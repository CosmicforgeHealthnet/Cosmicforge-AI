"""FastAPI application factory."""

from fastapi import FastAPI

from cosmicforge_ai.gateway.api.routers import health
from cosmicforge_ai.shared.config.settings import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Central AI platform consumed by every CosmicForge product.",
    )
    app.include_router(health.router)
    return app


app = create_app()
