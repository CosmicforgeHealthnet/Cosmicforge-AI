"""Routing profiles: which model routes a request may use, in order.

Routes are built from settings. A route is included only when it is configured (key and
model set); nothing is faked. The catalog below lists every supported route with the
company that runs it, so rule 7 ("a primary and at least two fallbacks on different
providers") can be checked, and the kind of provider:

- ``commercial``: OpenAI, Anthropic (Claude), Google (Gemini)
- ``open_weight_hosted``: hosted open-weight inference (Groq, Together, Fireworks;
  OpenRouter, which resells several)
- ``self_hosted``: our own llama.cpp server (``cpu``)

The order comes from ``CHAT_ROUTE_ORDER`` (signed-in chats) and ``BRAIN_ROUTE_ORDER``
(the public brain). Staging and production skip a model until it is certified for the
task, and skip any model the request's data class may not go to (``models/registry``).
"""

from dataclasses import dataclass
from typing import Literal

import httpx

from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.failover.health import RouteHealth
from cosmicforge_ai.models.gateway import ChatModel, EmbeddingModel
from cosmicforge_ai.models.providers.anthropic import AnthropicModel
from cosmicforge_ai.models.providers.base import OpenAICompatibleEmbedder, OpenAICompatibleModel
from cosmicforge_ai.models.usage import MeteredRoute
from cosmicforge_ai.shared.config.settings import Settings

REQUIRED_ROUTES = 3  # a primary plus two fallbacks (AGENTS.md rule 7)
REQUIRED_OPEN_WEIGHT_HOSTS = 2  # Phase 0: two independent hosted open-weight providers

Kind = Literal["commercial", "open_weight_hosted", "self_hosted"]


@dataclass(frozen=True)
class RouteSpec:
    name: str  # the route name used in route orders, kill switches and budgets
    company: str  # who runs it: routes of one company are not independent
    kind: Kind
    wire: Literal["openai", "anthropic"]
    base_url: str | None  # None: from settings (cpu)


# Also the default order when no route order is given.
CATALOG: tuple[RouteSpec, ...] = (
    RouteSpec("groq", "groq", "open_weight_hosted", "openai", "https://api.groq.com/openai/v1"),
    RouteSpec("cpu", "cosmicforge", "self_hosted", "openai", None),
    RouteSpec(
        "openrouter", "openrouter", "open_weight_hosted", "openai", "https://openrouter.ai/api/v1"
    ),
    RouteSpec(
        "together", "together", "open_weight_hosted", "openai", "https://api.together.xyz/v1"
    ),
    RouteSpec(
        "fireworks",
        "fireworks",
        "open_weight_hosted",
        "openai",
        "https://api.fireworks.ai/inference/v1",
    ),
    RouteSpec("openai", "openai", "commercial", "openai", "https://api.openai.com/v1"),
    RouteSpec("anthropic", "anthropic", "commercial", "anthropic", None),
    RouteSpec(
        "gemini",
        "google",
        "commercial",
        "openai",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    ),
)
BY_NAME = {spec.name: spec for spec in CATALOG}

# Kept for callers that referred to them by name.
GROQ_URL = BY_NAME["groq"].base_url
OPENROUTER_URL = BY_NAME["openrouter"].base_url


def _credentials(settings: Settings, name: str) -> tuple[str | None, str | None]:
    """(api key, model) for a route, or (None, None) when it isn't configured."""
    if name == "cpu":
        if not settings.cpu_model_base_url:
            return None, None
        key = settings.cpu_model_api_key.get_secret_value() if settings.cpu_model_api_key else ""
        return key, settings.cpu_model_name
    secret = getattr(settings, f"{name}_api_key", None)
    model = getattr(settings, f"{name}_model", None)
    if secret is None or not model:
        return None, None
    return secret.get_secret_value(), model


def configured(settings: Settings) -> list[RouteSpec]:
    return [spec for spec in CATALOG if _credentials(settings, spec.name)[1] is not None]


def build_routes(settings: Settings, http: httpx.AsyncClient) -> list[ChatModel]:
    routes: list[ChatModel] = []
    for spec in configured(settings):
        key, model = _credentials(settings, spec.name)
        assert model is not None
        if spec.wire == "anthropic":
            routes.append(
                AnthropicModel(
                    name=spec.name,
                    model=model,
                    api_key=key or "",
                    timeout_seconds=max(settings.model_timeout_seconds, 60.0),
                    max_tokens=settings.anthropic_max_tokens,
                    effort=settings.anthropic_effort or None,
                )
            )
            continue
        routes.append(
            OpenAICompatibleModel(
                name=spec.name,
                base_url=spec.base_url or settings.cpu_model_base_url or "",
                model=model,
                api_key=key or None,
                http=http,
                # Small models on a CPU are slow; give them longer.
                timeout_seconds=(
                    settings.cpu_model_timeout_seconds
                    if spec.name == "cpu"
                    else settings.model_timeout_seconds
                ),
            )
        )
    # Every call on every route is metered (models/usage).
    return [MeteredRoute(route) for route in routes]


def build_model(
    settings: Settings,
    http: httpx.AsyncClient,
    order: str | None = None,
    health: RouteHealth | None = None,
) -> FailoverModel | None:
    """A routing profile, or None when no route is configured.

    ``order`` is a comma-separated list of route names ("cpu,groq,anthropic"); only
    configured routes named in it are used, in that order. None = the catalog order.
    ``health`` is shared by every profile of a process, so one provider outage opens
    its circuit for all of them.
    """
    routes = build_routes(settings, http)
    if order is not None:
        by_name = {route.name: route for route in routes}
        routes = [by_name[n] for n in (part.strip() for part in order.split(",")) if n in by_name]
    if not routes:
        return None
    return FailoverModel(routes, health=health or health_for(settings))


def health_for(settings: Settings) -> RouteHealth:
    return RouteHealth(
        failure_threshold=settings.circuit_failure_threshold,
        open_seconds=settings.circuit_open_seconds,
    )


def build_embedder(settings: Settings, http: httpx.AsyncClient) -> EmbeddingModel | None:
    """The embedding route for knowledge search, or None (keyword search only)."""
    if not settings.embedding_base_url:
        return None
    return OpenAICompatibleEmbedder(
        name="embeddings",
        base_url=settings.embedding_base_url,
        model=settings.embedding_model,
        api_key=(
            settings.embedding_api_key.get_secret_value() if settings.embedding_api_key else None
        ),
        http=http,
        timeout_seconds=settings.model_timeout_seconds,
        query_prefix=settings.embedding_query_prefix,
        passage_prefix=settings.embedding_passage_prefix,
    )


def independent_companies(model: FailoverModel | None) -> int:
    """How many different companies the profile's routes belong to."""
    if model is None:
        return 0
    return len({BY_NAME[r.name].company if r.name in BY_NAME else r.name for r in model.routes})


def missing_fallbacks(model: FailoverModel | None) -> int:
    """Routes still needed for a primary plus two fallbacks on different providers."""
    return max(REQUIRED_ROUTES - independent_companies(model), 0)
