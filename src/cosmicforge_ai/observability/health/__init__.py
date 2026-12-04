"""Readiness of the services the API depends on."""

import asyncio
import logging
from collections.abc import Awaitable

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

CHECK_TIMEOUT_SECONDS = 2


async def check_dependencies(engine: AsyncEngine, valkey: Redis) -> dict[str, bool]:
    database_ok, valkey_ok = await asyncio.gather(
        _passes("database", _ping_database(engine)),
        _passes("valkey", valkey.ping()),
    )
    return {"database": database_ok, "valkey": valkey_ok}


async def _ping_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def _passes(name: str, check: Awaitable[object]) -> bool:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            await check
    except Exception as exc:  # any failure means "not ready"
        logger.warning("Readiness check failed: %s (%s)", name, type(exc).__name__)
        return False
    return True
