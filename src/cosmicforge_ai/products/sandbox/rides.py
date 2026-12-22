"""Ride tools of the ``sandbox`` test product: the milestone 25.1 scenario ("Book me a ride
to the airport"). Development and tests only.

Thin, like every adapter (AGENTS.md code rule 1): the mock backend finds places and
computes fares; these tools only call it. Booking is a write: it becomes a confirmation
card, carries an idempotency key, is verified by reading the ride back, and an unclear
outcome is settled through the product's status lookup (``GET /rides?idempotency_key=``).
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.sandbox import PRODUCT
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import (
    CardLine,
    ConfirmationLevel,
    ExecutionResult,
    Proposal,
    ReadTool,
    ToolDefinition,
    ToolKind,
    Verification,
    VerifyStatus,
    WriteTool,
)

# ─── what the model sees ──────────────────────────────────────────────────────


class PlaceQuery(BaseModel):
    query: str = Field(
        min_length=1,
        max_length=100,
        description="The place in the user's words, e.g. 'the airport' or 'Lekki'.",
    )


class RideRequest(BaseModel):
    """Both places are required: if the user hasn't said where to be picked up, ask."""

    pickup_place_id: str = Field(
        min_length=1, max_length=64, description="From sandbox.places.search. Never guessed."
    )
    destination_place_id: str = Field(
        min_length=1, max_length=64, description="From sandbox.places.search."
    )


class RideId(BaseModel):
    ride_id: str = Field(min_length=1, max_length=64, description="e.g. RIDE-4F2A9C")


class NoInput(BaseModel):
    pass


class PlaceOut(BaseModel):
    id: str
    name: str


class Places(BaseModel):
    places: list[PlaceOut]


class RideQuote(BaseModel):
    pickup: PlaceOut
    destination: PlaceOut
    distance_km: float
    fare: Money
    pickup_eta_minutes: int
    trip_minutes: int


class Ride(BaseModel):
    id: str
    status: str
    pickup: PlaceOut
    destination: PlaceOut
    fare: Money
    driver: str
    car: str


class Rides(BaseModel):
    rides: list[Ride]


def _quote(raw: dict[str, Any]) -> RideQuote:
    return RideQuote(
        pickup=PlaceOut(**raw["pickup"]),
        destination=PlaceOut(**raw["destination"]),
        distance_km=float(raw["distance_km"]),
        fare=Money.from_minor(int(raw["fare_minor"])),
        pickup_eta_minutes=int(raw["pickup_eta_minutes"]),
        trip_minutes=int(raw["trip_minutes"]),
    )


def _ride(raw: dict[str, Any]) -> Ride:
    return Ride(
        id=str(raw["id"]),
        status=str(raw["status"]),
        pickup=PlaceOut(**raw["pickup"]),
        destination=PlaceOut(**raw["destination"]),
        fare=Money.from_minor(int(raw["fare_minor"])),
        driver=str(raw["driver"]),
        car=str(raw["car"]),
    )


def _definition(
    name: str,
    kind: ToolKind,
    description: str,
    input_model: type[BaseModel],
    output_model: type[BaseModel],
    *,
    level: ConfirmationLevel = ConfirmationLevel.L0,
    moves_money: bool = False,
) -> ToolDefinition:
    return ToolDefinition(
        name=f"{PRODUCT}.{name}",
        version=1,
        kind=kind,
        description=description,
        product=PRODUCT,
        roles=frozenset({"user"}),
        scopes=frozenset(),
        input_model=input_model,
        output_model=output_model,
        confirmation_level=level,
        data_class_out=DataClass.PERSONAL_OPERATIONAL,
        timeout_ms=20_000 if kind is ToolKind.WRITE else 10_000,
        moves_money=moves_money,
    )


