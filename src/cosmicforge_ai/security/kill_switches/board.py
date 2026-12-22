"""The switchboard: which kill switches are on, answered fast and failing closed.

The database is the truth. Each process keeps a snapshot for at most
``cache_seconds``; a Valkey signal (``signals``) invalidates it at once on every
process, so a change normally applies within a second and at worst within the cache
time, well inside the 60 seconds the specification allows. If the switches can't be
read, the checks that guard actions refuse (fail closed).
"""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)

CACHE_SECONDS = 10.0


class Scope(StrEnum):
    PLATFORM = "platform"  # the whole AI platform
    WRITES = "writes"  # every action (read-only mode)
    PRODUCT = "product"  # one product integration
    PROVIDER = "provider"  # one model provider (a route, e.g. groq)
    MODEL = "model"  # one model id, on any provider
    TOOL = "tool"  # one tool
    AGENT = "agent"  # one agent


NEEDS_TARGET = frozenset({Scope.PRODUCT, Scope.PROVIDER, Scope.MODEL, Scope.TOOL, Scope.AGENT})


@dataclass(frozen=True)
class Switch:
    id: str
    scope: Scope
    target: str
    reason: str
    set_by: str
    set_at: datetime


Load = Callable[[], Awaitable[list[Switch]]]


def paused(code: str, message: str) -> PlatformError:
    return PlatformError(code, message, status=503)


def unavailable() -> PlatformError:
    return PlatformError(
        "ASSISTANT_UNAVAILABLE",
        "The assistant is unavailable right now. Please try again shortly.",
        status=503,
    )


class Switchboard:
    def __init__(
        self,
        load: Load,
        *,
        cache_seconds: float = CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._load = load
        self._cache_seconds = cache_seconds
        self._clock = clock
        self._on: frozenset[tuple[Scope, str]] = frozenset()
        self._loaded_at: float | None = None

    def invalidate(self) -> None:
        self._loaded_at = None

    async def refresh(self) -> frozenset[tuple[Scope, str]]:
        """The switches that are on. Raises ``ASSISTANT_UNAVAILABLE`` if they can't be read."""
        now = self._clock()
        if self._loaded_at is not None and now - self._loaded_at < self._cache_seconds:
            return self._on
        try:
            switches = await self._load()
        except Exception as exc:
            logger.error("kill switches unreadable: %s", type(exc).__name__)
            raise unavailable() from exc
        self._on = frozenset((s.scope, s.target) for s in switches)
        self._loaded_at = now
        return self._on

    # ─── checks that refuse (async: they make sure the snapshot is fresh) ────────

    async def ensure_serving(self, product: str | None = None) -> None:
        on = await self.refresh()
        if (Scope.PLATFORM, "") in on:
            raise paused("PLATFORM_PAUSED", "The assistant is paused right now. Please try later.")
        if product and (Scope.PRODUCT, product) in on:
            raise paused(
                "PRODUCT_PAUSED",
                "The assistant is paused in this app right now. Please try again later.",
            )

    async def ensure_writes(self, tool: str | None = None) -> None:
        on = await self.refresh()
        if (Scope.PLATFORM, "") in on or (Scope.WRITES, "") in on:
            raise paused(
                "WRITES_PAUSED",
                "Actions are paused right now; I can still answer questions. Nothing was done.",
            )
        if tool and (Scope.TOOL, tool) in on:
            raise paused("TOOL_PAUSED", "This action is switched off right now. Nothing was done.")

    # ─── quick checks on the current snapshot (sync, for menus and routing) ───────

    def is_on(self, scope: Scope, target: str = "") -> bool:
        return (scope, target) in self._on

    def tool_off(self, tool: str) -> bool:
        return self.is_on(Scope.TOOL, tool)

    def route_off(self, provider: str, model: str | None = None) -> bool:
        return self.is_on(Scope.PROVIDER, provider) or bool(
            model and self.is_on(Scope.MODEL, model)
        )

    def agent_off(self, agent: str) -> bool:
        return self.is_on(Scope.AGENT, agent)

    def state(self, product: str | None = None) -> str:
        """For ``GET /v1/status``: available, read_only or paused (from the snapshot)."""
        if self.is_on(Scope.PLATFORM) or (product and self.is_on(Scope.PRODUCT, product)):
            return "paused"
        if self.is_on(Scope.WRITES):
            return "read_only"
        return "available"


async def _nothing() -> list[Switch]:
    return []


# One switchboard per process, installed at startup (API, worker). Until then, and in
# unit tests that don't install one, no switch is on.
_installed: Switchboard = Switchboard(_nothing, cache_seconds=3600)


def install(switchboard: Switchboard) -> None:
    global _installed
    _installed = switchboard


def board() -> Switchboard:
    return _installed
