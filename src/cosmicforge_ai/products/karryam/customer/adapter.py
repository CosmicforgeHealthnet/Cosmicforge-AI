"""Calls KarryGo customer-service on behalf of one customer."""

from pydantic import BaseModel

from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.karryam.product import PRODUCT
from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductPrincipal,
)


class KarryamCustomer(BaseModel):
    """Only the fields the AI needs. Phone and email are deliberately not kept."""

    id: str
    first_name: str | None = None
    onboarding_status: str = ""
    status: str = "active"


async def get_me(client: ProductClient, token: str) -> KarryamCustomer:
    """GET /me: who this token belongs to. Fails with UNAUTHORIZED for a bad or expired token."""
    data = await client.get("/me", token=token)
    return KarryamCustomer.model_validate(data)


class KarryamAuthenticator:
    """Verifies a Karryam customer token by asking customer-service who it belongs to.

    KarryGo signs tokens with a shared secret (HS256), so the AI never holds that
    secret and asks the product instead.
    """

    def __init__(self, customer_client: ProductClient) -> None:
        self._client = customer_client

    async def authenticate(self, token: str) -> ProductPrincipal:
        try:
            customer = await get_me(self._client, token)
        except ProductError as exc:
            if exc.code in (ErrorCode.UNAUTHORIZED, ErrorCode.FORBIDDEN, ErrorCode.NOT_FOUND):
                raise AuthenticationError(AuthFailure.INVALID_TOKEN) from exc
            raise AuthenticationError(AuthFailure.PRODUCT_UNAVAILABLE) from exc

        if customer.status != "active":
            raise AuthenticationError(AuthFailure.ACCOUNT_INACTIVE)
        return ProductPrincipal(
            product=PRODUCT,
            account_id=customer.id,
            role="customer",
            access_token=token,
            profile_complete=customer.onboarding_status != "profile_required",
        )
