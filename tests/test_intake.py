"""Tests for Starlette intake server, StoreApprovalResolver, and TemporalTicketDispatcher."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from temporalio.exceptions import WorkflowAlreadyStartedError

from eidos_factory.db import InMemoryFactoryStateStore, TicketRecord
from eidos_factory.forge_broker import ApprovalEvidence, GitHubForgeBroker, GitLabForgeBroker
from eidos_factory.intake import (
    DispatchReceipt,
    DispatchUnavailableError,
    DuplicateTicketError,
    StoreApprovalResolver,
    TemporalTicketDispatcher,
    TicketSubmission,
    create_intake_app,
)


class _FakeDispatcher:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.submissions: list[TicketSubmission] = []
        self.signals: list[ApprovalEvidence] = []
        self.error = error

    async def submit_ticket(self, submission: TicketSubmission) -> DispatchReceipt:
        if self.error is not None:
            raise self.error
        self.submissions.append(submission)
        return DispatchReceipt(
            ticket_id=submission.ticket_id,
            workflow_id=f"ticket-{submission.repo_id}-{submission.ticket_id}",
            mode=submission.mode,
        )

    async def signal_approval(self, evidence: ApprovalEvidence) -> bool:
        self.signals.append(evidence)
        return True


class _FakeWorkflowHandle:
    def __init__(self) -> None:
        self.signals: list[tuple[Any, Any]] = []

    async def signal(self, sig_fn: Any, arg: Any) -> None:
        self.signals.append((sig_fn, arg))


class _FakeTemporalClient:
    def __init__(self, *, duplicate: bool = False) -> None:
        self.started: list[dict[str, Any]] = []
        self.handle = _FakeWorkflowHandle()
        self.duplicate = duplicate

    async def start_workflow(self, fn: Any, arg: Any, *, id: str, task_queue: str) -> None:
        if self.duplicate:
            raise WorkflowAlreadyStartedError(id, "SinglePRTicketWorkflow")
        self.started.append({"fn": fn, "arg": arg, "id": id, "task_queue": task_queue})

    def get_workflow_handle(self, workflow_id: str) -> _FakeWorkflowHandle:
        return self.handle


def test_intake_bearer_auth_and_webhook_routing() -> None:
    """Verify INV-INTAKE-AUTH-FAIL-CLOSED and INV-INTAKE-WEBHOOK-BOUNDED across tickets and webhooks."""
    gh_secret = "gh-webhook-secret"
    gl_secret = "gl-webhook-secret"
    gh = GitHubForgeBroker(owner="mchawa", repo="demo", host_env={"GITHUB_WEBHOOK_SECRET": gh_secret})
    gl = GitLabForgeBroker(
        owner="mchawa",
        repo="demo",
        host_env={"GITLAB_WEBHOOK_TOKEN": gl_secret},
        allowed_approvers=["bob"],
    )
    gh_no_secret = GitHubForgeBroker(owner="mchawa", repo="demo", host_env={"GITHUB_WEBHOOK_SECRET": "   "})
    dispatcher = _FakeDispatcher()

    app = create_intake_app(
        dispatcher=dispatcher,
        github_broker=gh,
        gitlab_broker=gl,
        api_token_env="FACTORY_API_TOKEN",
        allowed_providers=frozenset({"anthropic", "openai"}),
        max_webhook_bytes=512,
        max_ticket_bytes=512,
        host_env={"FACTORY_API_TOKEN": "secret-bearer"},
    )
    app_dup = create_intake_app(
        dispatcher=_FakeDispatcher(error=DuplicateTicketError("exists")),
        host_env={"FACTORY_API_TOKEN": "secret-bearer"},
    )
    app_unavail = create_intake_app(
        dispatcher=_FakeDispatcher(error=DispatchUnavailableError("down")),
        host_env={"FACTORY_API_TOKEN": "secret-bearer"},
    )
    app_no_forges = create_intake_app(
        dispatcher=dispatcher,
        github_broker=gh_no_secret,
        api_token_env="FACTORY_API_TOKEN",
        allowed_providers=frozenset(),
        host_env={"FACTORY_API_TOKEN": "   "},
    )

    with pytest.raises(ValueError, match=">= 1"):
        create_intake_app(dispatcher=dispatcher, max_webhook_bytes=0)

    gh_payload = json.dumps(
        {
            "repository": {"full_name": "mchawa/demo"},
            "action": "created",
            "issue": {"number": 5, "state": "open", "pull_request": {}},
            "comment": {
                "body": "/approve-spec",
                "author_association": "OWNER",
                "user": {"login": "alice", "type": "User"},
            },
        }
    ).encode("utf-8")
    gh_sig = "sha256=" + hmac.new(gh_secret.encode("utf-8"), gh_payload, hashlib.sha256).hexdigest()

    gl_payload = json.dumps(
        {
            "project": {"path_with_namespace": "mchawa/demo"},
            "object_kind": "note",
            "user": {"username": "bob"},
            "object_attributes": {"noteable_type": "MergeRequest", "note": "/approve-spec"},
            "merge_request": {"iid": 9, "state": "opened"},
        }
    ).encode("utf-8")

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            health = await client.get("/healthz")
            assert health.status_code == 200
            assert health.json()["github_enabled"] is True and health.json()["gitlab_enabled"] is True

            assert (await client.post("/v1/tickets", json={})).status_code == 401
            assert (
                await client.post("/v1/tickets", headers={"Authorization": "Bearer wrong-token"}, json={})
            ).status_code == 401
            auth_headers = {"Authorization": "Bearer secret-bearer"}
            assert (await client.post("/v1/tickets", headers=auth_headers, content=b"x" * 600)).status_code == 413
            assert (await client.post("/v1/tickets", headers=auth_headers, content=b"{bad")).status_code == 400
            assert (await client.post("/v1/tickets", headers=auth_headers, json={"ticket_id": True})).status_code == 400

            # Disallowed provider, punctuation provider, and traversal file_paths rejected
            for bad_prov in ("unknown", "anthropic;rm"):
                bad_provider = {"ticket_id": 1, "title": "T", "provider": bad_prov, "model": "m"}
                assert (await client.post("/v1/tickets", headers=auth_headers, json=bad_provider)).status_code == 400
            bad_path = {
                "ticket_id": 1,
                "title": "T",
                "provider": "anthropic",
                "model": "m",
                "file_paths": ["../escape.py"],
            }
            assert (await client.post("/v1/tickets", headers=auth_headers, json=bad_path)).status_code == 400

            ok_req = await client.post(
                "/v1/tickets",
                headers=auth_headers,
                json={
                    "repo_id": 1,
                    "ticket_id": 101,
                    "title": "Add wave bisect",
                    "body": "Detailed body",
                    "priority": 10,
                    "mode": "planned",
                    "provider": "anthropic",
                    "model": "claude-sonnet-4-6",
                    "file_paths": ["./src/a.py"],
                },
            )
            assert ok_req.status_code == 202
            assert dispatcher.submissions[-1].body == "Detailed body"
            assert dispatcher.submissions[-1].priority == 10
            assert dispatcher.submissions[-1].file_paths == ("src/a.py",)

            # Oversized webhooks rejected with 413 BEFORE signature/JSON parsing
            oversized = b"x" * 600
            assert (await client.post("/webhooks/github", content=oversized)).status_code == 413
            assert (await client.post("/webhooks/gitlab", content=oversized)).status_code == 413

            # Invalid auth returns 401; malformed JSON with valid sig returns 400
            assert (await client.post("/webhooks/github", content=gh_payload)).status_code == 401
            assert (await client.post("/webhooks/gitlab", content=gl_payload)).status_code == 401

            bad_json = b"{broken"
            bad_sig = "sha256=" + hmac.new(gh_secret.encode("utf-8"), bad_json, hashlib.sha256).hexdigest()
            assert (
                await client.post(
                    "/webhooks/github",
                    headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": bad_sig},
                    content=bad_json,
                )
            ).status_code == 400

            gh_ok = await client.post(
                "/webhooks/github",
                headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": gh_sig},
                content=gh_payload,
            )
            assert gh_ok.status_code == 202 and gh_ok.json()["approver"] == "alice"

            gl_ok = await client.post("/webhooks/gitlab", headers={"X-Gitlab-Token": gl_secret}, content=gl_payload)
            assert gl_ok.status_code == 202 and gl_ok.json()["approver"] == "bob"

            ping = b'{"repository":{"full_name":"mchawa/demo"}}'
            ping_sig = "sha256=" + hmac.new(gh_secret.encode("utf-8"), ping, hashlib.sha256).hexdigest()
            ignored = await client.post(
                "/webhooks/github",
                headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": ping_sig},
                content=ping,
            )
            assert ignored.status_code == 200 and ignored.json()["ignored"] is True

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_dup), base_url="http://test") as client:
            dup_res = await client.post(
                "/v1/tickets",
                headers={"Authorization": "Bearer secret-bearer"},
                json={"ticket_id": 1, "title": "T", "provider": "anthropic", "model": "m"},
            )
            assert dup_res.status_code == 409

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_unavail), base_url="http://test") as client:
            unavail_res = await client.post(
                "/v1/tickets",
                headers={"Authorization": "Bearer secret-bearer"},
                json={"ticket_id": 1, "title": "T", "provider": "anthropic", "model": "m"},
            )
            assert unavail_res.status_code == 503

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_no_forges), base_url="http://test"
        ) as client:
            missing_secret = await client.post("/webhooks/github", content=gh_payload)
            assert missing_secret.status_code == 503
            assert "GITHUB_WEBHOOK_SECRET" not in missing_secret.text
            assert (await client.post("/webhooks/gitlab", content=gl_payload)).status_code == 404
            assert (
                await client.post("/v1/tickets", headers={"Authorization": "Bearer secret-bearer"}, json={})
            ).status_code == 401
            assert (
                await client.post("/v1/tickets", headers={"Authorization": "Bearer    "}, json={})
            ).status_code == 401

        # StoreApprovalResolver + TemporalTicketDispatcher end-to-end wiring with strict forge->repo_id isolation
        store = InMemoryFactoryStateStore()
        store.seed_ticket(
            TicketRecord(
                id=101,
                repo_id=1,
                title="Test",
                body="Body",
                mode="planned",
                state="awaiting_spec_approval",
                pr_number=5,
                base_commit_sha="deadbeef",
                approved_contract_hash="ab" * 32,
            )
        )
        fake_client = _FakeTemporalClient()
        t_disp = TemporalTicketDispatcher(
            fake_client,
            base_queue="eidos-factory",
            approval_resolver=StoreApprovalResolver(store, repo_ids_by_forge={"github": 1, "gitlab": 2}),
        )
        receipt = await t_disp.submit_ticket(
            TicketSubmission(
                repo_id=1,
                ticket_id=101,
                title="Test",
                body="Body",
                mode="planned",
                provider="openai",
                model="gpt-5",
                priority=7,
            )
        )
        assert receipt.workflow_id == "ticket-1-101"
        assert fake_client.started[0]["arg"].body == "Body"
        assert fake_client.started[0]["arg"].priority == 7

        # GitLab MR !5 must NOT spoof GitHub PR #5 on repo_id 1
        ev_cross_forge = ApprovalEvidence(forge="gitlab", pr_number=5, approver="mallory", trigger="comment_command")
        assert await t_disp.signal_approval(ev_cross_forge) is False

        # Stale head_sha must NOT approve ticket 101
        ev_stale = ApprovalEvidence(forge="github", pr_number=5, approver="alice", trigger="label", head_sha="cafebabe")
        assert await t_disp.signal_approval(ev_stale) is False

        ev = ApprovalEvidence(forge="github", pr_number=5, approver="alice", trigger="label", head_sha="deadbeef")
        assert await t_disp.signal_approval(ev) is True
        assert fake_client.handle.signals[0][1].contract_hash == "ab" * 32

        ev_missing = ApprovalEvidence(forge="github", pr_number=99, approver="alice", trigger="comment_command")
        assert await t_disp.signal_approval(ev_missing) is False

        # Unmapped forge returns None
        unmapped_resolver = StoreApprovalResolver(store, repo_ids_by_forge={"github": 1})
        assert await unmapped_resolver.resolve(ev_cross_forge) is None

        dup_disp = TemporalTicketDispatcher(_FakeTemporalClient(duplicate=True))
        with pytest.raises(DuplicateTicketError):
            await dup_disp.submit_ticket(
                TicketSubmission(
                    repo_id=1, ticket_id=1, title="T", body="", mode="direct", provider="openai", model="m"
                )
            )

    asyncio.run(_run())
