"""Container health check for a worker: exit 0 when its own heartbeat is fresh.

python -m cosmicforge_ai.workers.health
"""

import asyncio

from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.observability.health.workers import live_workers
from cosmicforge_ai.shared.config.settings import get_settings


async def _check() -> int:
    settings = get_settings()
    valkey = create_valkey(settings)
    try:
        beats = await live_workers(valkey)
    finally:
        await valkey.aclose()
    return 0 if any(b.worker_id == settings.worker_id for b in beats) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_check()))
