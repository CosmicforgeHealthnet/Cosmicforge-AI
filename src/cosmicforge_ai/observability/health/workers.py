"""Worker readiness: each durable-workflow worker says it is alive, every few seconds.

The worker writes ``workers:heartbeat:<WORKER_ID>`` in Valkey with a short expiry once it
has launched DBOS and recovered its workflows. A worker that stops, hangs or loses Valkey
disappears within ``HEARTBEAT_TTL_SECONDS``. ``GET /health/workers`` and the Compose
health check (``python -m cosmicforge_ai.workers.health``) read it.
"""

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass

from redis.asyncio import Redis

logger = logging.getLogger(__name__)

PREFIX = "workers:heartbeat:"
HEARTBEAT_SECONDS = 10.0
HEARTBEAT_TTL_SECONDS = 30


@dataclass(frozen=True)
class WorkerBeat:
    worker_id: str
    workflow_version: str
    at: float  # unix time of the last heartbeat
    pid: int

    @property
    def age_seconds(self) -> float:
        return max(time.time() - self.at, 0.0)


async def beat(valkey: Redis, worker_id: str, workflow_version: str) -> None:
    body = {"worker_id": worker_id, "v": workflow_version, "at": time.time(), "pid": os.getpid()}
    await valkey.set(PREFIX + worker_id, json.dumps(body), ex=HEARTBEAT_TTL_SECONDS)


async def heartbeat_loop(valkey: Redis, worker_id: str, workflow_version: str) -> None:
    while True:
        try:
            await beat(valkey, worker_id, workflow_version)
        except Exception as exc:  # readiness shows the gap; the worker keeps working
            logger.warning("worker heartbeat not written: %s", type(exc).__name__)
        await asyncio.sleep(HEARTBEAT_SECONDS)


async def stop(valkey: Redis, worker_id: str) -> None:
    """On a clean shutdown: disappear at once instead of after the expiry."""
    try:
        await valkey.delete(PREFIX + worker_id)
    except Exception as exc:
        logger.warning("worker heartbeat not removed: %s", type(exc).__name__)


async def live_workers(valkey: Redis) -> list[WorkerBeat]:
    beats: list[WorkerBeat] = []
    async for key in valkey.scan_iter(match=PREFIX + "*", count=100):
        raw = await valkey.get(key)
        if raw is None:
            continue
        try:
            data = json.loads(raw)
            beats.append(
                WorkerBeat(
                    str(data["worker_id"]), str(data["v"]), float(data["at"]), int(data["pid"])
                )
            )
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(beats, key=lambda b: b.worker_id)
