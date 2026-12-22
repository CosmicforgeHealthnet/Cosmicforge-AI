"""A product's registry status: the lifecycle pause of one product integration.

Checked together with the kill switches (``board``): the whole-platform switch and the
product's own switch. A product is served only when it has a reviewed config
(``configs/products``) and its registry status is ``active``. Status is cached for a few
seconds, so a pause takes effect well inside the 60 seconds the specification allows.
If the status cannot be read, requests are refused (fail closed): a kill switch that
opens when the database is down is not a kill switch.
"""

import logging
import time
from collections.abc import Awaitable, Callable, Collection

from cosmicforge_ai.products.registry import ProductState, ProductStatus
from cosmicforge_ai.security.kill_switches.board import board
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)

CACHE_SECONDS = 10.0

StateLookup = Callable[[str], Awaitable[ProductState | None]]


def not_connected() -> PlatformError:
    return PlatformError(
        "UNKNOWN_PRODUCT", "This app is not connected to the assistant.", status=401
    )


class ProductSwitch:
    def __init__(
        self,
        lookup: StateLookup,
        configured: Collection[str],
        *,
        cache_seconds: float = CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lookup = lookup
        self._configured = frozenset(configured)
        self._cache_seconds = cache_seconds
        self._clock = clock
        self._cache: dict[str, tuple[float, ProductStatus | None]] = {}

    async def ensure_enabled(self, product: str) -> None:
        if product not in self._configured:
            raise not_connected()
        await board().ensure_serving(product)
        status = await self._status(product)
        if status is None:
            raise not_connected()
        if status is not ProductStatus.ACTIVE:
            raise PlatformError(
                "PRODUCT_PAUSED",
                "The assistant is paused in this app right now. Please try again later.",
                status=503,
            )

    async def _status(self, product: str) -> ProductStatus | None:
        now = self._clock()
        cached = self._cache.get(product)
        if cached and now - cached[0] < self._cache_seconds:
            return cached[1]
        try:
            state = await self._lookup(product)
        except Exception as exc:  # fail closed
            logger.error("product status unavailable: product=%s %s", product, type(exc).__name__)
            raise PlatformError(
                "ASSISTANT_UNAVAILABLE",
                "The assistant is unavailable right now. Please try again shortly.",
                status=503,
            ) from exc
        status = state.status if state else None
        self._cache[product] = (now, status)
        return status
