"""/v1/sessions: chats with the assistant, like a chat app.

Start a new chat, continue an old one, list, rename and delete chats. Every chat
belongs to one user in one app. No business logic here: routes check who is
calling and call ``gateway/sessions``.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from cosmicforge_ai.core.intelligence import ToolCallRecord
from cosmicforge_ai.core.intelligence.grounding import SourceRef
from cosmicforge_ai.gateway import sessions
from cosmicforge_ai.gateway.api.dependencies import CurrentPrincipal
from cosmicforge_ai.gateway.api.errors import COMMON_ERRORS
from cosmicforge_ai.gateway.api.idempotency import IdempotencyKey, run_once
from cosmicforge_ai.gateway.api.streaming import (
    EventStreamResponse,
    event_stream,
    sse_example,
    wants_json,
)
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.errors import ErrorResponse, PlatformError
from cosmicforge_ai.tools import idempotency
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
    turn_id: str = Field(description="This answer; its stream events carry the same id.")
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
async def create_session(
    request: Request, principal: CurrentPrincipal, idempotency_key: IdempotencyKey = None
) -> sessions.SessionInfo | JSONResponse:
    async def run() -> sessions.SessionInfo:
        return await sessions.create(request.app.state.session_factory, principal)

    return await run_once(request, principal, idempotency_key, 201, run)  # type: ignore[return-value]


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
        **sse_example(
            "id: 42",
            "event: message.started",
            'data: {"seq":42,"type":"message.started","turn_id":"t…","data":{…}, …}',
            "",
            "id: 43",
            "event: message.delta",
            'data: {"seq":43,"type":"message.delta","data":{"text":"That is ₦3,000 "}, …}',
            "",
            "id: 44",
            "event: confirmation.required",
            'data: {"seq":44,"type":"confirmation.required","data":{"card_id":"…", …}, …}',
            "",
            "id: 45",
            "event: message.completed",
            'data: {"seq":45,"type":"message.completed","data":{"reply":"…","cards":[…]}, …}',
        ),
        401: COMMON_ERRORS[401],
        404: NOT_FOUND,
        409: {
            "model": ErrorResponse,
            "description": "`SESSION_BUSY`: the previous message is still being answered.",
        },
        422: COMMON_ERRORS[422],
        429: {
            "model": ErrorResponse,
            "description": "`PRODUCT_BUDGET_REACHED`: this app has used today's AI budget; "
            "the assistant works again tomorrow (Lagos time).",
        },
        503: {
            "model": ErrorResponse,
            "description": "`ASSISTANT_NOT_CONFIGURED` (no model route set up) or "
            "`ASSISTANT_UNAVAILABLE` (every model route failed). Nothing was saved; "
            "the user can send the message again.",
        },
    },
)
async def send_message(
    request: Request,
    principal: CurrentPrincipal,
    body: SendMessage,
    session_id: str = SessionId,
    idempotency_key: IdempotencyKey = None,
) -> AssistantReply | JSONResponse | StreamingResponse:
    """One message can ask for anything the user's app supports. Reads are answered
    straight away. Bookings, cancellations and reports come back as **cards** the user
    must confirm; the assistant never completes them on its own.

    **Streams by default** (Server-Sent Events): `message.started`, `tool.started` /
    `tool.completed`, `message.delta` (text as it is written), `confirmation.required`,
    then `message.completed` with the whole reply (or `error`), and the response ends. The
    answer is produced in the background: if the connection drops, it still finishes;
    reconnect with `GET /v1/sessions/{session_id}/stream` and `Last-Event-ID` to get what
    was missed. Send `Accept: application/json` to get the whole reply as JSON instead.

    Before answering, the assistant looks up the app's knowledge base and what this user
    said in their **earlier chats in this app**, and lists what it used in `sources`. Live
    facts (fares, balances, bookings) always come from the app itself.

    Send an `Idempotency-Key`: if the same request is sent again (for example the app
    wasn't sure it arrived), the first answer is returned or replayed instead of asking
    the assistant twice."""
    if wants_json(request):
        return await run_once(  # type: ignore[return-value]
            request,
            principal,
            idempotency_key,
            200,
            lambda: _answer(request, principal, body, session_id),
        )
    return event_stream(await _stream_answer(request, principal, body, session_id, idempotency_key))


async def _answer(
    request: Request, principal: ProductPrincipal, body: SendMessage, session_id: str
) -> AssistantReply:
    state = request.app.state
    started = await sessions.start_turn(
        state.session_factory,
        state.assistant,
        principal,
        session_id,
        body.message,
        log=state.event_log,
        tasks=state.turn_tasks,
    )
    turn = await started.done
    return AssistantReply(**sessions.turn_payload(session_id, started.turn_id, turn))


async def _stream_answer(
    request: Request,
    principal: ProductPrincipal,
    body: SendMessage,
    session_id: str,
    key: str | None,
) -> AsyncIterator[str]:
    """Start the answer (or find the one this Idempotency-Key already started) and
    stream its events from its first one."""
    state = request.app.state
    db, log = state.session_factory, state.event_log
    if key is not None:
        fingerprint = idempotency.request_hash("POST", request.url.path, await request.body())
        replay = await idempotency.begin(db, principal, key, fingerprint)
        if replay is not None:
            turn_id = str((replay.body or {}).get("turn_id") or "")
            first = await log.first_of_turn(session_id, turn_id) if turn_id else None
            if first is None:
                raise PlatformError(
                    "REPLAY_UNAVAILABLE",
                    "That answer is no longer available to replay. Open the chat instead.",
                    status=410,
                )
            return log.follow(session_id, first - 1, turn_id=turn_id)
    try:
        started = await sessions.start_turn(
            db,
            state.assistant,
            principal,
            session_id,
            body.message,
            log=log,
            tasks=state.turn_tasks,
        )
    except BaseException:
        if key is not None:
            await idempotency.abandon(db, principal, key)
        raise
    if key is not None:
        await idempotency.finish(
            db, principal, key, 202, {"session_id": session_id, "turn_id": started.turn_id}
        )
    return log.follow(session_id, (started.first_seq or 1) - 1, turn_id=started.turn_id)


@router.get(
    "/{session_id}/stream",
    summary="Live events of a chat, with replay",
    operation_id="stream_session",
    response_class=EventStreamResponse,
    responses={
        **sse_example(
            "id: 43",
            "event: workflow.progress",
            'data: {"seq":43,"type":"workflow.progress","data":{"state":"executing",'
            '"message":"Doing it now…"}, …}',
            "",
            ": heartbeat",
        ),
        401: COMMON_ERRORS[401],
        404: NOT_FOUND,
    },
)
async def stream(
    request: Request,
    principal: CurrentPrincipal,
    session_id: str = SessionId,
    last_event_id: Annotated[
        int | None,
        Header(
            alias="Last-Event-ID",
            description="The `id` of the last event the app received. Everything after it "
            "is sent first (events are kept 24 hours), then new ones as they happen.",
        ),
    ] = None,
    after: Annotated[
        int | None,
        Query(ge=0, description="Same as `Last-Event-ID`, for clients that can't set headers."),
    ] = None,
    follow: Annotated[
        bool,
        Query(description="`false`: send what is stored after the given id, then end."),
    ] = True,
) -> StreamingResponse:
    """Keep this open while the chat is on screen. It carries everything that happens in
    the chat: answers (also those sent from another device), **progress of confirmed
    actions** (`workflow.progress`, `workflow.completed` with the reference,
    `workflow.failed`, `confirmation.expired`) and `safety.notice`. A `: heartbeat` comment
    every 15 seconds keeps it open.

    Every event has `id` = its sequence number in the chat (no gaps). After a dropped
    connection, reconnect with `Last-Event-ID`: only what was missed is sent. This only
    reads what happened: reconnecting never runs an action again."""
    db, log = request.app.state.session_factory, request.app.state.event_log
    await sessions.ensure_owned(db, principal, session_id)
    since = last_event_id if last_event_id is not None else (after or 0)
    return event_stream(log.follow(session_id, since, keep_open=follow))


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
