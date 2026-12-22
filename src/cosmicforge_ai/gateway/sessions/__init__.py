"""Assistant sessions (chats): one user's conversations with the assistant in one product.

A session belongs to exactly one product and account; every lookup filters on
both, so one user's chats are never visible to another, and chats in one product
never inform another (principle 4). Every message is kept, like a chat app:
users can list, rename and delete their chats, start new ones or continue old
ones, and the assistant recalls what they said in earlier chats
(``search_history``). Deleting a chat removes it from that recall at once.
Logs carry ids only.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai import policy
from cosmicforge_ai.core import intelligence
from cosmicforge_ai.core.intelligence.grounding import PastMessage
from cosmicforge_ai.gateway.sessions.models import MessageRow, SessionRow
from cosmicforge_ai.gateway.streaming import EventLog
from cosmicforge_ai.gateway.streaming.turns import TurnRecorder
from cosmicforge_ai.knowledge.search_terms import tsquery
from cosmicforge_ai.models.gateway import AllRoutesFailed, Message, ToolCall
from cosmicforge_ai.models.registry import policy as model_policy
from cosmicforge_ai.models.usage import usage_context
from cosmicforge_ai.policy import DataClass, Use
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)

# How much stored history is loaded per turn (the model sees a trimmed part of it).
HISTORY_LIMIT = 200
# A turn that crashed without releasing its session frees it after this long.
BUSY_TIMEOUT = timedelta(minutes=5)
TITLE_CHARS = 60
UNTITLED = "New chat"
# Conversations in these products are health data: kept for the chat itself, but never
# recalled into other chats (AGENTS.md principle 5).
CONVERSATION_CLASS = {"healthnet": DataClass.HEALTH}

Db = async_sessionmaker[AsyncSession]


class SessionInfo(BaseModel):
    session_id: str
    created_at: datetime


class SessionSummary(BaseModel):
    session_id: str
    title: str = Field(
        description="From the first message, or as renamed. `New chat` until the first message.",
        examples=["How much to move a fridge from Ikeja City Mall to Lekki?"],
    )
    created_at: datetime
    last_message_at: datetime | None = Field(
        description="When the last message was answered; null for an empty chat."
    )


class ChatMessage(BaseModel):
    role: str  # "user" or "assistant"
    content: str
    created_at: datetime


async def create(db: Db, principal: ProductPrincipal) -> SessionInfo:
    row = SessionRow(
        id=str(uuid4()),
        product=principal.product,
        account_id=principal.account_id,
        created_at=datetime.now(UTC),
    )
    async with db() as session, session.begin():
        session.add(row)
    return SessionInfo(session_id=row.id, created_at=row.created_at)


async def chats(db: Db, principal: ProductPrincipal, limit: int = 50) -> list[SessionSummary]:
    """This user's chats in this product, most recently used first."""
    async with db() as session:
        rows = await session.scalars(
            select(SessionRow)
            .where(*_mine(principal))
            .order_by(
                func.coalesce(SessionRow.last_message_at, SessionRow.created_at).desc(),
                SessionRow.id,
            )
            .limit(limit)
        )
        return [_summary(row) for row in rows]


async def rename(
    db: Db, principal: ProductPrincipal, session_id: str, title: str
) -> SessionSummary:
    title = " ".join(title.split())[:120]
    async with db() as session, session.begin():
        row = await session.scalar(
            update(SessionRow)
            .where(*_mine(principal), SessionRow.id == session_id)
            .values(title=title)
            .returning(SessionRow)
        )
        if row is None:
            raise _not_found()
        return _summary(row)


async def delete_chat(db: Db, principal: ProductPrincipal, session_id: str) -> None:
    """Deletes the chat and every message in it; the assistant can no longer recall it."""
    async with db() as session, session.begin():
        result = await session.execute(
            delete(SessionRow)
            .where(*_mine(principal), SessionRow.id == session_id)
            .returning(SessionRow.id)
        )
        if result.first() is None:
            raise _not_found()
    logger.info("chat deleted: product=%s session=%s", principal.product, session_id)


