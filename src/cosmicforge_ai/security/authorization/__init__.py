"""Single owner of confirmation levels and spending limits.

Baseline (PDR C09, configurable): one ordinary (L2) action may be at most
₦20,000, and one user may spend at most ₦50,000 a day through the assistant. An
action above the per-action limit needs L3 (confirmation plus reauthentication
in the product), which the assistant cannot collect yet, so it is refused.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import ConfirmationLevel

# Nigeria has no daylight saving time, so a fixed offset gives the local day.
LAGOS = timezone(timedelta(hours=1))


@dataclass(frozen=True)
class SpendingLimits:
    per_action_minor: int
    daily_minor: int


def required_level(
    tool_level: ConfirmationLevel, amount: Money | None, limits: SpendingLimits
) -> ConfirmationLevel:
    """Policy may raise a tool's level but never lower it."""
    if amount is not None and amount.amount_minor > limits.per_action_minor:
        return ConfirmationLevel.L3
    return tool_level


def ensure_assistant_can_confirm(level: ConfirmationLevel, amount: Money | None) -> None:
    if level is ConfirmationLevel.L3:
        limit_note = f" of {amount.display}" if amount else ""
        raise PlatformError(
            "REAUTHENTICATION_REQUIRED",
            f"A payment{limit_note} needs your PIN in the app. Please complete it in the app.",
            status=403,
        )


def ensure_within_daily_limit(
    amount: Money | None, spent_today_minor: int, limits: SpendingLimits
) -> None:
    if amount is None:
        return
    if spent_today_minor + amount.amount_minor > limits.daily_minor:
        remaining = Money.from_minor(
            max(limits.daily_minor - spent_today_minor, 0), amount.currency
        )
        raise PlatformError(
            "DAILY_LIMIT_REACHED",
            f"This would pass your daily assistant limit. You can still spend {remaining.display} "
            "today here, or complete it in the app.",
            status=403,
        )


def start_of_local_day(now: datetime | None = None) -> datetime:
    local = (now or datetime.now(UTC)).astimezone(LAGOS)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)
