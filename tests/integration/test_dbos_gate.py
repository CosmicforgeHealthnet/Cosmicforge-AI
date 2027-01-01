"""The week-1 gate (specification section 5): with the real DBOS worker process, a write
workflow survives the worker being killed mid-step, waits durably for the user's
confirmation, and never writes twice. Recorded in ADR 0002.

Runs a real worker (``python -m cosmicforge_ai.workers``) and the sandbox product's mock
backend as separate processes, and kills the worker with no warning. Needs
TEST_DATABASE_URL and TEST_VALKEY_URL (the worker reads the user's login from Valkey);
skipped otherwise. Takes about a minute.
"""

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures.sandbox import ADA
from tests.integration.conftest import TEST_DATABASE_URL

from cosmicforge_ai.core.orchestration import store as workflows
from cosmicforge_ai.core.orchestration.states import WorkflowState
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.infrastructure.orchestration import DbosOrchestrator
from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.products.sandbox.tools import OrderRequest
from cosmicforge_ai.security.authentication.central import signing_key
from cosmicforge_ai.security.authentication.delegation import DelegationVault, vault_key
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.tools import confirmations
from cosmicforge_ai.tools.execution.models import ExecutionStatus
from cosmicforge_ai.tools.registry import WriteTool

TEST_VALKEY_URL = os.environ.get("TEST_VALKEY_URL")
pytestmark = pytest.mark.skipif(
    not (TEST_DATABASE_URL and TEST_VALKEY_URL),
    reason="needs TEST_DATABASE_URL and TEST_VALKEY_URL (real worker process)",
)

