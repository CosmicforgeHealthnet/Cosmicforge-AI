"""Kill-switch signals over Valkey (``infrastructure/messaging``): when a switch
changes, every API server and worker drops its cached snapshot at once.

A lost signal is harmless: the snapshot expires within the cache time anyway.
"""

import asyncio
import logging
from typing import Any

from cosmicforge_ai.security.kill_switches.board import Switchboard

logger = logging.getLogger(__name__)

CHANNEL = "cosmicforge:kill-switches"


async def publish(valkey: Any) -> None:
    try:
        await valkey.publish(CHANNEL, "changed")
    except Exception as exc:  # the cache still expires; never fail the change itself
        logger.warning("kill-switch signal not sent: %s", type(exc).__name__)


async def listen(valkey: Any, switchboard: Switchboard) -> None:
    """Run until cancelled; reconnect after errors."""
    while True:
        pubsub = valkey.pubsub()
        try:
            await pubsub.subscribe(CHANNEL)
            async for message in pubsub.listen():
                if message.get("type") == "message":
                    switchboard.invalidate()
        except asyncio.CancelledError:
            await pubsub.aclose()
            raise
        except Exception as exc:
            logger.warning("kill-switch listener reconnecting: %s", type(exc).__name__)
            switchboard.invalidate()
            await asyncio.sleep(2)
        finally:
            try:
                await pubsub.aclose()
            except Exception:  # noqa: S110 - closing a broken connection
                pass
