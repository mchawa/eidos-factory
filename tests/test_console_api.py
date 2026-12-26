"""Tests for CNT-FACTORY-CONSOLE-API endpoints, auth, audit logging, blast radius, and SSE."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from starlette.testclient import TestClient

from eidos_factory.config import load_factory_config
from eidos_factory.console_api import (
    ArchiveTriggerReceipt,
    ConsoleMutationError,
    HttpBlastRadiusClient,
    LocalBlastRadiusClient,
    TemporalConsoleController,
    WaveTriggerReceipt,
    build_lock_contention_graph,
    create_console_api_app,
)
from eidos_factory.db import (
    InMemoryFactoryStateStore,
    LockRequest,
    RepoRecord,
    TicketRecord,
    WaveBatchRecord,
    WorkerRunRecord,
)
from eidos_factory.forge_broker import CommitStatusReport, ForgeBrokerError
from eidos_factory.index_service import IndexServiceError

REPO_ROOT = Path(__file__).resolve().parents[1]
VALID_HASH = "a1b2c3d4" * 8
ALT_HASH = "f0e1d2c3" * 8
API_TOKEN = "console-secret-token-42"


class _FakeController:
    def __init__(self, *, fail_start: bool = False, fail_signal: bool = False, fail_archive: bool = False) -> None:
        self.started: list[dict[str, Any]] = []
        self.signals: list[dict[str, Any]] = []
        self.cancelled: list[tuple[int, int, int]] = []
        self.archives: list[dict[str, Any]] = []
        self.waves: list[dict[str, Any]] = []
        self.fail_start = fail_start
        self.fail_signal = fail_signal
        self.fail_archive = fail_archive

    async def start_ticket_workflow(
        self,
        *,
        workflow_id: str,
        repo_id: int,
        ticket_id: int,
        mode: str,
        title: str,
        body: str,
        provider: str,
        model: str,
        priority: int,
        file_paths: tuple[str, ...],
    ) -> str:
        if self.fail_start:
            raise ConsoleMutationError("Temporal down", status_code=503)
        self.started.append(
            {
                "workflow_id": workflow_id,
                "repo_id": repo_id,
                "ticket_id": ticket_id,
                "mode": mode,
                "title": title,
                "provider": provider,
                "model": model,
                "priority": priority,
                "file_paths": file_paths,
            }
        )
        return workflow_id

    async def signal_spec_approval(
        self,
        *,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        approver: str,
        contract_hash: str,
        attempts: int = 0,
    ) -> None:
        if self.fail_signal:
            raise ConsoleMutationError("Temporal signal failed", status_code=503)
        self.signals.append(
            {
                "repo_id": repo_id,
                "ticket_id": ticket_id,
                "pr_number": pr_number,
                "approver": approver,
                "contract_hash": contract_hash,
                "attempts": attempts,
            }
        )

    async def cancel_ticket_workflow(self, *, repo_id: int, ticket_id: int, attempts: int = 0) -> bool:
        self.cancelled.append((repo_id, ticket_id, attempts))
        return True

    async def trigger_delta_archive(self, *, repo_id: int, repo_slug: str, keep_recent: int) -> ArchiveTriggerReceipt:
        if self.fail_archive:
            raise ConsoleMutationError("Archive unavailable", status_code=503)
        self.archives.append({"repo_id": repo_id, "repo_slug": repo_slug, "keep_recent": keep_recent})
        return ArchiveTriggerReceipt(
            workflow_id=f"delta-archive-{repo_id}-abcd1234",
            repo_id=repo_id,
            repo_slug=repo_slug,
            keep_recent=keep_recent,
        )

    async def trigger_wave_merge(
        self,
        *,
        repo_id: int,
        repo_slug: str,
        wave_prefix: str = "eidos/wave",
        max_batch_size: int = 15,
        check_baseline: bool = True,
    ) -> WaveTriggerReceipt:
        if self.fail_archive:
            raise ConsoleMutationError("Wave unavailable", status_code=503)
        self.waves.append(
            {
                "repo_id": repo_id,
                "repo_slug": repo_slug,
                "wave_prefix": wave_prefix,
                "max_batch_size": max_batch_size,
                "check_baseline": check_baseline,
            }
        )
        return WaveTriggerReceipt(
            workflow_id=f"wave-merge-{repo_id}-abcd1234",
            repo_id=repo_id,
            repo_slug=repo_slug,
            wave_prefix=wave_prefix,
            max_batch_size=max_batch_size,
            check_baseline=check_baseline,
        )


class _FakeForgeBroker:
    def __init__(self, *, fail: bool = False) -> None:
        self.statuses: list[CommitStatusReport] = []
        self.fail = fail

    async def set_commit_status(self, report: CommitStatusReport) -> None:
        if self.fail:
            raise ForgeBrokerError("GitHub rate limited")
        self.statuses.append(report)


class _FakeBlastClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    async def get_blast_radius(
        self,
        target: str,
        *,
        depth: int = 2,
        min_confidence: str = "derived",
    ) -> dict[str, Any]:
        if self.fail:
            raise IndexServiceError("Index failed", status_code=502, public_message="Index backend unavailable.")
        return {
            "target": target,
            "depth": depth,
            "min_confidence": min_confidence,
            "affected_entities": ["CMP-DB-REPOSITORY", {"id": "CNT-FACTORY-DB"}],
            "files": ["packages/factory-core/src/eidos_factory/db/repository.py"],
        }


def _seed_store() -> InMemoryFactoryStateStore:
    store = InMemoryFactoryStateStore()
    now = datetime.now(UTC)
    store.seed_repo(RepoRecord(id=1, slug="mchawa/eidos-factory", forge="github", indexed_main_sha="abc123def456"))
    store.seed_ticket(
        TicketRecord(
            id=1,
            repo_id=1,
            title="Add console approval inbox",
            body="Detailed body",
            mode="planned",
            state="awaiting_spec_approval",
            pr_number=101,
            dlt_id="DLT-2026-007",
            branch_name="factory/ticket-1",
            base_commit_sha="deadbeef" * 5,
            approved_contract_hash=VALID_HASH,
            priority=10,
            created_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=15),
        )
    )
    store.seed_ticket(
        TicketRecord(
            id=2,
            repo_id=1,
            title="Refactor DB lock acquisition",
            body="Body 2",
            mode="planned",
            state="building",
            pr_number=102,
            dlt_id="DLT-2026-008",
            branch_name="factory/ticket-2",
            priority=20,
        )
    )
    store.seed_ticket(
        TicketRecord(
            id=3,
            repo_id=1,
            title="Waiting on DB lock",
            body="Body 3",
            mode="direct",
            state="waiting_lock",
            priority=30,
        )
    )
    store.seed_ticket(
        TicketRecord(
            id=4,
            repo_id=1,
            title="Merged wave PR",
            body="Body 4",
            mode="planned",
            state="merged",
            pr_number=99,
            dlt_id="DLT-2026-006",
            gate_passed_at=now - timedelta(minutes=20),
            merged_at=now - timedelta(minutes=10),
        )
    )
    store.seed_ticket(
        TicketRecord(
            id=5,
            repo_id=1,
            title="Failed verification run",
            body="Body 5",
            mode="direct",
            state="failed",
            attempts=1,
        )
    )
    store.seed_worker_run(
        WorkerRunRecord(
            id=11,
            ticket_id=2,
            stage="build",
            provider="anthropic",
            model="claude-sonnet-4-6",
            harness="goose",
            sandbox_name="pod-2-build",
            input_tokens=12000,
            output_tokens=3000,
            started_at=now - timedelta(minutes=5),
            finished_at=None,
        )
    )
    store.seed_worker_run(
        WorkerRunRecord(
            id=12,
            ticket_id=4,
            stage="build",
            provider="openai",
            model="gpt-5",
            harness="goose",
            sandbox_name="pod-4-build",
            exit_code=0,
            input_tokens=20000,
            output_tokens=5000,
            patch_sha256="11" * 32,
            started_at=now - timedelta(minutes=30),
            finished_at=now - timedelta(minutes=25),
        )
    )
    store.seed_wave_batch(
        WaveBatchRecord(
            id=1,
            repo_id=1,
            wave_branch="factory/wave-1",
            state="bisecting",
            ticket_ids=(2, 4, 5),
            created_at=now - timedelta(minutes=12),
        )
    )

    async def _seed_locks() -> None:
        await store.try_acquire_locks(
            1,
            2,
            [
                LockRequest("entity_direct", "CMP-DB-REPOSITORY", "modify"),
                LockRequest("file_path", "packages/factory-core/src/eidos_factory/db/repository.py", "modify"),
            ],
        )
        await store.try_acquire_locks(
            1,
            3,
            [LockRequest("entity_direct", "CMP-DB-REPOSITORY", "modify")],
        )

    asyncio.run(_seed_locks())
    return store


def _make_client(
    *,
    store: InMemoryFactoryStateStore | None = None,
    controller: _FakeController | None = None,
    github_broker: Any = None,
    blast_client: Any = None,
    host_env: dict[str, str] | None = None,
    sse_max_events: int | None = 1,
) -> tuple[TestClient, InMemoryFactoryStateStore, _FakeController]:
    cfg = load_factory_config(REPO_ROOT / "factory.yaml")
    st = store or _seed_store()
    ctrl = controller or _FakeController()
    env = {"FACTORY_API_TOKEN": API_TOKEN} if host_env is None else host_env
    app = create_console_api_app(
        store=st,
        controller=ctrl,
        config=cfg,
        github_broker=github_broker,
        blast_radius_client=blast_client,
        host_env=env,
        sse_heartbeat_seconds=0.05,
        sse_max_events=sse_max_events,
    )
    return TestClient(app), st, ctrl


def test_console_api_auth_fail_closed() -> None:
    """Verify INV-CONSOLE-API-AUTH-FAIL-CLOSED: every /v1/* endpoint rejects missing/bad/unset Bearer tokens with 401."""
    client, _, _ = _make_client(blast_client=_FakeBlastClient())
    assert client.get("/healthz").status_code == 200

    protected_routes = [
        ("GET", "/v1/overview"),
        ("GET", "/v1/config"),
        ("GET", "/v1/metrics/readiness"),
        ("GET", "/v1/tickets"),
        ("POST", "/v1/tickets"),
        ("GET", "/v1/tickets/1"),
        ("POST", "/v1/tickets/1/approve-spec"),
        ("POST", "/v1/tickets/1/cancel"),
        ("POST", "/v1/tickets/5/retry"),
        ("POST", "/v1/tickets/2/release-locks"),
        ("POST", "/v1/tickets/4/flags"),
        ("GET", "/v1/locks"),
        ("GET", "/v1/waves"),
        ("POST", "/v1/waves/run"),
        ("POST", "/v1/blast-radius"),
        ("GET", "/v1/circuit-breaker"),
        ("POST", "/v1/circuit-breaker/trip"),
        ("POST", "/v1/circuit-breaker/reset"),
        ("POST", "/v1/maintenance/archive"),
        ("GET", "/v1/audit-events"),
        ("GET", "/v1/events/stream"),
    ]
    for method, path in protected_routes:
        assert client.request(method, path).status_code == 401, path
        assert client.request(method, path, headers={"Authorization": "Bearer wrong"}).status_code == 401, path

    # Unset FACTORY_API_TOKEN also fails closed even if caller passes a token
    unset_client, _, _ = _make_client(host_env={"FACTORY_API_TOKEN": "   "})
    assert unset_client.get("/v1/overview", headers={"Authorization": f"Bearer {API_TOKEN}"}).status_code == 401


def test_console_config_never_leaks_secret_values() -> None:
    """Verify INV-CONSOLE-NO-SECRET-LEAKAGE: /v1/config and /v1/overview expose env var names only, never secret values."""
    secrets = {
        "FACTORY_API_TOKEN": API_TOKEN,
        "DATABASE_URL": "postgresql://eidos:super-db-secret@pg:5432/factory",
        "ANTHROPIC_API_KEY": "sk-ant-ultra-secret-value",
        "OPENAI_API_KEY": "sk-openai-ultra-secret-value",
        "GEMINI_API_KEY": "AIza-gemini-ultra-secret-value",
        "GITHUB_TOKEN": "ghp_ultra_secret_token",
    }
    client, _, _ = _make_client(host_env=secrets)
    headers = {"Authorization": f"Bearer {API_TOKEN}"}

    cfg_resp = client.get("/v1/config", headers=headers)
    assert cfg_resp.status_code == 200
    cfg_text = cfg_resp.text
    cfg_json = cfg_resp.json()
    assert cfg_json["x_eidos"]["providers"]["anthropic"]["api_key_env"] == "ANTHROPIC_API_KEY"
    assert cfg_json["name"] == "eidos-factory"

    ov_resp = client.get("/v1/overview", headers=headers)
    assert ov_resp.status_code == 200
    combined = cfg_text + ov_resp.text
    for secret_value in secrets.values():
        assert secret_value not in combined


def test_console_approve_spec_enforces_contract_hash_and_state() -> None:
    """Verify INV-CONSOLE-APPROVAL-HASH-GUARD: approve-spec requires awaiting_spec_approval and exact 64-hex hash match."""
    broker = _FakeForgeBroker()
    client, store, ctrl = _make_client(github_broker=broker)
    headers = {"Authorization": f"Bearer {API_TOKEN}", "X-Factory-Actor": "alice-maintainer"}

    # Bad hash format -> 400
    assert (
        client.post("/v1/tickets/1/approve-spec", headers=headers, json={"contract_hash": "short"}).status_code == 400
    )
    # Mismatched 64-hex hash -> 409 and zero Temporal signals
    mismatch = client.post("/v1/tickets/1/approve-spec", headers=headers, json={"contract_hash": ALT_HASH})
    assert mismatch.status_code == 409
    assert ctrl.signals == []

    # Wrong ticket state (ticket 2 is building) -> 409
    wrong_state = client.post("/v1/tickets/2/approve-spec", headers=headers, json={"contract_hash": VALID_HASH})
    assert wrong_state.status_code == 409

    # Valid hash + awaiting_spec_approval -> 202, signals Temporal, posts forge status, transitions to waiting_lock, audits
    ok = client.post("/v1/tickets/1/approve-spec", headers=headers, json={"contract_hash": VALID_HASH.upper()})
    assert ok.status_code == 202
    body = ok.json()
    assert body["approved"] is True
    assert body["forge_status_posted"] is True
    assert body["ticket"]["state"] == "waiting_lock"
    assert body["ticket"]["approved_by"] == "alice-maintainer"
    assert len(ctrl.signals) == 1
    assert ctrl.signals[0]["contract_hash"] == VALID_HASH
    assert len(broker.statuses) == 1
    assert broker.statuses[0].context == "eidos/spec-approved"
    assert any(
        ev.event_type == "spec_approved_via_console" and ev.actor == "alice-maintainer" for ev in store.audit_events
    )


def test_console_mutations_record_audit_events_and_enforce_guards() -> None:
    """Verify INV-CONSOLE-MUTATION-AUDIT-LOG: all mutating console actions append audit_events and enforce safety guards."""
    client, store, ctrl = _make_client(blast_client=_FakeBlastClient())
    headers = {"Authorization": f"Bearer {API_TOKEN}", "X-Factory-Actor": "ops-marwan"}

    # 1. Submit new ticket
    sub = client.post(
        "/v1/tickets",
        headers=headers,
        json={
            "repo_id": 1,
            "title": "Add lock contention graph",
            "body": "Visualize delta_locks",
            "mode": "planned",
            "provider": "anthropic",
            "model": "claude-sonnet-4-6",
            "priority": 15,
            "file_paths": ["packages/factory-core/src/eidos_factory/db/repository.py"],
        },
    )
    assert sub.status_code == 202
    new_tid = sub.json()["ticket"]["id"]
    assert ctrl.started[-1]["ticket_id"] == new_tid

    # 2. Force release locks on ticket 2
    rel = client.post("/v1/tickets/2/release-locks", headers=headers, json={"reason": "Stale pod"})
    assert rel.status_code == 200
    assert rel.json()["released_count"] == 2

    # 3. Cancel ticket 3 (releases its declared lock + cancels workflow)
    can = client.post("/v1/tickets/3/cancel", headers=headers, json={"reason": "Superseded"})
    assert can.status_code == 200
    assert can.json()["ticket"]["state"] == "cancelled"
    assert can.json()["released_locks"] == 1
    assert ctrl.cancelled[-1] == (1, 3, 0)
    # Merged ticket 4 cannot be cancelled -> 409
    assert client.post("/v1/tickets/4/cancel", headers=headers, json={}).status_code == 409

    # 4. Retry failed ticket 5 -> 202, increments attempt to 2
    ret = client.post("/v1/tickets/5/retry", headers=headers, json={"provider": "openai", "model": "gpt-5"})
    assert ret.status_code == 202
    assert ret.json()["ticket"]["attempts"] == 2
    assert ret.json()["workflow_id"] == "ticket-1-5-attempt-2"
    # Active ticket 2 cannot be retried -> 409
    assert client.post("/v1/tickets/2/retry", headers=headers, json={}).status_code == 409

    # 5. Update outcome flags on merged ticket 4 (reject reverted=True on non-merged ticket 2)
    assert client.post("/v1/tickets/2/flags", headers=headers, json={"reverted": True}).status_code == 400
    flg = client.post("/v1/tickets/4/flags", headers=headers, json={"missed_conflict": True, "reverted": True})
    assert flg.status_code == 200
    assert flg.json()["ticket"]["missed_conflict"] is True
    assert flg.json()["ticket"]["reverted"] is True

    # 6. Trip circuit breaker -> blocks new submit & retry with 503 -> reset restores dispatch
    trip = client.post("/v1/circuit-breaker/trip", headers=headers, json={"reason": "Provider 429 storm"})
    assert trip.status_code == 200
    assert trip.json()["state"] == "open"
    assert (
        client.post(
            "/v1/tickets",
            headers=headers,
            json={"title": "Blocked", "provider": "anthropic", "model": "claude-sonnet-4-6"},
        ).status_code
        == 503
    )
    assert client.post("/v1/tickets/3/retry", headers=headers, json={}).status_code == 503

    rst = client.post("/v1/circuit-breaker/reset", headers=headers, json={"reason": "Recovered"})
    assert rst.status_code == 200
    assert rst.json()["state"] == "closed"

    # 7. Trigger DeltaArchiveWorkflow maintenance job & WaveMergeWorkflow
    arch = client.post("/v1/maintenance/archive", headers=headers, json={"repo_id": 1, "keep_recent": 10})
    assert arch.status_code == 202
    assert arch.json()["keep_recent"] == 10
    assert ctrl.archives[-1]["repo_slug"] == "mchawa/eidos-factory"

    wave_run = client.post(
        "/v1/waves/run",
        headers=headers,
        json={"repo_id": 1, "max_batch_size": 10, "wave_prefix": "eidos/wave", "check_baseline": True},
    )
    assert wave_run.status_code == 202
    assert wave_run.json()["max_batch_size"] == 10
    assert ctrl.waves[-1]["repo_slug"] == "mchawa/eidos-factory"

    recorded_types = {ev.event_type for ev in store.audit_events}
    assert {
        "ticket_submitted",
        "locks_force_released",
        "ticket_cancelled",
        "ticket_retried",
        "ticket_flags_updated",
        "circuit_breaker_tripped",
        "circuit_breaker_reset",
        "delta_archive_triggered",
        "wave_merge_triggered",
    } <= recorded_types
    assert all(ev.actor == "ops-marwan" for ev in store.audit_events)


def test_console_read_endpoints_locks_waves_metrics_blast_and_sse() -> None:
    """Verify overview, readiness metrics, ticket detail, locks graph, waves, blast-radius preview, audit, and SSE."""
    client, _, _ = _make_client(blast_client=_FakeBlastClient(), sse_max_events=1)
    headers = {"Authorization": f"Bearer {API_TOKEN}"}

    ov = client.get("/v1/overview", headers=headers)
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["total_tickets"] == 5
    assert ov_data["awaiting_spec_approval"] == 1
    assert ov_data["held_locks"] == 2
    assert ov_data["waiting_locks"] == 1
    anthropic_sem = next(p for p in ov_data["providers"] if p["provider"] == "anthropic")
    assert anthropic_sem["active_runs"] == 1

    metrics = client.get("/v1/metrics/readiness?current_concurrency=5&min_samples=2", headers=headers)
    assert metrics.status_code == 200
    m_data = metrics.json()
    assert m_data["ladder"] == [5, 25, 100, 500, 1000]
    assert m_data["decision"]["metrics"]["merged_tickets"] == 1
    assert m_data["decision"]["metrics"]["p50_wave_latency_seconds"] == pytest.approx(600.0, abs=1.0)
    assert client.get("/v1/metrics/readiness?current_concurrency=7", headers=headers).status_code == 400

    tickets = client.get("/v1/tickets?state=awaiting_spec_approval&q=approval", headers=headers)
    assert tickets.status_code == 200
    assert tickets.json()["total"] == 1
    assert tickets.json()["items"][0]["pr_url"] == "https://github.com/mchawa/eidos-factory/pull/101"

    detail = client.get("/v1/tickets/2", headers=headers)
    assert detail.status_code == 200
    assert len(detail.json()["worker_runs"]) == 1
    assert len(detail.json()["locks"]) == 2
    assert client.get("/v1/tickets/999", headers=headers).status_code == 404

    locks = client.get("/v1/locks", headers=headers)
    assert locks.status_code == 200
    lock_data = locks.json()
    assert lock_data["summary"]["blocking_edge_count"] == 1
    assert lock_data["blocking_edges"][0]["blocked_ticket_id"] == 3
    assert lock_data["blocking_edges"][0]["blocking_ticket_id"] == 2
    assert lock_data["hot_entities"][0]["scope_key"] == "CMP-DB-REPOSITORY"

    waves = client.get("/v1/waves?state=bisecting", headers=headers)
    assert waves.status_code == 200
    assert waves.json()["total"] == 1
    assert len(waves.json()["items"][0]["tickets"]) == 3

    blast = client.post("/v1/blast-radius", headers=headers, json={"target": "CMP-DB-REPOSITORY", "depth": 2})
    assert blast.status_code == 200
    assert len(blast.json()["lock_collisions"]) >= 2

    audit = client.get("/v1/audit-events", headers=headers)
    assert audit.status_code == 200
    assert audit.json()["total"] == 0

    sse = client.get("/v1/events/stream", headers=headers)
    assert sse.status_code == 200
    assert "text/event-stream" in sse.headers["content-type"]
    assert "event: overview" in sse.text
    assert '"factory_name":"eidos-factory"' in sse.text


def test_http_and_local_blast_clients_and_temporal_controller() -> None:
    """Exercise HttpBlastRadiusClient, LocalBlastRadiusClient, TemporalConsoleController, and error boundaries."""
    seen_auth: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization", ""))
        if request.url.path == "/v1/blast-radius":
            return httpx.Response(200, json={"target": "CMP-A", "affected_entities": ["CMP-B"]})
        return httpx.Response(404)

    async def _run() -> None:
        http_client = HttpBlastRadiusClient(
            "http://index-service:8081",
            host_env={"FACTORY_API_TOKEN": API_TOKEN},
            transport=httpx.MockTransport(_handler),
        )
        res = await http_client.get_blast_radius("CMP-A")
        assert res["affected_entities"] == ["CMP-B"]
        assert seen_auth == [f"Bearer {API_TOKEN}"]

        no_tok_client = HttpBlastRadiusClient("http://index-service:8081", host_env={})
        with pytest.raises(IndexServiceError) as exc_info:
            await no_tok_client.get_blast_radius("CMP-A")
        assert exc_info.value.status_code == 503

        class _StubIndexSvc:
            def get_blast_radius(
                self, target: str, *, depth: int = 2, min_confidence: str = "derived"
            ) -> dict[str, Any]:
                return {"target": target, "depth": depth, "min_confidence": min_confidence}

        local = LocalBlastRadiusClient(cast(Any, _StubIndexSvc()))
        assert (await local.get_blast_radius("CMP-X", depth=1))["target"] == "CMP-X"

        class _FakeHandle:
            def __init__(self, wf_id: str) -> None:
                self.wf_id = wf_id
                self.signaled: list[Any] = []
                self.cancel_calls = 0

            async def signal(self, sig: Any, arg: Any) -> None:
                self.signaled.append(arg)

            async def cancel(self) -> None:
                self.cancel_calls += 1

        class _FakeTemporalClient:
            def __init__(self) -> None:
                self.started: list[str] = []
                self.handles: dict[str, _FakeHandle] = {}
                self.already_started_ids: set[str] = set()

            async def start_workflow(self, fn: Any, arg: Any, *, id: str, task_queue: str, **kwargs: Any) -> None:
                if id in self.already_started_ids:
                    from temporalio.exceptions import WorkflowAlreadyStartedError

                    raise WorkflowAlreadyStartedError(id, "WaveMergeWorkflow")
                self.started.append(id)

            def get_workflow_handle(self, wf_id: str) -> _FakeHandle:
                return self.handles.setdefault(wf_id, _FakeHandle(wf_id))

        t_client = _FakeTemporalClient()
        ctrl = TemporalConsoleController(t_client)
        wf_id = await ctrl.start_ticket_workflow(
            workflow_id="ticket-1-7",
            repo_id=1,
            ticket_id=7,
            mode="planned",
            title="Test",
            body="",
            provider="anthropic",
            model="claude-sonnet-4-6",
            priority=100,
            file_paths=(),
        )
        assert wf_id == "ticket-1-7"
        await ctrl.signal_spec_approval(
            repo_id=1, ticket_id=7, pr_number=10, approver="alice", contract_hash=VALID_HASH
        )
        assert t_client.handles["ticket-1-7"].signaled[0].approver == "alice"
        assert await ctrl.cancel_ticket_workflow(repo_id=1, ticket_id=7) is True
        assert t_client.handles["ticket-1-7"].cancel_calls == 1
        arch = await ctrl.trigger_delta_archive(repo_id=1, repo_slug="mchawa/eidos-factory", keep_recent=15)
        assert arch.workflow_id.startswith("delta-archive-1-")
        wave_rcpt = await ctrl.trigger_wave_merge(
            repo_id=1, repo_slug="mchawa/eidos-factory", wave_prefix="eidos/wave", max_batch_size=12
        )
        assert wave_rcpt.workflow_id == "wave-merge-1" and wave_rcpt.max_batch_size == 12

        # Duplicate concurrent wave trigger for same repo_id fails closed with HTTP 409
        t_client.already_started_ids.add("wave-merge-1")
        with pytest.raises(ConsoleMutationError) as dup_wave:
            await ctrl.trigger_wave_merge(repo_id=1, repo_slug="mchawa/eidos-factory")
        assert dup_wave.value.status_code == 409

    asyncio.run(_run())

    # build_lock_contention_graph handles empty and mixed roles cleanly
    empty = build_lock_contention_graph([], {})
    assert empty["summary"]["active_lock_count"] == 0


def test_console_api_validation_errors_and_upstream_failures() -> None:
    """Verify input validation (400/404/409/413), upstream 503/502 failures, and GitLab PR URL generation."""
    store = _seed_store()
    store.seed_repo(RepoRecord(id=2, slug="org/gl-repo", forge="gitlab"))
    store.seed_ticket(
        TicketRecord(
            id=20,
            repo_id=2,
            title="GitLab MR waiting",
            body="",
            mode="planned",
            state="awaiting_spec_approval",
            pr_number=55,
            approved_contract_hash=VALID_HASH,
            base_commit_sha="cafebabe" * 5,
        )
    )
    client, _, _ = _make_client(store=store, blast_client=_FakeBlastClient(fail=True))
    headers = {"Authorization": f"Bearer {API_TOKEN}"}

    # GitLab PR URL built cleanly
    gl_detail = client.get("/v1/tickets/20", headers=headers)
    assert gl_detail.status_code == 200
    assert gl_detail.json()["ticket"]["pr_url"] == "https://gitlab.com/org/gl-repo/-/merge_requests/55"

    # Bad query parameters -> 400
    assert client.get("/v1/overview?repo_id=abc", headers=headers).status_code == 400
    assert client.get("/v1/tickets?state=bogus", headers=headers).status_code == 400
    assert client.get("/v1/tickets?mode=bogus", headers=headers).status_code == 400
    assert client.get("/v1/tickets?limit=0", headers=headers).status_code == 400
    assert client.get("/v1/locks?repo_id=0", headers=headers).status_code == 400
    assert client.get("/v1/waves?state=bogus", headers=headers).status_code == 400
    assert client.get("/v1/audit-events?ticket_id=nope", headers=headers).status_code == 400
    assert client.get("/v1/metrics/readiness?min_merge_rate=2.0", headers=headers).status_code == 400

    # Bad ticket creation payloads -> 400 / 413
    assert client.post("/v1/tickets", headers=headers, content=b"not-json").status_code == 400
    assert client.post("/v1/tickets", headers=headers, json=[]).status_code == 400
    assert (
        client.post(
            "/v1/tickets", headers=headers, json={"title": "", "provider": "anthropic", "model": "m"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/tickets", headers=headers, json={"title": "x", "mode": "bad", "provider": "anthropic", "model": "m"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/tickets", headers=headers, json={"title": "x", "provider": "unknown", "model": "m"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/tickets", headers=headers, json={"title": "x", "provider": "anthropic", "model": ""}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/tickets",
            headers=headers,
            json={"title": "x", "provider": "anthropic", "model": "m", "file_paths": ["../escape"]},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/v1/tickets",
            headers=headers,
            json={"title": "x", "provider": "anthropic", "model": "m", "body": "a" * (70 * 1024)},
        ).status_code
        == 400
    )

    # Bad mutation payloads & 404s
    assert (
        client.post("/v1/tickets/999/approve-spec", headers=headers, json={"contract_hash": VALID_HASH}).status_code
        == 404
    )
    assert client.post("/v1/tickets/999/cancel", headers=headers, json={}).status_code == 404
    assert client.post("/v1/tickets/999/retry", headers=headers, json={}).status_code == 404
    assert client.post("/v1/tickets/999/release-locks", headers=headers, json={}).status_code == 404
    assert client.post("/v1/tickets/999/flags", headers=headers, json={"missed_conflict": True}).status_code == 404
    assert client.post("/v1/tickets/4/flags", headers=headers, json={}).status_code == 400
    assert client.post("/v1/tickets/4/flags", headers=headers, json={"missed_conflict": "yes"}).status_code == 400
    assert client.post("/v1/maintenance/archive", headers=headers, json={"keep_recent": 0}).status_code == 400

    # Blast radius validation & upstream 502
    assert client.post("/v1/blast-radius", headers=headers, json={"target": ""}).status_code == 400
    assert client.post("/v1/blast-radius", headers=headers, json={"target": "CMP-A", "depth": 9}).status_code == 400
    assert (
        client.post("/v1/blast-radius", headers=headers, json={"target": "CMP-A", "min_confidence": "bad"}).status_code
        == 400
    )
    assert client.post("/v1/blast-radius", headers=headers, json={"target": "CMP-A"}).status_code == 502

    # Unconfigured blast-radius -> 503
    no_blast, _, _ = _make_client(blast_client=None)
    assert no_blast.post("/v1/blast-radius", headers=headers, json={"target": "CMP-A"}).status_code == 503

    # Upstream Temporal failures on submit / approve-spec / retry / archive -> 503
    failing_ctrl = _FakeController(fail_start=True, fail_signal=True, fail_archive=True)
    fail_client, fail_store, _ = _make_client(controller=failing_ctrl)
    r_sub = fail_client.post(
        "/v1/tickets",
        headers=headers,
        json={"title": "Will fail start", "provider": "anthropic", "model": "claude-sonnet-4-6"},
    )
    assert r_sub.status_code == 503
    assert (
        fail_client.post("/v1/tickets/1/approve-spec", headers=headers, json={"contract_hash": VALID_HASH}).status_code
        == 503
    )
    assert fail_client.post("/v1/tickets/5/retry", headers=headers, json={}).status_code == 503
    assert fail_client.post("/v1/maintenance/archive", headers=headers, json={"repo_id": 1}).status_code == 503
    t5 = fail_store.get_ticket(5)
    assert t5 is not None and t5.state == "failed"

    # Circuit breaker GET endpoint works
    cb = client.get("/v1/circuit-breaker", headers=headers)
    assert cb.status_code == 200 and cb.json()["state"] == "closed"

    # Oversized payload -> 413
    cfg = load_factory_config(REPO_ROOT / "factory.yaml")
    tiny_app = create_console_api_app(
        store=_seed_store(),
        controller=_FakeController(),
        config=cfg,
        host_env={"FACTORY_API_TOKEN": API_TOKEN},
        max_body_bytes=16,
    )
    tiny_client = TestClient(tiny_app)
    assert tiny_client.post("/v1/tickets", headers=headers, content=b'{"title": "exceeds 16 bytes"}').status_code == 413


def test_console_api_audit_regressions() -> None:
    """Cover atomic approval claim/rollback, BIGINT path bounds, FK errors, provider validation, and archive 404."""
    headers = {"Authorization": f"Bearer {API_TOKEN}", "X-Factory-Actor": "sec-ops"}
    ctrl = _FakeController()
    client, store, _ = _make_client(controller=ctrl, blast_client=_FakeBlastClient())

    # 1. BIGINT overflow (> 2^63 - 1) on path params and blast-radius repo_id -> 400
    huge_id = (1 << 63) + 5
    assert client.get(f"/v1/tickets/{huge_id}", headers=headers).status_code == 400
    assert (
        client.post(
            f"/v1/tickets/{huge_id}/approve-spec", headers=headers, json={"contract_hash": VALID_HASH}
        ).status_code
        == 400
    )
    assert client.post(f"/v1/tickets/{huge_id}/cancel", headers=headers, json={}).status_code == 400
    assert client.post(f"/v1/tickets/{huge_id}/retry", headers=headers, json={}).status_code == 400
    assert client.post(f"/v1/tickets/{huge_id}/release-locks", headers=headers, json={}).status_code == 400
    assert (
        client.post(f"/v1/tickets/{huge_id}/flags", headers=headers, json={"missed_conflict": True}).status_code == 400
    )
    assert (
        client.post("/v1/blast-radius", headers=headers, json={"target": "CMP-A", "repo_id": huge_id}).status_code
        == 400
    )

    # 2. Unknown repo_id FK error on create_ticket -> 400
    fk_resp = client.post(
        "/v1/tickets",
        headers=headers,
        json={"repo_id": 999, "title": "Bad repo", "provider": "anthropic", "model": "claude-sonnet-4-6"},
    )
    assert fk_resp.status_code == 400

    # 3. Unknown repo_id on archive trigger -> 404 (no silent fallback to config.repositories[0])
    arch_404 = client.post("/v1/maintenance/archive", headers=headers, json={"repo_id": 999, "keep_recent": 10})
    assert arch_404.status_code == 404

    # 4. Retry rejects non-string and invalid-format provider names -> 400
    assert client.post("/v1/tickets/5/retry", headers=headers, json={"provider": 123}).status_code == 400
    assert client.post("/v1/tickets/5/retry", headers=headers, json={"provider": "bad;prov"}).status_code == 400
    assert client.post("/v1/tickets/5/retry", headers=headers, json={"model": 456}).status_code == 400

    # 5. Atomic approve-spec rollback on Temporal failure -> retry succeeds; duplicate approval -> 409
    ctrl.fail_signal = True
    r_fail = client.post("/v1/tickets/1/approve-spec", headers=headers, json={"contract_hash": VALID_HASH})
    assert r_fail.status_code == 503
    t1_after_fail = store.get_ticket(1)
    assert t1_after_fail is not None and t1_after_fail.state == "awaiting_spec_approval"
    assert t1_after_fail.approved_by is None and t1_after_fail.approved_at is None

    ctrl.fail_signal = False
    r_ok = client.post("/v1/tickets/1/approve-spec", headers=headers, json={"contract_hash": VALID_HASH})
    assert r_ok.status_code == 202
    r_dup = client.post("/v1/tickets/1/approve-spec", headers=headers, json={"contract_hash": VALID_HASH})
    assert r_dup.status_code == 409

    # 6. Multi-repo hot_entities in lock graph stay separated by (repo_id, scope_key)
    from eidos_factory.db import DeltaLockRecord

    locks = [
        DeltaLockRecord(
            repo_id=1,
            ticket_id=1,
            scope_kind="entity_direct",
            scope_key="CMP-SHARED",
            operation="modify",
            lock_state="held",
        ),
        DeltaLockRecord(
            repo_id=2,
            ticket_id=2,
            scope_kind="entity_direct",
            scope_key="CMP-SHARED",
            operation="modify",
            lock_state="declared",
        ),
    ]
    graph = build_lock_contention_graph(locks, {})
    assert len(graph["hot_entities"]) == 2
    assert {ent["repo_id"] for ent in graph["hot_entities"]} == {1, 2}
    assert graph["blocking_edges"] == []


@pytest.mark.invariant
def test_circuit_breaker_persisted_and_enforced_across_services() -> None:
    """Verify INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE across console-api replicas, intake, and wave selection."""
    from eidos_factory.intake import CircuitBreakerOpenError, TemporalTicketDispatcher, TicketSubmission
    from eidos_factory.scheduler import LockManager
    from eidos_factory.workflows import select_disjoint_wave_tickets

    store = _seed_store()
    replica_1, _, _ = _make_client(store=store)
    replica_2, _, _ = _make_client(store=store)
    headers = {"Authorization": f"Bearer {API_TOKEN}", "X-Factory-Actor": "ops-lead"}

    # Trip on replica #1 -> immediately visible on replica #2 and blocks /v1/tickets, /v1/waves/run, intake, and worker waves
    tripped = replica_1.post("/v1/circuit-breaker/trip", headers=headers, json={"reason": "Sustained provider 429"})
    assert tripped.status_code == 200 and tripped.json()["state"] == "open"

    cb_r2 = replica_2.get("/v1/circuit-breaker", headers=headers)
    assert cb_r2.status_code == 200
    assert cb_r2.json()["state"] == "open"
    assert cb_r2.json()["updated_by"] == "ops-lead"
    assert replica_2.get("/healthz").json()["circuit_breaker_state"] == "open"
    assert replica_2.post("/v1/waves/run", headers=headers, json={"repo_id": 1}).status_code == 503

    async def _check_cross_service() -> None:
        class _UnusedClient:
            async def start_workflow(self, *args: object, **kwargs: object) -> None:
                raise AssertionError("start_workflow must not be called when circuit breaker is open")

        intake_disp = TemporalTicketDispatcher(_UnusedClient(), state_store=store)
        with pytest.raises(CircuitBreakerOpenError):
            await intake_disp.submit_ticket(
                TicketSubmission(
                    repo_id=1, ticket_id=777, title="Blocked", body="", mode="direct", provider="anthropic", model="m"
                )
            )
        sel = await select_disjoint_wave_tickets(store, LockManager(store), repo_id=1, max_batch_size=15)
        assert sel.allowed is False

    asyncio.run(_check_cross_service())

    # Reset on replica #2 -> unblocks replica #1 and worker wave selection
    rst = replica_2.post("/v1/circuit-breaker/reset", headers=headers, json={"reason": "Healthy again"})
    assert rst.status_code == 200 and rst.json()["state"] == "closed"
    assert replica_1.get("/v1/circuit-breaker", headers=headers).json()["state"] == "closed"
    assert replica_1.post("/v1/waves/run", headers=headers, json={"repo_id": 1}).status_code == 202


@pytest.mark.invariant
def test_console_sse_receives_cross_process_store_events() -> None:
    """Verify INV-CONSOLE-SSE-PG-NOTIFY: Console API SSE stream bridges cross-process LISTEN/NOTIFY events live."""
    from collections.abc import AsyncIterator

    store = _seed_store()
    ctrl = _FakeController()
    cfg = load_factory_config(REPO_ROOT / "factory.yaml")

    async def _fake_pg_notify_stream(stop_event: asyncio.Event) -> AsyncIterator[dict[str, Any]]:
        await asyncio.sleep(0.02)
        if not stop_event.is_set():
            yield {
                "event": "wave_merge_completed",
                "data": {"batch_id": 9, "repo_id": 1, "state": "merged"},
                "ts": "2026-12-26T12:00:00+00:00",
            }

    app = create_console_api_app(
        store=store,
        controller=ctrl,
        config=cfg,
        host_env={"FACTORY_API_TOKEN": API_TOKEN},
        sse_heartbeat_seconds=0.5,
        sse_max_events=2,
        event_stream_factory=_fake_pg_notify_stream,
    )
    headers = {"Authorization": f"Bearer {API_TOKEN}"}
    with TestClient(app) as client:
        sse = client.get("/v1/events/stream", headers=headers)
        assert sse.status_code == 200
        assert "event: overview" in sse.text
        assert "event: wave_merge_completed" in sse.text
        assert '"batch_id":9' in sse.text


def test_events_broadcaster_overflow_and_initial_breaker_fallback() -> None:
    """Cover PersistentCircuitBreaker initial_breaker fallback, EventBroadcaster queue overflow, and bridge no-op."""
    from eidos_factory.console_api.events import (
        EventBroadcaster,
        PersistentCircuitBreaker,
        run_event_listener_bridge,
    )
    from eidos_factory.metrics import WaveCircuitBreaker

    store = _seed_store()

    async def _run() -> None:
        init_cb = WaveCircuitBreaker(window_size=4, min_events=2, failure_rate_threshold=0.5)
        init_cb.record_outcome(False)
        init_cb.record_outcome(False)
        pcb = PersistentCircuitBreaker(store, initial_breaker=init_cb)
        assert await pcb.state() == "open"
        assert await pcb.allow_dispatch() is False
        snap = await pcb.reset(actor="ops", reason="reset initial")
        assert snap["state"] == "closed"

        broadcaster = EventBroadcaster()
        q = broadcaster.subscribe()
        for i in range(70):
            broadcaster.publish("tick", {"n": i})
        assert q.qsize() == 64
        broadcaster.unsubscribe(q)

        stop = asyncio.Event()
        await run_event_listener_bridge(broadcaster, stop_event=stop)

        # Early break closes async generator via contextlib.aclosing (no leaked LISTEN connection)
        closed = False

        async def _closable_stream(ev: asyncio.Event):
            nonlocal closed
            try:
                yield {"event": "ticket_updated", "data": {"ticket_id": 1}}
                ev.set()
                yield {"event": "ticket_updated", "data": {"ticket_id": 2}}
            finally:
                closed = True

        stop2 = asyncio.Event()
        await run_event_listener_bridge(broadcaster, stream_factory=_closable_stream, stop_event=stop2)
        assert closed is True

        # /healthz catches transient DB errors and stays 200 (safe for K8s livenessProbe)
        class _BrokenBreakerStore(InMemoryFactoryStateStore):
            async def get_circuit_breaker(self, breaker_key: str = "global"):
                raise RuntimeError("transient postgres failover")

        cfg = load_factory_config(REPO_ROOT / "factory.yaml")
        degraded_app = create_console_api_app(
            store=_BrokenBreakerStore(),
            controller=_FakeController(),
            config=cfg,
            host_env={"FACTORY_API_TOKEN": API_TOKEN},
        )
        degraded_client = TestClient(degraded_app)
        hz = degraded_client.get("/healthz")
        assert hz.status_code == 200
        hz_body = hz.json()
        assert hz_body["status"] == "ok"
        assert hz_body["db_ok"] is False
        assert hz_body["circuit_breaker_state"] == "unknown"

    asyncio.run(_run())
