import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.karryam.hauling.tools import EstimateFareInput, hauling_tools
from cosmicforge_ai.products.karryam.product import KarryamServices, KarryGoFormat
from cosmicforge_ai.products.karryam.wallet.tools import wallet_tools
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import ConfirmationLevel, ReadTool, ToolKind, ToolRegistry

TOKEN = "customer-token"  # noqa: S105 - test value
CUSTOMER = ProductPrincipal(
    product="karryam", account_id="c-42", role="customer", access_token=TOKEN
)

Handler = Callable[[httpx.Request], httpx.Response]


def ok(data: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data})


def booking(**fields: Any) -> dict[str, Any]:
    return {
        "id": "b-1",
        "customer_id": "c-42",
        "pickup_address": "Ikeja City Mall",
        "pickup_lat": 6.61,
        "pickup_lng": 3.36,
        "dropoff_address": "Lekki Phase 1",
        "dropoff_lat": 6.45,
        "dropoff_lng": 3.47,
        "receiver_name": "Bola",
        "receiver_phone": "+2348011111111",
        "cargo_type": "",
        "preferred_truck_type": "",
        "cargo_weight_kg": 1200,
        "helper_count": 2,
        "fare_estimate_kobo": 1_840_000,
        "payment_method": "wallet",
        "payment_status": "unpaid",
        "status": "pending_match",
        "created_at": "2026-12-06T10:00:00Z",
    } | fields


def services(handler: Handler) -> tuple[KarryamServices, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async def no_sleep(_: float) -> None:
        return None

    http = httpx.AsyncClient(transport=httpx.MockTransport(record))

    def client(base: str) -> ProductClient:
        return ProductClient(
            product="karryam",
            base_url=f"http://karrygo.test{base}",
            http=http,
            response_format=KarryGoFormat(),
            sleep=no_sleep,
        )

    return (
        KarryamServices(
            customer=client("/api/v1/customer"),
            hauling=client("/api/v1/hauling"),
            wallet=client("/api/v1/payment-wallet"),
            support=client("/api/v1/support-disputes"),
        ),
        seen,
    )


def tool(services: KarryamServices, name: str) -> ReadTool:
    registry = ToolRegistry()
    registry.register(hauling_tools(services))
    registry.register(wallet_tools(services))
    found = registry.get(name)
    assert found is not None
    return found


async def run(services: KarryamServices, name: str, **args: Any) -> Any:
    selected = tool(services, name)
    return await selected.handler(CUSTOMER, selected.definition.input_model(**args))


async def test_check_availability() -> None:
    svc, seen = services(lambda _: ok({"available": True, "count": 3}))

    result = await run(svc, "karryam.hauling.check_availability")

    assert result.trucks_available and result.trucks_online == 3
    assert seen[0].url.path == "/api/v1/hauling/customer/availability"
    assert seen[0].headers["Authorization"] == f"Bearer {TOKEN}"


async def test_estimate_fare_sends_trip_and_formats_money() -> None:
    estimate = {
        "distance_km": 21.43,
        "fare_estimate_kobo": 1_840_000,
        "breakdown": {
            "base_fare_kobo": 500_000,
            "per_km_fare_kobo": 535_750,
            "weight_surcharge_kobo": 103_575,
            "helper_fee_kobo": 400_000,
        },
    }
    svc, seen = services(lambda _: ok(estimate))

    result = await run(
        svc,
        "karryam.hauling.estimate_fare",
        pickup_lat=6.61,
        pickup_lng=3.36,
        dropoff_lat=6.45,
        dropoff_lng=3.47,
        cargo_weight_kg=1200,
        helper_count=2,
    )

    assert seen[0].method == "POST"
    assert seen[0].url.path == "/api/v1/hauling/customer/bookings/estimate"
    assert json.loads(seen[0].content) == {
        "pickup_lat": 6.61,
        "pickup_lng": 3.36,
        "dropoff_lat": 6.45,
        "dropoff_lng": 3.47,
        "cargo_weight_kg": 1200,
        "helper_count": 2,
    }
    assert result.distance_km == 21.4
    assert result.fare.amount_minor == 1_840_000
    assert result.fare.display == "₦18,400"
    assert result.breakdown.distance_charge.display == "₦5,357.50"


async def test_estimate_is_retried_like_a_read() -> None:
    responses = iter(
        [
            httpx.Response(503, json={"success": False, "error": {"code": "service_unavailable"}}),
            ok({"distance_km": 1, "fare_estimate_kobo": 525_000, "breakdown": {}}),
        ]
    )
    svc, seen = services(lambda _: next(responses))

    result = await run(
        svc,
        "karryam.hauling.estimate_fare",
        pickup_lat=6.6,
        pickup_lng=3.3,
        dropoff_lat=6.5,
        dropoff_lng=3.4,
        cargo_weight_kg=100,
    )

    assert result.fare.display == "₦5,250"
    assert len(seen) == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"pickup_lat": 0, "pickup_lng": 0},
        {"cargo_weight_kg": 0},
        {"pickup_lat": 95},
        {"helper_count": -1},
    ],
)
def test_estimate_rejects_impossible_input(bad: dict[str, Any]) -> None:
    trip = {
        "pickup_lat": 6.6,
        "pickup_lng": 3.3,
        "dropoff_lat": 6.5,
        "dropoff_lng": 3.4,
        "cargo_weight_kg": 100,
    }
    with pytest.raises(ValidationError):
        EstimateFareInput(**(trip | bad))


