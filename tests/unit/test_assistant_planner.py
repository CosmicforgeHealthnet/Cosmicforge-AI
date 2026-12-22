"""The tool-calling loop: reads run, writes only become cards, limits hold."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel
from tests.fixtures.karrygo import TRIP, FakeKarryGo
from tests.fixtures.models import ScriptedModel, call, say, tool_results

from cosmicforge_ai.core.intelligence import Assistant, ToolCallStatus, respond
from cosmicforge_ai.core.intelligence.context import recent_history
from cosmicforge_ai.core.intelligence.responder import OVER_BUDGET_REPLY
from cosmicforge_ai.models.gateway import Message
from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.karryam.hauling.booking import booking_tools
from cosmicforge_ai.products.karryam.hauling.tools import hauling_tools
from cosmicforge_ai.products.karryam.places import places_tools
from cosmicforge_ai.products.karryam.support.tools import support_tools
from cosmicforge_ai.products.karryam.wallet.tools import wallet_tools
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.tools.confirmations import ConfirmationCard, ConfirmationPolicy
from cosmicforge_ai.tools.confirmations.models import CardStatus
from cosmicforge_ai.tools.registry import (
    ConfirmationLevel,
    ReadTool,
    ToolDefinition,
    ToolKind,
    ToolRegistry,
    WriteTool,
)

TOKEN = "customer-token"  # noqa: S105 - test value
CUSTOMER = ProductPrincipal(
    product="karryam", account_id="c-42", role="customer", access_token=TOKEN
)
POLICY = ConfirmationPolicy(
    ttl=timedelta(minutes=5),
    limits=SpendingLimits(per_action_minor=2_000_000, daily_minor=5_000_000),
)
NO_DB: Any = None  # the fake card factory below never touches a database


class CardMaker:
    """Stands in for tools.confirmations.create: runs prepare (read-only), stores nothing."""

    def __init__(self) -> None:
        self.made: list[str] = []

    async def __call__(
        self,
        _db: Any,
        tool: WriteTool,
        principal: ProductPrincipal,
        args: BaseModel,
        _policy: ConfirmationPolicy,
        *,
        session_id: str | None = None,
    ) -> ConfirmationCard:
        proposal = await tool.prepare(principal, args)
        self.made.append(tool.definition.name)
        return ConfirmationCard(
            card_id=f"card-{len(self.made)}",
            tool=tool.definition.name,
            title=proposal.title,
            lines=proposal.lines,
            amount=proposal.amount,
            level=tool.definition.confirmation_level,
            status=CardStatus.PENDING,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            actions=["confirm", "cancel"],
        )


def registry(fake: FakeKarryGo) -> ToolRegistry:
    services = fake.services()
    reg = ToolRegistry()
    reg.register(places_tools(None))  # no Google key: dependency-blocked
    reg.register(hauling_tools(services))
    reg.register(booking_tools(services))
    reg.register(wallet_tools(services))
    reg.register(support_tools(services))
    return reg


def assistant(model: ScriptedModel, reg: ToolRegistry, cards: CardMaker | None = None) -> Assistant:
    return Assistant(
        model=model,
        registry=reg,
        confirmation_policy=POLICY,
        create_card=cards or CardMaker(),
    )


async def test_a_question_is_answered_from_a_read_tool() -> None:
    fake = FakeKarryGo()
    model = ScriptedModel(call("karryam.wallet.get_balance"), say("You have ₦100,000."))

    turn = await respond(assistant(model, registry(fake)), NO_DB, CUSTOMER, [], "My balance?")

    assert turn.reply == "You have ₦100,000."
    assert [(r.tool, r.status) for r in turn.tool_calls] == [
        ("karryam.wallet.get_balance", ToolCallStatus.OK)
    ]
    # The second model call saw the live balance from KarryGo as a tool result.
    [balance] = tool_results(model.seen[1])
    assert balance["available"]["display"] == "₦100,000"
    assert [m.role for m in turn.messages] == ["user", "assistant", "tool", "assistant"]


async def test_a_booking_request_only_prepares_a_card() -> None:
    fake = FakeKarryGo()
    cards = CardMaker()
    model = ScriptedModel(call("karryam.hauling.book_truck", TRIP), say("Please confirm."))

    turn = await respond(assistant(model, registry(fake), cards), NO_DB, CUSTOMER, [], "Book it")

    assert cards.made == ["karryam.hauling.book_truck"]
    assert fake.count("POST /api/v1/hauling/customer/bookings") == 0  # nothing booked
    assert [c.status for c in turn.cards] == [CardStatus.PENDING]
    assert turn.tool_calls[0].status is ToolCallStatus.CARD
    [shown] = tool_results(model.seen[1])
    assert shown["status"] == "awaiting_user_confirmation"
    assert shown["amount"] == "₦9,500"


async def test_empty_reply_after_a_card_still_tells_the_user_to_confirm() -> None:
    model = ScriptedModel(call("karryam.hauling.book_truck", TRIP), say(""))

    turn = await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "Book")

    assert "confirm" in turn.reply


async def test_only_the_users_usable_tools_are_offered() -> None:
    model = ScriptedModel(say("Hi"))

    await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "Hi")

    offered = {t.name for t in model.tools_seen[0]}
    assert "karryam__wallet__get_balance" in offered
    assert "karryam__hauling__book_truck" in offered
    assert not any(name.startswith("karryam__places") for name in offered)  # blocked
    book = next(t for t in model.tools_seen[0] if t.name == "karryam__hauling__book_truck")
    assert "confirmation card" in book.description


async def test_another_role_gets_no_customer_tools() -> None:
    driver = ProductPrincipal(
        product="karryam", account_id="d-1", role="driver", access_token=TOKEN
    )
    model = ScriptedModel(say("Hi"))

    await respond(assistant(model, registry(FakeKarryGo())), NO_DB, driver, [], "Hi")

    assert model.tools_seen[0] == []


async def test_a_tool_the_user_cannot_use_is_refused_without_running() -> None:
    driver = ProductPrincipal(
        product="karryam", account_id="d-1", role="driver", access_token=TOKEN
    )
    fake = FakeKarryGo()
    model = ScriptedModel(call("karryam.wallet.get_balance"), say("Sorry."))

    turn = await respond(assistant(model, registry(fake)), NO_DB, driver, [], "Balance")

    assert turn.tool_calls[0].error_code == "UNKNOWN_TOOL"
    assert fake.count("GET /api/v1/payment-wallet/wallets/me") == 0


async def test_health_data_tools_are_never_offered_to_the_model() -> None:
    class Empty(BaseModel):
        pass

    async def handler(_: ProductPrincipal, __: Empty) -> Empty:
        raise AssertionError("must not run")

    reg = ToolRegistry()
    reg.register(
        [
            ReadTool(
                ToolDefinition(
                    name="karryam.test.health_record",
                    version=1,
                    kind=ToolKind.READ,
                    description="x",
                    product="karryam",
                    roles=frozenset({"customer"}),
                    scopes=frozenset(),
                    input_model=Empty,
                    output_model=Empty,
                    confirmation_level=ConfirmationLevel.L0,
                    data_class_out=DataClass.HEALTH,
                    timeout_ms=1_000,
                ),
                handler,
            )
        ]
    )
    model = ScriptedModel(call("karryam.test.health_record"), say("No."))

    turn = await respond(assistant(model, reg), NO_DB, CUSTOMER, [], "x")

    assert model.tools_seen[0] == []
    assert turn.tool_calls[0].error_code == "UNKNOWN_TOOL"


async def test_invalid_arguments_go_back_to_the_model_to_fix() -> None:
    model = ScriptedModel(
        call("karryam.hauling.estimate_fare", {"pickup_lat": 6.6}), say("Where to?")
    )

    turn = await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "Fare?")

    assert turn.tool_calls[0].error_code == "INVALID_ARGUMENTS"
    [error] = tool_results(model.seen[1])
    assert error["details"]  # field-level errors, without echoing the input
    assert turn.reply == "Where to?"


async def test_arguments_that_are_not_json_are_refused() -> None:
    model = ScriptedModel(call("karryam.hauling.list_bookings", "{not json"), say("Sorry"))

    turn = await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "x")

    assert turn.tool_calls[0].error_code == "INVALID_ARGUMENTS"


async def test_a_product_refusal_is_explained_not_raised() -> None:
    fake = FakeKarryGo()
    fake.trucks_online = 0
    cards = CardMaker()
    model = ScriptedModel(call("karryam.hauling.book_truck", TRIP), say("No trucks right now."))

    turn = await respond(assistant(model, registry(fake), cards), NO_DB, CUSTOMER, [], "Book")

    assert cards.made == []
    assert turn.cards == []
    assert turn.tool_calls[0].status is ToolCallStatus.ERROR
    assert "No trucks" in tool_results(model.seen[1])[0]["message"]


async def test_the_loop_stops_at_the_model_call_budget() -> None:
    model = ScriptedModel(call("karryam.hauling.check_availability"), repeat_last=True)

    turn = await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "x")

    assert model.calls == 8
    assert turn.reply == OVER_BUDGET_REPLY
    assert turn.messages[-1].content == OVER_BUDGET_REPLY


async def test_history_is_passed_and_trimmed_at_a_user_message() -> None:
    history = [
        Message(role="user", content="first"),
        Message(role="assistant", content="one"),
        Message(role="tool", content="{}", tool_call_id="c"),
        Message(role="assistant", content="two"),
        Message(role="user", content="second"),
        Message(role="assistant", content="three"),
    ]
    assert [m.content for m in recent_history(history, 4)] == ["second", "three"]
    assert recent_history(history, 0) == []

    model = ScriptedModel(say("ok"))
    await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, history, "third")

    seen = model.seen[0]
    assert seen[0].role == "system"
    assert [m.content for m in seen[1:]] == [m.content for m in history] + ["third"]


async def test_a_product_without_an_assistant_prompt_is_refused() -> None:
    other = ProductPrincipal(product="cfmeet", account_id="u", role="member", access_token=TOKEN)

    with pytest.raises(PlatformError) as caught:
        await respond(assistant(ScriptedModel(), ToolRegistry()), NO_DB, other, [], "hi")

    assert caught.value.code == "ASSISTANT_UNAVAILABLE"