def ride_tools(client: ProductClient) -> list[ReadTool | WriteTool]:
    # ─── reads ───────────────────────────────────────────────────────────────

    async def search_places(principal: ProductPrincipal, args: PlaceQuery) -> Places:
        found = await client.get("/places", token=principal.access_token, params={"q": args.query})
        return Places(places=[PlaceOut(**p) for p in found or []])

    async def quote(principal: ProductPrincipal, args: RideRequest) -> RideQuote:
        raw = await client.get(
            "/rides/quote",
            token=principal.access_token,
            params={"pickup": args.pickup_place_id, "destination": args.destination_place_id},
        )
        return _quote(raw)

    async def list_rides(principal: ProductPrincipal, _: NoInput) -> Rides:
        found = await client.get("/rides", token=principal.access_token)
        return Rides(rides=[_ride(raw) for raw in found or []])

    async def get_ride(principal: ProductPrincipal, args: RideId) -> Ride:
        return _ride(await client.get(f"/rides/{args.ride_id}", token=principal.access_token))

    # ─── book a ride ─────────────────────────────────────────────────────────

    async def prepare_booking(principal: ProductPrincipal, args: RideRequest) -> Proposal:
        priced = await quote(principal, args)
        return Proposal(
            title="Book a ride",
            lines=[
                CardLine(label="From", value=priced.pickup.name),
                CardLine(label="To", value=priced.destination.name),
                CardLine(label="Distance", value=f"{priced.distance_km:g} km"),
                CardLine(label="Driver arrives", value=f"in about {priced.pickup_eta_minutes} min"),
                CardLine(label="Fare", value=priced.fare.display),
            ],
            payload={
                "pickup": args.pickup_place_id,
                "destination": args.destination_place_id,
            },
            amount=priced.fare,
        )

    async def send_booking(
        principal: ProductPrincipal, payload: dict[str, Any], key: str, _: Money | None
    ) -> ExecutionResult:
        try:
            raw = await client.post(
                "/rides", token=principal.access_token, json=payload, idempotency_key=key
            )
        except ProductError as exc:
            if exc.status == 409:  # the same booking is still being processed there
                raise ProductError(
                    exc.code, product=PRODUCT, message=exc.message, outcome_unknown=True
                ) from exc
            raise
        return ExecutionResult(reference=str(raw["id"]), result=_ride(raw))

    async def verify_booking(
        principal: ProductPrincipal, payload: dict[str, Any], reference: str
    ) -> Verification:
        try:
            ride = await get_ride(principal, RideId(ride_id=reference))
        except ProductError as exc:
            if exc.code is ErrorCode.NOT_FOUND:
                return Verification(VerifyStatus.UNVERIFIED)
            raise
        same = ride.pickup.id == payload["pickup"] and ride.destination.id == payload["destination"]
        if not same:
            return Verification(
                VerifyStatus.MISMATCH,
                ride,
                [f"The product booked {ride.pickup.name} to {ride.destination.name}."],
            )
        return Verification(VerifyStatus.VERIFIED, ride)

    async def find_booking(
        principal: ProductPrincipal, _: dict[str, Any], key: str
    ) -> ExecutionResult | None:
        found = await client.get(
            "/rides", token=principal.access_token, params={"idempotency_key": key}
        )
        if not found:
            return None
        return ExecutionResult(reference=str(found[0]["id"]), result=_ride(found[0]))

    # ─── cancel a ride ───────────────────────────────────────────────────────

    async def prepare_cancel(principal: ProductPrincipal, args: RideId) -> Proposal:
        ride = await get_ride(principal, args)
        if ride.status == "cancelled":
            raise ProductError(
                ErrorCode.CONFLICT, product=PRODUCT, message="This ride is already cancelled."
            )
        return Proposal(
            title="Cancel a ride",
            lines=[
                CardLine(label="Ride", value=ride.id),
                CardLine(label="Trip", value=f"{ride.pickup.name} to {ride.destination.name}"),
            ],
            payload={"ride_id": ride.id},
        )

    async def send_cancel(
        principal: ProductPrincipal, payload: dict[str, Any], key: str, _: Money | None
    ) -> ExecutionResult:
        raw = await client.post(
            f"/rides/{payload['ride_id']}/cancel",
            token=principal.access_token,
            json={"reason": "cancelled through the assistant"},
            idempotency_key=key,
        )
        return ExecutionResult(reference=str(raw["id"]), result=_ride(raw))

    async def verify_cancel(
        principal: ProductPrincipal, _: dict[str, Any], reference: str
    ) -> Verification:
        ride = await get_ride(principal, RideId(ride_id=reference))
        if ride.status != "cancelled":
            return Verification(VerifyStatus.UNVERIFIED)
        return Verification(VerifyStatus.VERIFIED, ride)

    async def find_cancel(
        principal: ProductPrincipal, payload: dict[str, Any], _: str
    ) -> ExecutionResult | None:
        ride = await get_ride(principal, RideId(ride_id=payload["ride_id"]))
        return ExecutionResult(ride.id, ride) if ride.status == "cancelled" else None

    return [
        ReadTool(
            _definition(
                "places.search",
                ToolKind.READ,
                "Find a place by the user's words; returns place ids for rides.",
                PlaceQuery,
                Places,
            ),
            search_places,
        ),
        ReadTool(
            _definition(
                "rides.quote", ToolKind.READ, "Fare and times for a ride.", RideRequest, RideQuote
            ),
            quote,
        ),
        ReadTool(
            _definition("rides.list", ToolKind.READ, "The user's rides.", NoInput, Rides),
            list_rides,
        ),
        ReadTool(
            _definition("rides.get", ToolKind.READ, "One ride by its id.", RideId, Ride),
            get_ride,
        ),
        WriteTool(
            _definition(
                "rides.book",
                ToolKind.WRITE,
                "Book a ride between two places (needs both place ids).",
                RideRequest,
                Ride,
                level=ConfirmationLevel.L2,
                moves_money=True,
            ),
            prepare=prepare_booking,
            execute=send_booking,
            reconcile=_no_guessing,
            verify=verify_booking,
            status_lookup=find_booking,
        ),
        WriteTool(
            _definition(
                "rides.cancel",
                ToolKind.WRITE,
                "Cancel one of the user's rides.",
                RideId,
                Ride,
                level=ConfirmationLevel.L2,
            ),
            prepare=prepare_cancel,
            execute=send_cancel,
            reconcile=_no_guessing,
            verify=verify_cancel,
            status_lookup=find_cancel,
        ),
    ]


async def _no_guessing(
    _: ProductPrincipal, __: dict[str, Any], ___: datetime
) -> ExecutionResult | None:
    """This product has a status lookup, so it never needs to match by guesswork."""
    return None
