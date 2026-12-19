"""Knowledge documents and their searchable passages. Owned by ``knowledge``; other
modules use its functions, never these tables."""

from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from cosmicforge_ai.database.base import Base


class DocumentRow(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (UniqueConstraint("collection", "source_uri"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    collection: Mapped[str] = mapped_column(String(80))
    tenant: Mapped[str] = mapped_column(String(80))
    product: Mapped[str] = mapped_column(String(40))
    data_class: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(300))
    source_uri: Mapped[str] = mapped_column(String(1000))
    content_sha256: Mapped[str] = mapped_column(String(64))
    chunk_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChunkRow(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        Index("ix_knowledge_chunks_scope", "tenant", "product", "data_class"),
        Index("ix_knowledge_chunks_terms", "terms", postgresql_using="gin"),
        Index("ix_knowledge_chunks_document", "document_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_documents.id", ondelete="CASCADE")
    )
    # Copied from the document so a search filters on one table.
    collection: Mapped[str] = mapped_column(String(80))
    tenant: Mapped[str] = mapped_column(String(80))
    product: Mapped[str] = mapped_column(String(40))
    data_class: Mapped[str] = mapped_column(String(40))
    position: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    # 'simple': no stemming or stop words, so Pidgin and names match as written.
    terms: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', heading || ' ' || text)", persisted=True)
    )
    # No fixed size: the embedding model can change; searches compare one model only.
    embedding: Mapped[list[float] | None] = mapped_column(Vector())
    embedding_model: Mapped[str | None] = mapped_column(String(120))
