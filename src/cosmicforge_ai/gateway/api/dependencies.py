"""Request context: which product and which user is calling (``security/authentication``)."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductPrincipal,
)
from cosmicforge_ai.security.authentication.central import CentralAuth

PRODUCT_HEADER = "X-CF-Product"

# Declared as security schemes so Swagger UI shows an "Authorize" button for both.
assistant_token = HTTPBearer(
    auto_error=False,
    scheme_name="AssistantToken",
    description="The assistant token from `POST /v1/auth/token` (5 minutes, bound to one app "
    "and one user). **Development only:** the user's own app login token together with the "
    "`X-CF-Product` header also works.",
)
product_name = APIKeyHeader(
    name=PRODUCT_HEADER,
    auto_error=False,
    scheme_name="Product",
    description="**Development only (legacy).** Which app the user is in, for example "
    "`karryam`, when signing in with the app's own login token instead of an assistant "
    "token. Ignored when an assistant token is sent, and off in staging and production.",
)

MESSAGES = {
    AuthFailure.MISSING_TOKEN: "Sign in to use the assistant.",
    AuthFailure.UNKNOWN_PRODUCT: "This app is not connected to the assistant.",
    AuthFailure.INVALID_TOKEN: "Your session has expired. Please sign in again.",
    AuthFailure.ACCOUNT_INACTIVE: "This account cannot use the assistant.",
    AuthFailure.ROLE_NOT_ALLOWED: "The assistant is not available for this account type yet.",
    AuthFailure.PRODUCT_UNAVAILABLE: "The assistant is unavailable right now. Please try again.",
    AuthFailure.INVALID_PRODUCT_CREDENTIAL: "The app's credentials were not accepted.",
    AuthFailure.AUTH_UNAVAILABLE: "The assistant is unavailable right now. Please try again.",
}
STATUS = {
    AuthFailure.ROLE_NOT_ALLOWED: status.HTTP_403_FORBIDDEN,
    AuthFailure.PRODUCT_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    AuthFailure.AUTH_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
}


def auth_error(exc: AuthenticationError) -> HTTPException:
    code = STATUS.get(exc.reason, status.HTTP_401_UNAUTHORIZED)
    return HTTPException(
        status_code=code,
        detail={"code": exc.reason.value.upper(), "message": MESSAGES[exc.reason]},
        headers={"WWW-Authenticate": "Bearer"} if code == status.HTTP_401_UNAUTHORIZED else None,
    )


def central_auth(request: Request) -> CentralAuth:
    auth: CentralAuth | None = request.app.state.auth
    if auth is None:  # only before startup has finished
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Starting up.")
    return auth


def bearer(credentials: HTTPAuthorizationCredentials | None) -> str | None:
    return credentials.credentials.strip() if credentials else None


async def get_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(assistant_token)],
    product: Annotated[str | None, Depends(product_name)],
) -> ProductPrincipal:
    """The calling user and their product. Paused products are refused here
    (``PRODUCT_PAUSED``) before anything else runs."""
    try:
        return await central_auth(request).principal(bearer(credentials), product)
    except AuthenticationError as exc:
        raise auth_error(exc) from exc


CurrentPrincipal = Annotated[ProductPrincipal, Depends(get_principal)]