async def delete_all_chats(db: Db, principal: ProductPrincipal) -> int:
    async with db() as session, session.begin():
        result = await session.execute(
            delete(SessionRow).where(*_mine(principal)).returning(SessionRow.id)
        )
        deleted = len(result.all())
    logger.info("chats deleted: product=%s count=%d", principal.product, deleted)
    return deleted


def recall_allowed(product: str) -> bool:
    data_class = CONVERSATION_CLASS.get(product, DataClass.PERSONAL_OPERATIONAL)
    return policy.allowed(data_class, Use.CHAT_RECALL)


async def search_history(
    db: Db,
    principal: ProductPrincipal,
    text: str,
    exclude_session: str | None,
    limit: int,
) -> list[PastMessage]:
    """What this user said in their other chats in this product that matches ``text``,
    each with the assistant's answer, best match first."""
    words = tsquery(text)
    if limit <= 0 or not words or not recall_allowed(principal.product):
        return []
    query = func.to_tsquery("simple", words)
    filters = [
        *_mine(principal),
        MessageRow.role == "user",
        MessageRow.terms.op("@@")(query),
    ]
    if exclude_session:
        filters.append(SessionRow.id != exclude_session)
    async with db() as session:
        hits = (
            await session.execute(
                select(MessageRow, SessionRow.title)
                .join(SessionRow, SessionRow.id == MessageRow.session_id)
                .where(*filters)
                .order_by(func.ts_rank_cd(MessageRow.terms, query).desc(), MessageRow.id.desc())
                .limit(limit)
            )
        ).all()
        found: list[PastMessage] = []
        for message, title in hits:
            replied = await session.scalar(
                select(MessageRow.content)
                .where(
                    MessageRow.session_id == message.session_id,
                    MessageRow.id > message.id,
                    MessageRow.role == "assistant",
                    MessageRow.content.is_not(None),
                    MessageRow.content != "",
                )
                .order_by(MessageRow.id)
                .limit(1)
            )
            found.append(
                PastMessage(
                    session_id=message.session_id,
                    title=title or UNTITLED,
                    at=message.created_at,
                    said=message.content or "",
                    replied=replied,
                )
            )
    return found


async def messages(db: Db, principal: ProductPrincipal, session_id: str) -> list[ChatMessage]:
    """What the user and assistant said, without tool traffic."""
    async with db() as session:
        await _owned(session, principal, session_id)
        rows = await session.scalars(
            select(MessageRow)
            .where(MessageRow.session_id == session_id, MessageRow.role.in_(("user", "assistant")))
            .order_by(MessageRow.id)
        )
        return [
            ChatMessage(role=r.role, content=r.content, created_at=r.created_at)
            for r in rows
            if r.content
        ]


@dataclass(frozen=True)
class StartedTurn:
    """An answer being produced in the background."""

    turn_id: str
    first_seq: int | None  # its first stream event (message.started)
    done: "asyncio.Task[intelligence.Turn]"


async def ensure_owned(db: Db, principal: ProductPrincipal, session_id: str) -> None:
    async with db() as session:
        await _owned(session, principal, session_id)


def turn_payload(session_id: str, turn_id: str, turn: intelligence.Turn) -> dict[str, Any]:
    """The finished answer: what ``message.completed`` carries and the JSON reply holds."""
    return {
        "session_id": session_id,
        "turn_id": turn_id,
        "reply": turn.reply,
        "tool_calls": [r.model_dump(mode="json") for r in turn.tool_calls],
        "cards": [c.model_dump(mode="json") for c in turn.cards],
        "sources": [s.model_dump(mode="json") for s in turn.sources],
    }


