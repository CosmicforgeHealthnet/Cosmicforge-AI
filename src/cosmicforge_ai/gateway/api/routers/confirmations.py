"""/v1/confirmations/{card_id}: view, confirm or cancel a confirmation card."""

from fastapi import APIRouter, Path, Request

from cosmicforge_ai.gateway.api.dependencies import CurrentPrincipal
from cosmicforge_ai.gateway.api.errors import COMMON_ERRORS
from cosmicforge_ai.tools import confirmations
from cosmicforge_ai.tools.confirmations import ConfirmationCard

router = APIRouter(prefix="/v1/confirmations", tags=["confirmations"])

CardId = Path(
    description="The `card_id` from the assistant's `cards`, or from a tool's `/prepare` endpoint."
)


@router.get(
    "/{card_id}",
    summary="Get a card and, once confirmed, the result of its action",
    response_model=ConfirmationCard,
    operation_id="get_card",
    responses=COMMON_ERRORS,
)
async def get_card(
    request: Request, principal: CurrentPrincipal, card_id: str = CardId
) -> ConfirmationCard:
    """If the action's outcome was unclear (`execution.status` = `unknown`), each call asks the
    product again whether it happened, and updates the result when it finds out."""
    return await confirmations.get(
        request.app.state.session_factory,
        request.app.state.tools,
        principal,
        card_id,
        orchestrator=request.app.state.orchestrator,
    )


@router.post(
    "/{card_id}/confirm",
    summary="The user confirms: carry out the action exactly once",
    response_model=ConfirmationCard,
    operation_id="confirm_card",
    responses=COMMON_ERRORS,
)
async def confirm_card(
    request: Request, principal: CurrentPrincipal, card_id: str = CardId
) -> ConfirmationCard:
    """Safe to repeat: confirming the same card again returns the same result and never runs
    the action twice.

    Before acting, the live facts (price, availability, wallet balance, booking state) are read
    again. If anything material changed, the card is voided and this returns **409
    `CARD_CHANGED`** with the replacement card in `detail.data.card` for the user to review.

    The action then runs in the background and survives server restarts. This waits up to
    about 25 seconds for it. The response's `execution.status` is:

    - `succeeded`: done, and confirmed by the product (read back after it was sent);
    - `failed`: not done; `execution.message` says why;
    - `executing`: still running; poll `GET /v1/confirmations/{card_id}`;
    - `unknown`: sent, but the product hasn't confirmed it yet. It is being checked
      automatically for up to a day. Poll `GET /v1/confirmations/{card_id}` and **never repeat
      the action**.
    """
    return await confirmations.confirm(
        request.app.state.session_factory,
        request.app.state.tools,
        principal,
        card_id,
        request.app.state.confirmation_policy,
        orchestrator=request.app.state.orchestrator,
    )


@router.post(
    "/{card_id}/cancel",
    summary="The user declines: the card can no longer be confirmed",
    response_model=ConfirmationCard,
    operation_id="cancel_card",
    responses=COMMON_ERRORS,
)
async def cancel_card(
    request: Request, principal: CurrentPrincipal, card_id: str = CardId
) -> ConfirmationCard:
    return await confirmations.cancel(
        request.app.state.session_factory,
        principal,
        card_id,
        orchestrator=request.app.state.orchestrator,
    )
