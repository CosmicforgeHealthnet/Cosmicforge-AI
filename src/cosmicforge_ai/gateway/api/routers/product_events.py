"""/v1/products/events: outcome and identity events from a product's backend (capability
6). Signed with the product's service assertion; no business logic here
(``products/framework/events``)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from cosmicforge_ai.gateway.api.dependencies import auth_error, central_auth
from cosmicforge_ai.products.framework.events import EventHandler, ProductEvent
from cosmicforge_ai.security.authentication import AuthenticationError
from cosmicforge_ai.shared.errors import ErrorResponse, PlatformError

router = APIRouter(prefix="/v1/products", tags=["product events"])

product_assertion = HTTPBearer(auto_error=False, description="The product's signed assertion")


class EventAccepted(BaseModel):
    status: str  # accepted | duplicate
    action: str  # tokens_revoked | reconciling | alerted | recorded | ignored


@router.post(
    "/events",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=EventAccepted,
    summary="Report an operation outcome or an identity change",
    operation_id="product_event",
    responses={
        401: {"model": ErrorResponse, "description": "`INVALID_PRODUCT_CREDENTIAL`."},
        422: {"model": ErrorResponse, "description": "The event doesn't match the contract."},
    },
    description="Called by the **product's backend** with a fresh signed assertion in "
    "`Authorization: Bearer <assertion>` (single use, 60 seconds), once per event. "
    "The contract is `contracts/events/product-event.v1.schema.json`.\n\n"
    "- `identity.*`: every assistant token of `user_id` ends at once.\n"
    "- `operation.*` with the `idempotency_key` we sent: an unclear write is reconciled "
    "now through your status lookup.\n\n"
    "Send each event until you get `202`; a repeated `event_id` answers `duplicate` and "
    "changes nothing.",
)
async def product_event(
    request: Request,
    event: ProductEvent,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(product_assertion)],
) -> EventAccepted:
    if credentials is None:
        raise PlatformError(
            "INVALID_PRODUCT_CREDENTIAL", "Send the product's signed assertion.", status=401
        )
    auth = central_auth(request)
    try:
        product = await auth.product(credentials.credentials)
    except AuthenticationError as exc:
        raise auth_error(exc) from exc
    handler = EventHandler(
        db=request.app.state.session_factory,
        dedup=request.app.state.valkey,
        revoker=auth,
        orchestrator=request.app.state.orchestrator,
        alerts=getattr(request.app.state, "alerts", None),
    )
    handled = await handler.handle(product, event)
    return EventAccepted(status=handled.outcome.value, action=handled.action)
