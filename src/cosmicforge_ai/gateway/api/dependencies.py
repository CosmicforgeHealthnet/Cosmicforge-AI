"""Request context: CFID, product, role, tenant."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductPrincipal,
    authenticate,
)

PRODUCT_HEADER = "X-CF-Product"

# Declared as security schemes so Swagger UI shows an "Authorize" button for both.
product_token = HTTPBearer(
    auto_error=False,
    scheme_name="ProductToken",
    description="The user's normal login token from their app. "
    "For Karryam this is the KarryGo customer access token.",
)
product_name = APIKeyHeader(
    name=PRODUCT_HEADER,
    auto_error=False,
    scheme_name="Product",
    description="Which app the user is in, for example `karryam`.",
)

_MESSAGES = {
    AuthFailure.MISSING_TOKEN: "Sign in to use the assistant.",
    AuthFailure.UNKNOWN_PRODUCT: "This app is not connected to the assistant.",
    AuthFailure.INVALID_TOKEN: "Your session has expired. Please sign in again.",
    AuthFailure.ACCOUNT_INACTIVE: "This account cannot use the assistant.",
    AuthFailure.PRODUCT_UNAVAILABLE: "The assistant is unavailable right now. Please try again.",
}


async def get_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(product_token)],
    product: Annotated[str | None, Depends(product_name)],
) -> ProductPrincipal:
    """The calling user, verified by their own product."""
    token = credentials.credentials.strip() if credentials else None
    try:
        return await authenticate(product, token, request.app.state.authenticators)
    except AuthenticationError as exc:
        unavailable = exc.reason is AuthFailure.PRODUCT_UNAVAILABLE
        raise HTTPException(
            status_code=(
                status.HTTP_503_SERVICE_UNAVAILABLE if unavailable else status.HTTP_401_UNAUTHORIZED
            ),
            detail={"code": exc.reason.value.upper(), "message": _MESSAGES[exc.reason]},
            headers=None if unavailable else {"WWW-Authenticate": "Bearer"},
        ) from exc


CurrentPrincipal = Annotated[ProductPrincipal, Depends(get_principal)]
