"""Streaming: replayable stream events (kept 24 hours), and the chat a card came from.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "stream_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("event_id", sa.String(36), nullable=False, unique=True),
        sa.Column("session_id", sa.String(36), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("turn_id", sa.String(36), nullable=True),
        sa.Column("workflow_id", sa.String(36), nullable=True),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("session_id", "seq", name="uq_stream_events_session_seq"),
    )
    op.create_index("ix_stream_events_at", "stream_events", ["at"])
    op.add_column("confirmations", sa.Column("session_id", sa.String(36), nullable=True))


def downgrade() -> None:
    op.drop_column("confirmations", "session_id")
    op.drop_index("ix_stream_events_at", table_name="stream_events")
    op.drop_table("stream_events")
