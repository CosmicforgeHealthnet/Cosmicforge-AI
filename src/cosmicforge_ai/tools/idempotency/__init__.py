"""(C08) Single owner of idempotency: the same request never has its effect twice.

**Outbound** (us → a product). Every confirmed write carries ``Idempotency-Key`` = the
id of the confirmation card that approved it (``outbound_key``), so a product receiving
it twice applies it once. Products must honour it (capability 1).

**Inbound** (an app → us). Apps may send an ``Idempotency-Key`` header on requests that
create something (a chat, a message). The first request with a key runs and its
response is kept for 24 hours; a repeat with the same key and the same body gets that
response again instead of running twice. A repeat with a different body is refused
(``422 IDEMPOTENCY_KEY_REUSED``); one that arrives while the first is still running gets
``409 REQUEST_IN_PROGRESS``. Keys are scoped to one user in one product. Failed requests
are not kept, so they can be retried with the same key.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.tools.idempotency.models import IdempotencyKeyRow

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
KEEP_FOR = timedelta(hours=24)
MAX_KEY_LENGTH = 200

Db = async_sessionmaker[AsyncSession]


def outbound_key(card_id: str) -> str:
    """The key sent to a product with a confirmed write: the approving card's id."""
    return card_id


def request_hash(method: str, path: str, body: bytes) -> str:
    return hashlib.sha256(b"\n".join([method.encode(), path.encode(), body])).hexdigest()


@dataclass(frozen=True)
class Replay:
    status_code: int
    body: Any


async def begin(db: Db, principal: ProductPrincipal, key: str, fingerprint: str) -> Replay | None:
    """Claim ``key`` for this request. None = go ahead (and call ``finish`` or
    ``abandon``); a ``Replay`` = this request already ran, answer with its response."""
    if not key or len(key) > MAX_KEY_LENGTH or not key.isprintable():
        raise PlatformError(
            "INVALID_IDEMPOTENCY_KEY",
            f"The Idempotency-Key must be 1 to {MAX_KEY_LENGTH} printable characters.",
            status=422,
        )
    now = datetime.now(UTC)
    owner = (
        IdempotencyKeyRow.product == principal.product,
        IdempotencyKeyRow.account_id == principal.account_id,
        IdempotencyKeyRow.key == key,
    )
    async with db.begin() as session:
        await session.execute(
            delete(IdempotencyKeyRow).where(*owner, IdempotencyKeyRow.expires_at <= now)
        )
        claimed = await session.scalar(
            insert(IdempotencyKeyRow)
            .values(
                product=principal.product,
                account_id=principal.account_id,
                key=key,
                request_hash=fingerprint,
                state="in_progress",
                created_at=now,
                expires_at=now + KEEP_FOR,
            )
            .on_conflict_do_nothing()
            .returning(IdempotencyKeyRow.key)
        )
        if claimed:
            return None
        row = await session.scalar(select(IdempotencyKeyRow).where(*owner))
    if row is None:  # removed in between; treat as new
        return await begin(db, principal, key, fingerprint)
    if row.request_hash != fingerprint:
        raise PlatformError(
            "IDEMPOTENCY_KEY_REUSED",
            "This Idempotency-Key was already used for a different request.",
            status=422,
        )
    if row.state != "done" or row.status_code is None:
        raise PlatformError(
            "REQUEST_IN_PROGRESS",
            "The same request is still being processed. Please wait for it.",
            status=409,
        )
    return Replay(row.status_code, row.response)


async def finish(
    db: Db, principal: ProductPrincipal, key: str, status_code: int, body: Any
) -> None:
    async with db.begin() as session:
        await session.execute(
            update(IdempotencyKeyRow)
            .where(
                IdempotencyKeyRow.product == principal.product,
                IdempotencyKeyRow.account_id == principal.account_id,
                IdempotencyKeyRow.key == key,
            )
            .values(state="done", status_code=status_code, response=body)
        )


async def abandon(db: Db, principal: ProductPrincipal, key: str) -> None:
    """The request failed: forget the key so the app can retry with it."""
    async with db.begin() as session:
        await session.execute(
            delete(IdempotencyKeyRow).where(
                IdempotencyKeyRow.product == principal.product,
                IdempotencyKeyRow.account_id == principal.account_id,
                IdempotencyKeyRow.key == key,
                IdempotencyKeyRow.state == "in_progress",
            )
        )


async def remove_expired(db: Db) -> int:
    async with db.begin() as session:
        result = await session.execute(
            delete(IdempotencyKeyRow).where(IdempotencyKeyRow.expires_at <= datetime.now(UTC))
        )
    return int(getattr(result, "rowcount", 0) or 0)
