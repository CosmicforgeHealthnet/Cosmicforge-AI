import logging

import httpx
import pytest

from cosmicforge_ai.observability.logging import configure_logging
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.karryam.places import places_tools
from cosmicforge_ai.research.external_data_apis.google_places import GooglePlaces
from cosmicforge_ai.tools.registry import ToolStatus

KEY = "places-key"


def google(handler: httpx.MockTransport) -> GooglePlaces:
    return GooglePlaces(KEY, httpx.AsyncClient(transport=handler))


async def test_autocomplete_is_limited_to_nigeria_and_near_the_user() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "predictions": [{"place_id": "p1", "description": "Ikeja City Mall, Lagos"}],
            },
        )

    found = await google(httpx.MockTransport(handle)).autocomplete(
        "ikeja mall",
        session_token="s1",  # noqa: S106 - not a secret
        near=(6.6, 3.35),
    )

    params = seen[0].url.params
    assert seen[0].url.path == "/maps/api/place/autocomplete/json"
    assert params["components"] == "country:ng"
    assert params["location"] == "6.6,3.35"
    assert params["sessiontoken"] == "s1"
    assert params["key"] == KEY
    assert [s.description for s in found] == ["Ikeja City Mall, Lagos"]


async def test_details_gives_exact_coordinates() -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        result = {
            "place_id": "p1",
            "name": "Ikeja City Mall",
            "formatted_address": "Obafemi Awolowo Way, Ikeja, Lagos",
            "geometry": {"location": {"lat": 6.6136, "lng": 3.3576}},
        }
        return httpx.Response(200, json={"status": "OK", "result": result})

    place = await google(httpx.MockTransport(handle)).details("p1")

    assert (place.lat, place.lng) == (6.6136, 3.3576)
    assert place.address == "Obafemi Awolowo Way, Ikeja, Lagos"


@pytest.mark.parametrize(
    ("status", "code"),
    [("REQUEST_DENIED", ErrorCode.UNAVAILABLE), ("NOT_FOUND", ErrorCode.NOT_FOUND)],
)
async def test_google_errors(status: str, code: ErrorCode) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"status": status}))

    with pytest.raises(ProductError) as caught:
        await google(transport).details("p1")

    assert caught.value.code is code


async def test_the_api_key_never_reaches_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    configure_logging("DEBUG")
    caplog.set_level(logging.DEBUG)
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"status": "ZERO_RESULTS", "predictions": []})
    )

    await google(transport).autocomplete("anywhere")

    assert KEY not in caplog.text


def test_place_tools_are_blocked_without_a_key() -> None:
    assert {t.definition.status for t in places_tools(None)} == {ToolStatus.DEPENDENCY_BLOCKED}
