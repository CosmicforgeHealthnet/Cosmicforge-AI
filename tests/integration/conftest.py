"""Database fixtures. Set TEST_DATABASE_URL to a migrated, disposable PostgreSQL database
(``alembic upgrade head``); tests that need it are skipped otherwise."""

import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

needs_database = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set (needs a migrated PostgreSQL)"
)


async def clear_tables() -> None:
    assert TEST_DATABASE_URL
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE confirmations, tool_executions, assistant_messages, "
                "assistant_sessions, knowledge_chunks, knowledge_documents, product_keys, "
                "workflows, idempotency_keys, kill_switches, approval_requests, staff_challenges, "
                "staff_sessions, staff_recovery_codes, staff_mfa, staff_accounts, "
                "admin_audit_events, stream_events, usage_records, "
                "evaluation_results, evaluation_runs"
            )
        )
        # Back to what migration 0004 leaves: only Karryam, switched on.
        await connection.execute(text("DELETE FROM products WHERE id <> 'karryam'"))
        await connection.execute(
            text("UPDATE products SET status = 'active', status_reason = NULL WHERE id = 'karryam'")
        )
    await engine.dispose()


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    assert TEST_DATABASE_URL
    await clear_tables()
    engine = create_async_engine(TEST_DATABASE_URL)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()
