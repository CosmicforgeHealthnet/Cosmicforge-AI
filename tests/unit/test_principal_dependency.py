"""How sign-in failures reach an app: status codes and error codes over HTTP."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.unit.test_central_auth import GOOD, World

from cosmicforge_ai.gateway.api import errors
from cosmicforge_ai.gateway.api.dependencies import PRODUCT_HEADER, CurrentPrincipal
from cosmicforge_ai.products.registry import ProductStatus
from cosmicforge_ai.security.authentication import AuthFailure


def client(world: World) -> TestClient:
    app = FastAPI()
    app.state.auth = world.auth
    errors.register(app)

    @app.get("/whoami")
    async def whoami(principal: CurrentPrincipal) -> dict[str, str]:
        return {"product": principal.product, "account_id": principal.account_id}

    return TestClient(app)


def call(world: World, token: str | None, product: str | None = None) -> tuple[int, dict]:
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if product is not None:
        headers[PRODUCT_HEADER] = product
    response = client(world).get("/whoami", headers=headers)
    return response.status_code, response.json()


async def test_an_assistant_token_reaches_the_endpoint() -> None:
    world = World()

    assert call(world, await world.token(), product="cfmeet") == (
        200,
        {"product": "karryam", "account_id": "c-42"},
    )


@pytest.mark.parametrize(
    ("token", "product", "code"),
    [
        (None, None, "MISSING_TOKEN"),
        ("rubbish", None, "INVALID_TOKEN"),
        (GOOD, "karryam", "INVALID_TOKEN"),  # legacy header is off
    ],
)
def test_refused_sign_ins_get_401(token: str | None, product: str | None, code: str) -> None:
    status, body = call(World(), token, product)

    assert status == 401
    assert body["detail"]["code"] == code


def test_legacy_sign_in_in_development() -> None:
    status, body = call(World(legacy=True), GOOD, "karryam")

    assert status == 200
    assert body["product"] == "karryam"


async def test_a_paused_product_gets_503() -> None:
    world = World()
    token = await world.token()
    world.status["karryam"] = ProductStatus.PAUSED

    status, body = call(world, token)

    assert status == 503
    assert body["detail"]["code"] == "PRODUCT_PAUSED"


def test_product_outage_gets_503() -> None:
    world = World(legacy=True)
    world.karryam.failure = AuthFailure.PRODUCT_UNAVAILABLE

    status, body = call(world, GOOD, "karryam")

    assert status == 503
    assert body["detail"]["code"] == "PRODUCT_UNAVAILABLE"


def test_role_not_allowed_gets_403() -> None:
    world = World(legacy=True)
    world.karryam.role = "driver"

    status, body = call(world, GOOD, "karryam")

    assert status == 403
    assert body["detail"]["code"] == "ROLE_NOT_ALLOWED"
