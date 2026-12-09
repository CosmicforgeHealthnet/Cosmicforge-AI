"""Single owner of inbound authentication: verifying the product login a request carries.

Each product stays the authority for its own users. A product authenticator turns
that product's login token into a ``ProductPrincipal``; nothing else in the
platform decides who a caller is.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


@dataclass(frozen=True)
class ProductPrincipal:
    """A user verified by their own product, for the duration of one request."""

    product: str
    account_id: str
    role: str
    # Used only to call that product on this user's behalf. Never logged or stored.
    access_token: str = field(repr=False)
    profile_complete: bool = True


class AuthFailure(StrEnum):
    MISSING_TOKEN = "missing_token"  # noqa: S105 - a reason name, not a secret
    UNKNOWN_PRODUCT = "unknown_product"
    INVALID_TOKEN = "invalid_token"  # noqa: S105 - a reason name, not a secret
    ACCOUNT_INACTIVE = "account_inactive"
    PRODUCT_UNAVAILABLE = "product_unavailable"


class AuthenticationError(Exception):
    def __init__(self, reason: AuthFailure) -> None:
        super().__init__(reason.value)
        self.reason = reason


class ProductAuthenticator(Protocol):
    async def authenticate(self, token: str) -> ProductPrincipal: ...


async def authenticate(
    product: str | None,
    token: str | None,
    authenticators: Mapping[str, ProductAuthenticator],
) -> ProductPrincipal:
    if not token:
        raise AuthenticationError(AuthFailure.MISSING_TOKEN)
    authenticator = authenticators.get(product or "")
    if authenticator is None:
        raise AuthenticationError(AuthFailure.UNKNOWN_PRODUCT)
    return await authenticator.authenticate(token)
