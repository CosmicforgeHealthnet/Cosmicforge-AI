"""Read calls to KarryGo hauling-service, always as the signed-in customer."""

from typing import Any
from urllib.parse import quote

from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.products.karryam.hauling import mappers


def _booking_path(booking_id: str, suffix: str = "") -> str:
    return f"/customer/bookings/{quote(booking_id, safe='')}{suffix}"


async def check_availability(client: ProductClient, token: str) -> mappers.Availability:
    data = await client.get("/customer/availability", token=token)
    return mappers.to_availability(data)


async def estimate_fare(
    client: ProductClient,
    token: str,
    *,
    pickup_lat: float,
    pickup_lng: float,
    dropoff_lat: float,
    dropoff_lng: float,
    cargo_weight_kg: int,
    helper_count: int,
) -> mappers.FareEstimate:
    data = await client.post_read(
        "/customer/bookings/estimate",
        token=token,
        json={
            "pickup_lat": pickup_lat,
            "pickup_lng": pickup_lng,
            "dropoff_lat": dropoff_lat,
            "dropoff_lng": dropoff_lng,
            "cargo_weight_kg": cargo_weight_kg,
            "helper_count": helper_count,
        },
    )
    return mappers.to_fare_estimate(data)


async def list_bookings(
    client: ProductClient, token: str, *, limit: int, offset: int = 0
) -> mappers.BookingList:
    data = await client.get(
        "/customer/bookings", token=token, params={"limit": limit, "offset": offset}
    )
    return mappers.BookingList(bookings=[mappers.to_booking(item) for item in data or []])


async def get_booking(client: ProductClient, token: str, booking_id: str) -> mappers.Booking:
    # KarryGo only returns bookings that belong to this customer (404 otherwise).
    data = await client.get(_booking_path(booking_id), token=token)
    return mappers.to_booking(data)


async def get_driver_location(
    client: ProductClient, token: str, booking_id: str
) -> mappers.DriverLocation:
    data = await client.get(_booking_path(booking_id, "/location"), token=token)
    return mappers.to_driver_location(data)


# ─── Writes (only ever called by a confirmed execution) ────────────────────────


async def create_booking(
    client: ProductClient, token: str, payload: dict[str, Any], *, idempotency_key: str
) -> dict[str, Any]:
    data: dict[str, Any] = await client.post(
        "/customer/bookings", token=token, json=payload, idempotency_key=idempotency_key
    )
    return data


async def cancel_booking(
    client: ProductClient, token: str, booking_id: str, reason: str, *, idempotency_key: str
) -> dict[str, Any]:
    data: dict[str, Any] = await client.put(
        _booking_path(booking_id, "/cancel"),
        token=token,
        json={"reason": reason},
        idempotency_key=idempotency_key,
    )
    return data


async def recent_bookings_raw(
    client: ProductClient, token: str, *, limit: int
) -> list[dict[str, Any]]:
    """Unmapped bookings, for matching an unclear write against what KarryGo holds."""
    data = await client.get("/customer/bookings", token=token, params={"limit": limit, "offset": 0})
    return list(data or [])
