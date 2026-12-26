"""Cross-service integration test enforcing shared persisted circuit breaker state."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from console_api import (
    ArchiveTriggerReceipt,
    WaveTriggerReceipt,
    create_console_api_app,
)
from factory_core.db import InMemoryFactoryStateStore, ProviderConfigRecord, RepoRecord
from factory_core.db.seed import build_factory_config_snapshot
from factory_core.scheduler import LockManager
from intake import CircuitBreakerOpenError, TemporalTicketDispatcher, TicketSubmission
from worker import select_disjoint_wave_tickets

REPO_ROOT = Path(__file__).resolve().parents[1]
API_TOKEN = "cross-service-breaker-token"


class _NoopController:
    async def start_ticket_workflow(self, **kwargs: Any) -> str:
        return str(kwargs["workflow_id"])

    async def signal_spec_approval(self, **kwargs: Any) -> None:
        return None

    async def cancel_ticket_workflow(self, **kwargs: Any) -> bool:
        return True

    async def trigger_delta_archive(self, *, repo_id: int, repo_slug: str, keep_recent: int) -> ArchiveTriggerReceipt:
        return ArchiveTriggerReceipt(
            workflow_id=f"delta-archive-{repo_id}",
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
        return WaveTriggerReceipt(
            workflow_id=f"wave-merge-{repo_id}",
            repo_id=repo_id,
            repo_slug=repo_slug,
            wave_prefix=wave_prefix,
            max_batch_size=max_batch_size,
            check_baseline=check_baseline,
        )


def _make_console_client(store: InMemoryFactoryStateStore) -> TestClient:
    cfg = build_factory_config_snapshot(
        repos=[RepoRecord(id=1, slug="mchawa/eidos-factory", forge="github")],
        providers=[
            ProviderConfigRecord(name="anthropic", api_key_env="ANTHROPIC_API_KEY", max_concurrent_runs=40),
            ProviderConfigRecord(name="openai", api_key_env="OPENAI_API_KEY", max_concurrent_runs=60),
        ],
    )
    app = create_console_api_app(
        store=store,
        controller=_NoopController(),
        config=cfg,
        host_env={"FACTORY_API_TOKEN": API_TOKEN},
    )
    return TestClient(app)


@pytest.mark.invariant
def test_circuit_breaker_persisted_and_enforced_across_services() -> None:
    """Verify INV-CIRCUIT-BREAKER-SHARED-PERSISTENCE across console-api replicas, intake, and wave selection."""
    store = InMemoryFactoryStateStore()
    store.seed_repo(RepoRecord(id=1, slug="mchawa/eidos-factory", forge="github", indexed_main_sha="abc123def456"))
    replica_1 = _make_console_client(store)
    replica_2 = _make_console_client(store)
    headers = {"Authorization": f"Bearer {API_TOKEN}", "X-Factory-Actor": "ops-lead"}

    # Trip on replica #1 -> immediately visible on replica #2 and blocks /v1/waves/run, intake, and worker waves.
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
                    repo_id=1,
                    ticket_id=777,
                    title="Blocked",
                    body="",
                    mode="direct",
                    provider="anthropic",
                    model="m",
                )
            )
        sel = await select_disjoint_wave_tickets(store, LockManager(store), repo_id=1, max_batch_size=15)
        assert sel.allowed is False

    asyncio.run(_check_cross_service())

    # Reset on replica #2 -> unblocks replica #1 and worker wave selection.
    rst = replica_2.post("/v1/circuit-breaker/reset", headers=headers, json={"reason": "Healthy again"})
    assert rst.status_code == 200 and rst.json()["state"] == "closed"
    assert replica_1.get("/v1/circuit-breaker", headers=headers).json()["state"] == "closed"
    assert replica_1.post("/v1/waves/run", headers=headers, json={"repo_id": 1}).status_code == 202