async def start_turn(
    db: Db,
    assistant: intelligence.Assistant | None,
    principal: ProductPrincipal,
    session_id: str,
    text: str,
    *,
    log: EventLog | None = None,
    tasks: set["asyncio.Task[intelligence.Turn]"] | None = None,
) -> StartedTurn:
    """Claim the chat and start answering in the background. The answer carries on even
    if the caller disconnects; its progress is recorded as stream events."""
    if assistant is None:
        raise PlatformError(
            "ASSISTANT_NOT_CONFIGURED",
            "The assistant is not set up yet. Please try again later.",
            status=503,
        )
    # A product over today's budget gets 429 before anything starts (spec 14.6).
    await model_policy.current().ensure_product_budget(principal.product)
    await _claim(db, principal, session_id)
    turn_id = str(uuid4())
    recorder = TurnRecorder(log, session_id, turn_id) if log is not None else None
    try:
        if recorder is not None:
            await recorder.started(text)
    except BaseException:
        await _release(db, session_id)
        raise
    task = asyncio.create_task(
        _run_turn(db, assistant, principal, session_id, turn_id, text, recorder),
        name=f"turn-{turn_id}",
    )
    if tasks is not None:
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    return StartedTurn(turn_id, recorder.first_seq if recorder else None, task)


async def send_message(
    db: Db,
    assistant: intelligence.Assistant | None,
    principal: ProductPrincipal,
    session_id: str,
    text: str,
    *,
    log: EventLog | None = None,
    tasks: set["asyncio.Task[intelligence.Turn]"] | None = None,
) -> intelligence.Turn:
    """Answer and wait for the whole reply (the non-streaming way)."""
    started = await start_turn(db, assistant, principal, session_id, text, log=log, tasks=tasks)
    return await started.done


async def _run_turn(
    db: Db,
    assistant: intelligence.Assistant,
    principal: ProductPrincipal,
    session_id: str,
    turn_id: str,
    text: str,
    recorder: TurnRecorder | None,
) -> intelligence.Turn:
    try:
        history = await _history(db, session_id)
        try:
            with usage_context(
                purpose="chat",
                product=principal.product,
                tenant=principal.tenant,
                account_id=principal.account_id,
                session_id=session_id,
                turn_id=turn_id,
                data_class=CONVERSATION_CLASS.get(
                    principal.product, DataClass.PERSONAL_OPERATIONAL
                ),
            ):
                turn = await intelligence.respond(
                    assistant, db, principal, history, text, session_id, events=recorder
                )
        except AllRoutesFailed as exc:
            logger.error(
                "all model routes failed: session=%s routes=%s",
                session_id,
                ",".join(e.route for e in exc.errors) or "none",
            )
            raise PlatformError(
                "ASSISTANT_UNAVAILABLE",
                "The assistant is unavailable right now. Please try again shortly.",
                status=503,
            ) from exc
        await _save(db, session_id, turn.messages)
        if recorder is not None:
            await recorder.completed(turn_payload(session_id, turn_id, turn))
        logger.info(
            "assistant turn: session=%s turn=%s route=%s tools=%s cards=%d",
            session_id,
            turn_id,
            turn.route,
            ",".join(f"{r.tool}:{r.status}" for r in turn.tool_calls) or "-",
            len(turn.cards),
        )
        return turn
    except PlatformError as exc:
        if recorder is not None:
            await recorder.error(exc.code, exc.message)
        raise
    except Exception:
        logger.exception("assistant turn failed: session=%s turn=%s", session_id, turn_id)
        if recorder is not None:
            await recorder.error("INTERNAL", "Something went wrong. Please try again.")
        raise
    finally:
        await _release(db, session_id)


# ─── helpers ──────────────────────────────────────────────────────────────────


