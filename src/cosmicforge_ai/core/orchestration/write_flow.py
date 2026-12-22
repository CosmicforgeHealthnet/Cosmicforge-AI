"""The durable write workflow: from a confirmation card to a verified result.

    card created ──► wait until the card is confirmed, cancelled or expires
                     (the database decides; a wake-up message only shortens the wait)
    confirmed    ──► send the write once (idempotency key = card id)
                 ──► verify it with the product
                 ──► unclear? reconcile: ask the product, with growing waits, for up to 24 h
                 ──► completed / failed

The API does every check that needs the user (ownership, expiry, live price, binding
hash, daily limit) before it marks the card confirmed. This workflow only does what
must survive a crash. It is engine-neutral: DBOS runs it in the worker
(``infrastructure/orchestration``), ``inline`` runs it in-process for tests. Its code
must be deterministic: everything that touches the outside world is a step.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

WAKE_TOPIC = "wake"

# Waits between reconciliation attempts (seconds): about 24 hours in total.
RECONCILE_WAITS: tuple[int, ...] = (10, 30, 60, 120, 300, 600, 900, 1800) + (3600,) * 23


class Decision(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    REPLACED = "replaced"  # the facts changed; a new card took its place
    EXPIRED = "expired"


class Outcome(StrEnum):
    SENT = "sent"  # the product accepted it; not verified yet
    SUCCEEDED = "succeeded"  # verified with the product
    FAILED = "failed"  # the product refused, or it was never sent
    UNKNOWN = "unknown"  # it may have happened; reconcile before anything else


@dataclass(frozen=True)
class CardDecision:
    decision: Decision
    seconds_left: float


class Runtime(Protocol):
    async def wait(self, topic: str, timeout_seconds: float) -> object | None:
        """Wait durably for a message, or until the timeout."""
        ...


class WriteSteps(Protocol):
    """Each method is one recorded step. Arguments and results are plain values."""

    async def decision(self, card_id: str) -> CardDecision: ...
    async def close(self, card_id: str, decision: Decision) -> None: ...
    async def begin(self, card_id: str) -> None: ...
    async def send(self, card_id: str) -> Outcome: ...
    async def verify(self, card_id: str) -> Outcome: ...
    async def start_reconciling(self, card_id: str) -> None: ...
    async def reconcile(self, card_id: str) -> Outcome: ...
    async def finish(self, card_id: str, outcome: Outcome) -> None: ...


async def write_flow(runtime: Runtime, steps: WriteSteps, card_id: str) -> str:
    # 1. Wait for the user's decision. The card in the database is the truth.
    while True:
        current = await steps.decision(card_id)
        if current.decision is Decision.CONFIRMED:
            break
        if current.decision is not Decision.PENDING:
            await steps.close(card_id, current.decision)
            return current.decision.value
        await runtime.wait(WAKE_TOPIC, max(current.seconds_left, 0.5))

    # 2. Send once, then verify.
    await steps.begin(card_id)
    outcome = await steps.send(card_id)
    if outcome is Outcome.SENT:
        outcome = await steps.verify(card_id)

    # 3. Unclear: ask the product what happened. Never send it again blindly.
    if outcome is Outcome.UNKNOWN:
        await steps.start_reconciling(card_id)
        for wait in RECONCILE_WAITS:
            outcome = await steps.reconcile(card_id)
            if outcome is not Outcome.UNKNOWN:
                break
            await runtime.wait(WAKE_TOPIC, wait)
        else:
            outcome = await steps.reconcile(card_id)

    await steps.finish(card_id, outcome)
    return outcome.value
