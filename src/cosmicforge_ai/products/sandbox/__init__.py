"""A pretend product for testing the platform without a real product backend.

Development and CI only (``configs/products/sandbox.yaml`` has ``development_only``;
it is never loaded in staging or production). Its users log in with a token of the
form ``sandbox:<account id>``, for example ``sandbox:ada``. Its tools (``tools.py``:
test orders; ``rides.py``: rides, the milestone 25.1 scenario) talk to ``mock_backend``
the way a real product's tools must: product-owned prices, idempotent writes,
verification and status lookup.
"""

from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductPrincipal,
)

PRODUCT = "sandbox"
TOKEN_PREFIX = "sandbox:"  # noqa: S105 - a format, not a secret


class SandboxAuthenticator:
    async def authenticate(self, token: str) -> ProductPrincipal:
        account = token.removeprefix(TOKEN_PREFIX)
        if not token.startswith(TOKEN_PREFIX) or not account.isalnum() or len(account) > 40:
            raise AuthenticationError(AuthFailure.INVALID_TOKEN)
        return ProductPrincipal(
            product=PRODUCT, account_id=account, role="user", access_token=token
        )
