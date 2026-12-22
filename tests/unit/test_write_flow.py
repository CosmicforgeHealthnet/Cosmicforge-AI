"""The write workflow's decisions, with scripted steps (no database, no engine)."""

from collections.abc import Iterator

from cosmicforge_ai.core.orchestration.write_flow import (
    RECONCILE_WAITS,
    CardDecision,
    Decision,
    Outcome,
    write_flow,
)


class Runtime:
    def __init__(self) -> None:
        self.waits: list[float] = []

    async def wait(self, topic: str, timeout_seconds: float) -> object | None:
        self.waits.append(timeout_seconds)
        return None


class Steps:
    def __init__(
        self,
        decisions: list[Decision],
        send: Outcome = Outcome.SENT,
        verify: Outcome = Outcome.SUCCEEDED,
        reconcile: list[Outcome] | None = None,
    ) -> None:
        self._decisions: Iterator[Decision] = iter(decisions)
        self._send, self._verify = send, verify
        self._reconcile = iter(reconcile or [])
        self.calls: list[str] = []

    async def decision(self, card_id: str) -> CardDecision:
        self.calls.append("decision")
        return CardDecision(next(self._decisions), 60)

    async def close(self, card_id: str, decision: Decision) -> None:
        self.calls.append(f"close:{decision.value}")

    async def begin(self, card_id: str) -> None:
        self.calls.append("begin")

    async def send(self, card_id: str) -> Outcome:
        self.calls.append("send")
        return self._send

    async def verify(self, card_id: str) -> Outcome:
        self.calls.append("verify")
        return self._verify

    async def start_reconciling(self, card_id: str) -> None:
        self.calls.append("start_reconciling")

    async def reconcile(self, card_id: str) -> Outcome:
        self.calls.append("reconcile")
        return next(self._reconcile, Outcome.UNKNOWN)

    async def finish(self, card_id: str, outcome: Outcome) -> None:
        self.calls.append(f"finish:{outcome.value}")


async def test_waits_for_the_decision_then_sends_once_and_verifies() -> None:
    runtime, steps = Runtime(), Steps([Decision.PENDING, Decision.PENDING, Decision.CONFIRMED])

    result = await write_flow(runtime, steps, "card")

    assert result == "succeeded"
    assert steps.calls.count("send") == 1
    assert steps.calls[-4:] == ["begin", "send", "verify", "finish:succeeded"]
    assert runtime.waits == [60, 60]


async def test_a_refused_write_is_not_verified_or_reconciled() -> None:
    steps = Steps([Decision.CONFIRMED], send=Outcome.FAILED)

    assert await write_flow(Runtime(), steps, "card") == "failed"
    assert "verify" not in steps.calls and "reconcile" not in steps.calls


async def test_an_unclear_write_is_reconciled_and_never_sent_again() -> None:
    runtime = Runtime()
    steps = Steps(
        [Decision.CONFIRMED],
        send=Outcome.UNKNOWN,
        reconcile=[Outcome.UNKNOWN, Outcome.UNKNOWN, Outcome.SUCCEEDED],
    )

    assert await write_flow(runtime, steps, "card") == "succeeded"
    assert steps.calls.count("send") == 1
    assert steps.calls.count("reconcile") == 3
    assert runtime.waits == list(RECONCILE_WAITS[:2])


async def test_unverified_goes_to_reconciliation() -> None:
    steps = Steps([Decision.CONFIRMED], verify=Outcome.UNKNOWN, reconcile=[Outcome.SUCCEEDED])

    assert await write_flow(Runtime(), steps, "card") == "succeeded"
    assert "start_reconciling" in steps.calls


async def test_still_unclear_after_about_a_day_is_given_up_as_failed() -> None:
    runtime = Runtime()
    steps = Steps([Decision.CONFIRMED], send=Outcome.UNKNOWN)

    assert await write_flow(runtime, steps, "card") == "unknown"
    assert steps.calls[-1] == "finish:unknown"  # the step closes it as failed
    assert steps.calls.count("send") == 1
    assert 24 * 3600 <= sum(RECONCILE_WAITS) <= 26 * 3600
    assert runtime.waits == list(RECONCILE_WAITS)


async def test_cancelled_replaced_and_expired_cards_never_send() -> None:
    for decision in (Decision.CANCELLED, Decision.REPLACED, Decision.EXPIRED):
        steps = Steps([Decision.PENDING, decision])

        assert await write_flow(Runtime(), steps, "card") == decision.value
        assert "send" not in steps.calls
        assert steps.calls[-1] == f"close:{decision.value}"
