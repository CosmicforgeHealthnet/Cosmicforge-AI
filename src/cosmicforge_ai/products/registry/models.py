"""Registered products and their public keys. Owned by ``products/registry``; other
modules use its functions, never these tables."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from cosmicforge_ai.database.base import Base


class ProductRow(Base):
    __tablename__ = "products"
    __table_args__ = (CheckConstraint("status IN ('active', 'paused')", name="status"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    # "active" or "paused". Paused = the product's kill switch is on.
    status: Mapped[str] = mapped_column(String(20))
    status_reason: Mapped[str | None] = mapped_column(String(200))
    status_changed_by: Mapped[str | None] = mapped_column(String(100))
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProductKeyRow(Base):
    """A product's PUBLIC key, used to check the service assertions its backend signs.
    The private key never leaves the product."""

    __tablename__ = "product_keys"
    __table_args__ = (CheckConstraint("status IN ('active', 'revoked')", name="status"),)

    product_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("products.id", ondelete="CASCADE"), primary_key=True
    )
    kid: Mapped[str] = mapped_column(String(64), primary_key=True)
    public_key: Mapped[str] = mapped_column(Text)
    # "active" or "revoked".
    status: Mapped[str] = mapped_column(String(20))
    created_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_by: Mapped[str | None] = mapped_column(String(100))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
