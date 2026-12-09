"""Turn KarryGo hauling responses into what the AI sees.

Only fields the assistant needs are kept. Receiver phone numbers, coordinates and
internal IDs of other people stay out of the model's context.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from cosmicforge_ai.shared.schemas import Money

# Plain-language status for each KarryGo booking state.
STATUS_LABELS = {
    "pending_match": "Looking for a truck",
    "awaiting_acceptance": "Waiting for a driver to accept",
    "accepted": "Driver accepted",
    "en_route_pickup": "Driver on the way to pickup",
    "arrived_at_pickup": "Driver at pickup",
    "picked_up": "Cargo picked up",
    "en_route_delivery": "On the way to drop-off",
    "delivered": "Delivered",
    "completed": "Completed",
    "cancelled": "Cancelled",
    "unmatched": "No truck found",
}
FINISHED_STATUSES = frozenset({"completed", "cancelled", "unmatched"})


class Availability(BaseModel):
    trucks_available: bool
    trucks_online: int


class FareBreakdown(BaseModel):
    base_fare: Money
    distance_charge: Money
    weight_surcharge: Money
    helper_fee: Money


class FareEstimate(BaseModel):
    distance_km: float
    fare: Money
    breakdown: FareBreakdown


class Booking(BaseModel):
    id: str
    status: str
    status_label: str
    finished: bool
    pickup_address: str
    dropoff_address: str
    preferred_truck_type: str | None
    cargo_weight_kg: int
    helper_count: int
    fare: Money | None
    payment_method: str | None
    payment_status: str | None
    driver_assigned: bool
    cancel_reason: str | None
    scheduled_at: datetime | None
    created_at: datetime
    accepted_at: datetime | None
    picked_up_at: datetime | None
    delivered_at: datetime | None
    completed_at: datetime | None
    cancelled_at: datetime | None


class BookingList(BaseModel):
    bookings: list[Booking]


class DriverLocation(BaseModel):
    booking_id: str
    available: bool
    lat: float | None
    lng: float | None
    updated_at: int | None


def to_availability(data: dict[str, Any]) -> Availability:
    return Availability(
        trucks_available=bool(data.get("available")), trucks_online=int(data.get("count", 0))
    )


def to_fare_estimate(data: dict[str, Any]) -> FareEstimate:
    breakdown = data.get("breakdown") or {}
    return FareEstimate(
        distance_km=round(float(data["distance_km"]), 1),
        fare=Money.from_minor(int(data["fare_estimate_kobo"])),
        breakdown=FareBreakdown(
            base_fare=Money.from_minor(int(breakdown.get("base_fare_kobo", 0))),
            distance_charge=Money.from_minor(int(breakdown.get("per_km_fare_kobo", 0))),
            weight_surcharge=Money.from_minor(int(breakdown.get("weight_surcharge_kobo", 0))),
            helper_fee=Money.from_minor(int(breakdown.get("helper_fee_kobo", 0))),
        ),
    )


def to_booking(data: dict[str, Any]) -> Booking:
    status = str(data["status"])
    # KarryGo charges the final fare when set, otherwise the estimate.
    fare_kobo = data.get("fare_final_kobo") or data.get("fare_estimate_kobo")
    return Booking(
        id=data["id"],
        status=status,
        status_label=STATUS_LABELS.get(status, status.replace("_", " ").capitalize()),
        finished=status in FINISHED_STATUSES,
        pickup_address=data.get("pickup_address", ""),
        dropoff_address=data.get("dropoff_address", ""),
        preferred_truck_type=data.get("preferred_truck_type") or None,
        cargo_weight_kg=int(data.get("cargo_weight_kg", 0)),
        helper_count=int(data.get("helper_count", 0)),
        fare=Money.from_minor(int(fare_kobo)) if fare_kobo else None,
        payment_method=data.get("payment_method") or None,
        payment_status=data.get("payment_status") or None,
        driver_assigned=bool(data.get("provider_id")),
        cancel_reason=data.get("cancel_reason"),
        scheduled_at=data.get("scheduled_at"),
        created_at=data["created_at"],
        accepted_at=data.get("accepted_at"),
        picked_up_at=data.get("picked_up_at"),
        delivered_at=data.get("delivered_at"),
        completed_at=data.get("completed_at"),
        cancelled_at=data.get("cancelled_at"),
    )


def to_driver_location(data: dict[str, Any]) -> DriverLocation:
    available = bool(data.get("available"))
    return DriverLocation(
        booking_id=data["booking_id"],
        available=available,
        lat=data.get("lat") if available else None,
        lng=data.get("lng") if available else None,
        updated_at=data.get("updated_at") if available else None,
    )
