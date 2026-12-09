"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from fastapi import FastAPI

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.gateway.api import docs, errors
from cosmicforge_ai.gateway.api.routers import (
    attachments,
    confirmations,
    conversations,
    feedback,
    health,
    ingest,
    sessions,
    stream,
    tools,
    workflows,
)
from cosmicforge_ai.gateway.middleware.request_id import RequestIdMiddleware
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.observability.logging import configure_logging
from cosmicforge_ai.products.karryam import product as karryam
from cosmicforge_ai.products.karryam.customer.adapter import KarryamAuthenticator
from cosmicforge_ai.products.karryam.hauling.booking import booking_tools
from cosmicforge_ai.products.karryam.hauling.tools import hauling_tools
from cosmicforge_ai.products.karryam.places import places_tools
from cosmicforge_ai.products.karryam.support.tools import support_tools
from cosmicforge_ai.products.karryam.wallet.tools import wallet_tools
from cosmicforge_ai.research.external_data_apis.google_places import GooglePlaces
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.config.settings import Settings, get_settings
from cosmicforge_ai.tools.confirmations import ConfirmationPolicy
from cosmicforge_ai.tools.registry import ToolRegistry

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


def build_tools(
    settings: Settings, http: httpx.AsyncClient
) -> tuple[ToolRegistry, karryam.KarryamServices]:
    services = karryam.create_services(settings, http)
    places = (
        GooglePlaces(settings.google_maps_api_key.get_secret_value(), http)
        if settings.google_maps_api_key
        else None
    )
    registry = ToolRegistry()
    registry.register(places_tools(places))
    registry.register(hauling_tools(services))
    registry.register(booking_tools(services))
    registry.register(wallet_tools(services))
    registry.register(support_tools(services))
    return registry, services


def create_app(settings: Settings | None = None, http: httpx.AsyncClient | None = None) -> FastAPI:
    settings = settings or get_settings()
    # One shared HTTP connection pool for every product API. Tools are built here,
    # not at startup, so each one gets its own documented endpoint.
    http = http or httpx.AsyncClient()
    registry, karryam_services = build_tools(settings, http)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        app.state.engine = create_engine(settings)
        app.state.session_factory = create_session_factory(app.state.engine)
        app.state.valkey = create_valkey(settings)
        try:
            yield
        finally:
            await http.aclose()
            await app.state.valkey.aclose()
            await app.state.engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=docs.DESCRIPTION,
        openapi_tags=docs.TAGS,
        # Interactive docs are off in production.
        openapi_url=None if settings.app_env == "production" else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.http = http
    app.state.karryam = karryam_services
    app.state.tools = registry
    app.state.authenticators = {karryam.PRODUCT: KarryamAuthenticator(karryam_services.customer)}
    app.state.confirmation_policy = ConfirmationPolicy(
        ttl=timedelta(seconds=settings.confirmation_ttl_seconds),
        limits=SpendingLimits(
            per_action_minor=settings.assistant_action_limit_minor,
            daily_minor=settings.assistant_daily_limit_minor,
        ),
    )

    app.add_middleware(RequestIdMiddleware)
    errors.register(app)
    for module in ROUTERS:
        app.include_router(module.router)
    app.include_router(tools.build_router(registry))
    return app


app = create_app()
