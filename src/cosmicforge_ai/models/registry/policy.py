"""Which routes a model call may use right now: the registry and the budgets.

The router asks ``admit`` after the kill switches. A route is skipped when:

- its model isn't in the registry, or may not receive this request's data class
  (e.g. ``health`` never goes to an external provider);
- its model isn't certified for the task (assistant, brain). Enforced in staging and
  production; development logs a warning and allows it;
- its provider is over its daily budget (traffic moves to the next route; HQ is told
  through the audit log).

A product over its daily budget is refused before the answer starts
(``ensure_product_budget``). Budget totals are cached for a few seconds.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field

from cosmicforge_ai.models.registry import TASK_FOR_PURPOSE, Registry
from cosmicforge_ai.models.usage.context import UsageContext
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)

BUDGETS_PATH = Path("configs/models/budgets.yaml")
CACHE_SECONDS = 15.0

Route = TypeVar("Route")


class ProviderBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    daily_usd: float = Field(gt=0)


class ProductBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    daily_tokens: int = Field(gt=0)


class Budgets(BaseModel):
    model_config = ConfigDict(extra="forbid")
    providers: dict[str, ProviderBudget] = Field(default_factory=dict)
    products: dict[str, ProductBudget] = Field(default_factory=dict)


def load_budgets(path: Path = BUDGETS_PATH) -> Budgets:
    if not path.exists():
        return Budgets()
    return Budgets.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


@dataclass(frozen=True)
class Totals:
    """Today's spending: micro-USD per provider route, tokens per product."""

    provider_micro_usd: dict[str, int] = field(default_factory=dict)
    product_tokens: dict[str, int] = field(default_factory=dict)


TotalsLoader = Callable[[], Awaitable[Totals]]
Alert = Callable[[str, str], Coroutine[Any, Any, None]]  # (kind, key): once per key per day


class ModelPolicy:
    def __init__(
        self,
        models: Registry,
        budgets: Budgets,
        *,
        totals: TotalsLoader | None = None,
        enforce_certification: bool = True,
        alert: Alert | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._models = models
        self._budgets = budgets
        self._totals_loader = totals
        self._enforce = enforce_certification
        self._alert = alert
        self._clock = clock
        self._totals = Totals()
        self._loaded_at: float | None = None
        self._alerted: set[str] = set()
        self._warned: set[str] = set()

    async def refresh(self) -> None:
        if self._totals_loader is None:
            return
        now = self._clock()
        if self._loaded_at is not None and now - self._loaded_at < CACHE_SECONDS:
            return
        try:
            self._totals = await self._totals_loader()
            self._loaded_at = now
        except Exception as exc:  # budgets are a guard, not a gate: keep the last totals
            logger.warning("usage totals unavailable for budgets: %s", type(exc).__name__)

    def admit(self, routes: Sequence[Route], context: UsageContext) -> list[Route]:
        task = TASK_FOR_PURPOSE.get(context.purpose)
        data_class = context.data_class
        allowed: list[Route] = []
        for route in routes:
            name = str(getattr(route, "name", ""))
            model_id = getattr(route, "model", None)
            entry = self._models.get(model_id)
            if entry is None:
                if self._skip_or_warn(
                    f"unregistered:{model_id}",
                    f"model {model_id} isn't in configs/models/registry.yaml",
                ):
                    continue
            elif data_class not in entry.data_classes:
                logger.warning("route skipped: %s may not receive %s data", name, data_class.value)
                continue
            elif task and task not in entry.certified:
                if self._skip_or_warn(
                    f"uncertified:{entry.id}:{task}", f"model {entry.id} isn't certified for {task}"
                ):
                    continue
            if self._provider_over_budget(name):
                continue
            allowed.append(route)
        return allowed

    async def ensure_product_budget(self, product: str) -> None:
        budget = self._budgets.products.get(product)
        if budget is None:
            return
        await self.refresh()
        used = self._totals.product_tokens.get(product, 0)
        if used >= budget.daily_tokens:
            await self._tell("product", product)
            raise PlatformError(
                "PRODUCT_BUDGET_REACHED",
                "The assistant has reached today's usage limit in this app. "
                "Please try again tomorrow.",
                status=429,
            )

    def _provider_over_budget(self, route: str) -> bool:
        budget = self._budgets.providers.get(route)
        if budget is None:
            return False
        spent = self._totals.provider_micro_usd.get(route, 0)
        if spent < budget.daily_usd * 1_000_000:
            return False
        logger.warning("route skipped: %s is over its daily budget", route)
        self._alert_later("provider", route)
        return True

    def _skip_or_warn(self, key: str, message: str) -> bool:
        """True = skip the route (enforced); False = allow it with a one-time warning."""
        if self._enforce:
            logger.warning("route skipped: %s", message)
            return True
        if key not in self._warned:
            self._warned.add(key)
            logger.warning("development: %s (allowed here; refused in staging/production)", message)
        return False

    def _alert_key(self, kind: str, key: str) -> str:
        return f"{kind}:{key}:{date.today().isoformat()}"  # once per key per day

    def _alert_later(self, kind: str, key: str) -> None:
        if self._alert is None or self._alert_key(kind, key) in self._alerted:
            return
        self._alerted.add(self._alert_key(kind, key))
        try:
            asyncio.get_running_loop().create_task(self._alert(kind, key))
        except RuntimeError:
            pass

    async def _tell(self, kind: str, key: str) -> None:
        if self._alert is not None and self._alert_key(kind, key) not in self._alerted:
            self._alerted.add(self._alert_key(kind, key))
            await self._alert(kind, key)


class _Permissive(ModelPolicy):
    """No registry or budgets: used until a process installs the real policy (and in
    unit tests that don't)."""

    def admit(self, routes: Sequence[Route], context: UsageContext) -> list[Route]:
        return list(routes)

    async def ensure_product_budget(self, product: str) -> None:
        return None


_installed: ModelPolicy = _Permissive(Registry(models=[]), Budgets())


def install(policy: ModelPolicy) -> None:
    global _installed
    _installed = policy


def uninstall() -> None:
    install(_Permissive(Registry(models=[]), Budgets()))


def current() -> ModelPolicy:
    return _installed


__all__ = ["Budgets", "ModelPolicy", "Totals", "current", "install", "load_budgets", "uninstall"]
