"""Hauling tool definitions (read-only). Writes such as booking come in a later step."""

from pydantic import BaseModel, Field, model_validator

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.karryam.hauling import adapter, mappers
from cosmicforge_ai.products.karryam.product import PRODUCT, KarryamServices
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.tools.registry import (
    ConfirmationLevel,
    ReadHandler,
    ReadTool,
    ToolDefinition,
    ToolKind,
)

CUSTOMER = frozenset({"customer"})
READ_SCOPE = frozenset({"karryam:hauling:read"})


class NoInput(BaseModel):
    pass


class EstimateFareInput(BaseModel):
    pickup_lat: float = Field(ge=-90, le=90)
    pickup_lng: float = Field(ge=-180, le=180)
    dropoff_lat: float = Field(ge=-90, le=90)
    dropoff_lng: float = Field(ge=-180, le=180)
    cargo_weight_kg: int = Field(gt=0, le=60_000, description="Cargo weight in kilograms.")
    helper_count: int = Field(default=0, ge=0, le=10, description="Loaders needed.")

    @model_validator(mode="after")
    def _real_places(self) -> "EstimateFareInput":
        # KarryGo rejects 0,0 ("null island") as a missing location.
        for lat, lng in ((self.pickup_lat, self.pickup_lng), (self.dropoff_lat, self.dropoff_lng)):
            if lat == 0 and lng == 0:
                raise ValueError("Pickup and drop-off must be real places.")
        return self


class ListBookingsInput(BaseModel):
    limit: int = Field(default=5, ge=1, le=20, description="How many recent bookings to return.")


class BookingIdInput(BaseModel):
    booking_id: str = Field(min_length=1, max_length=64)


def hauling_tools(services: KarryamServices) -> list[ReadTool]:
    client = services.hauling

    async def check_availability(principal: ProductPrincipal, _: NoInput) -> mappers.Availability:
        return await adapter.check_availability(client, principal.access_token)

    async def estimate_fare(
        principal: ProductPrincipal, args: EstimateFareInput
    ) -> mappers.FareEstimate:
        return await adapter.estimate_fare(client, principal.access_token, **args.model_dump())

    async def list_bookings(
        principal: ProductPrincipal, args: ListBookingsInput
    ) -> mappers.BookingList:
        return await adapter.list_bookings(client, principal.access_token, limit=args.limit)

    async def get_booking(principal: ProductPrincipal, args: BookingIdInput) -> mappers.Booking:
        return await adapter.get_booking(client, principal.access_token, args.booking_id)

    async def get_driver_location(
        principal: ProductPrincipal, args: BookingIdInput
    ) -> mappers.DriverLocation:
        return await adapter.get_driver_location(client, principal.access_token, args.booking_id)

    def read_tool(
        name: str,
        description: str,
        input_model: type[BaseModel],
        output_model: type[BaseModel],
        data_class: DataClass,
        handler: ReadHandler,
    ) -> ReadTool:
        return ReadTool(
            definition=ToolDefinition(
                name=f"{PRODUCT}.hauling.{name}",
                version=1,
                kind=ToolKind.READ,
                description=description,
                product=PRODUCT,
                roles=CUSTOMER,
                scopes=READ_SCOPE,
                input_model=input_model,
                output_model=output_model,
                confirmation_level=ConfirmationLevel.L0,
                data_class_out=data_class,
                timeout_ms=10_000,
            ),
            handler=handler,
        )

    return [
        read_tool(
            "check_availability",
            "Check whether any trucks are online right now.",
            NoInput,
            mappers.Availability,
            DataClass.PUBLIC_PRODUCT,
            check_availability,
        ),
        read_tool(
            "estimate_fare",
            "Get the exact truck fare for a trip. Coordinates must come from a place lookup.",
            EstimateFareInput,
            mappers.FareEstimate,
            DataClass.PUBLIC_PRODUCT,
            estimate_fare,
        ),
        read_tool(
            "list_bookings",
            "List the customer's most recent truck bookings, newest first.",
            ListBookingsInput,
            mappers.BookingList,
            DataClass.PERSONAL_OPERATIONAL,
            list_bookings,
        ),
        read_tool(
            "get_booking",
            "Get the current status and details of one of the customer's truck bookings.",
            BookingIdInput,
            mappers.Booking,
            DataClass.PERSONAL_OPERATIONAL,
            get_booking,
        ),
        read_tool(
            "get_driver_location",
            "Get the live location of the driver assigned to a booking.",
            BookingIdInput,
            mappers.DriverLocation,
            DataClass.PERSONAL_OPERATIONAL,
            get_driver_location,
        ),
    ]