Db = async_sessionmaker[AsyncSession]
POLICY = confirmations.ConfirmationPolicy(
    ttl=timedelta(minutes=5),
    limits=SpendingLimits(per_action_minor=2_000_000, daily_minor=5_000_000),
    wait_seconds=0,  # don't wait: the test watches the worker itself
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Processes:
    def __init__(self, tmp: Path, env: dict[str, str], mock_port: int) -> None:
        self.tmp, self.env, self.mock_port = tmp, env, mock_port
        self.worker: subprocess.Popen[bytes] | None = None
        self.mock: subprocess.Popen[bytes] | None = None
        self.starts = 0

    def start_mock(self) -> None:
        self.mock = subprocess.Popen(  # noqa: S603 - fixed command
            [
                sys.executable,
                "-m",
                "uvicorn",
                "cosmicforge_ai.products.sandbox.mock_backend:app",
                "--port",
                str(self.mock_port),
                "--log-level",
                "warning",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        wait_until(lambda: self.stats() is not None, "mock backend up")

    def start_worker(self) -> None:
        self.starts += 1
        log = self.tmp / f"worker-{self.starts}.log"
        with log.open("wb") as out:
            self.worker = subprocess.Popen(  # noqa: S603 - fixed command
                [sys.executable, "-m", "cosmicforge_ai.workers"],
                env=self.env,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        wait_until(lambda: "worker ready" in log.read_text(errors="ignore"), "worker ready", 90)

    def kill_worker(self) -> None:
        assert self.worker is not None
        self.worker.kill()  # no warning, no clean shutdown
        self.worker.wait()

    def control(self, action: str) -> None:
        httpx.post(f"http://127.0.0.1:{self.mock_port}/_control/{action}", timeout=5)

    def stats(self) -> dict | None:
        try:
            return httpx.get(f"http://127.0.0.1:{self.mock_port}/_control/stats", timeout=2).json()
        except httpx.HTTPError:
            return None

    def stop(self) -> None:
        for proc in (self.worker, self.mock):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()


def wait_until(check: object, what: str, within: float = 30) -> None:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if check():  # type: ignore[operator]
            return
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for: {what}")


async def wait_for(check: object, what: str, within: float = 60) -> None:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if await check():  # type: ignore[operator]
            return
        await asyncio.sleep(0.2)
    raise AssertionError(f"timed out waiting for: {what}")


@pytest.fixture
def gate(tmp_path: Path) -> Iterator[tuple[Settings, Processes]]:
    pem = (
        Ed25519PrivateKey.generate()
        .private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        .decode()
        .replace("\n", "\\n")
    )
    mock_port = free_port()
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url=TEST_DATABASE_URL or "",
        valkey_url=TEST_VALKEY_URL or "",
        assistant_token_signing_key=pem,
        sandbox_backend_url=f"http://127.0.0.1:{mock_port}",
        worker_id="gate-worker",
        workflow_version="gate",
    )
    env = {
        **os.environ,
        "APP_ENV": "development",
        "DATABASE_URL": settings.database_url,
        "VALKEY_URL": settings.valkey_url,
        "ASSISTANT_TOKEN_SIGNING_KEY": pem,
        "SANDBOX_BACKEND_URL": settings.sandbox_backend_url,
        "WORKER_ID": settings.worker_id,
        "WORKFLOW_VERSION": settings.workflow_version,
    }
    processes = Processes(tmp_path, env, mock_port)
    try:
        processes.start_mock()
        processes.start_worker()
        yield settings, processes
    finally:
        processes.stop()


@pytest.fixture
async def api_side(
    gate: tuple[Settings, Processes], sessions: Db
) -> AsyncIterator[tuple[Db, object, DbosOrchestrator, Processes]]:
    settings, processes = gate
    http = httpx.AsyncClient()
    valkey = create_valkey(settings)
    registry, _ = build_tools(settings, http)
    orchestrator = DbosOrchestrator(
        settings, DelegationVault(valkey, vault_key(signing_key(settings)))
    )
    try:
        yield sessions, registry, orchestrator, processes
    finally:
        await orchestrator.close()
        await valkey.aclose()
        await http.aclose()


async def new_card(db: Db, registry: object, orchestrator: DbosOrchestrator, **policy: object):  # type: ignore[no-untyped-def]
    tool = registry.get("sandbox.orders.create")  # type: ignore[attr-defined]
    assert isinstance(tool, WriteTool)
    chosen = replace(POLICY, **policy) if policy else POLICY  # type: ignore[arg-type]
    return await confirmations.create(
        db, tool, ADA, OrderRequest(item="parcel", quantity=1), chosen, orchestrator=orchestrator
    )


async def confirm(db: Db, registry: object, orchestrator: DbosOrchestrator, card_id: str) -> None:
    await confirmations.confirm(db, registry, ADA, card_id, POLICY, orchestrator=orchestrator)  # type: ignore[arg-type]


async def state_is(db: Db, card_id: str, state: WorkflowState) -> bool:
    found = await workflows.get(db, card_id)
    return bool(found and found.state is state)


async def execution_is(db: Db, card_id: str, status: ExecutionStatus) -> bool:
    from cosmicforge_ai.tools import execution

    return await execution.status_of(db, card_id) is status


async def test_the_week_1_gate(api_side: tuple[Db, object, DbosOrchestrator, Processes]) -> None:
    db, registry, orchestrator, processes = api_side

    # 1. Killed mid-step: the product call is in flight when the worker dies.
    processes.control("hold")
    card = await new_card(db, registry, orchestrator)
    await confirm(db, registry, orchestrator, card.card_id)
    wait_until(lambda: (processes.stats() or {}).get("held", 0) >= 1, "write reached the product")
    processes.kill_worker()
    processes.control("release")  # the product completes the order anyway
    processes.start_worker()
    await wait_for(lambda: execution_is(db, card.card_id, ExecutionStatus.SUCCEEDED), "recovery")
    stats = processes.stats() or {}
    assert stats["created"] == 1, stats  # exactly one order
    assert stats["write_requests"] == 1, stats  # found by status lookup, never resent
    await wait_for(lambda: state_is(db, card.card_id, WorkflowState.COMPLETED), "completed")
    found = await workflows.get(db, card.card_id)
    assert found and "reconciling" in [h["state"] for h in found.history]

    # 2. Killed while waiting for the user's confirmation.
    card = await new_card(db, registry, orchestrator)
    await asyncio.sleep(2)  # let the worker pick it up and start waiting
    processes.kill_worker()
    processes.start_worker()
    await confirm(db, registry, orchestrator, card.card_id)
    await wait_for(lambda: execution_is(db, card.card_id, ExecutionStatus.SUCCEEDED), "confirm")
    assert (processes.stats() or {})["created"] == 2

    # 3. Five taps on Confirm at once.
    card = await new_card(db, registry, orchestrator)
    await asyncio.gather(*(confirm(db, registry, orchestrator, card.card_id) for _ in range(5)))
    await wait_for(lambda: execution_is(db, card.card_id, ExecutionStatus.SUCCEEDED), "taps")
    assert (processes.stats() or {})["created"] == 3

    # 4. Nobody confirms: the card expires by itself, nothing is written.
    card = await new_card(db, registry, orchestrator, ttl=timedelta(seconds=2))

    await wait_for(lambda: state_is(db, card.card_id, WorkflowState.EXPIRED), "expiry", 30)
    assert (processes.stats() or {})["created"] == 3


async def test_the_real_worker_reports_readiness(
    gate: tuple[Settings, Processes],
) -> None:
    """Worker readiness monitoring: the running worker's heartbeat is visible (what
    GET /health/workers and the Compose health check read)."""
    from cosmicforge_ai.observability.health.workers import live_workers

    settings, processes = gate
    valkey = create_valkey(settings)
    try:
        beats = await live_workers(valkey)
        assert "gate-worker" in [b.worker_id for b in beats]
        [mine] = [b for b in beats if b.worker_id == "gate-worker"]
        assert mine.workflow_version == "gate"
        assert mine.age_seconds < 15
    finally:
        await valkey.aclose()
