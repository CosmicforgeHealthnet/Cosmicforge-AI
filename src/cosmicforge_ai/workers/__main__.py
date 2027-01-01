"""The worker: runs durable workflows (confirmed writes) with DBOS.

    uv run python -m cosmicforge_ai.workers

Uses DATABASE_URL, VALKEY_URL, ASSISTANT_TOKEN_SIGNING_KEY (to read the delegation
vault the API writes), WORKER_ID and WORKFLOW_VERSION. On start it recovers the
unfinished workflows of its WORKER_ID, so a killed worker restarted with the same id
carries on where it stopped.
"""

import asyncio
import logging
import signal
from datetime import timedelta
from functools import partial

import httpx

from cosmicforge_ai.core.orchestration.write_steps import CardWriteSteps
from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.gateway.streaming import EventLog
from cosmicforge_ai.infrastructure import orchestration
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.observability.alerts import Alerts
from cosmicforge_ai.observability.health import workers as worker_health
from cosmicforge_ai.observability.logging import configure_logging
from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.security import kill_switches
from cosmicforge_ai.security.authentication.central import signing_key
from cosmicforge_ai.security.authentication.delegation import DelegationVault, vault_key
from cosmicforge_ai.security.kill_switches import signals as switch_signals
from cosmicforge_ai.security.kill_switches import store as switch_store
from cosmicforge_ai.shared.config.settings import get_settings

logger = logging.getLogger("cosmicforge_ai.workers")

READY = "worker ready"


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    if not settings.assistant_token_signing_key:
        # The API and the worker must share the vault key, which comes from this key.
        raise SystemExit("ASSISTANT_TOKEN_SIGNING_KEY must be set for the worker.")
    http = httpx.AsyncClient()
    engine = create_engine(settings)
    valkey = create_valkey(settings)
    registry, _ = build_tools(settings, http)
    db = create_session_factory(engine)
    # Kill switches: checked again just before a write is sent.
    switchboard = kill_switches.Switchboard(
        partial(switch_store.active, db), cache_seconds=settings.kill_switch_cache_seconds
    )
    kill_switches.install(switchboard)
    listener = asyncio.create_task(switch_signals.listen(valkey, switchboard))
    events = EventLog(db, valkey)
    steps = CardWriteSteps(
        db=db,
        registry=registry,
        vault=DelegationVault(valkey, vault_key(signing_key(settings))),
        events=events,
        alerts=Alerts(
            db=db,
            http=http,
            webhook_url=(
                settings.alert_webhook_url.get_secret_value()
                if settings.alert_webhook_url
                else None
            ),
            source=f"worker:{settings.worker_id}",
        ),
    )
    retention = timedelta(hours=settings.stream_retention_hours)
    cleaner = asyncio.create_task(_clean_streams(events, retention))
    await orchestration.launch(settings, steps)
    # Readiness: only once DBOS is up and this worker's workflows are recovered.
    heartbeat = asyncio.create_task(
        worker_health.heartbeat_loop(valkey, settings.worker_id, settings.workflow_version)
    )
    logger.info(READY)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        try:
            loop.add_signal_handler(getattr(signal, name), stop.set)
        except (NotImplementedError, AttributeError):  # Windows
            pass
    try:
        await stop.wait()
    finally:
        heartbeat.cancel()
        await worker_health.stop(valkey, settings.worker_id)
        listener.cancel()
        cleaner.cancel()
        orchestration.shutdown()
        await http.aclose()
        await valkey.aclose()
        await engine.dispose()


async def _clean_streams(events: EventLog, retention: timedelta) -> None:
    """Every hour, remove stream events older than the retention (PDR: 24 hours)."""
    while True:
        try:
            removed = await events.cleanup(retention)
            if removed:
                logger.info("stream events removed: %d", removed)
        except Exception as exc:
            logger.warning("stream cleanup failed: %s", type(exc).__name__)
        await asyncio.sleep(3600)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
