"""FastAPI application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from fastapi import FastAPI

from cosmicforge_ai.core.intelligence import Assistant
from cosmicforge_ai.core.intelligence.brain import Brain
from cosmicforge_ai.core.intelligence.grounding import PastMessage, RetrievalGrounder
from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.gateway import sessions as chat_store
from cosmicforge_ai.gateway.api import docs, errors
from cosmicforge_ai.gateway.api.routers import auth, brain, confirmations, health, sessions
from cosmicforge_ai.gateway.middleware.request_id import RequestIdMiddleware
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.models import router as model_router
from cosmicforge_ai.models.gateway import ChatModel, EmbeddingModel
from cosmicforge_ai.observability.logging import configure_logging
from cosmicforge_ai.products.catalog import build_authenticators, build_tools
from cosmicforge_ai.security.abuse import RateLimiter, Window
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.central import (
    build_central_auth,
    load_products,
    signing_key,
)
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.config.settings import Settings, get_settings
from cosmicforge_ai.tools.confirmations import ConfirmationPolicy

ROUTERS = (health, auth, brain, sessions, confirmations)

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    http: httpx.AsyncClient | None = None,
    model: ChatModel | None = None,
    embedder: EmbeddingModel | None = None,
) -> FastAPI:
    """``model`` and ``embedder`` replace the configured routes (tests use scripted ones)."""
    settings = settings or get_settings()
    # One shared HTTP connection pool for every product API and model route.
    http = http or httpx.AsyncClient()
    registry, karryam_services = build_tools(settings, http)
    # Central authentication: checked at startup so a bad product config or a missing
    # signing key stops the API instead of failing a user's request later.
    products = load_products(settings)
    authenticators = build_authenticators(settings, karryam_services)
    token_key = signing_key(settings)
    injected = model is not None
    routed = None if injected else model_router.build_model(settings, http)
    model = model if injected else routed
    brain_model = (
        model if injected else model_router.build_model(settings, http, settings.brain_route_order)
    )
    embedder = embedder or model_router.build_embedder(settings, http)
    confirmation_policy = ConfirmationPolicy(
        ttl=timedelta(seconds=settings.confirmation_ttl_seconds),
        limits=SpendingLimits(
            per_action_minor=settings.assistant_action_limit_minor,
            daily_minor=settings.assistant_daily_limit_minor,
        ),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        if not injected:
            missing = model_router.missing_fallbacks(routed)
            if missing:
                logger.warning(
                    "model routes: %d configured, %d more needed (primary + 2 fallbacks)",
                    model_router.REQUIRED_ROUTES - missing,
                    missing,
                )
        app.state.engine = create_engine(settings)
        app.state.session_factory = create_session_factory(app.state.engine)
        app.state.valkey = create_valkey(settings)
        db = app.state.session_factory
        app.state.auth = build_central_auth(
            settings,
            products=products,
            authenticators=authenticators,
            key=token_key,
            db=db,
            valkey=app.state.valkey,
        )

        async def search_history(
            principal: ProductPrincipal, text: str, exclude: str | None, limit: int
        ) -> list[PastMessage]:
            return await chat_store.search_history(db, principal, text, exclude, limit)

        grounder = RetrievalGrounder(
            db=db,
            embedder=embedder,
            history=search_history,
            passages=settings.knowledge_passages_per_turn,
            history_items=settings.history_items_per_turn,
            max_distance=settings.knowledge_max_distance,
        )
        app.state.assistant = (
            Assistant(
                model=model,
                registry=registry,
                confirmation_policy=confirmation_policy,
                grounder=grounder,
                grounding_budget_chars=settings.grounding_budget_chars,
            )
            if model
            else None
        )
        app.state.brain = (
            Brain(
                model=brain_model,
                grounder=grounder,
                grounding_budget_chars=settings.grounding_budget_chars,
            )
            if brain_model
            else None
        )
        app.state.brain_limiter = RateLimiter(
            app.state.valkey,
            [
                Window(60, settings.brain_requests_per_minute),
                Window(86_400, settings.brain_requests_per_day),
            ],
            prefix="ratelimit:brain",
        )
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
    # Built at startup (needs the database and Valkey): see lifespan.
    app.state.auth = None
    app.state.confirmation_policy = confirmation_policy
    app.state.embedder = embedder
    # Built at startup (they need the database): see lifespan.
    app.state.assistant = None
    app.state.brain = None
    app.state.brain_limiter = None

    app.add_middleware(RequestIdMiddleware)
    errors.register(app)
    for module in ROUTERS:
        app.include_router(module.router)
    return app


app = create_app()
