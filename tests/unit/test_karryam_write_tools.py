from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from tests.fixtures.karrygo import TRIP, FakeKarryGo, ok

from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.karryam.hauling.booking import (
    CancelBookingInput,
    CreateBookingInput,
    booking_tools,
)
from cosmicforge_ai.products.karryam.support.tools import ReportProblemInput, support_tools
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import WriteTool

TOKEN = "customer-token"  # noqa: S105 - test value
CUSTOMER = ProductPrincipal(
    product="karryam", account_id="c-42", role="customer", access_token=TOKEN
)


def write_tool(fake: FakeKarryGo, name: str) -> WriteTool:
    tools = {t.definition.name: t for t in booking_tools(fake.services())}
    tools |= {t.definition.name: t for t in support_tools(fake.services())}
    tool = tools[name]
    assert isinstance(tool, WriteTool)
    return tool


def lines(proposal: Any) -> dict[str, str]:
    return {line.label: line.value for line in proposal.lines}


# ─── book a truck ─────────────────────────────────────────────────────────────


async def test_booking_card_shows_the_live_fare_and_wallet() -> None:
    fake = FakeKarryGo()
    tool = write_tool(fake, "karryam.hauling.book_truck")

    proposal = await tool.prepare(CUSTOMER, CreateBookingInput.model_validate(TRIP))

    shown = lines(proposal)
    assert proposal.title == "Book a truck"
    assert shown["From"] == "Ikeja City Mall, Lagos"
    assert shown["Fare"] == "₦9,500"
    assert shown["Payment"] == "Wallet (balance ₦100,000)"
    assert proposal.amount == Money.from_minor(950_000)
    # The payload is exactly KarryGo's create-booking body.
    assert proposal.payload["pickup_lat"] == 6.6136
    assert proposal.payload["requires_helpers"] is True
    assert proposal.payload["payment_method"] == "wallet"
    assert fake.count("POST /api/v1/hauling/customer/bookings") == 0  # nothing booked yet


async def test_booking_is_refused_when_no_trucks_are_online() -> None:
    fake = FakeKarryGo()
    fake.trucks_online = 0

    with pytest.raises(ProductError) as caught:
        await write_tool(fake, "karryam.hauling.book_truck").prepare(
            CUSTOMER, CreateBookingInput.model_validate(TRIP)
        )

    assert caught.value.code is ErrorCode.UNAVAILABLE
    assert "No trucks" in caught.value.message


async def test_booking_is_refused_when_the_wallet_is_short() -> None:
    fake = FakeKarryGo()
    fake.wallet_kobo = 500_000

    with pytest.raises(ProductError) as caught:
        await write_tool(fake, "karryam.hauling.book_truck").prepare(
            CUSTOMER, CreateBookingInput.model_validate(TRIP)
        )

    assert caught.value.code is ErrorCode.INSUFFICIENT_FUNDS
    assert "₦5,000" in caught.value.message and "₦9,500" in caught.value.message


async def test_cash_booking_does_not_need_wallet_money() -> None:
    fake = FakeKarryGo()
    fake.wallet_kobo = 0

    proposal = await write_tool(fake, "karryam.hauling.book_truck").prepare(
        CUSTOMER, CreateBookingInput.model_validate(TRIP | {"payment_method": "cash"})
    )

    assert lines(proposal)["Payment"] == "Cash to the driver"
    assert fake.count("GET /api/v1/payment-wallet/wallets/me") == 0


