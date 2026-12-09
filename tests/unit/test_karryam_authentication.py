from typing import Any

import httpx
import pytest

from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.products.karryam.customer.adapter import KarryamAuthenticator
from cosmicforge_ai.products.karryam.product import KarryGoFormat
from cosmicforge_ai.security.authentication import AuthenticationError, AuthFailure

TOKEN = "customer-token"  # noqa: S105 - test value


def authenticator(status: int, body: Any) -> KarryamAuthenticator:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/customer/me"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(status, json=body)

    async def no_sleep(_: float) -> None:
        return None

    client = ProductClient(
        product="karryam",
        base_url="http://karrygo.test/api/v1/customer",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        response_format=KarryGoFormat(),
        sleep=no_sleep,
    )
    return KarryamAuthenticator(client)


def me(**fields: Any) -> dict[str, Any]:
    customer = {
        "id": "c-42",
        "phone": "+2348000000000",
        "email": "ada@example.com",
        "first_name": "Ada",
        "last_name": "Obi",
        "onboarding_status": "complete",
        "status": "active",
    }
    return {"success": True, "data": customer | fields}


async def test_valid_token_becomes_a_customer_principal() -> None:
    principal = await authenticator(200, me()).authenticate(TOKEN)

    assert principal.product == "karryam"
    assert principal.account_id == "c-42"
    assert principal.role == "customer"
    assert principal.access_token == TOKEN
    assert principal.profile_complete
    assert TOKEN not in repr(principal)


async def test_incomplete_profile_is_flagged() -> None:
    principal = await authenticator(200, me(onboarding_status="profile_required")).authenticate(
        TOKEN
    )

    assert not principal.profile_complete


async def test_expired_token_is_rejected() -> None:
    body = {"success": False, "error": {"code": "unauthorized", "message": "Expired."}}

    with pytest.raises(AuthenticationError) as caught:
        await authenticator(401, body).authenticate(TOKEN)

    assert caught.value.reason is AuthFailure.INVALID_TOKEN


async def test_inactive_account_is_rejected() -> None:
    with pytest.raises(AuthenticationError) as caught:
        await authenticator(200, me(status="suspended")).authenticate(TOKEN)

    assert caught.value.reason is AuthFailure.ACCOUNT_INACTIVE


async def test_karrygo_down_is_reported_as_unavailable() -> None:
    body = {"success": False, "error": {"code": "service_unavailable", "message": "Down."}}

    with pytest.raises(AuthenticationError) as caught:
        await authenticator(503, body).authenticate(TOKEN)

    assert caught.value.reason is AuthFailure.PRODUCT_UNAVAILABLE
