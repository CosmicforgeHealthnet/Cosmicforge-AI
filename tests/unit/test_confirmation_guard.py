"""The assistant never asks for a spoken "yes" instead of making a confirmation card, and
malformed or failed model answers never turn into actions."""

import pytest
from tests.fixtures.karrygo import TRIP, FakeKarryGo
from tests.fixtures.models import ScriptedModel, call, say
from tests.unit.test_assistant_planner import CUSTOMER, NO_DB, CardMaker, assistant, registry

from cosmicforge_ai.core.intelligence import ToolCallStatus, respond
from cosmicforge_ai.core.intelligence.planner import CONFIRM_CORRECTION, asks_for_confirmation
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import AllRoutesFailed, Message, ModelError, ToolCall


@pytest.mark.parametrize(
    "text",
    [
        "Shall I book it?",
        "Should I go ahead?",
        "Do you want me to book this truck?",
        "Would you like me to place the order?",
        "Please confirm and I will book the ride.",
        "Please confirm the booking.",
        "Make I book am for you?",
    ],
)
def test_spoken_confirmation_requests_are_recognised(text: str) -> None:
    assert asks_for_confirmation(text)


@pytest.mark.parametrize(
    "text",
    [
        "Where should I pick you up?",
        "Your truck is booked. Reference KG-1.",
        "Tap Confirm on the card to book it.",
        "Can you confirm your pickup address?",
        "I can help with rides and orders.",
        None,
    ],
)
def test_ordinary_replies_are_left_alone(text: str | None) -> None:
    assert not asks_for_confirmation(text)


async def test_a_spoken_confirmation_request_becomes_a_card() -> None:
    fake = FakeKarryGo()
    cards = CardMaker()
    model = ScriptedModel(
        say("The truck costs ₦9,500. Shall I book it?"),
        call("karryam.hauling.book_truck", TRIP),
        say("Here is your booking; tap Confirm."),
    )

    turn = await respond(assistant(model, registry(fake), cards), NO_DB, CUSTOMER, [], "Book it")

    assert cards.made == ["karryam.hauling.book_truck"]
    assert [c.status.value for c in turn.cards] == ["pending"]
    # The correction was shown to the model once and never stored for the user.
    assert model.seen[1][-1] == Message(role="system", content=CONFIRM_CORRECTION)
    assert all(m.content != CONFIRM_CORRECTION for m in turn.messages)
    assert fake.count("POST /api/v1/hauling/customer/bookings") == 0  # still only a card


async def test_the_correction_happens_once_per_turn() -> None:
    model = ScriptedModel(say("Shall I book it?"), say("Shall I book it?"))

    turn = await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "Book")

    assert model.calls == 2
    assert turn.reply == "Shall I book it?"
    assert turn.cards == []


async def test_no_correction_when_a_card_already_exists() -> None:
    model = ScriptedModel(call("karryam.hauling.book_truck", TRIP), say("Shall I book it?"))

    turn = await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "Book")

    assert model.calls == 2
    assert len(turn.cards) == 1


async def test_no_correction_for_a_user_without_write_tools() -> None:
    from cosmicforge_ai.security.authentication import ProductPrincipal

    driver = ProductPrincipal(
        product="karryam",
        account_id="d-1",
        role="driver",
        access_token="t",  # noqa: S106 - test value
    )
    model = ScriptedModel(say("Shall I book it?"))

    await respond(assistant(model, registry(FakeKarryGo())), NO_DB, driver, [], "Book")

    assert model.calls == 1


# ─── malformed and failed model answers ──────────────────────────────────────


async def test_invalid_tool_arguments_never_make_a_card() -> None:
    cards = CardMaker()
    model = ScriptedModel(
        call("karryam.hauling.book_truck", "{not json"),
        say("Sorry, which pickup?"),
    )

    turn = await respond(assistant(model, registry(FakeKarryGo()), cards), NO_DB, CUSTOMER, [], "x")

    assert cards.made == []
    assert turn.tool_calls[0].status is ToolCallStatus.ERROR
    assert turn.tool_calls[0].error_code == "INVALID_ARGUMENTS"


async def test_a_broken_answer_moves_to_the_next_route() -> None:
    broken = ScriptedModel(
        Message(
            role="assistant",
            tool_calls=(ToolCall(id="1", name="no_such_tool", arguments="{}"),),
        ),
        name="primary",
    )
    good = ScriptedModel(say("Hello"), name="fallback")
    model = FailoverModel([broken, good])

    turn = await respond(assistant(model, registry(FakeKarryGo())), NO_DB, CUSTOMER, [], "Hi")  # type: ignore[arg-type]

    assert turn.reply == "Hello"
    assert turn.route == "fallback"


async def test_every_route_failing_raises_without_any_action() -> None:
    cards = CardMaker()
    model = FailoverModel(
        [
            ScriptedModel(ModelError("a", "HTTP 500"), name="a"),
            ScriptedModel(ModelError("b", "timeout"), name="b"),
        ]
    )

    with pytest.raises(AllRoutesFailed):
        await respond(assistant(model, registry(FakeKarryGo()), cards), NO_DB, CUSTOMER, [], "x")  # type: ignore[arg-type]
    assert cards.made == []
