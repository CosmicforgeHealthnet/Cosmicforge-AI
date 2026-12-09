"""The /v1/tools and /v1/confirmations HTTP API, from login to a verified booking."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.karrygo import TRIP, FakeKarryGo, fail
from tests.integration.conftest import TEST_DATABASE_URL, needs_database

from cosmicforge_ai.main import create_app
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = needs_database

HEADERS = {"Authorization": "Bearer customer-token", "X-CF-Product": "karryam"}


@pytest.fixture
def karrygo() -> FakeKarryGo:
    return FakeKarryGo()


@pytest.fixture
def api(karrygo: FakeKarryGo, sessions: object) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        karryam_customer_url="http://karrygo.test/api/v1/customer",
        karryam_hauling_url="http://karrygo.test/api/v1/hauling",
        karryam_wallet_url="http://karrygo.test/api/v1/payment-wallet",
        karryam_support_url="http://karrygo.test/api/v1/support-disputes",
    )
    with TestClient(create_app(settings, http=karrygo.http())) as client:
        yield client


def test_lists_only_usable_tools(api: TestClient) -> None:
    response = api.get("/v1/tools", headers=HEADERS)

    assert response.status_code == 200
    names = {tool["name"] for tool in response.json()}
    assert "karryam.hauling.book_truck" in names
    assert "karryam.places.search" not in names  # no Google key configured
    book = next(t for t in response.json() if t["name"] == "karryam.hauling.book_truck")
    assert book["endpoint"] == "/v1/tools/karryam.hauling.book_truck/prepare"
    assert book["moves_money"] is True


def test_requires_login(api: TestClient) -> None:
    response = api.get("/v1/tools")

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "MISSING_TOKEN"


def test_read_tool(api: TestClient) -> None:
    response = api.post("/v1/tools/karryam.hauling.check_availability", headers=HEADERS)

    assert response.status_code == 200
    assert response.json() == {"trucks_available": True, "trucks_online": 2}


def test_unconfigured_tool_is_unavailable(api: TestClient) -> None:
    response = api.post("/v1/tools/karryam.places.search", headers=HEADERS, json={"query": "Ikeja"})

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "TOOL_UNAVAILABLE"


def test_book_a_truck_end_to_end(api: TestClient, karrygo: FakeKarryGo) -> None:
    prepared = api.post("/v1/tools/karryam.hauling.book_truck/prepare", headers=HEADERS, json=TRIP)
    assert prepared.status_code == 201
    card = prepared.json()
    assert card["amount"]["display"] == "₦9,500"
    assert karrygo.bookings == {}  # nothing booked before confirmation

    confirmed = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=HEADERS)
    repeated = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=HEADERS)
    fetched = api.get(f"/v1/confirmations/{card['card_id']}", headers=HEADERS)

    assert confirmed.status_code == 200
    execution = confirmed.json()["execution"]
    assert execution["status"] == "succeeded"
    assert execution["reference"] == "b-1"
    assert execution["result"]["status_label"] == "Looking for a truck"
    assert repeated.json()["execution"]["reference"] == "b-1"
    assert fetched.json()["status"] == "confirmed"
    assert len(karrygo.bookings) == 1
    sent = next(r for r in karrygo.calls if r.method == "POST" and r.url.path.endswith("/bookings"))
    assert sent.headers["Idempotency-Key"] == card["card_id"]


def test_cancel_a_booking_end_to_end(api: TestClient, karrygo: FakeKarryGo) -> None:
    booked = api.post("/v1/tools/karryam.hauling.book_truck/prepare", headers=HEADERS, json=TRIP)
    api.post(f"/v1/confirmations/{booked.json()['card_id']}/confirm", headers=HEADERS)

    card = api.post(
        "/v1/tools/karryam.hauling.cancel_booking/prepare",
        headers=HEADERS,
        json={"booking_id": "b-1", "reason": "Plans changed"},
    ).json()
    result = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=HEADERS).json()

    assert result["execution"]["status"] == "succeeded"
    assert karrygo.bookings["b-1"]["status"] == "cancelled"
    assert karrygo.bookings["b-1"]["cancel_reason"] == "Plans changed"


def test_short_wallet_error_is_shown_to_the_user(api: TestClient, karrygo: FakeKarryGo) -> None:
    karrygo.wallet_kobo = 100_000

    response = api.post("/v1/tools/karryam.hauling.book_truck/prepare", headers=HEADERS, json=TRIP)

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "INSUFFICIENT_FUNDS"
    assert detail["message"].startswith("Your wallet has ₦1,000")


def test_product_refusal_after_confirm_is_a_failed_execution(
    api: TestClient, karrygo: FakeKarryGo
) -> None:
    card = api.post(
        "/v1/tools/karryam.hauling.book_truck/prepare", headers=HEADERS, json=TRIP
    ).json()
    # The last truck goes offline between the card and the confirmation, so KarryGo refuses.
    karrygo.on(
        "POST /api/v1/hauling/customer/bookings",
        lambda _: fail(503, "service_unavailable", "No truck providers are currently available."),
    )

    result = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=HEADERS).json()

    assert result["execution"]["status"] == "failed"
    assert result["execution"]["message"] == "No truck providers are currently available."


def test_invalid_input_is_rejected_before_any_product_call(
    api: TestClient, karrygo: FakeKarryGo
) -> None:
    response = api.post(
        "/v1/tools/karryam.hauling.book_truck/prepare",
        headers=HEADERS,
        json=TRIP | {"payment_method": "card"},
    )

    assert response.status_code == 422
    assert not any("/hauling/" in r.url.path for r in karrygo.calls)
