"""/v1/auth: how a product's app gets an assistant token, and signs out.

No business logic here: routes call ``security/authentication``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from cosmicforge_ai.gateway.api.dependencies import (
    assistant_token,
    auth_error,
    bearer,
    central_auth,
)
from cosmicforge_ai.security.authentication import AuthenticationError
from cosmicforge_ai.shared.errors import ErrorResponse

router = APIRouter(prefix="/v1/auth", tags=["auth"])


class TokenRequest(BaseModel):
    product_assertion: str = Field(
        min_length=1,
        max_length=4_096,
        description="A JWT signed by the **product's backend** with its Ed25519 private key "
        "(`alg` `EdDSA`, `kid` = its registered key id). Claims: `iss` = the product id (for "
        'example `karryam`), `aud` = `"cosmicforge-ai"`, `iat`, `exp` (at most 60 seconds '
        "after `iat`) and a unique `jti`. Each assertion can be used once.",
    )
    user_token: str = Field(
        min_length=1,
        max_length=8_192,
        description="The user's own login token for that product (Karryam: the KarryGo "
        "customer access token). The platform asks the product who it belongs to.",
    )


class TokenResponse(BaseModel):
    access_token: str = Field(
        description="Send as `Authorization: Bearer <access_token>` to `/v1/sessions` and "
        "`/v1/confirmations`. Bound to this app and this user."
    )
    token_type: str = Field(default="Bearer", examples=["Bearer"])
    expires_in: int = Field(
        description="Seconds until it expires (at most 300, less when the user's own login "
        "expires sooner). Get a new one before then, or when a call returns 401.",
        examples=[300],
    )
    expires_at: int = Field(description="Expiry as a Unix timestamp.", examples=[1797561590])
    product: str = Field(examples=["karryam"])


@router.post(
    "/token",
    summary="Exchange the app's credentials and the user's login for an assistant token",
    operation_id="create_assistant_token",
    response_model=TokenResponse,
    responses={
        401: {
            "model": ErrorResponse,
            "description": "`INVALID_PRODUCT_CREDENTIAL` (assertion refused), "
            "`UNKNOWN_PRODUCT`, or `INVALID_TOKEN` (the product did not accept the user's "
            "login).",
        },
        403: {
            "model": ErrorResponse,
            "description": "`ROLE_NOT_ALLOWED` or `ACCOUNT_INACTIVE`.",
        },
        503: {
            "model": ErrorResponse,
            "description": "`PRODUCT_PAUSED` (the assistant is switched off for this app), "
            "`PRODUCT_UNAVAILABLE` or `AUTH_UNAVAILABLE`.",
        },
    },
    description="Called by the **product's backend** (never by the app itself: the app "
    "cannot keep a private key). The backend passes the returned token to its app, which "
    "then talks to the assistant directly.\n\n"
    "1. The assertion proves **which product** is calling.\n"
    "2. The product must be switched on.\n"
    "3. The product confirms **which user** the login belongs to.\n"
    "4. A 5-minute assistant token bound to that product and user is returned.",
)
async def create_token(request: Request, body: TokenRequest) -> TokenResponse:
    try:
        issued = await central_auth(request).exchange(body.product_assertion, body.user_token)
    except AuthenticationError as exc:
        raise auth_error(exc) from exc
    return TokenResponse(
        access_token=issued.access_token,
        expires_in=issued.expires_in,
        expires_at=issued.expires_at,
        product=issued.product,
    )


@router.delete(
    "/token",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out: end this assistant token now",
    operation_id="revoke_assistant_token",
    responses={401: {"model": ErrorResponse, "description": "Not an assistant token."}},
    description="Call when the user signs out of the app. The token stops working at once, "
    "even before it expires.",
)
async def revoke_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(assistant_token)],
) -> Response:
    try:
        await central_auth(request).sign_out(bearer(credentials))
    except AuthenticationError as exc:
        raise auth_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
