"""Alembic environment: async migrations against DATABASE_URL."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from cosmicforge_ai.database.base import Base

# The `models as _x` imports load each module's tables, so autogenerate can compare
# them with the database.
from cosmicforge_ai.gateway.sessions import models as _sessions  # noqa: F401
from cosmicforge_ai.knowledge import models as _knowledge  # noqa: F401
from cosmicforge_ai.products.registry import models as _products  # noqa: F401
from cosmicforge_ai.shared.config.settings import get_settings
from cosmicforge_ai.tools.confirmations import models as _confirmations  # noqa: F401
from cosmicforge_ai.tools.execution import models as _executions  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:  # type: ignore[no-untyped-def]
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(get_settings().database_url)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