@pytest.mark.parametrize(
    "change",
    [
        {"payment_method": "card"},
        {"cargo_weight_kg": 0},
        {"pickup": {"address": "Nowhere", "lat": 0, "lng": 0}},
        {"receiver_phone": "call me"},
    ],
)
def test_booking_input_rules(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CreateBookingInput.model_validate(TRIP | change)


async def test_booking_executes_with_idempotency_key_and_verifies() -> None:
    fake = FakeKarryGo()
    tool = write_tool(fake, "karryam.hauling.book_truck")
    proposal = await tool.prepare(CUSTOMER, CreateBookingInput.model_validate(TRIP))

    outcome = await tool.execute(CUSTOMER, proposal.payload, "exec-1", proposal.amount)

    create = next(r for r in fake.calls if r.method == "POST" and r.url.path.endswith("/bookings"))
    assert create.headers["Idempotency-Key"] == "exec-1"
    assert outcome.reference == "b-1"
    assert outcome.result.model_dump()["status_label"] == "Looking for a truck"
    assert outcome.warnings == []
    assert fake.count("GET /api/v1/hauling/customer/bookings/b-1") == 1  # re-read to verify


async def test_booking_flags_a_fare_that_differs_from_the_card() -> None:
    fake = FakeKarryGo()
    tool = write_tool(fake, "karryam.hauling.book_truck")
    proposal = await tool.prepare(CUSTOMER, CreateBookingInput.model_validate(TRIP))

    outcome = await tool.execute(CUSTOMER, proposal.payload, "exec-1", Money.from_minor(900_000))

    assert outcome.warnings == ["Karryam recorded a fare of ₦9,500, not ₦9,000."]


async def test_reconcile_finds_a_booking_whose_response_was_lost() -> None:
    fake = FakeKarryGo()
    tool = write_tool(fake, "karryam.hauling.book_truck")
    proposal = await tool.prepare(CUSTOMER, CreateBookingInput.model_validate(TRIP))
    attempted_at = datetime.now(UTC)
    await tool.execute(CUSTOMER, proposal.payload, "exec-1", proposal.amount)  # "lost" reply

    found = await tool.reconcile(CUSTOMER, proposal.payload, attempted_at)
    other_trip = proposal.payload | {"cargo_weight_kg": 999}
    not_found = await tool.reconcile(CUSTOMER, other_trip, attempted_at)
    too_old = await tool.reconcile(CUSTOMER, proposal.payload, attempted_at + timedelta(hours=1))

    assert found is not None and found.reference == "b-1"
    assert not_found is None
    assert too_old is None


# ─── cancel ───────────────────────────────────────────────────────────────────


async def test_cancel_card_then_cancel() -> None:
    fake = FakeKarryGo()
    booking = await _book(fake)
    tool = write_tool(fake, "karryam.hauling.cancel_booking")

    proposal = await tool.prepare(CUSTOMER, CancelBookingInput(booking_id=booking))
    outcome = await tool.execute(CUSTOMER, proposal.payload, "exec-2", None)

    assert lines(proposal)["Status"] == "Looking for a truck"
    assert proposal.amount is None
    assert outcome.result.model_dump()["status"] == "cancelled"
    assert await tool.reconcile(CUSTOMER, proposal.payload, datetime.now(UTC)) is not None


async def test_a_delivered_booking_cannot_be_cancelled() -> None:
    fake = FakeKarryGo()
    booking = await _book(fake)
    fake.bookings[booking]["status"] = "delivered"

    with pytest.raises(ProductError) as caught:
        await write_tool(fake, "karryam.hauling.cancel_booking").prepare(
            CUSTOMER, CancelBookingInput(booking_id=booking)
        )

    assert caught.value.code is ErrorCode.CONFLICT
    assert "delivered" in caught.value.message


# ─── report a problem ─────────────────────────────────────────────────────────


async def test_report_problem_card_and_filing() -> None:
    fake = FakeKarryGo()
    booking = await _book(fake)
    created = {
        "id": "cp-1",
        "subject": "Late driver",
        "category": "delayed_arrival",
        "service_type": "hauling",
        "booking_reference": booking,
        "status": "open",
        "created_at": datetime.now(UTC).isoformat(),
    }
    fake.on("POST /api/v1/support-disputes/complaints", lambda _: ok(created, 201))
    fake.on("GET /api/v1/support-disputes/complaints/cp-1", lambda _: ok(created))
    tool = write_tool(fake, "karryam.support.report_problem")
    args = ReportProblemInput(
        category="delayed_arrival",
        subject="Late driver",
        description="The driver arrived two hours late.",
        booking_id=booking,
    )

    proposal = await tool.prepare(CUSTOMER, args)
    outcome = await tool.execute(CUSTOMER, proposal.payload, "exec-3", None)

    assert lines(proposal)["Category"] == "Late arrival"
    assert proposal.payload["booking_reference"] == booking
    assert outcome.reference == "cp-1"
    assert outcome.result.model_dump()["status_label"] == "Open"


def test_emergencies_are_not_reported_through_the_assistant() -> None:
    with pytest.raises(ValidationError):
        ReportProblemInput.model_validate(
            {"category": "emergency", "subject": "Help", "description": "There is an accident."}
        )


async def test_report_cannot_reference_someone_elses_booking() -> None:
    fake = FakeKarryGo()
    args = ReportProblemInput(
        category="other", subject="Question", description="About this booking.", booking_id="x"
    )

    with pytest.raises(ProductError) as caught:
        await write_tool(fake, "karryam.support.report_problem").prepare(CUSTOMER, args)

    assert caught.value.code is ErrorCode.NOT_FOUND


async def _book(fake: FakeKarryGo) -> str:
    tool = write_tool(fake, "karryam.hauling.book_truck")
    proposal = await tool.prepare(CUSTOMER, CreateBookingInput.model_validate(TRIP))
    return (await tool.execute(CUSTOMER, proposal.payload, "seed", proposal.amount)).reference