async def _owned(session: AsyncSession, principal: ProductPrincipal, session_id: str) -> SessionRow:
    row = await session.scalar(
        select(SessionRow).where(
            SessionRow.id == session_id,
            SessionRow.product == principal.product,
            SessionRow.account_id == principal.account_id,
        )
    )
    if row is None:
        raise PlatformError(
            "SESSION_NOT_FOUND", "This conversation could not be found.", status=404
        )
    return row


async def _claim(db: Db, principal: ProductPrincipal, session_id: str) -> None:
    now = datetime.now(UTC)
    async with db() as session, session.begin():
        claimed = await session.scalar(
            update(SessionRow)
            .where(
                SessionRow.id == session_id,
                SessionRow.product == principal.product,
                SessionRow.account_id == principal.account_id,
                or_(SessionRow.busy_until.is_(None), SessionRow.busy_until < now),
            )
            .values(busy_until=now + BUSY_TIMEOUT)
            .returning(SessionRow.id)
        )
        if claimed is None:
            await _owned(session, principal, session_id)  # 404 if not this user's
            raise PlatformError(
                "SESSION_BUSY",
                "I'm still answering your last message. Please wait a moment.",
                status=409,
            )


async def _release(db: Db, session_id: str) -> None:
    async with db() as session, session.begin():
        await session.execute(
            update(SessionRow).where(SessionRow.id == session_id).values(busy_until=None)
        )


async def _history(db: Db, session_id: str) -> list[Message]:
    async with db() as session:
        rows = list(
            await session.scalars(
                select(MessageRow)
                .where(MessageRow.session_id == session_id)
                .order_by(MessageRow.id.desc())
                .limit(HISTORY_LIMIT)
            )
        )
    return [_message(row) for row in reversed(rows)]


async def _save(db: Db, session_id: str, new: list[Message]) -> None:
    first_said = next((m.content for m in new if m.role == "user" and m.content), None)
    try:
        async with db() as session, session.begin():
            session.add_all(
                MessageRow(
                    session_id=session_id,
                    role=m.role,
                    content=m.content,
                    tool_calls=(
                        [
                            {"id": c.id, "name": c.name, "arguments": c.arguments}
                            for c in m.tool_calls
                        ]
                        or None
                    ),
                    tool_call_id=m.tool_call_id,
                )
                for m in new
            )
            await session.execute(
                update(SessionRow)
                .where(SessionRow.id == session_id)
                .values(last_message_at=datetime.now(UTC))
            )
            if first_said:
                await session.execute(
                    update(SessionRow)
                    .where(SessionRow.id == session_id, SessionRow.title.is_(None))
                    .values(title=title_from(first_said))
                )
    except IntegrityError:
        # The user deleted this chat while it was being answered: nothing to keep.
        logger.info("chat deleted during a turn: session=%s", session_id)


def title_from(text: str) -> str:
    """A chat's title from its first message: the first line, cut at a word."""
    line = " ".join(text.strip().splitlines()[0].split()) if text.strip() else ""
    if len(line) <= TITLE_CHARS:
        return line or UNTITLED
    cut = line[:TITLE_CHARS].rsplit(" ", 1)[0]
    return (cut or line[:TITLE_CHARS]) + "…"


def _mine(principal: ProductPrincipal) -> tuple[ColumnElement[bool], ...]:
    return (
        SessionRow.product == principal.product,
        SessionRow.account_id == principal.account_id,
    )


def _summary(row: SessionRow) -> SessionSummary:
    return SessionSummary(
        session_id=row.id,
        title=row.title or UNTITLED,
        created_at=row.created_at,
        last_message_at=row.last_message_at,
    )


def _not_found() -> PlatformError:
    return PlatformError("SESSION_NOT_FOUND", "This conversation could not be found.", status=404)


def _message(row: MessageRow) -> Message:
    return Message(
        role=row.role,  # type: ignore[arg-type]  # only ever written from Message.role
        content=row.content,
        tool_calls=tuple(ToolCall(**c) for c in row.tool_calls or []),
        tool_call_id=row.tool_call_id,
    )
