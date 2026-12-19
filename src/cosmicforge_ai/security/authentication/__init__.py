"""Single owner of inbound authentication: which product is calling, and which user.

Two questions, two authorities:

- **Which product?** The product's backend proves it with a short-lived service
  assertion signed by its own private key (``service_tokens``); CosmicForge holds only
  the public key (``products/registry``).
- **Which user?** The product stays the authority for its own users. A product
  authenticator turns that product's login token into a ``ProductPrincipal``.

The two are joined once, at token exchange, into a 5-minute assistant token bound to
one product and one user (``assistant_tokens``, ``central``). Nothing else in the
platform decides who a caller is.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

DEFAULT_TENANT = "cosmicforge"


@dataclass(frozen=True)
class ProductPrincipal:
    """A user verified by their own product, for the duration of one request."""

    product: str
    account_id: str
    role: str
    # Used only to call that product on this user's behalf. Never logged; kept only
    # server-side, for as long as the assistant token that carries it.
    access_token: str = field(repr=False)
    profile_complete: bool = True
    tenant: str = DEFAULT_TENANT


class AuthFailure(StrEnum):
    MISSING_TOKEN = "missing_token"  # noqa: S105 - a reason name, not a secret
    UNKNOWN_PRODUCT = "unknown_product"
    INVALID_TOKEN = "invalid_token"  # noqa: S105 - a reason name, not a secret
    ACCOUNT_INACTIVE = "account_inactive"
    ROLE_NOT_ALLOWED = "role_not_allowed"
    PRODUCT_UNAVAILABLE = "product_unavailable"
    INVALID_PRODUCT_CREDENTIAL = "invalid_product_credential"
    AUTH_UNAVAILABLE = "auth_unavailable"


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
    """Verify a user's own product login token with that product."""
    if not token:
        raise AuthenticationError(AuthFailure.MISSING_TOKEN)
    authenticator = authenticators.get(product or "")
    if authenticator is None:
        raise AuthenticationError(AuthFailure.UNKNOWN_PRODUCT)
    principal = await authenticator.authenticate(token)
    if principal.product != product:
        # An authenticator vouches only for its own product's users.
        raise AuthenticationError(AuthFailure.INVALID_TOKEN)
    return principal
