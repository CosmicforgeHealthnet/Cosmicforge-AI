"""The confirmation and execution rules, on a real PostgreSQL database."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures.auth import FakeStore
from tests.integration.conftest import needs_database

from cosmicforge_ai.core.orchestration.inline import InlineOrchestrator
from cosmicforge_ai.core.orchestration.write_steps import CardWriteSteps
from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.delegation import DelegationVault, vault_key
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools import confirmations
from cosmicforge_ai.tools.confirmations.models import CardStatus, ConfirmationRow
from cosmicforge_ai.tools.execution.models import ExecutionStatus
from cosmicforge_ai.tools.registry import (
    CardLine,
    ConfirmationLevel,
    ExecutionResult,
    Proposal,
    ToolDefinition,
    ToolKind,
    ToolRegistry,
    WriteTool,
)

pytestmark = needs_database

TOKEN = "test-token"  # noqa: S105 - test value

ADA = ProductPrincipal(product="karryam", account_id="c-42", role="customer", access_token=TOKEN)
BOLA = ProductPrincipal(product="karryam", account_id="c-99", role="customer", access_token=TOKEN)
POLICY = confirmations.ConfirmationPolicy(
    ttl=timedelta(minutes=5),
    limits=SpendingLimits(per_action_minor=2_000_000, daily_minor=5_000_000),
    wait_seconds=5,
)


class Order(BaseModel):
    item: str


class Done(BaseModel):
    order_id: str


class FakeShop:
    """A write tool whose price, failures and outcomes the test controls."""

    def __init__(self) -> None:
        self.price = 1_000_000
        self.executed: list[str] = []
        self.fail_with: ProductError | None = None
        self.product_has_it = False

    def tool(self) -> WriteTool:
        async def prepare(_: ProductPrincipal, args: Order) -> Proposal:
            amount = Money.from_minor(self.price)
            return Proposal(
                title="Buy",
                lines=[CardLine(label="Item", value=args.item)],
                payload={"item": args.item},
                amount=amount,
            )

        async def execute(
            _: ProductPrincipal, payload: dict[str, Any], execution_id: str, __: Money | None
        ) -> ExecutionResult:
            self.executed.append(execution_id)
            await asyncio.sleep(0.05)
            if self.fail_with:
                raise self.fail_with
            return ExecutionResult(
                reference=f"order-{len(self.executed)}", result=Done(order_id="o")
            )

        async def reconcile(
            _: ProductPrincipal, __: dict[str, Any], ___: datetime
        ) -> ExecutionResult | None:
            return (
                ExecutionResult(reference="found", result=Done(order_id="o"))
                if self.product_has_it
                else None
            )

        definition = ToolDefinition(
            name="karryam.shop.buy",
            version=1,
            kind=ToolKind.WRITE,
            description="Buy",
            product="karryam",
            roles=frozenset({"customer"}),
            scopes=frozenset(),
            input_model=Order,
            output_model=Done,
            confirmation_level=ConfirmationLevel.L2,
            data_class_out=DataClass.PERSONAL_OPERATIONAL,
            timeout_ms=1000,
            moves_money=True,
        )
        return WriteTool(definition, prepare, execute, reconcile)


@pytest.fixture
def shop() -> FakeShop:
    return FakeShop()


@pytest.fixture
def registry(shop: FakeShop) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register([shop.tool()])
    return registry


@pytest.fixture
async def orchestrator(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry
) -> AsyncIterator[InlineOrchestrator]:
    """The same workflow the worker runs, in-process."""
    vault = DelegationVault(FakeStore(), vault_key(Ed25519PrivateKey.generate()))
    runner = InlineOrchestrator(CardWriteSteps(db=sessions, registry=registry, vault=vault), vault)
    yield runner
    await runner.close()


@pytest.fixture(autouse=True)
def _bind(orchestrator: InlineOrchestrator) -> None:
    global RUNNER
    RUNNER = orchestrator


RUNNER: InlineOrchestrator


async def confirm(
    sessions: async_sessionmaker[AsyncSession],
    registry: ToolRegistry,
    who: ProductPrincipal,
    card_id: str,
    policy: confirmations.ConfirmationPolicy,
) -> confirmations.ConfirmationCard:
    return await confirmations.confirm(
        sessions, registry, who, card_id, policy, orchestrator=RUNNER
    )


async def new_card(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, who: ProductPrincipal = ADA
) -> confirmations.ConfirmationCard:
    tool = registry.get("karryam.shop.buy")
    assert isinstance(tool, WriteTool)
    return await confirmations.create(
        sessions, tool, who, Order(item="sofa"), POLICY, orchestrator=RUNNER
    )


async def test_confirm_executes_once_and_records_the_result(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    card = await new_card(sessions, registry)
    assert card.status is CardStatus.PENDING and card.actions == ["confirm", "cancel"]
    assert shop.executed == []

    confirmed = await confirm(sessions, registry, ADA, card.card_id, POLICY)
    again = await confirm(sessions, registry, ADA, card.card_id, POLICY)

    assert confirmed.status is CardStatus.CONFIRMED
    assert confirmed.execution and confirmed.execution.status is ExecutionStatus.SUCCEEDED
    assert confirmed.execution.reference == "order-1"
    assert again.execution and again.execution.reference == "order-1"
    assert shop.executed == [card.card_id]  # once, keyed by the card id


async def test_simultaneous_confirms_execute_once(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    card = await new_card(sessions, registry)

    results = await asyncio.gather(
        *(confirm(sessions, registry, ADA, card.card_id, POLICY) for _ in range(5))
    )

    assert len(shop.executed) == 1
    assert all(r.status is CardStatus.CONFIRMED for r in results)


async def test_another_user_cannot_see_or_confirm_the_card(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    card = await new_card(sessions, registry)

    with pytest.raises(PlatformError) as caught:
        await confirm(sessions, registry, BOLA, card.card_id, POLICY)

    assert caught.value.code == "CARD_NOT_FOUND"
    assert shop.executed == []


async def test_a_price_change_voids_the_card_and_offers_a_new_one(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    card = await new_card(sessions, registry)
    shop.price = 1_200_000

    with pytest.raises(PlatformError) as caught:
        await confirm(sessions, registry, ADA, card.card_id, POLICY)

    assert caught.value.code == "CARD_CHANGED"
    assert caught.value.data
    replacement = caught.value.data["card"]
    assert replacement["amount"]["display"] == "₦12,000"
    old = await confirmations.get(sessions, registry, ADA, card.card_id)
    assert old.status is CardStatus.VOID
    assert shop.executed == []

    confirmed = await confirm(sessions, registry, ADA, replacement["card_id"], POLICY)
    assert confirmed.execution and confirmed.execution.status is ExecutionStatus.SUCCEEDED


async def test_an_expired_card_cannot_be_confirmed(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    card = await new_card(sessions, registry)
    async with sessions() as session, session.begin():
        await session.execute(
            update(ConfirmationRow)
            .where(ConfirmationRow.id == card.card_id)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    with pytest.raises(PlatformError) as caught:
        await confirm(sessions, registry, ADA, card.card_id, POLICY)

    assert caught.value.code == "CARD_EXPIRED"
    assert shop.executed == []


async def test_a_cancelled_card_cannot_be_confirmed(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    card = await new_card(sessions, registry)

    cancelled = await confirmations.cancel(sessions, ADA, card.card_id, orchestrator=RUNNER)
    with pytest.raises(PlatformError) as caught:
        await confirm(sessions, registry, ADA, card.card_id, POLICY)

    assert cancelled.status is CardStatus.CANCELLED and cancelled.actions == []
    assert caught.value.code == "CARD_CANCELLED"
    assert shop.executed == []


async def test_daily_limit_counts_earlier_confirmed_spending(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    shop.price = 2_000_000  # ₦20,000 each; daily limit ₦50,000
    for _ in range(2):
        card = await new_card(sessions, registry)
        await confirm(sessions, registry, ADA, card.card_id, POLICY)

    third = await new_card(sessions, registry)
    with pytest.raises(PlatformError) as caught:
        await confirm(sessions, registry, ADA, third.card_id, POLICY)

    assert caught.value.code == "DAILY_LIMIT_REACHED"
    assert len(shop.executed) == 2
    # Another customer is not affected.
    other = await new_card(sessions, registry, BOLA)
    await confirm(sessions, registry, BOLA, other.card_id, POLICY)
    assert len(shop.executed) == 3


async def test_amount_above_the_action_limit_gets_no_card(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    shop.price = 2_500_000

    with pytest.raises(PlatformError) as caught:
        await new_card(sessions, registry)

    assert caught.value.code == "REAUTHENTICATION_REQUIRED"


async def test_a_refused_write_is_failed_with_the_product_message(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    shop.fail_with = ProductError(ErrorCode.UNAVAILABLE, product="karryam", message="No trucks.")
    card = await new_card(sessions, registry)

    result = await confirm(sessions, registry, ADA, card.card_id, POLICY)

    assert result.execution and result.execution.status is ExecutionStatus.FAILED
    assert result.execution.message == "No trucks."


async def test_an_unclear_write_is_never_repeated_and_is_reconciled(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    shop.fail_with = ProductError(
        ErrorCode.TIMEOUT, product="karryam", message="Slow.", outcome_unknown=True
    )
    card = await new_card(sessions, registry)

    first = await confirm(sessions, registry, ADA, card.card_id, POLICY)
    repeat = await confirm(sessions, registry, ADA, card.card_id, POLICY)
    assert first.execution and first.execution.status is ExecutionStatus.UNKNOWN
    assert repeat.execution and repeat.execution.status is ExecutionStatus.UNKNOWN
    assert len(shop.executed) == 1

    shop.product_has_it = True  # the product shows the order was made after all
    checked = await confirmations.get(sessions, registry, ADA, card.card_id)

    assert checked.execution and checked.execution.status is ExecutionStatus.SUCCEEDED
    assert checked.execution.reference == "found"
    assert len(shop.executed) == 1


async def test_changed_details_void_the_card_and_need_a_new_confirmation(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    """Anything the card was bound to (who, tool, payload, amount) differing from the
    product's current facts voids it; the user must confirm the new card."""
    card = await new_card(sessions, registry)
    async with sessions() as session, session.begin():
        await session.execute(
            update(ConfirmationRow)
            .where(ConfirmationRow.id == card.card_id)
            .values(binding_hash="0" * 64)  # what was shown no longer matches
        )

    with pytest.raises(PlatformError) as caught:
        await confirm(sessions, registry, ADA, card.card_id, POLICY)

    assert caught.value.code == "CARD_CHANGED"
    assert shop.executed == []


