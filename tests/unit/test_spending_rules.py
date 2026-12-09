from datetime import UTC, datetime

import pytest

from cosmicforge_ai.security.authorization import (
    SpendingLimits,
    ensure_assistant_can_confirm,
    ensure_within_daily_limit,
    required_level,
    start_of_local_day,
)
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import ConfirmationLevel

LIMITS = SpendingLimits(per_action_minor=2_000_000, daily_minor=5_000_000)


def test_ordinary_payment_keeps_the_tool_level() -> None:
    assert required_level(ConfirmationLevel.L2, Money.from_minor(2_000_000), LIMITS) is (
        ConfirmationLevel.L2
    )


def test_payment_above_the_action_limit_needs_l3_which_the_assistant_refuses() -> None:
    amount = Money.from_minor(2_000_001)
    level = required_level(ConfirmationLevel.L2, amount, LIMITS)

    assert level is ConfirmationLevel.L3
    with pytest.raises(PlatformError) as caught:
        ensure_assistant_can_confirm(level, amount)
    assert caught.value.code == "REAUTHENTICATION_REQUIRED"


def test_policy_never_lowers_a_level() -> None:
    assert required_level(ConfirmationLevel.L3, None, LIMITS) is ConfirmationLevel.L3


def test_daily_limit() -> None:
    ensure_within_daily_limit(Money.from_minor(1_000_000), 4_000_000, LIMITS)
    with pytest.raises(PlatformError) as caught:
        ensure_within_daily_limit(Money.from_minor(1_000_001), 4_000_000, LIMITS)
    assert caught.value.code == "DAILY_LIMIT_REACHED"
    assert "₦10,000" in caught.value.message


def test_the_day_starts_at_midnight_in_lagos() -> None:
    # 23:30 UTC on 5 Dec is 00:30 on 6 Dec in Lagos.
    start = start_of_local_day(datetime(2026, 12, 5, 23, 30, tzinfo=UTC))
    assert start.astimezone(UTC) == datetime(2026, 12, 5, 23, 0, tzinfo=UTC)
