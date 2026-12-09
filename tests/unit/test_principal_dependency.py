import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cosmicforge_ai.gateway.api.dependencies import PRODUCT_HEADER, CurrentPrincipal
from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductPrincipal,
)

GOOD_TOKEN = "good"  # noqa: S105 - test value


class FakeAuthenticator:
    def __init__(self, failure: AuthFailure | None = None) -> None:
        self.failure = failure

    async def authenticate(self, token: str) -> ProductPrincipal:
        if self.failure:
            raise AuthenticationError(self.failure)
        if token != GOOD_TOKEN:
            raise AuthenticationError(AuthFailure.INVALID_TOKEN)
        return ProductPrincipal(
            product="karryam", account_id="c-42", role="customer", access_token=token
        )


def client(authenticator: FakeAuthenticator) -> TestClient:
    app = FastAPI()
    app.state.authenticators = {"karryam": authenticator}

    @app.get("/whoami")
    async def whoami(principal: CurrentPrincipal) -> dict[str, str]:
        return {"account_id": principal.account_id, "role": principal.role}

    return TestClient(app)


def call(
    test_client: TestClient, token: str | None, product: str | None = "karryam"
) -> tuple[int, dict]:
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if product is not None:
        headers[PRODUCT_HEADER] = product
    response = test_client.get("/whoami", headers=headers)
    return response.status_code, response.json()


def test_valid_login_reaches_the_endpoint() -> None:
    assert call(client(FakeAuthenticator()), GOOD_TOKEN) == (
        200,
        {"account_id": "c-42", "role": "customer"},
    )


@pytest.mark.parametrize(
    ("token", "product", "reason"),
    [
        (None, "karryam", "MISSING_TOKEN"),
        (GOOD_TOKEN, None, "UNKNOWN_PRODUCT"),
        (GOOD_TOKEN, "healthnet", "UNKNOWN_PRODUCT"),
        ("bad", "karryam", "INVALID_TOKEN"),
    ],
)
def test_rejected_logins_get_401(token: str | None, product: str | None, reason: str) -> None:
    status, body = call(client(FakeAuthenticator()), token, product)

    assert status == 401
    assert body["detail"]["code"] == reason


def test_product_outage_gets_503() -> None:
    status, body = call(client(FakeAuthenticator(AuthFailure.PRODUCT_UNAVAILABLE)), GOOD_TOKEN)

    assert status == 503
    assert body["detail"]["code"] == "PRODUCT_UNAVAILABLE"
