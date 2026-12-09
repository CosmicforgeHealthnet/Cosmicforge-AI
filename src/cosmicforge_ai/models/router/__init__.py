"""Routing profiles: which model routes a request may use, in order.

The default profile is built from settings. A route is included only when it is
configured; nothing is faked. Order:

1. ``groq``: hosted ``gpt-oss-120b`` (primary)
2. ``cpu``: a small open model on our own llama.cpp server (VPS or local Docker)
3. ``openrouter``: a third provider

AGENTS.md rule 7 requires a primary plus at least two fallbacks on different
providers in staging and production; ``missing_fallbacks`` reports a shortfall.
"""

import httpx

from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import ChatModel
from cosmicforge_ai.models.providers.base import OpenAICompatibleModel
from cosmicforge_ai.shared.config.settings import Settings

GROQ_URL = "https://api.groq.com/openai/v1"
OPENROUTER_URL = "https://openrouter.ai/api/v1"
REQUIRED_ROUTES = 3


def build_routes(settings: Settings, http: httpx.AsyncClient) -> list[ChatModel]:
    timeout = settings.model_timeout_seconds
    routes: list[ChatModel] = []
    if settings.groq_api_key:
        routes.append(
            OpenAICompatibleModel(
                name="groq",
                base_url=GROQ_URL,
                model=settings.groq_model,
                api_key=settings.groq_api_key.get_secret_value(),
                http=http,
                timeout_seconds=timeout,
            )
        )
    if settings.cpu_model_base_url:
        routes.append(
            OpenAICompatibleModel(
                name="cpu",
                base_url=settings.cpu_model_base_url,
                model=settings.cpu_model_name,
                api_key=(
                    settings.cpu_model_api_key.get_secret_value()
                    if settings.cpu_model_api_key
                    else None
                ),
                http=http,
                # Small models on a CPU are slow; give them longer.
                timeout_seconds=max(timeout, 60.0),
            )
        )
    if settings.openrouter_api_key and settings.openrouter_model:
        routes.append(
            OpenAICompatibleModel(
                name="openrouter",
                base_url=OPENROUTER_URL,
                model=settings.openrouter_model,
                api_key=settings.openrouter_api_key.get_secret_value(),
                http=http,
                timeout_seconds=timeout,
            )
        )
    return routes


def build_model(settings: Settings, http: httpx.AsyncClient) -> FailoverModel | None:
    """The default routing profile, or None when no route is configured."""
    routes = build_routes(settings, http)
    return FailoverModel(routes) if routes else None


def missing_fallbacks(model: FailoverModel | None) -> int:
    configured = len(model.routes) if model else 0
    return max(REQUIRED_ROUTES - configured, 0)