async def test_list_bookings_maps_status_and_hides_receiver_phone() -> None:
    data = [
        booking(status="en_route_pickup", provider_id="p-9", fare_final_kobo=1_900_000),
        booking(id="b-0", status="completed"),
    ]
    svc, seen = services(lambda _: ok(data))

    result = await run(svc, "karryam.hauling.list_bookings", limit=2)

    assert seen[0].url.params["limit"] == "2"
    first, second = result.bookings
    assert first.status_label == "Driver on the way to pickup"
    assert first.driver_assigned and not first.finished
    assert first.fare.display == "₦19,000"  # the final fare wins over the estimate
    assert second.finished
    assert "+2348011111111" not in result.model_dump_json()


async def test_get_booking_of_another_customer_is_not_found() -> None:
    error = {"success": False, "error": {"code": "not_found", "message": "Booking not found."}}
    svc, _ = services(lambda _: httpx.Response(404, json=error))

    with pytest.raises(ProductError) as caught:
        await run(svc, "karryam.hauling.get_booking", booking_id="someone-elses")

    assert caught.value.code is ErrorCode.NOT_FOUND


async def test_booking_id_cannot_change_the_path() -> None:
    svc, seen = services(lambda _: ok(booking()))

    await run(svc, "karryam.hauling.get_booking", booking_id="../provider/earnings")

    assert seen[0].url.raw_path == b"/api/v1/hauling/customer/bookings/..%2Fprovider%2Fearnings"


async def test_driver_location_before_a_driver_is_assigned() -> None:
    svc, _ = services(lambda _: ok({"booking_id": "b-1", "available": False}))

    result = await run(svc, "karryam.hauling.get_driver_location", booking_id="b-1")

    assert not result.available and result.lat is None


async def test_wallet_balance() -> None:
    summary = {
        "owner_type": "customer",
        "owner_id": "c-42",
        "currency": "NGN",
        "available_kobo": 2_500_050,
        "escrow_kobo": 1_840_000,
        "pending_kobo": 0,
    }
    svc, seen = services(lambda _: ok(summary))

    result = await run(svc, "karryam.wallet.get_balance")

    assert seen[0].url.path == "/api/v1/payment-wallet/wallets/me"
    assert result.available.display == "₦25,000.50"
    assert result.held_for_trips.display == "₦18,400"


def test_every_tool_is_a_customer_read_with_no_confirmation() -> None:
    svc, _ = services(lambda _: ok(None))
    registry = ToolRegistry()
    registry.register(hauling_tools(svc))
    registry.register(wallet_tools(svc))

    offered = registry.available_to(CUSTOMER)

    assert {t.definition.name for t in offered} == {
        "karryam.hauling.check_availability",
        "karryam.hauling.estimate_fare",
        "karryam.hauling.list_bookings",
        "karryam.hauling.get_booking",
        "karryam.hauling.get_driver_location",
        "karryam.wallet.get_balance",
    }
    for t in offered:
        assert t.definition.kind is ToolKind.READ
        assert t.definition.confirmation_level is ConfirmationLevel.L0
        assert t.definition.input_schema["type"] == "object"


def test_tools_are_not_offered_to_other_roles_or_products() -> None:
    svc, _ = services(lambda _: ok(None))
    registry = ToolRegistry()
    registry.register(hauling_tools(svc))

    driver = ProductPrincipal(
        product="karryam", account_id="p-1", role="truck_provider", access_token=TOKEN
    )
    patient = ProductPrincipal(
        product="healthnet", account_id="h-1", role="customer", access_token=TOKEN
    )

    assert registry.available_to(driver) == []
    assert registry.available_to(patient) == []


def test_a_tool_cannot_be_registered_twice() -> None:
    svc, _ = services(lambda _: ok(None))
    registry = ToolRegistry()
    registry.register(wallet_tools(svc))

    with pytest.raises(ValueError, match="registered twice"):
        registry.register(wallet_tools(svc))


@pytest.mark.parametrize(
    ("kobo", "display"),
    [(0, "₦0"), (5, "₦0.05"), (1_840_000, "₦18,400"), (-150, "-₦1.50")],
)
def test_money_display(kobo: int, display: str) -> None:
    assert Money.from_minor(kobo).display == display
