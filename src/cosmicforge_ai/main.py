"""FastAPI application factory."""

import asyncio
import ipaddress
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from functools import partial
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.administration import Admin
from cosmicforge_ai.core.intelligence import Assistant
from cosmicforge_ai.core.intelligence.brain import Brain
from cosmicforge_ai.core.intelligence.grounding import PastMessage, RetrievalGrounder
from cosmicforge_ai.core.orchestration import Orchestrator
from cosmicforge_ai.core.orchestration.inline import InlineOrchestrator
from cosmicforge_ai.core.orchestration.write_steps import CardWriteSteps
from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.gateway import sessions as chat_store
from cosmicforge_ai.gateway.api import docs, errors
from cosmicforge_ai.gateway.api.routers import (
    admin,
    auth,
    brain,
    confirmations,
    health,
    product_events,
    sessions,
    status,
    usage,
)
from cosmicforge_ai.gateway.middleware.request_id import RequestIdMiddleware
from cosmicforge_ai.gateway.streaming import EventLog
from cosmicforge_ai.identity.staff.secrets import StaffKeys
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.infrastructure.orchestration import DbosOrchestrator
from cosmicforge_ai.models import router as model_router
from cosmicforge_ai.models import usage as metering
from cosmicforge_ai.models.failover.health import probe_loop
from cosmicforge_ai.models.gateway import ChatModel, EmbeddingModel
from cosmicforge_ai.models.registry import policy as model_policy
from cosmicforge_ai.models.registry import registry as model_registry
from cosmicforge_ai.models.usage import store as usage_store
from cosmicforge_ai.observability.alerts import Alerts
from cosmicforge_ai.observability.logging import configure_logging
from cosmicforge_ai.observability.tracing import LangfuseTracer, Tee
from cosmicforge_ai.products.catalog import build_authenticators, build_tools
from cosmicforge_ai.security import auditing, kill_switches
from cosmicforge_ai.security.abuse import RateLimiter, Window
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.central import (
    build_central_auth,
    load_products,
    signing_key,
)
from cosmicforge_ai.security.authentication.delegation import DelegationVault, vault_key
from cosmicforge_ai.security.authentication.staff import StaffAuth, StaffPolicy
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.security.kill_switches import signals as switch_signals
from cosmicforge_ai.security.kill_switches import store as switch_store
from cosmicforge_ai.shared.config.settings import Settings, get_settings
from cosmicforge_ai.tools import confirmations as cards
from cosmicforge_ai.tools.confirmations import ConfirmationCard, ConfirmationPolicy
from cosmicforge_ai.tools.registry import WriteTool

