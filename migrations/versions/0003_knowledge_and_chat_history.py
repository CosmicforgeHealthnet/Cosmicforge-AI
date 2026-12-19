"""Knowledge base (documents, passages) with pgvector; chat titles and chat history search.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("collection", sa.String(80), nullable=False),
        sa.Column("tenant", sa.String(80), nullable=False),
        sa.Column("product", sa.String(40), nullable=False),
        sa.Column("data_class", sa.String(40), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("source_uri", sa.String(1000), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("collection", "source_uri", name="uq_knowledge_documents_collection"),
    )

    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "document_id",
            sa.String(36),
            sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("collection", sa.String(80), nullable=False),
        sa.Column("tenant", sa.String(80), nullable=False),
        sa.Column("product", sa.String(40), nullable=False),
        sa.Column("data_class", sa.String(40), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("heading", sa.String(300), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "terms",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', heading || ' ' || text)", persisted=True),
            nullable=False,
        ),
        sa.Column("embedding", Vector(), nullable=True),
        sa.Column("embedding_model", sa.String(120), nullable=True),
    )
    op.create_index(
        "ix_knowledge_chunks_scope", "knowledge_chunks", ["tenant", "product", "data_class"]
    )
    op.create_index(
        "ix_knowledge_chunks_terms", "knowledge_chunks", ["terms"], postgresql_using="gin"
    )
    op.create_index("ix_knowledge_chunks_document", "knowledge_chunks", ["document_id"])

    # Chat history: titles for the chat list, and keyword search over what users said so
    # the assistant can recall earlier chats.
    op.add_column("assistant_sessions", sa.Column("title", sa.String(120), nullable=True))
    op.add_column(
        "assistant_messages",
        sa.Column(
            "terms",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', coalesce(content, ''))", persisted=True),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_assistant_messages_terms", "assistant_messages", ["terms"], postgresql_using="gin"
    )


def downgrade() -> None:
    op.drop_index("ix_assistant_messages_terms", table_name="assistant_messages")
    op.drop_column("assistant_messages", "terms")
    op.drop_column("assistant_sessions", "title")
    op.drop_index("ix_knowledge_chunks_document", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_terms", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_scope", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")
    op.drop_table("knowledge_documents")
