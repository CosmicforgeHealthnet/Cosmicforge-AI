"""/v1/sessions: chats with the assistant, like a chat app.

Start a new chat, continue an old one, list, rename and delete chats. Every chat
belongs to one user in one app. No business logic here: routes check who is
calling and call ``gateway/sessions``.
"""

from fastapi import APIRouter, Path, Query, Request, Response, status
from pydantic import BaseModel, Field

from cosmicforge_ai.core.intelligence import ToolCallRecord
from cosmicforge_ai.core.intelligence.grounding import SourceRef
from cosmicforge_ai.gateway import sessions
from cosmicforge_ai.gateway.api.dependencies import CurrentPrincipal
from cosmicforge_ai.gateway.api.errors import COMMON_ERRORS
from cosmicforge_ai.shared.errors import ErrorResponse
from cosmicforge_ai.tools.confirmations import ConfirmationCard

router = APIRouter(prefix="/v1/sessions", tags=["assistant"])

SessionId = Path(description="The `session_id` from `POST /v1/sessions` or `GET /v1/sessions`.")
NOT_FOUND = {
    "model": ErrorResponse,
    "description": "`SESSION_NOT_FOUND`: no such chat for this user in this app.",
}
SCOPE_NOTE = (
    "\n\nChats belong to **this user in this app only** (both come from the assistant "
    "token): "
    "another user, or the same user in another CosmicForge app, never sees them."
)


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
    sources: list[SourceRef] = Field(
        default_factory=list,
        description="What was looked up before answering and cited in `reply`: the app's "
        "knowledge base (`k1`…) and this user's earlier chats in this app (`c1`…, with "
        "`session_id` to link to that chat).",
    )


class ChatTitle(BaseModel):
    title: str = Field(min_length=1, max_length=120, examples=["Moving to Lekki"])


class Deleted(BaseModel):
    deleted: int = Field(description="How many chats were deleted.", examples=[4])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Start a new chat",
    operation_id="create_session",
    response_model=sessions.SessionInfo,
    responses={401: COMMON_ERRORS[401]},
    description="Returns a `session_id`. Send messages to it; to continue an old chat "
    "later, send to its `session_id` again (see `GET /v1/sessions`)." + SCOPE_NOTE,
)
async def create_session(request: Request, principal: CurrentPrincipal) -> sessions.SessionInfo:
    return await sessions.create(request.app.state.session_factory, principal)


@router.get(
    "",
    summary="My chats",
    operation_id="list_sessions",
    response_model=list[sessions.SessionSummary],
    responses={401: COMMON_ERRORS[401], 422: COMMON_ERRORS[422]},
    description="This user's chats in this app, most recently used first, for the app's "
    "chat list. Each has a title taken from its first message (or as renamed)." + SCOPE_NOTE,
)
async def list_sessions(
    request: Request,
    principal: CurrentPrincipal,
    limit: int = Query(50, ge=1, le=200, description="How many chats to return."),
) -> list[sessions.SessionSummary]:
    return await sessions.chats(request.app.state.session_factory, principal, limit)


@router.post(
    "/{session_id}/messages",
    summary="Send a message; the assistant answers and prepares any actions",
    operation_id="send_message",
    response_model=AssistantReply,
    responses={
        401: COMMON_ERRORS[401],
        404: NOT_FOUND,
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
    must confirm; the assistant never completes them on its own.

    Before answering, the assistant looks up the app's knowledge base and what this user
    said in their **earlier chats in this app** (for example an address they gave last
    week), and lists what it used in `sources`. Live facts (fares, balances, bookings)
    always come from the app itself."""
    turn = await sessions.send_message(
        request.app.state.session_factory,
        request.app.state.assistant,
        principal,
        session_id,
        body.message,
    )
    return AssistantReply(
        session_id=session_id,
        reply=turn.reply,
        tool_calls=turn.tool_calls,
        cards=turn.cards,
        sources=turn.sources,
    )


@router.get(
    "/{session_id}/messages",
    summary="The chat so far",
    operation_id="list_messages",
    response_model=list[sessions.ChatMessage],
    responses={401: COMMON_ERRORS[401], 404: NOT_FOUND, 422: COMMON_ERRORS[422]},
    description="What the user and the assistant said, oldest first, to show when the "
    "user reopens an old chat.",
)
async def list_messages(
    request: Request, principal: CurrentPrincipal, session_id: str = SessionId
) -> list[sessions.ChatMessage]:
    return await sessions.messages(request.app.state.session_factory, principal, session_id)


@router.patch(
    "/{session_id}",
    summary="Rename a chat",
    operation_id="rename_session",
    response_model=sessions.SessionSummary,
    responses={401: COMMON_ERRORS[401], 404: NOT_FOUND, 422: COMMON_ERRORS[422]},
)
async def rename_session(
    request: Request, principal: CurrentPrincipal, body: ChatTitle, session_id: str = SessionId
) -> sessions.SessionSummary:
    return await sessions.rename(
        request.app.state.session_factory, principal, session_id, body.title
    )


@router.delete(
    "/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a chat",
    operation_id="delete_session",
    responses={401: COMMON_ERRORS[401], 404: NOT_FOUND},
    description="Deletes the chat and all its messages for good. The assistant can no "
    "longer recall anything from it. Confirmation cards and completed actions (bookings, "
    "complaints) are not affected.",
)
async def delete_session(
    request: Request, principal: CurrentPrincipal, session_id: str = SessionId
) -> Response:
    await sessions.delete_chat(request.app.state.session_factory, principal, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "",
    summary="Delete all my chats",
    operation_id="delete_all_sessions",
    response_model=Deleted,
    responses={401: COMMON_ERRORS[401]},
    description="Deletes every chat of this user in this app (chats in other apps stay). "
    "The assistant can no longer recall any of them.",
)
async def delete_all_sessions(request: Request, principal: CurrentPrincipal) -> Deleted:
    return Deleted(
        deleted=await sessions.delete_all_chats(request.app.state.session_factory, principal)
    )