Db = async_sessionmaker[AsyncSession]
ROUTERS = (
    health,
    status,
    auth,
    brain,
    sessions,
    confirmations,
    usage,
    product_events,
    admin,
)

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    http: httpx.AsyncClient | None = None,
    model: ChatModel | None = None,
    embedder: EmbeddingModel | None = None,
) -> FastAPI:
    """``model`` and ``embedder`` replace the configured routes (tests use scripted ones)."""
    settings = settings or get_settings()
    if settings.orchestrator == "inline" and not settings.is_development:
        raise RuntimeError("ORCHESTRATOR=inline is for development and tests only.")
    # One shared HTTP connection pool for every product API and model route.
    http = http or httpx.AsyncClient()
    registry, karryam_services = build_tools(settings, http)
    # Central authentication: checked at startup so a bad product config or a missing
    # signing key stops the API instead of failing a user's request later.
    products = load_products(settings)
    authenticators = build_authenticators(settings, karryam_services)
    token_key = signing_key(settings)
    injected = model is not None
    # One breaker per route for the whole process: an outage seen by chats also moves the
    # brain off that provider (models/failover/health.py).
    route_health = model_router.health_for(settings)
    routed = (
        None
        if injected
        else model_router.build_model(
            settings, http, settings.chat_route_order, health=route_health
        )
    )
    model = model if injected else routed
    brain_routed = (
        None
        if injected
        else model_router.build_model(
            settings, http, settings.brain_route_order, health=route_health
        )
    )
    brain_model = model if injected else brain_routed
    probed = {r.name: r for m in (routed, brain_routed) if m is not None for r in m.routes}
    embedder = embedder or model_router.build_embedder(settings, http)
    confirmation_policy = ConfirmationPolicy(
        ttl=timedelta(seconds=settings.confirmation_ttl_seconds),
        limits=SpendingLimits(
            per_action_minor=settings.assistant_action_limit_minor,
            daily_minor=settings.assistant_daily_limit_minor,
        ),
        wait_seconds=settings.confirm_wait_seconds,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        if not injected:
            missing = model_router.missing_fallbacks(routed)
            if missing:
                logger.warning(
                    "model routes: %d independent providers, %d more needed "
                    "(primary + 2 fallbacks on different providers)",
                    model_router.REQUIRED_ROUTES - missing,
                    missing,
                )
        prober = (
            asyncio.create_task(
                probe_loop(
                    list(probed.values()), route_health, settings.provider_health_interval_seconds
                )
            )
            if probed and settings.provider_health_interval_seconds > 0
            else None
        )
        app.state.engine = create_engine(settings)
        app.state.session_factory = create_session_factory(app.state.engine)
        app.state.valkey = create_valkey(settings)
        # Kill switches: one switchboard for this process, told of changes over Valkey.
        switchboard = kill_switches.Switchboard(
            partial(switch_store.active, app.state.session_factory),
            cache_seconds=settings.kill_switch_cache_seconds,
        )
        previous_board = kill_switches.board()
        kill_switches.install(switchboard)
        app.state.switchboard = switchboard
        listener = asyncio.create_task(switch_signals.listen(app.state.valkey, switchboard))

        # Usage metering and the model policy (registry, certification, budgets).
        recorder = usage_store.UsageRecorder(app.state.session_factory)
        recorder.start()
        tracer = (
            LangfuseTracer(
                host=settings.langfuse_host,
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key.get_secret_value(),
                http=http,
                environment=settings.app_env,
            )
            if settings.langfuse_host
            and settings.langfuse_public_key
            and settings.langfuse_secret_key
            else None
        )
        if tracer is not None:
            tracer.start()
            metering.install(Tee(recorder, tracer))
        else:
            metering.install(recorder)
        model_policy.install(
            model_policy.ModelPolicy(
                model_registry(),
                model_policy.load_budgets(),
                totals=partial(usage_store.today_totals, app.state.session_factory),
                enforce_certification=not settings.is_development,
                alert=partial(_budget_alert, app.state.session_factory),
            )
        )

        # Central Admin (/v1/admin): staff sign-in, approvals, kill switches.
        valkey = app.state.valkey

        async def switches_changed() -> None:
            await switch_signals.publish(valkey)

        staff_keys = StaffKeys(token_key)
        app.state.staff_auth = StaffAuth(
            app.state.session_factory,
            staff_keys,
            StaffPolicy(
                idle=timedelta(minutes=settings.staff_session_idle_minutes),
                absolute=timedelta(hours=settings.staff_session_hours),
                lockout_after=settings.staff_lockout_attempts,
                lockout_for=timedelta(minutes=settings.staff_lockout_minutes),
            ),
        )
        app.state.admin = Admin(
            db=app.state.session_factory,
            keys=staff_keys,
            notify=switches_changed,
            approval_ttl=timedelta(minutes=settings.approval_ttl_minutes),
        )
        app.state.staff_login_limiter = RateLimiter(
            valkey, [Window(60, settings.staff_login_per_minute)], prefix="ratelimit:staff-login"
        )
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
        # Streaming: numbered events per chat, replayable for 24 hours.
        app.state.event_log = EventLog(
            db, app.state.valkey, heartbeat_seconds=settings.stream_heartbeat_seconds
        )
        app.state.turn_tasks = set()

        # Durable writes: every confirmation card gets a workflow (core/orchestration).
        vault = DelegationVault(app.state.valkey, vault_key(token_key))
        app.state.alerts = Alerts(
            db=db,
            http=http,
            webhook_url=(
                settings.alert_webhook_url.get_secret_value()
                if settings.alert_webhook_url
                else None
            ),
            source="api",
        )
        steps = CardWriteSteps(
            db=db,
            registry=registry,
            vault=vault,
            events=app.state.event_log,
            alerts=app.state.alerts,
        )
        orchestrator: Orchestrator = (
            InlineOrchestrator(steps, vault)
            if settings.orchestrator == "inline"
            else DbosOrchestrator(settings, vault)
        )
        app.state.orchestrator = orchestrator

        async def create_card(
            sessions: Db,
            tool: WriteTool,
            principal: ProductPrincipal,
            args: BaseModel,
            policy: ConfirmationPolicy,
            *,
            session_id: str | None = None,
        ) -> ConfirmationCard:
            return await cards.create(
                sessions,
                tool,
                principal,
                args,
                policy,
                orchestrator=orchestrator,
                session_id=session_id,
            )

        app.state.assistant = (
            Assistant(
                model=model,
                registry=registry,
                confirmation_policy=confirmation_policy,
                create_card=create_card,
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
            if prober is not None:
                prober.cancel()
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener
            kill_switches.install(previous_board)
            for task in list(app.state.turn_tasks):
                task.cancel()
            await asyncio.gather(*app.state.turn_tasks, return_exceptions=True)
            await recorder.stop()
            if tracer is not None:
                await tracer.stop()
            metering.uninstall()
            model_policy.uninstall()
            await orchestrator.close()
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
    app.state.orchestrator = None
    app.state.event_log = None
    app.state.turn_tasks = set()
    app.state.admin_networks = [
        ipaddress.ip_network(net.strip(), strict=False)
        for net in settings.admin_allowed_networks.split(",")
        if net.strip()
    ]
    app.state.brain = None
    app.state.brain_limiter = None
    app.state.route_health = route_health
    app.state.model_routes = sorted(probed)

    app.add_middleware(RequestIdMiddleware)
    # Development only: the public assistant test page (examples/brain-chat) at /demo.
    demo = Path(__file__).resolve().parents[2] / "examples" / "brain-chat"
    if settings.is_development and demo.is_dir():
        app.mount("/demo", StaticFiles(directory=demo, html=True), name="demo")
    errors.register(app)
    for module in ROUTERS:
        app.include_router(module.router)
    return app


app = create_app()


async def _budget_alert(db: async_sessionmaker[AsyncSession], kind: str, key: str) -> None:
    """Tell HQ a budget was reached: an audit event (spec 14.6), once per key per process."""
    try:
        await auditing.record_alone(
            db,
            auditing.Actor("system", "model-policy"),
            "budget.reached",
            outcome="blocked" if kind == "product" else "rerouted",
            target_type=kind,
            target_id=key,
        )
    except Exception as exc:
        logger.error(
            "budget alert not recorded: kind=%s key=%s (%s)", kind, key, type(exc).__name__
        )
