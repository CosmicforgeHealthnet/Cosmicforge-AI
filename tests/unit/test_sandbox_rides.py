"""The sandbox ride tools (milestone 25.1) against the mock backend: places found by the
user's words, fares computed by the product, one ride per idempotency key, read-back
verification, status lookup, and a price change visible to the card."""

from collections.abc import AsyncIterator, Iterator

import pytest
from tests.fixtures import sandbox
from tests.fixtures.sandbox import ADA, BAYO

from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.sandbox import mock_backend
from cosmicforge_ai.products.sandbox.rides import PlaceQuery, RideId, RideRequest, ride_tools
from cosmicforge_ai.tools.registry import ReadTool, VerifyStatus, WriteTool

KEY = "card-0001"
TO_AIRPORT = RideRequest(pickup_place_id="lekki-phase-1", destination_place_id="mmia")
PAYLOAD = {"pickup": "lekki-phase-1", "destination": "mmia"}


@pytest.fixture
def world() -> Iterator[mock_backend.World]:
    yield from sandbox.fresh_world()


@pytest.fixture
async def tools(world: mock_backend.World) -> AsyncIterator[dict[str, ReadTool | WriteTool]]:
    async with sandbox.http() as http:
        yield {t.definition.name: t for t in ride_tools(sandbox.client(http))}


def read(tools: dict[str, ReadTool | WriteTool], name: str) -> ReadTool:
    tool = tools[f"sandbox.{name}"]
    assert isinstance(tool, ReadTool)
    return tool


def write(tools: dict[str, ReadTool | WriteTool], name: str) -> WriteTool:
    tool = tools[f"sandbox.{name}"]
    assert isinstance(tool, WriteTool)
    return tool


@pytest.mark.parametrize(
    ("words", "found"),
    [
        ("the airport", ["mmia"]),
        ("Book me a ride to the airport", ["mmia"]),
        ("Lekki", ["lekki-phase-1"]),
        ("VI", ["victoria-island"]),
        ("drive", []),  # "vi" is matched as a word, not inside other words
        ("the moon", []),
    ],
)
async def test_places_are_found_by_the_users_words(
    tools: dict, words: str, found: list[str]
) -> None:
    places = await read(tools, "places.search").handler(ADA, PlaceQuery(query=words))
    assert [p.id for p in places.places] == found


async def test_the_card_shows_the_fare_the_product_computed(tools: dict) -> None:
    proposal = await write(tools, "rides.book").prepare(ADA, TO_AIRPORT)

    assert proposal.title == "Book a ride"
    lines = {line.label: line.value for line in proposal.lines}
    assert lines["From"] == "Lekki Phase 1"
    assert lines["To"] == "Lagos Airport (Murtala Muhammed International)"
    assert lines["Distance"] == "28.7 km"
    assert lines["Fare"] == "₦6,650"
    assert proposal.amount and proposal.amount.display == "₦6,650"
    assert proposal.payload == PAYLOAD  # no price sent by us: the product owns it


async def test_a_price_change_shows_on_a_new_card(tools: dict, world: mock_backend.World) -> None:
    world.surge = 1.5
    proposal = await write(tools, "rides.book").prepare(ADA, TO_AIRPORT)
    assert proposal.amount and proposal.amount.display == "₦10,000"


async def test_one_ride_per_idempotency_key(tools: dict, world: mock_backend.World) -> None:
    book = write(tools, "rides.book")
    first = await book.execute(ADA, PAYLOAD, KEY, None)
    again = await book.execute(ADA, PAYLOAD, KEY, None)

    assert first.reference == again.reference and first.reference.startswith("RIDE-")
    assert world.rides_created == 1 and world.write_requests == 2


async def test_a_booking_is_verified_by_reading_it_back(tools: dict) -> None:
    book = write(tools, "rides.book")
    done = await book.execute(ADA, PAYLOAD, KEY, None)

    checked = await book.verify(ADA, PAYLOAD, done.reference)
    assert checked.status is VerifyStatus.VERIFIED
    other_trip = {"pickup": "yaba", "destination": "mmia"}
    assert (await book.verify(ADA, other_trip, done.reference)).status is VerifyStatus.MISMATCH
    assert (await book.verify(ADA, PAYLOAD, "RIDE-000000")).status is VerifyStatus.UNVERIFIED


async def test_an_unclear_booking_is_settled_by_status_lookup(tools: dict) -> None:
    book = write(tools, "rides.book")
    assert book.status_lookup is not None
    assert await book.status_lookup(ADA, PAYLOAD, KEY) is None  # never sent
    done = await book.execute(ADA, PAYLOAD, KEY, None)
    found = await book.status_lookup(ADA, PAYLOAD, KEY)
    assert found is not None and found.reference == done.reference


async def test_a_user_sees_only_their_own_rides(tools: dict) -> None:
    done = await write(tools, "rides.book").execute(ADA, PAYLOAD, KEY, None)
    with pytest.raises(ProductError) as caught:
        await read(tools, "rides.get").handler(BAYO, RideId(ride_id=done.reference))
    assert caught.value.code is ErrorCode.NOT_FOUND


async def test_unknown_or_identical_places_are_refused(tools: dict) -> None:
    book = write(tools, "rides.book")
    for request in (
        RideRequest(pickup_place_id="the-moon", destination_place_id="mmia"),
        RideRequest(pickup_place_id="mmia", destination_place_id="mmia"),
    ):
        with pytest.raises(ProductError) as caught:
            await book.prepare(ADA, request)
        assert caught.value.code is ErrorCode.VALIDATION_FAILED


async def test_a_ride_can_be_cancelled_once(tools: dict) -> None:
    done = await write(tools, "rides.book").execute(ADA, PAYLOAD, KEY, None)
    cancel = write(tools, "rides.cancel")
    proposal = await cancel.prepare(ADA, RideId(ride_id=done.reference))
    cancelled = await cancel.execute(ADA, proposal.payload, "card-0002", None)
    assert (await cancel.verify(ADA, proposal.payload, cancelled.reference)).status is (
        VerifyStatus.VERIFIED
    )
    with pytest.raises(ProductError) as caught:
        await cancel.prepare(ADA, RideId(ride_id=done.reference))
    assert caught.value.code is ErrorCode.CONFLICT