async def test_repeated_confirms_after_success_never_execute_again(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    card = await new_card(sessions, registry)
    await confirm(sessions, registry, ADA, card.card_id, POLICY)

    again = await asyncio.gather(
        *(confirm(sessions, registry, ADA, card.card_id, POLICY) for _ in range(5))
    )

    assert len(shop.executed) == 1
    assert {r.execution.reference for r in again if r.execution} == {"order-1"}


async def test_a_write_never_confirmed_is_closed_and_hq_is_alerted(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    from cosmicforge_ai.core.orchestration.write_flow import Outcome
    from cosmicforge_ai.core.orchestration.write_steps import OUTCOME_UNCONFIRMED
    from cosmicforge_ai.observability.alerts import Alerts
    from cosmicforge_ai.security import auditing
    from cosmicforge_ai.tools import execution

    shop.fail_with = ProductError(
        ErrorCode.TIMEOUT, product="karryam", message="Slow.", outcome_unknown=True
    )
    card = await new_card(sessions, registry)
    await confirm(sessions, registry, ADA, card.card_id, POLICY)
    steps = CardWriteSteps(
        db=sessions,
        registry=registry,
        vault=DelegationVault(FakeStore(), vault_key(Ed25519PrivateKey.generate())),
        alerts=Alerts(db=sessions, source="test"),
    )

    await steps.finish(card.card_id, Outcome.UNKNOWN)  # still unclear after ~24 hours

    assert await execution.error_code_of(sessions, card.card_id) == OUTCOME_UNCONFIRMED
    [alert] = await auditing.recent(sessions, action_prefix="alert.execution_unresolved")
    assert alert.target_id == card.card_id
    listed = await execution.unresolved(
        sessions,
        closed_code=OUTCOME_UNCONFIRMED,
        since=datetime.now(UTC) - timedelta(days=1),
        stuck_after=timedelta(minutes=10),
    )
    assert [r.id for r in listed] == [card.card_id]
    assert len(shop.executed) == 1  # never resent


class Woken:
    def __init__(self) -> None:
        self.cards: list[str] = []

    async def wake(self, card_id: str, principal: object = None) -> None:
        self.cards.append(card_id)


async def test_an_outcome_event_reconciles_an_unclear_write_through_the_product(
    sessions: async_sessionmaker[AsyncSession], registry: ToolRegistry, shop: FakeShop
) -> None:
    from cosmicforge_ai.products.framework.events import EventHandler, ProductEvent

    shop.fail_with = ProductError(
        ErrorCode.TIMEOUT, product="karryam", message="Slow.", outcome_unknown=True
    )
    card = await new_card(sessions, registry)
    await confirm(sessions, registry, ADA, card.card_id, POLICY)
    woken = Woken()
    handler = EventHandler(db=sessions, dedup=FakeStore(), revoker=None, orchestrator=woken)  # type: ignore[arg-type]
    event = ProductEvent(
        event_id="evt-00000001",
        type="operation.completed",  # type: ignore[arg-type]
        occurred_at=datetime.now(UTC),
        user_id=ADA.account_id,
        operation_id="order-77",
        idempotency_key=card.card_id,
    )

    handled = await handler.handle("karryam", event)
    repeat = await handler.handle("karryam", event)

    assert handled.action == "reconciling"
    assert woken.cards == [card.card_id]  # checked with the product, not marked done
    assert repeat.outcome.value == "duplicate"
    # Another user's id with the same key changes nothing.
    other = event.model_copy(update={"event_id": "evt-00000002", "user_id": BOLA.account_id})
    assert (await handler.handle("karryam", other)).action == "recorded"
