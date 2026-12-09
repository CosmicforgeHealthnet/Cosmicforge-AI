"""Assistant sessions: one user's conversation with the assistant in one product.

A session belongs to exactly one product and account; every lookup filters on
both, so one user's conversation is never visible to another (principle 4).
History is kept so follow-ups ("cancel that one") work. Logs carry ids only.
"""

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.core import intelligence
from cosmicforge_ai.gateway.sessions.models import MessageRow, SessionRow
from cosmicforge_ai.models.gateway import AllRoutesFailed, Message, ToolCall
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)

# How much stored history is loaded per turn (the model sees a trimmed part of it).
HISTORY_LIMIT = 200
# A turn that crashed without releasing its session frees it after this long.
BUSY_TIMEOUT = timedelta(minutes=5)

Db = async_sessionmaker[AsyncSession]


class SessionInfo(BaseModel):
    session_id: str
    created_at: datetime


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


async def send_message(
    db: Db,
    assistant: intelligence.Assistant | None,
    principal: ProductPrincipal,
    session_id: str,
    text: str,
) -> intelligence.Turn:
    if assistant is None:
        raise PlatformError(
            "ASSISTANT_NOT_CONFIGURED",
            "The assistant is not set up yet. Please try again later.",
            status=503,
        )
    await _claim(db, principal, session_id)
    try:
        history = await _history(db, session_id)
        try:
            turn = await intelligence.respond(assistant, db, principal, history, text)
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
        logger.info(
            "assistant turn: session=%s route=%s tools=%s cards=%d",
            session_id,
            turn.route,
            ",".join(f"{r.tool}:{r.status}" for r in turn.tool_calls) or "-",
            len(turn.cards),
        )
        return turn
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
    async with db() as session, session.begin():
        session.add_all(
            MessageRow(
                session_id=session_id,
                role=m.role,
                content=m.content,
                tool_calls=(
                    [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in m.tool_calls]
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


def _message(row: MessageRow) -> Message:
    return Message(
        role=row.role,  # type: ignore[arg-type]  # only ever written from Message.role
        content=row.content,
        tool_calls=tuple(ToolCall(**c) for c in row.tool_calls or []),
        tool_call_id=row.tool_call_id,
    )
