"""Hauling write tools: book a truck, cancel a booking.

Facts come from KarryGo only: availability, the fare and the wallet balance are
read live when the card is prepared and again when it is confirmed.

Not offered here, on purpose:
- Card payment: it needs the Paystack checkout screen in the app.
- Scheduled trips: KarryGo starts looking for a truck immediately even when a
  time is given, so offering "book for later" would mislead the user.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.karryam.hauling import adapter, mappers
from cosmicforge_ai.products.karryam.product import PRODUCT, KarryamServices
from cosmicforge_ai.products.karryam.wallet import adapter as wallet_adapter
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import (
    CardLine,
    ConfirmationLevel,
    ExecutionResult,
    Proposal,
    ToolDefinition,
    ToolKind,
    WriteTool,
)

# KarryGo booking states from which a customer can no longer cancel.
NOT_CANCELLABLE = frozenset({"delivered", "completed", "cancelled", "unmatched"})
# How far back to look when checking whether an unclear booking was created.
RECONCILE_SKEW = timedelta(minutes=2)


class Stop(BaseModel):
    address: str = Field(min_length=3, max_length=300, examples=["Ikeja City Mall, Lagos"])
    lat: float = Field(ge=-90, le=90, examples=[6.6136])
    lng: float = Field(ge=-180, le=180, examples=[3.3576])

    @model_validator(mode="after")
    def _not_null_island(self) -> "Stop":
        if self.lat == 0 and self.lng == 0:
            raise ValueError("Use a real place (from karryam.places.resolve).")
        return self


class CreateBookingInput(BaseModel):
    pickup: Stop
    dropoff: Stop
    cargo_weight_kg: int = Field(gt=0, le=60_000, examples=[1200])
    helper_count: int = Field(default=0, ge=0, le=10, examples=[2])
    preferred_truck_type: str = Field(default="", max_length=40, examples=["flatbed"])
    cargo_description: str = Field(default="", max_length=500, examples=["Sofa and two beds"])
    receiver_name: str = Field(default="", max_length=100)
    receiver_phone: str = Field(default="", max_length=20, pattern=r"^\+?[0-9 ]*$")
    package_content: str = Field(default="", max_length=200)
    package_size: str = Field(default="", max_length=40)
    is_fragile: bool = False
    payment_method: Literal["wallet", "cash"] = Field(
        default="wallet",
        description="Card payment needs the app's checkout screen and is not available here.",
    )


class CancelBookingInput(BaseModel):
    booking_id: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=200, examples=["Plans changed"])


def booking_tools(services: KarryamServices) -> list[WriteTool]:
    hauling, wallet = services.hauling, services.wallet

    # ─── create booking ───────────────────────────────────────────────────────

    async def prepare_booking(principal: ProductPrincipal, args: CreateBookingInput) -> Proposal:
        token = principal.access_token
        availability = await adapter.check_availability(hauling, token)
        if not availability.trucks_available:
            raise ProductError(
                ErrorCode.UNAVAILABLE,
                product=PRODUCT,
                message="No trucks are online right now. Please try again in a few minutes.",
            )
        estimate = await adapter.estimate_fare(
            hauling,
            token,
            pickup_lat=args.pickup.lat,
            pickup_lng=args.pickup.lng,
            dropoff_lat=args.dropoff.lat,
            dropoff_lng=args.dropoff.lng,
            cargo_weight_kg=args.cargo_weight_kg,
            helper_count=args.helper_count,
        )
        fare = estimate.fare

        if args.payment_method == "wallet":
            balance = await wallet_adapter.get_balance(wallet, token)
            # KarryGo only charges the wallet when a driver accepts. If the balance is
            # short then, the booking silently ends as "no truck found", so check now.
            if balance.available.amount_minor < fare.amount_minor:
                raise ProductError(
                    ErrorCode.INSUFFICIENT_FUNDS,
                    product=PRODUCT,
                    message=(
                        f"Your wallet has {balance.available.display}, but this trip costs "
                        f"{fare.display}. Top up in the app or choose cash."
                    ),
                )
            payment_line = f"Wallet (balance {balance.available.display})"
        else:
            payment_line = "Cash to the driver"

        lines = [
            CardLine(label="From", value=args.pickup.address),
            CardLine(label="To", value=args.dropoff.address),
            CardLine(label="Cargo", value=_cargo(args)),
            CardLine(label="Helpers", value=str(args.helper_count)),
        ]
        if args.preferred_truck_type:
            lines.append(CardLine(label="Truck type", value=args.preferred_truck_type))
        lines += [
            CardLine(label="Distance", value=f"{estimate.distance_km} km"),
            CardLine(label="Fare", value=fare.display),
            CardLine(label="Payment", value=payment_line),
        ]
        return Proposal(
            title="Book a truck", lines=lines, payload=_booking_request(args), amount=fare
        )

    async def execute_booking(
        principal: ProductPrincipal,
        payload: dict[str, Any],
        execution_id: str,
        amount: Money | None,
    ) -> ExecutionResult:
        token = principal.access_token
        created = await adapter.create_booking(
            hauling, token, payload, idempotency_key=execution_id
        )
        booking_id = str(created["id"])
        warnings: list[str] = []
        try:
            booking = await adapter.get_booking(hauling, token, booking_id)
        except ProductError:
            booking = mappers.to_booking(created)
            warnings.append("Created, but the booking could not be re-read to verify it yet.")
        if amount and booking.fare and booking.fare.amount_minor != amount.amount_minor:
            warnings.append(
                f"Karryam recorded a fare of {booking.fare.display}, not {amount.display}."
            )
        return ExecutionResult(reference=booking_id, result=booking, warnings=warnings)

    async def reconcile_booking(
        principal: ProductPrincipal, payload: dict[str, Any], attempted_at: datetime
    ) -> ExecutionResult | None:
        recent = await adapter.recent_bookings_raw(hauling, principal.access_token, limit=10)
        for raw in recent:
            if _same_booking(raw, payload, attempted_at):
                return ExecutionResult(reference=str(raw["id"]), result=mappers.to_booking(raw))
        return None

    # ─── cancel booking ───────────────────────────────────────────────────────

    async def prepare_cancel(principal: ProductPrincipal, args: CancelBookingInput) -> Proposal:
        booking = await adapter.get_booking(hauling, principal.access_token, args.booking_id)
        if booking.status in NOT_CANCELLABLE:
            raise ProductError(
                ErrorCode.CONFLICT,
                product=PRODUCT,
                message=(
                    f"This booking is {booking.status_label.lower()}, so it can't be cancelled."
                ),
            )
        lines = [
            CardLine(label="Trip", value=f"{booking.pickup_address} → {booking.dropoff_address}"),
            CardLine(label="Status", value=booking.status_label),
        ]
        if booking.fare:
            lines.append(CardLine(label="Fare", value=booking.fare.display))
        if booking.payment_status == "held":
            lines.append(
                CardLine(label="Refund", value="The amount held from your wallet is returned")
            )
        return Proposal(
            title="Cancel truck booking",
            lines=lines,
            payload={"booking_id": booking.id, "reason": args.reason or "Cancelled by customer"},
        )

    async def execute_cancel(
        principal: ProductPrincipal,
        payload: dict[str, Any],
        execution_id: str,
        _: Money | None,
    ) -> ExecutionResult:
        data = await adapter.cancel_booking(
            hauling,
            principal.access_token,
            payload["booking_id"],
            payload["reason"],
            idempotency_key=execution_id,
        )
        booking = mappers.to_booking(data)
        warnings = (
            [] if booking.status == "cancelled" else ["Karryam did not report it as cancelled."]
        )
        return ExecutionResult(reference=booking.id, result=booking, warnings=warnings)

    async def reconcile_cancel(
        principal: ProductPrincipal, payload: dict[str, Any], _: datetime
    ) -> ExecutionResult | None:
        booking = await adapter.get_booking(hauling, principal.access_token, payload["booking_id"])
        if booking.status == "cancelled":
            return ExecutionResult(reference=booking.id, result=booking)
        return None

    return [
        WriteTool(
            definition=_write_definition(
                "book_truck",
                "Book a truck. Prepares a confirmation card with the exact fare; "
                "the booking is made only when the user confirms it.",
                CreateBookingInput,
                mappers.Booking,
                moves_money=True,
            ),
            prepare=prepare_booking,
            execute=execute_booking,
            reconcile=reconcile_booking,
        ),
        WriteTool(
            definition=_write_definition(
                "cancel_booking",
                "Cancel one of the customer's truck bookings, after the user confirms it.",
                CancelBookingInput,
                mappers.Booking,
                moves_money=False,
            ),
            prepare=prepare_cancel,
            execute=execute_cancel,
            reconcile=reconcile_cancel,
        ),
    ]


def _write_definition(
    name: str,
    description: str,
    input_model: type[BaseModel],
    output_model: type[BaseModel],
    *,
    moves_money: bool,
) -> ToolDefinition:
    return ToolDefinition(
        name=f"{PRODUCT}.hauling.{name}",
        version=1,
        kind=ToolKind.WRITE,
        description=description,
        product=PRODUCT,
        roles=frozenset({"customer"}),
        scopes=frozenset({f"karryam:hauling:{name}"}),
        input_model=input_model,
        output_model=output_model,
        confirmation_level=ConfirmationLevel.L2,
        data_class_out=DataClass.PERSONAL_OPERATIONAL,
        timeout_ms=20_000,
        moves_money=moves_money,
    )


def _cargo(args: CreateBookingInput) -> str:
    text = f"{args.cargo_weight_kg:,} kg"
    if args.cargo_description:
        text += f", {args.cargo_description}"
    if args.is_fragile:
        text += " (fragile)"
    return text


def _booking_request(args: CreateBookingInput) -> dict[str, Any]:
    """The exact body KarryGo's POST /customer/bookings expects."""
    return {
        "pickup_address": args.pickup.address,
        "pickup_lat": args.pickup.lat,
        "pickup_lng": args.pickup.lng,
        "dropoff_address": args.dropoff.address,
        "dropoff_lat": args.dropoff.lat,
        "dropoff_lng": args.dropoff.lng,
        "preferred_truck_type": args.preferred_truck_type,
        "cargo_weight_kg": args.cargo_weight_kg,
        "cargo_description": args.cargo_description,
        "requires_helpers": args.helper_count > 0,
        "helper_count": args.helper_count,
        "receiver_name": args.receiver_name,
        "receiver_phone": args.receiver_phone,
        "package_content": args.package_content,
        "package_size": args.package_size,
        "is_fragile": args.is_fragile,
        "payment_method": args.payment_method,
    }


def _same_booking(raw: dict[str, Any], payload: dict[str, Any], attempted_at: datetime) -> bool:
    created = datetime.fromisoformat(str(raw.get("created_at", "")).replace("Z", "+00:00"))
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if created < attempted_at - RECONCILE_SKEW:
        return False
    same_place = all(
        abs(float(raw.get(key, 0)) - float(payload[key])) < 1e-6
        for key in ("pickup_lat", "pickup_lng", "dropoff_lat", "dropoff_lng")
    )
    return (
        same_place
        and raw.get("cargo_weight_kg") == payload["cargo_weight_kg"]
        and raw.get("helper_count") == payload["helper_count"]
        and raw.get("payment_method") == payload["payment_method"]
    )
