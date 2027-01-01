"""Product events (capability 6, spec 11.2): what a product tells CosmicForge AI.

A product's backend posts each event to ``POST /v1/products/events`` with its signed
service assertion (the same 60-second Ed25519 JWT used for the token exchange), so the
product is proven by the signature and never by the body. The contract is
``contracts/events/product-event.v1.schema.json``, generated from ``ProductEvent``.

Two families:

- **Operation outcomes** (``operation.completed`` / ``operation.cancelled`` /
  ``operation.failed``): the product settled an operation. When it carries the
  ``idempotency_key`` we sent (the confirmation card id) and that write is still unclear,
  its workflow is woken to reconcile now, through the product's status lookup (the product
  owns the truth; nothing is marked done from the event alone). If the write was already
  closed as unconfirmed, HQ gets an alert to resolve it.
- **Identity revocations** (``identity.signed_out``, ``identity.password_changed``,
  ``identity.account_blocked``, ``identity.role_changed``): every assistant token of that
  user ends at once.

Events are processed at most once per ``event_id`` (kept 7 days). Only identifiers are
stored or logged.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.observability.alerts import Alerts
from cosmicforge_ai.security import auditing
from cosmicforge_ai.tools import execution
from cosmicforge_ai.tools.execution.models import ExecutionStatus

logger = logging.getLogger(__name__)

DEDUP_PREFIX = "product-events"
DEDUP_SECONDS = 7 * 24 * 3600
UNCONFIRMED = "OUTCOME_UNCONFIRMED"


class EventType(StrEnum):
    OPERATION_COMPLETED = "operation.completed"
    OPERATION_CANCELLED = "operation.cancelled"
    OPERATION_FAILED = "operation.failed"
    IDENTITY_SIGNED_OUT = "identity.signed_out"
    IDENTITY_PASSWORD_CHANGED = "identity.password_changed"  # noqa: S105 (an event name)
    IDENTITY_ACCOUNT_BLOCKED = "identity.account_blocked"
    IDENTITY_ROLE_CHANGED = "identity.role_changed"

    @property
    def is_identity(self) -> bool:
        return self.value.startswith("identity.")


class ProductEvent(BaseModel):
    """One event from a product. Unknown fields are refused so a typo is noticed."""

    model_config = ConfigDict(extra="forbid", title="ProductEvent")

    event_id: str = Field(
        min_length=8, max_length=128, description="Unique per event; repeats are ignored."
    )
    type: EventType
    occurred_at: datetime = Field(description="When it happened at the product (ISO 8601).")
    user_id: str = Field(
        min_length=1,
        max_length=100,
        description="The product's stable user id (the one its `/me` endpoint returns).",
    )
    operation_id: str | None = Field(
        default=None, max_length=100, description="The product's id for the operation."
    )
    idempotency_key: str | None = Field(
        default=None,
        max_length=100,
        description="The `Idempotency-Key` CosmicForge sent with the write, when the "
        "operation came from the assistant.",
    )
    reason: str | None = Field(
        default=None,
        max_length=60,
        description="A short machine code, e.g. `DRIVER_CANCELLED`. Never free text.",
    )


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class Handled:
    outcome: Outcome
    action: str  # what was done: tokens_revoked, reconciling, alerted, recorded


class Revoker(Protocol):
    async def revoke_user(self, product: str, account_id: str) -> None: ...


class Waker(Protocol):
    async def wake(self, card_id: str, principal: Any = None) -> None: ...


class Dedup(Protocol):
    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> Any: ...


@dataclass(frozen=True)
class EventHandler:
    db: async_sessionmaker[AsyncSession]
    dedup: Dedup
    revoker: Revoker
    orchestrator: Waker | None
    alerts: Alerts | None = None

    async def handle(self, product: str, event: ProductEvent) -> Handled:
        first = await self.dedup.set(
            f"{DEDUP_PREFIX}:{product}:{event.event_id}", "1", ex=DEDUP_SECONDS, nx=True
        )
        if not first:
            return Handled(Outcome.DUPLICATE, "ignored")
        if event.type.is_identity:
            await self.revoker.revoke_user(product, event.user_id)
            action = "tokens_revoked"
        else:
            action = await self._outcome(product, event)
        await auditing.record_alone(
            self.db,
            auditing.Actor("system", f"product:{product}"),
            f"product_event.{event.type.value}",
            outcome=action,
            target_type="user" if event.type.is_identity else "execution",
            target_id=event.user_id if event.type.is_identity else event.idempotency_key,
            details={
                "event_id": event.event_id,
                "operation_id": event.operation_id,
                "reason": event.reason,
            },
        )
        logger.info(
            "product event: product=%s type=%s event=%s action=%s",
            product,
            event.type.value,
            event.event_id,
            action,
        )
        return Handled(Outcome.ACCEPTED, action)

    async def _outcome(self, product: str, event: ProductEvent) -> str:
        if not event.idempotency_key:
            return "recorded"  # not started by the assistant
        row = await execution.find(self.db, product, event.user_id, event.idempotency_key)
        if row is None:
            return "recorded"
        if row.status == ExecutionStatus.UNKNOWN.value or row.status == (
            ExecutionStatus.EXECUTING.value
        ):
            if self.orchestrator is not None:
                await self.orchestrator.wake(row.id)
            return "reconciling"
        if row.status == ExecutionStatus.FAILED.value and row.error_code == UNCONFIRMED:
            if self.alerts is not None:
                await self.alerts.raise_alert(
                    "execution_outcome_reported",
                    target_type="execution",
                    target_id=row.id,
                    details={
                        "product": product,
                        "reported": event.type.value,
                        "operation_id": event.operation_id,
                    },
                )
            return "alerted"
        return "recorded"
