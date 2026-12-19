"""(C07/C09) Which products are connected: their status (the kill switch) and the
public keys their backends sign service assertions with.

Reviewed settings come from ``configs/products/*.yaml`` (``config``); what changes at
runtime lives in the ``products`` and ``product_keys`` tables, used only through the
functions here. Every change is logged with identifiers (product, kid, who, why).

    uv run python -m cosmicforge_ai.products.registry --help
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.products.registry.models import ProductKeyRow, ProductRow

logger = logging.getLogger(__name__)

Db = async_sessionmaker[AsyncSession]


class ProductStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"


class KeyStatus(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"


@dataclass(frozen=True)
class ProductState:
    id: str
    status: ProductStatus
    reason: str | None
    changed_by: str | None
    changed_at: datetime


@dataclass(frozen=True)
class ProductKey:
    product_id: str
    kid: str
    public_key: Ed25519PublicKey
    status: KeyStatus
    created_at: datetime


class RegistryError(ValueError):
    pass


def parse_public_key(pem: str) -> Ed25519PublicKey:
    """An Ed25519 public key in PEM form. A private key is refused outright: products
    keep theirs and send only the public half."""
    if "PRIVATE KEY" in pem:
        raise RegistryError("This is a private key. Send only the public key.")
    try:
        key = load_pem_public_key(pem.encode())
    except ValueError as exc:
        raise RegistryError("Not a valid PEM public key.") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise RegistryError("Only Ed25519 public keys are accepted.")
    return key


# ─── reads ────────────────────────────────────────────────────────────────────


async def get_state(db: Db, product_id: str) -> ProductState | None:
    async with db() as session:
        row = await session.get(ProductRow, product_id)
    return _state(row) if row else None


async def list_states(db: Db) -> list[ProductState]:
    async with db() as session:
        rows = (await session.scalars(select(ProductRow).order_by(ProductRow.id))).all()
    return [_state(row) for row in rows]


async def find_active_key(db: Db, product_id: str, kid: str) -> ProductKey | None:
    async with db() as session:
        row = await session.get(ProductKeyRow, (product_id, kid))
    if row is None or row.status != KeyStatus.ACTIVE:
        return None
    return _key(row)


async def list_keys(db: Db, product_id: str) -> list[ProductKey]:
    async with db() as session:
        rows = (
            await session.scalars(
                select(ProductKeyRow)
                .where(ProductKeyRow.product_id == product_id)
                .order_by(ProductKeyRow.created_at)
            )
        ).all()
    return [_key(row) for row in rows]


# ─── changes ──────────────────────────────────────────────────────────────────


async def add_product(db: Db, product_id: str, *, by: str) -> ProductState:
    """New products start PAUSED: someone resumes them deliberately once they are ready."""
    async with db.begin() as session:
        if await session.get(ProductRow, product_id):
            raise RegistryError(f"Product {product_id!r} is already registered.")
        row = ProductRow(
            id=product_id,
            status=ProductStatus.PAUSED,
            status_reason="new product",
            status_changed_by=by,
            status_changed_at=_now(),
        )
        session.add(row)
    logger.info("product added: product=%s by=%s status=paused", product_id, by)
    return _state(row)


async def set_status(
    db: Db, product_id: str, status: ProductStatus, *, by: str, reason: str | None = None
) -> ProductState:
    async with db.begin() as session:
        row = await session.get(ProductRow, product_id)
        if row is None:
            raise RegistryError(f"Product {product_id!r} is not registered.")
        row.status = status
        row.status_reason = reason
        row.status_changed_by = by
        row.status_changed_at = _now()
    logger.info("product status: product=%s status=%s by=%s", product_id, status.value, by)
    return _state(row)


async def add_key(db: Db, product_id: str, kid: str, pem: str, *, by: str) -> ProductKey:
    parse_public_key(pem)
    if not kid or len(kid) > 64:
        raise RegistryError("The key id (kid) must be 1 to 64 characters.")
    async with db.begin() as session:
        if await session.get(ProductRow, product_id) is None:
            raise RegistryError(f"Product {product_id!r} is not registered.")
        if await session.get(ProductKeyRow, (product_id, kid)):
            raise RegistryError(f"Key {kid!r} already exists for {product_id!r}; use a new kid.")
        row = ProductKeyRow(
            product_id=product_id,
            kid=kid,
            public_key=pem.strip() + "\n",
            status=KeyStatus.ACTIVE,
            created_by=by,
            created_at=_now(),
        )
        session.add(row)
    logger.info("product key added: product=%s kid=%s by=%s", product_id, kid, by)
    return _key(row)


async def revoke_key(db: Db, product_id: str, kid: str, *, by: str) -> None:
    async with db.begin() as session:
        result = await session.execute(
            update(ProductKeyRow)
            .where(
                ProductKeyRow.product_id == product_id,
                ProductKeyRow.kid == kid,
                ProductKeyRow.status == KeyStatus.ACTIVE,
            )
            .values(status=KeyStatus.REVOKED, revoked_by=by, revoked_at=_now())
        )
    if getattr(result, "rowcount", 0) == 0:
        raise RegistryError(f"No active key {kid!r} for {product_id!r}.")
    logger.info("product key revoked: product=%s kid=%s by=%s", product_id, kid, by)


# ─── helpers ──────────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(UTC)


def _state(row: ProductRow) -> ProductState:
    return ProductState(
        id=row.id,
        status=ProductStatus(row.status),
        reason=row.status_reason,
        changed_by=row.status_changed_by,
        changed_at=row.status_changed_at,
    )


def _key(row: ProductKeyRow) -> ProductKey:
    return ProductKey(
        product_id=row.product_id,
        kid=row.kid,
        public_key=parse_public_key(row.public_key),
        status=KeyStatus(row.status),
        created_at=row.created_at,
    )
