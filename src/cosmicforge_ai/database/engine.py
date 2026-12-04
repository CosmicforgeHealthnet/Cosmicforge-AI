"""SQLAlchemy engine."""

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from cosmicforge_ai.shared.config.settings import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    """Connections are opened on first use."""
    return create_async_engine(settings.database_url, pool_pre_ping=True)
