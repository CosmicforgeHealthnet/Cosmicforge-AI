"""DBOS: runs ``core/orchestration`` workflows durably. The only module that knows DBOS.

Decided by ADR 0002 (the week-1 gate). Two sides:

- **Worker** (``python -m cosmicforge_ai.workers``): ``launch`` registers the write
  workflow and its steps, starts DBOS and recovers this worker's unfinished workflows.
  Each step's result is saved in PostgreSQL, so after a crash a workflow resumes at the
  first step that had not finished.
- **API**: ``DbosOrchestrator`` starts workflows and wakes them through ``DBOSClient``,
  which only talks to DBOS's database; the API never runs workflows itself.

Recovery is per worker: a restarted worker recovers the workflows of its own
``WORKER_ID`` and ``WORKFLOW_VERSION``. Keep both fixed per worker.
"""

import logging
from typing import Any

import psycopg
from dbos import DBOS, DBOSClient, DBOSConfig, EnqueueOptions
from psycopg import conninfo, sql

from cosmicforge_ai.core.orchestration.write_flow import (
    CardDecision,
    Decision,
    Outcome,
    write_flow,
)
from cosmicforge_ai.core.orchestration.write_steps import CardWriteSteps
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.delegation import DelegationVault
from cosmicforge_ai.shared.config.settings import Settings

logger = logging.getLogger(__name__)

APP_NAME = "cosmicforge-ai"
QUEUE = "writes"
WRITE_WORKFLOW = "write"

# Set by ``launch`` in the worker; the registered step functions use it.
_steps: CardWriteSteps | None = None


def _impl() -> CardWriteSteps:
    if _steps is None:
        raise RuntimeError("DBOS steps used before the worker launched")
    return _steps


# ─── the workflow and its steps, as DBOS sees them ────────────────────────────
# Steps return plain values (strings, numbers) so their recorded results stay readable
# whatever the code version. Writes are never retried by DBOS: retries_allowed=False.


@DBOS.step(name="write.decision")
async def _decision(card_id: str) -> tuple[str, float]:
    found = await _impl().decision(card_id)
    return found.decision.value, found.seconds_left


@DBOS.step(name="write.close")
async def _close(card_id: str, decision: str) -> None:
    await _impl().close(card_id, Decision(decision))


@DBOS.step(name="write.begin")
async def _begin(card_id: str) -> None:
    await _impl().begin(card_id)


@DBOS.step(name="write.send")
async def _send(card_id: str) -> str:
    return (await _impl().send(card_id)).value


@DBOS.step(name="write.verify")
async def _verify(card_id: str) -> str:
    return (await _impl().verify(card_id)).value


@DBOS.step(name="write.start_reconciling")
async def _start_reconciling(card_id: str) -> None:
    await _impl().start_reconciling(card_id)


@DBOS.step(name="write.reconcile")
async def _reconcile(card_id: str) -> str:
    return (await _impl().reconcile(card_id)).value


@DBOS.step(name="write.finish")
async def _finish(card_id: str, outcome: str) -> None:
    await _impl().finish(card_id, Outcome(outcome))


class _DbosSteps:
    async def decision(self, card_id: str) -> CardDecision:
        decision, seconds_left = await _decision(card_id)
        return CardDecision(Decision(decision), seconds_left)

    async def close(self, card_id: str, decision: Decision) -> None:
        await _close(card_id, decision.value)

    async def begin(self, card_id: str) -> None:
        await _begin(card_id)

    async def send(self, card_id: str) -> Outcome:
        return Outcome(await _send(card_id))

    async def verify(self, card_id: str) -> Outcome:
        return Outcome(await _verify(card_id))

    async def start_reconciling(self, card_id: str) -> None:
        await _start_reconciling(card_id)

    async def reconcile(self, card_id: str) -> Outcome:
        return Outcome(await _reconcile(card_id))

    async def finish(self, card_id: str, outcome: Outcome) -> None:
        await _finish(card_id, outcome.value)


class _DbosRuntime:
    async def wait(self, topic: str, timeout_seconds: float) -> object | None:
        return await DBOS.recv_async(topic, timeout_seconds=timeout_seconds)


@DBOS.workflow(name=WRITE_WORKFLOW)
async def _write_workflow(card_id: str) -> str:
    return await write_flow(_DbosRuntime(), _DbosSteps(), card_id)


# ─── worker side ──────────────────────────────────────────────────────────────


def config(settings: Settings) -> DBOSConfig:
    return {
        "name": APP_NAME,
        "system_database_url": settings.dbos_system_database_url,
        "executor_id": settings.worker_id,
        "application_version": settings.workflow_version,
        "log_level": settings.log_level,
    }


async def launch(settings: Settings, steps: CardWriteSteps) -> None:
    """Start DBOS in this (worker) process and recover its unfinished workflows."""
    global _steps
    _steps = steps
    ensure_database(settings.dbos_system_database_url)
    DBOS(config=config(settings))
    DBOS.launch()
    await DBOS.register_queue_async(QUEUE)
    logger.info(
        "worker %s running workflows (version %s)", settings.worker_id, settings.workflow_version
    )


def shutdown() -> None:
    DBOS.destroy(workflow_completion_timeout_sec=5)


def ensure_database(url: str) -> None:
    """Create DBOS's database if it doesn't exist (DBOS creates its own tables in it)."""
    info = conninfo.conninfo_to_dict(url)
    name = str(info.get("dbname"))
    admin = conninfo.make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as connection:
        exists = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
        if not exists:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            logger.info("created database %s for DBOS", name)


# ─── API side ─────────────────────────────────────────────────────────────────


class DbosOrchestrator:
    """Starts and wakes workflows that the worker runs."""

    def __init__(self, settings: Settings, vault: DelegationVault) -> None:
        self._client = DBOSClient(system_database_url=settings.dbos_system_database_url, lazy=True)
        self._vault = vault

    async def start_write(self, card_id: str) -> None:
        options: EnqueueOptions = {
            "workflow_name": WRITE_WORKFLOW,
            "queue_name": QUEUE,
            "workflow_id": card_id,  # a second start for the same card attaches to the first
        }
        await self._client.enqueue_async(options, card_id)

    async def wake(self, card_id: str, principal: ProductPrincipal | None = None) -> None:
        if principal is not None:
            await self._vault.put(card_id, principal)
        await self._client.send_async(card_id, "wake", "wake")

    async def close(self) -> None:
        self._client.destroy()

    def raw_client(self) -> Any:
        return self._client
