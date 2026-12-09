"""An in-memory stand-in for KarryGo's HTTP API, for unit tests only.

Responses copy KarryGo's real shapes ({"success", "data"} / {"success", "error"}).
End-to-end tests run against the real KarryGo services instead.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.products.karryam.product import KarryamServices, KarryGoFormat

Route = Callable[[httpx.Request], httpx.Response]


def ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def fail(status: int, code: str, message: str = "Refused.") -> httpx.Response:
    body = {"success": False, "error": {"code": code, "message": message, "request_id": "kg"}}
    return httpx.Response(status, json=body)


class FakeKarryGo:
    """Routes by "METHOD /path". Unrouted calls fail the test loudly."""

    def __init__(self) -> None:
        self.routes: dict[str, Route] = {}
        self.calls: list[httpx.Request] = []
        self.bookings: dict[str, dict[str, Any]] = {}
        self.wallet_kobo = 10_000_000
        self.trucks_online = 2

        self.on("GET /api/v1/customer/me", lambda _: ok(customer()))
        self.on("GET /api/v1/hauling/customer/availability", self._availability)
        self.on("POST /api/v1/hauling/customer/bookings/estimate", self._estimate)
        self.on("GET /api/v1/payment-wallet/wallets/me", self._wallet)
        self.on("POST /api/v1/hauling/customer/bookings", self._create)
        self.on("GET /api/v1/hauling/customer/bookings", lambda _: ok(list(self.bookings.values())))

    def on(self, key: str, route: Route) -> None:
        self.routes[key] = route

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = f"{request.method} {request.url.path}"
        if key in self.routes:
            return self.routes[key](request)
        for prefix in ("GET", "PUT"):
            if request.method == prefix and "/customer/bookings/" in request.url.path:
                return self._booking_route(request)
        raise AssertionError(f"Unexpected KarryGo call: {key}")

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def services(self) -> KarryamServices:
        http = self.http()

        async def no_sleep(_: float) -> None:
            return None

        def client(base: str) -> ProductClient:
            return ProductClient(
                product="karryam",
                base_url=f"http://karrygo.test{base}",
                http=http,
                response_format=KarryGoFormat(),
                sleep=no_sleep,
            )

        return KarryamServices(
            customer=client("/api/v1/customer"),
            hauling=client("/api/v1/hauling"),
            wallet=client("/api/v1/payment-wallet"),
            support=client("/api/v1/support-disputes"),
        )

    def count(self, key: str) -> int:
        return sum(1 for r in self.calls if f"{r.method} {r.url.path}" == key)

    # ─── default behaviour, following KarryGo's real rules ─────────────────────

    def _availability(self, _: httpx.Request) -> httpx.Response:
        return ok({"available": self.trucks_online > 0, "count": self.trucks_online})

    def _estimate(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return ok(fare(body["cargo_weight_kg"], body["helper_count"]))

    def _wallet(self, _: httpx.Request) -> httpx.Response:
        return ok(
            {
                "owner_type": "customer",
                "owner_id": "c-42",
                "currency": "NGN",
                "available_kobo": self.wallet_kobo,
                "escrow_kobo": 0,
                "pending_kobo": 0,
            }
        )

    def _create(self, request: httpx.Request) -> httpx.Response:
        if self.trucks_online == 0:
            return fail(503, "service_unavailable", "No truck providers are currently available.")
        body = json.loads(request.content)
        booking_id = f"b-{len(self.bookings) + 1}"
        estimate = fare(body["cargo_weight_kg"], body["helper_count"])
        self.bookings[booking_id] = body | {
            "id": booking_id,
            "customer_id": "c-42",
            "status": "pending_match",
            "payment_status": "unpaid",
            "fare_estimate_kobo": estimate["fare_estimate_kobo"],
            "distance_km": estimate["distance_km"],
            "created_at": datetime.now(UTC).isoformat(),
        }
        return ok(self.bookings[booking_id], 201)

    def _booking_route(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/customer/bookings/")[1].split("/")
        booking = self.bookings.get(parts[0])
        if booking is None:
            return fail(404, "not_found", "Booking could not be found.")
        if request.method == "PUT" and parts[1:] == ["cancel"]:
            if booking["status"] in ("delivered", "completed", "cancelled"):
                return fail(409, "conflict", "Booking cannot be cancelled.")
            booking["status"] = "cancelled"
            booking["cancel_reason"] = json.loads(request.content).get("reason")
        return ok(booking)


def customer(**fields: Any) -> dict[str, Any]:
    return {
        "id": "c-42",
        "first_name": "Ada",
        "onboarding_status": "complete",
        "status": "active",
    } | fields


def fare(weight_kg: int, helpers: int) -> dict[str, Any]:
    """KarryGo's v1 formula for a fixed 10 km trip."""
    base, per_km = 500_000, 250_000
    surcharge = (base + per_km) // 10 if weight_kg > 500 else 0
    helper_fee = helpers * 200_000
    return {
        "distance_km": 10.0,
        "fare_estimate_kobo": base + per_km + surcharge + helper_fee,
        "breakdown": {
            "base_fare_kobo": base,
            "per_km_fare_kobo": per_km,
            "weight_surcharge_kobo": surcharge,
            "helper_fee_kobo": helper_fee,
        },
    }


TRIP = {
    "pickup": {"address": "Ikeja City Mall, Lagos", "lat": 6.6136, "lng": 3.3576},
    "dropoff": {"address": "Lekki Phase 1, Lagos", "lat": 6.4474, "lng": 3.4723},
    "cargo_weight_kg": 300,
    "helper_count": 1,
}
