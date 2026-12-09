"""Google Places: turn what a user types into an exact place with coordinates.

Uses the same Places endpoints as the KarryGo customer app (autocomplete, then
details), limited to Nigeria. The API key travels as a query parameter, so URLs
from this client must never be logged.
"""

from typing import Any

import httpx
from pydantic import BaseModel

from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError

BASE_URL = "https://maps.googleapis.com/maps/api"
TIMEOUT_SECONDS = 8.0
PROVIDER = "google_places"


class PlaceSuggestion(BaseModel):
    place_id: str
    description: str


class Place(BaseModel):
    place_id: str
    name: str
    address: str
    lat: float
    lng: float


class GooglePlaces:
    def __init__(self, api_key: str, http: httpx.AsyncClient, *, country: str = "ng") -> None:
        self._key = api_key
        self._http = http
        self._country = country

    async def autocomplete(
        self,
        query: str,
        *,
        session_token: str | None = None,
        near: tuple[float, float] | None = None,
    ) -> list[PlaceSuggestion]:
        params: dict[str, str] = {"input": query, "components": f"country:{self._country}"}
        if session_token:
            params["sessiontoken"] = session_token
        if near:
            params["location"] = f"{near[0]},{near[1]}"
            params["radius"] = "50000"
        body = await self._get("/place/autocomplete/json", params)
        return [
            PlaceSuggestion(place_id=item["place_id"], description=item["description"])
            for item in body.get("predictions", [])
        ]

    async def details(self, place_id: str, *, session_token: str | None = None) -> Place:
        params = {"place_id": place_id, "fields": "place_id,name,formatted_address,geometry"}
        if session_token:
            params["sessiontoken"] = session_token
        result = (await self._get("/place/details/json", params)).get("result") or {}
        location = (result.get("geometry") or {}).get("location") or {}
        if "lat" not in location or "lng" not in location:
            raise ProductError(
                ErrorCode.NOT_FOUND, product=PROVIDER, message="That place has no exact location."
            )
        return Place(
            place_id=result.get("place_id", place_id),
            name=result.get("name", ""),
            address=result.get("formatted_address") or result.get("name", ""),
            lat=float(location["lat"]),
            lng=float(location["lng"]),
        )

    async def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            response = await self._http.get(
                BASE_URL + path, params=params | {"key": self._key}, timeout=TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            raise ProductError(
                ErrorCode.UNAVAILABLE, product=PROVIDER, message="Place search is unavailable."
            ) from exc
        body: dict[str, Any] = response.json() if response.is_success else {}
        status = body.get("status")
        if status in ("OK", "ZERO_RESULTS"):
            return body
        if status == "NOT_FOUND" or status == "INVALID_REQUEST":
            raise ProductError(ErrorCode.NOT_FOUND, product=PROVIDER, message="Place not found.")
        # REQUEST_DENIED, OVER_QUERY_LIMIT, UNKNOWN_ERROR or an HTTP failure.
        raise ProductError(
            ErrorCode.UNAVAILABLE,
            product=PROVIDER,
            message="Place search is unavailable.",
            retryable=status in ("UNKNOWN_ERROR", "OVER_QUERY_LIMIT"),
        )
