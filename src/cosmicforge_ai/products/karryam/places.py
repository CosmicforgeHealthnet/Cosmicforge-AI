"""Place lookup tools for Karryam: what the user typed -> an exact pickup or drop-off.

KarryGo needs coordinates for every trip. The customer app finds them with Google
Places, so the assistant does the same. Without an API key the tools are
dependency-blocked (never offered), not faked.
"""

from pydantic import BaseModel, Field

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.karryam.product import PRODUCT
from cosmicforge_ai.research.external_data_apis.google_places import (
    GooglePlaces,
    Place,
    PlaceSuggestion,
)
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.tools.registry import (
    ConfirmationLevel,
    ReadTool,
    ToolDefinition,
    ToolKind,
    ToolStatus,
)


class SearchPlacesInput(BaseModel):
    query: str = Field(min_length=2, max_length=200, examples=["Ikeja City Mall"])
    near_lat: float | None = Field(
        default=None, ge=-90, le=90, description="Bias results near here."
    )
    near_lng: float | None = Field(default=None, ge=-180, le=180)
    session_token: str | None = Field(
        default=None, max_length=64, description="Same value for a search and its resolve."
    )


class PlaceSuggestions(BaseModel):
    suggestions: list[PlaceSuggestion]


class ResolvePlaceInput(BaseModel):
    place_id: str = Field(min_length=1, max_length=300)
    session_token: str | None = Field(default=None, max_length=64)


def places_tools(places: GooglePlaces | None) -> list[ReadTool]:
    status = ToolStatus.ACTIVE if places else ToolStatus.DEPENDENCY_BLOCKED

    async def search(_: ProductPrincipal, args: SearchPlacesInput) -> PlaceSuggestions:
        assert places is not None
        near = (
            (args.near_lat, args.near_lng)
            if args.near_lat is not None and args.near_lng is not None
            else None
        )
        found = await places.autocomplete(args.query, session_token=args.session_token, near=near)
        return PlaceSuggestions(suggestions=found[:5])

    async def resolve(_: ProductPrincipal, args: ResolvePlaceInput) -> Place:
        assert places is not None
        return await places.details(args.place_id, session_token=args.session_token)

    def definition(
        name: str, description: str, input_model: type[BaseModel], output_model: type[BaseModel]
    ) -> ToolDefinition:
        return ToolDefinition(
            name=f"{PRODUCT}.places.{name}",
            version=1,
            kind=ToolKind.READ,
            description=description,
            product=PRODUCT,
            roles=frozenset({"customer"}),
            scopes=frozenset({"karryam:places:read"}),
            input_model=input_model,
            output_model=output_model,
            confirmation_level=ConfirmationLevel.L0,
            data_class_out=DataClass.PUBLIC,
            timeout_ms=8_000,
            status=status,
        )

    return [
        ReadTool(
            definition(
                "search",
                "Find places in Nigeria matching what the user typed. Show the user the options.",
                SearchPlacesInput,
                PlaceSuggestions,
            ),
            search,
        ),
        ReadTool(
            definition(
                "resolve",
                "Get the exact address and coordinates of the place the user picked.",
                ResolvePlaceInput,
                Place,
            ),
            resolve,
        ),
    ]
