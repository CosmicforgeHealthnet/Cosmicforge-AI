"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.gateway.api.routers import (
    attachments,
    confirmations,
    conversations,
    feedback,
    health,
    ingest,
    sessions,
    stream,
    workflows,
)
from cosmicforge_ai.gateway.middleware.request_id import RequestIdMiddleware
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.observability.logging import configure_logging
from cosmicforge_ai.shared.config.settings import Settings, get_settings

ROUTERS = (
    health,
    sessions,
    stream,
    confirmations,
    workflows,
    conversations,
    attachments,
    feedback,
    ingest,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        app.state.engine = create_engine(settings)
        app.state.session_factory = create_session_factory(app.state.engine)
        app.state.valkey = create_valkey(settings)
        try:
            yield
        finally:
            await app.state.valkey.aclose()
            await app.state.engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Central AI platform consumed by every CosmicForge product.",
        # Interactive docs are off in production.
        openapi_url=None if settings.app_env == "production" else "/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(RequestIdMiddleware)
    for module in ROUTERS:
        app.include_router(module.router)
    return app


app = create_app()
