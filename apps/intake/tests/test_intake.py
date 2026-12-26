"""Tests for Starlette intake server, StoreApprovalResolver, and TemporalTicketDispatcher."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from factory_core.db import InMemoryFactoryStateStore, LockRequest, TicketRecord
from factory_core.forge_broker import ApprovalEvidence, GitHubForgeBroker, GitLabForgeBroker, PRClosedEvent
from intake import (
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
        self.closed_events: list[PRClosedEvent] = []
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

    async def handle_pr_closed(self, event: PRClosedEvent) -> list[int]:
        self.closed_events.append(event)
        return [101]


class _FakeWorkflowHandle:
    def __init__(self, *, rpc_error_status: RPCStatusCode | None = None) -> None:
        self.signals: list[tuple[Any, Any]] = []
        self.rpc_error_status = rpc_error_status

    async def signal(self, sig_fn: Any, arg: Any) -> None:
        if self.rpc_error_status is not None:
            raise RPCError("wf missing", self.rpc_error_status, b"")
        self.signals.append((sig_fn, arg))


class _FakeTemporalClient:
    def __init__(self, *, duplicate: bool = False, signal_error_status: RPCStatusCode | None = None) -> None:
        self.started: list[dict[str, Any]] = []
        self.handled_workflow_ids: list[str] = []
        self.handle = _FakeWorkflowHandle(rpc_error_status=signal_error_status)
        self.duplicate = duplicate

    async def start_workflow(
        self,
        fn: Any,
        arg: Any,
        *,
        id: str,
        task_queue: str,
        id_reuse_policy: Any = None,
    ) -> None:
        if self.duplicate:
            raise WorkflowAlreadyStartedError(id, "SinglePRTicketWorkflow")
        self.started.append(
            {"fn": fn, "arg": arg, "id": id, "task_queue": task_queue, "id_reuse_policy": id_reuse_policy}
        )

    def get_workflow_handle(self, workflow_id: str) -> _FakeWorkflowHandle:
        self.handled_workflow_ids.append(workflow_id)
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

            gh_closed = json.dumps(
                {
                    "repository": {"full_name": "mchawa/demo"},
                    "action": "closed",
                    "pull_request": {"number": 5, "merged": True, "head": {"ref": "factory/ticket-101"}},
                }
            ).encode("utf-8")
            gh_closed_sig = "sha256=" + hmac.new(gh_secret.encode("utf-8"), gh_closed, hashlib.sha256).hexdigest()
            closed_res = await client.post(
                "/webhooks/github",
                headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": gh_closed_sig},
                content=gh_closed,
            )
            assert closed_res.status_code == 200
            assert closed_res.json()["handled"] is True and closed_res.json()["released_tickets"] == [101]
            assert dispatcher.closed_events[-1].merged is True

            # Verify ForgeBrokerError raised by verify_and_parse_pr_closed maps cleanly to 400 (not 500)
            from factory_core.forge_broker import ForgeBrokerError

            orig_parse_closed: Any = gh.verify_and_parse_pr_closed

            def _raise_closed(**kwargs: Any) -> Any:
                raise ForgeBrokerError("malformed close payload")

            gh.verify_and_parse_pr_closed = _raise_closed  # type: ignore[method-assign]
            try:
                bad_closed = await client.post(
                    "/webhooks/github",
                    headers={
                        "X-GitHub-Event": "pull_request",
                        "X-Hub-Signature-256": gh_closed_sig,
                    },
                    content=gh_closed,
                )
                assert bad_closed.status_code == 400
            finally:
                gh.verify_and_parse_pr_closed = orig_parse_closed  # type: ignore[method-assign]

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

        # StoreApprovalResolver + TemporalTicketDispatcher end-to-end wiring with upsert_ticket, REJECT_DUPLICATE,
        # strict forge->repo_id isolation, and PR-closed lock release (C6, C9, H7).
        store = InMemoryFactoryStateStore()
        fake_client = _FakeTemporalClient()
        t_disp = TemporalTicketDispatcher(
            fake_client,
            base_queue="eidos-factory",
            approval_resolver=StoreApprovalResolver(store, repo_ids_by_forge={"github": 1, "gitlab": 2}),
            state_store=store,
            repo_ids_by_forge={"github": 1, "gitlab": 2},
            reviewer_provider="openai",
        )
        receipt = await t_disp.submit_ticket(
            TicketSubmission(
                repo_id=1,
                ticket_id=101,
                title="Test",
                body="Body",
                mode="planned",
                provider="anthropic",
                model="claude-sonnet-4-6",
                priority=7,
            )
        )
        assert receipt.workflow_id == "ticket-1-101"
        assert store.get_ticket(101) is not None
        assert fake_client.started[0]["fn"] == "SinglePRTicketWorkflow"
        assert fake_client.started[0]["id_reuse_policy"] == WorkflowIDReusePolicy.REJECT_DUPLICATE
        assert fake_client.started[0]["arg"].body == "Body"
        assert fake_client.started[0]["arg"].priority == 7
        assert fake_client.started[0]["arg"].reviewer_provider == "openai"

        # Cross-repo ticket_id reuse rejected cleanly
        with pytest.raises(DuplicateTicketError, match="already belongs to repo_id=1"):
            await t_disp.submit_ticket(
                TicketSubmission(
                    repo_id=2, ticket_id=101, title="Other", body="", mode="direct", provider="openai", model="m"
                )
            )

        await store.record_draft_pr(
            101,
            pr_number=5,
            branch_name="factory/ticket-101",
            draft_head_sha="deadbeef",
            dlt_id="DLT-2026-101",
            approved_contract_hash="ab" * 32,
        )

        # GitLab MR !5 must NOT spoof GitHub PR #5 on repo_id 1
        ev_cross_forge = ApprovalEvidence(forge="gitlab", pr_number=5, approver="mallory", trigger="comment_command")
        assert await t_disp.signal_approval(ev_cross_forge) is False

        # Stale head_sha must NOT approve ticket 101
        ev_stale = ApprovalEvidence(forge="github", pr_number=5, approver="alice", trigger="label", head_sha="cafebabe")
        assert await t_disp.signal_approval(ev_stale) is False

        ev = ApprovalEvidence(forge="github", pr_number=5, approver="alice", trigger="label", head_sha="deadbeef")
        assert await t_disp.signal_approval(ev) is True
        assert fake_client.handle.signals[0][0] == "approve_spec"
        assert fake_client.handle.signals[0][1].contract_hash == "ab" * 32
        approved_ticket = store.get_ticket(101)
        assert approved_ticket is not None and approved_ticket.approved_by == "alice"

        # Temporal NOT_FOUND returns False (HTTP 200) instead of raising 503
        not_found_disp = TemporalTicketDispatcher(
            _FakeTemporalClient(signal_error_status=RPCStatusCode.NOT_FOUND),
            approval_resolver=StoreApprovalResolver(store, repo_ids_by_forge={"github": 1}),
        )
        assert await not_found_disp.signal_approval(ev) is False

        # PR merged webhook releases held delta_locks and marks ticket merged (C9)
        await store.try_acquire_locks(1, 101, [LockRequest("entity_direct", "CMP-DEMO", "modify")])
        assert len(await store.list_active_locks(1)) == 1
        released = await t_disp.handle_pr_closed(PRClosedEvent(forge="github", pr_number=5, merged=True))
        assert released == [101]
        assert await store.list_active_locks(1) == []
        merged_ticket = store.get_ticket(101)
        assert merged_ticket is not None and merged_ticket.state == "merged"

        ev_missing = ApprovalEvidence(forge="github", pr_number=99, approver="alice", trigger="comment_command")
        assert await t_disp.signal_approval(ev_missing) is False

        # Unmapped forge returns None
        unmapped_resolver = StoreApprovalResolver(store, repo_ids_by_forge={"github": 1})
        assert await unmapped_resolver.resolve(ev_cross_forge) is None

        # Retried ticket (attempts > 0) resolves to ticket-{repo_id}-{ticket_id}-attempt-{attempts}
        store.seed_ticket(
            TicketRecord(
                id=102,
                repo_id=1,
                title="Retried ticket",
                body="Body",
                mode="planned",
                state="awaiting_spec_approval",
                pr_number=6,
                attempts=2,
                base_commit_sha="11223344",
                approved_contract_hash="cd" * 32,
            )
        )
        ev_retried = ApprovalEvidence(
            forge="github", pr_number=6, approver="alice", trigger="comment_command", head_sha="11223344"
        )
        resolved_retried = await unmapped_resolver.resolve(ev_retried)
        assert resolved_retried == ("ticket-1-102-attempt-2", "cd" * 32)

        dup_disp = TemporalTicketDispatcher(_FakeTemporalClient(duplicate=True))
        with pytest.raises(DuplicateTicketError):
            await dup_disp.submit_ticket(
                TicketSubmission(
                    repo_id=1, ticket_id=1, title="T", body="", mode="direct", provider="openai", model="m"
                )
            )

    asyncio.run(_run())


@pytest.mark.invariant
def test_intake_retried_ticket_approval_persists_db_and_audit() -> None:
    """Verify INV-INTAKE-RETRIED-APPROVAL-PERSISTS and persistent circuit-breaker gating on intake POST /v1/tickets."""
    from intake import CircuitBreakerOpenError

    async def _run() -> None:
        store = InMemoryFactoryStateStore()
        store.seed_ticket(
            TicketRecord(
                id=202,
                repo_id=1,
                title="Retried planned ticket",
                body="Body",
                mode="planned",
                state="awaiting_spec_approval",
                pr_number=19,
                attempts=2,
                draft_head_sha="99aabbcc" * 5,
                approved_contract_hash="ef" * 32,
            )
        )
        resolver = StoreApprovalResolver(store, repo_ids_by_forge={"github": 1})
        fake_client = _FakeTemporalClient()
        dispatcher = TemporalTicketDispatcher(
            fake_client,
            approval_resolver=resolver,
            state_store=store,
            repo_ids_by_forge={"github": 1},
        )
        ev = ApprovalEvidence(
            forge="github",
            pr_number=19,
            approver="reviewer-bob",
            trigger="comment_command",
            head_sha="99aabbcc" * 5,
        )
        assert await dispatcher.signal_approval(ev) is True
        assert fake_client.handled_workflow_ids[-1] == "ticket-1-202-attempt-2"
        assert len(fake_client.handle.signals) == 1

        # DB approval metadata and audit_events must be recorded for retried workflows (-attempt-N)
        persisted = await store.fetch_ticket(202)
        assert persisted is not None
        assert persisted.approved_by == "reviewer-bob"
        assert persisted.approved_contract_hash == "ef" * 32
        assert any(
            ev_rec.ticket_id == 202
            and ev_rec.event_type == "spec_approved"
            and ev_rec.actor == "webhook:github:reviewer-bob"
            for ev_rec in store.audit_events
        )

        # Persisted open circuit breaker blocks POST /v1/tickets with HTTP 503 while webhooks continue draining
        await store.set_circuit_breaker(
            state="open",
            manual_override=True,
            reason="429 storm",
            updated_by="ops",
        )
        with pytest.raises(CircuitBreakerOpenError, match="circuit breaker is open"):
            await dispatcher.submit_ticket(
                TicketSubmission(
                    repo_id=1, ticket_id=303, title="Blocked", body="", mode="direct", provider="openai", model="m"
                )
            )
        assert await store.fetch_ticket(303) is None

        app = create_intake_app(dispatcher=dispatcher, host_env={"FACTORY_API_TOKEN": "tok-sec"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/v1/tickets",
                headers={"Authorization": "Bearer tok-sec"},
                json={
                    "repo_id": 1,
                    "ticket_id": 304,
                    "title": "Blocked via HTTP",
                    "provider": "openai",
                    "model": "gpt-5",
                },
            )
            assert resp.status_code == 503
            assert "circuit breaker" in resp.json()["error"].lower()

            # Resetting the persisted breaker re-enables intake submission
            await store.set_circuit_breaker(state="closed", manual_override=False, reason="recovered", updated_by="ops")
            ok_resp = await client.post(
                "/v1/tickets",
                headers={"Authorization": "Bearer tok-sec"},
                json={"repo_id": 1, "ticket_id": 304, "title": "Allowed again", "provider": "openai", "model": "gpt-5"},
            )
            assert ok_resp.status_code == 202

    asyncio.run(_run())


def test_intake_push_webhook_triggers_idempotent_rebuild() -> None:
    """Verify INV-INTAKE-PUSH-REBUILD-TRIGGER: GitHub/GitLab default-branch pushes trigger fail-open index rebuilds."""
    import hashlib
    import hmac

    import orjson

    def _gh_sig(secret: str, body: bytes) -> str:
        return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

    async def _run() -> None:
        store = InMemoryFactoryStateStore()
        await store.ensure_default_settings(setup_completed=True, spec_approval={"allowed_approvers": []})
        gh_repo = await store.register_repo(
            "acme/api",
            "github",
            default_branch="main",
            webhook_secret_env="GH_SECRET",
        )
        gl_repo = await store.register_repo(
            "acme/group/web",
            "gitlab",
            default_branch="main",
            webhook_secret_env="GL_SECRET",
        )

        rebuild_calls: list[tuple[str, str, dict[str, object]]] = []
        fail_index = False

        def _index_handler(req: httpx.Request) -> httpx.Response:
            if fail_index:
                raise httpx.ConnectError("index-service down")
            rebuild_calls.append((str(req.url), req.headers.get("authorization", ""), orjson.loads(req.content)))
            return httpx.Response(202, json={"status": "queued"})

        index_client = httpx.AsyncClient(transport=httpx.MockTransport(_index_handler))
        host_env = {
            "FACTORY_API_TOKEN": "ctrl-admin-tok",
            "GH_SECRET": "gh-sec",
            "GL_SECRET": "gl-sec",
        }
        disp = _FakeDispatcher()
        app = create_intake_app(
            dispatcher=disp,
            state_store=store,
            index_service_url="http://index-service:8081",
            index_http_client=index_client,
            host_env=host_env,
        )

        sha = "a" * 40
        zero_sha = "0" * 40
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                # 1. Verified GitHub default-branch push triggers rebuild with FACTORY_API_TOKEN
                gh_body = orjson.dumps(
                    {"ref": "refs/heads/main", "after": sha, "repository": {"full_name": "acme/api"}}
                )
                gh_res = await client.post(
                    "/webhooks/github",
                    headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-sec", gh_body)},
                    content=gh_body,
                )
                assert gh_res.status_code == 202
                assert gh_res.json()["rebuild_triggered"] is True
                assert len(rebuild_calls) == 1
                assert rebuild_calls[0][0] == f"http://index-service:8081/v1/repos/{gh_repo.id}/index-snapshot/rebuild"
                assert rebuild_calls[0][1] == "Bearer ctrl-admin-tok"
                assert rebuild_calls[0][2] == {"sha": sha, "wait": False}

                # 2. Non-default branch, tag push, and branch deletion are ignored cleanly
                for bad_ref, bad_sha in (
                    ("refs/heads/feature", sha),
                    ("refs/tags/v1.0.0", sha),
                    ("refs/heads/main", zero_sha),
                ):
                    body = orjson.dumps({"ref": bad_ref, "after": bad_sha, "repository": {"full_name": "acme/api"}})
                    r = await client.post(
                        "/webhooks/github",
                        headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-sec", body)},
                        content=body,
                    )
                    assert r.status_code == 200 and r.json()["ignored"] is True
                assert len(rebuild_calls) == 1

                # 3. GitLab Push Hook works even with empty allowed_approvers (approvals remain fail-closed)
                gl_body = orjson.dumps(
                    {
                        "object_kind": "push",
                        "ref": "refs/heads/main",
                        "after": sha,
                        "project": {"path_with_namespace": "acme/group/web"},
                    }
                )
                gl_res = await client.post(
                    "/webhooks/gitlab",
                    headers={"X-Gitlab-Event": "Push Hook", "X-Gitlab-Token": "gl-sec"},
                    content=gl_body,
                )
                assert gl_res.status_code == 202
                assert gl_res.json()["repo_id"] == gl_repo.id
                assert len(rebuild_calls) == 2

                # 4. Fail-open when index-service is unreachable: webhook still returns 200 with rebuild_triggered=False
                fail_index = True
                fail_open_res = await client.post(
                    "/webhooks/github",
                    headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _gh_sig("gh-sec", gh_body)},
                    content=gh_body,
                )
                assert fail_open_res.status_code == 200
                assert fail_open_res.json()["handled"] is True
                assert fail_open_res.json()["rebuild_triggered"] is False
        finally:
            await index_client.aclose()

        # Finding #10: create_intake_app validates index_service_url eagerly at startup
        for bad_index_url in (
            "ftp://index-service:8081",
            "https://user:pass@index-service:8081",
            "https://index-service:8081?q=1",
            "https://index-service:8081#frag",
            'https://index-service:8081/"bad',
        ):
            with pytest.raises(ValueError, match="index_service_url"):
                create_intake_app(dispatcher=disp, index_service_url=bad_index_url)

    asyncio.run(_run())
