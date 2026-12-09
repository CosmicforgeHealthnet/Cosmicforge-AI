"""/v1/sessions: talk to the assistant in plain language.

No business logic here: routes check who is calling and call ``gateway/sessions``.
"""

from fastapi import APIRouter, Path, Request, status
from pydantic import BaseModel, Field

from cosmicforge_ai.core.intelligence import ToolCallRecord
from cosmicforge_ai.gateway import sessions
from cosmicforge_ai.gateway.api.dependencies import CurrentPrincipal
from cosmicforge_ai.gateway.api.errors import COMMON_ERRORS
from cosmicforge_ai.shared.errors import ErrorResponse
from cosmicforge_ai.tools.confirmations import ConfirmationCard

router = APIRouter(prefix="/v1/sessions", tags=["assistant"])

SessionId = Path(description="The `session_id` returned by `POST /v1/sessions`.")


class SendMessage(BaseModel):
    message: str = Field(
        min_length=1,
        max_length=4_000,
        examples=["How much to move a fridge from Ikeja City Mall to Lekki Phase 1?"],
    )


class AssistantReply(BaseModel):
    session_id: str
    reply: str
    tool_calls: list[ToolCallRecord]
    cards: list[ConfirmationCard] = Field(
        description="Actions waiting for the user. Confirm with "
        "POST /v1/confirmations/{card_id}/confirm; nothing has happened yet."
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Start a conversation",
    operation_id="create_session",
    response_model=sessions.SessionInfo,
    responses={401: COMMON_ERRORS[401]},
)
async def create_session(request: Request, principal: CurrentPrincipal) -> sessions.SessionInfo:
    return await sessions.create(request.app.state.session_factory, principal)


@router.post(
    "/{session_id}/messages",
    summary="Send a message; the assistant answers and prepares any actions",
    operation_id="send_message",
    response_model=AssistantReply,
    responses={
        401: COMMON_ERRORS[401],
        404: {"model": ErrorResponse, "description": "No such conversation for this user."},
        409: {
            "model": ErrorResponse,
            "description": "`SESSION_BUSY`: the previous message is still being answered.",
        },
        422: COMMON_ERRORS[422],
        503: {
            "model": ErrorResponse,
            "description": "`ASSISTANT_NOT_CONFIGURED` (no model route set up) or "
            "`ASSISTANT_UNAVAILABLE` (every model route failed). Nothing was saved; "
            "the user can send the message again.",
        },
    },
)
async def send_message(
    request: Request, principal: CurrentPrincipal, body: SendMessage, session_id: str = SessionId
) -> AssistantReply:
    """One message can ask for anything the user's app supports. Reads are answered
    straight away. Bookings, cancellations and reports come back as **cards** the user
    must confirm; the assistant never completes them on its own."""
    turn = await sessions.send_message(
        request.app.state.session_factory,
        request.app.state.assistant,
        principal,
        session_id,
        body.message,
    )
    return AssistantReply(
        session_id=session_id, reply=turn.reply, tool_calls=turn.tool_calls, cards=turn.cards
    )


@router.get(
    "/{session_id}/messages",
    summary="The conversation so far",
    operation_id="list_messages",
    response_model=list[sessions.ChatMessage],
    responses={401: COMMON_ERRORS[401], 404: COMMON_ERRORS[404], 422: COMMON_ERRORS[422]},
)
async def list_messages(
    request: Request, principal: CurrentPrincipal, session_id: str = SessionId
) -> list[sessions.ChatMessage]:
    return await sessions.messages(request.app.state.session_factory, principal, session_id)
