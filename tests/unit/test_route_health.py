"""Circuit breaking, background provider checks, failover and recovery (spec 14.6), and the
provider catalog behind rule 7 (a primary and two fallbacks on different providers)."""

import httpx
import pytest
from pydantic import SecretStr
from tests.fixtures.models import ScriptedModel, say

from cosmicforge_ai.models import router as model_router
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.failover.health import CircuitState, RouteHealth, probe_once
from cosmicforge_ai.models.gateway import Message, ModelError
from cosmicforge_ai.models.registry import Registry
from cosmicforge_ai.models.registry.policy import Budgets, ModelPolicy
from cosmicforge_ai.models.usage import usage_context
from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.shared.config.settings import Settings

HI = [Message(role="user", content="hi")]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_route_opens_after_the_threshold_and_half_opens_after_its_rest() -> None:
    clock = Clock()
    health = RouteHealth(failure_threshold=3, open_seconds=30, clock=clock)

    health.record_failure("groq", "HTTP 503")
    health.record_failure("groq", "HTTP 503")
    assert health.state("groq") is CircuitState.CLOSED
    health.record_failure("groq", "HTTP 503")
    assert health.state("groq") is CircuitState.OPEN
    assert not health.usable("groq")

    clock.now += 31
    assert health.state("groq") is CircuitState.HALF_OPEN
    assert health.usable("groq")


def test_a_failed_trial_reopens_at_once_and_a_good_one_closes() -> None:
    clock = Clock()
    health = RouteHealth(failure_threshold=3, open_seconds=30, clock=clock)
    for _ in range(3):
        health.record_failure("groq", "timeout")
    clock.now += 31
    health.record_failure("groq", "timeout")  # one failure in half-open is enough
    assert health.state("groq") is CircuitState.OPEN

    clock.now += 31
    health.record_success("groq")
    assert health.state("groq") is CircuitState.CLOSED
    [status] = health.statuses(["groq"])
    assert status.consecutive_failures == 0


class Probed:
    def __init__(self, name: str, ok: bool) -> None:
        self.name = name
        self.ok = ok

    async def probe(self) -> None:
        if not self.ok:
            raise ModelError(self.name, "HTTP 503")


async def test_background_probes_open_a_dead_provider_and_recover_a_live_one() -> None:
    clock = Clock()
    health = RouteHealth(failure_threshold=2, open_seconds=300, clock=clock)
    dead, live = Probed("groq", ok=False), Probed("anthropic", ok=True)

    await probe_once([dead, live], health)
    await probe_once([dead, live], health)
    assert health.state("groq") is CircuitState.OPEN
    assert health.state("anthropic") is CircuitState.CLOSED

    dead.ok = True  # the provider is back: the next probe ends the rest early
    await probe_once([dead], health)
    assert health.state("groq") is CircuitState.HALF_OPEN


async def test_the_platform_keeps_answering_when_the_primary_is_down_and_comes_back() -> None:
    clock = Clock()
    health = RouteHealth(failure_threshold=1, open_seconds=30, clock=clock)
    primary = ScriptedModel(ModelError("primary", "HTTP 503"), say("from primary"), name="primary")
    fallback = ScriptedModel(say("from fallback"), say("from fallback again"), name="fallback")
    model = FailoverModel([primary, fallback], health=health)

    first = await model.complete(HI, [])
    assert first.route == "fallback"
    # While the primary rests it isn't asked at all.
    second = await model.complete(HI, [])
    assert second.route == "fallback"
    assert primary.calls == 1

    clock.now += 31  # rest over: the primary takes the trial call and is back
    third = await model.complete(HI, [])
    assert third.route == "primary"
    assert health.state("primary") is CircuitState.CLOSED


async def test_streaming_failover_continues_on_the_fallback() -> None:
    model = FailoverModel(
        [
            ScriptedModel(ModelError("a", "timeout"), name="a"),
            ScriptedModel(say("hello"), name="b"),
        ]
    )
    chunks = [c async for c in model.stream(HI, [])]
    assert chunks[-1].route == "b"  # type: ignore[union-attr]


# ─── fallback routes respect data eligibility ────────────────────────────────


class Route:
    def __init__(self, name: str, model: str) -> None:
        self.name, self.model = name, model


def test_fallbacks_never_receive_data_their_model_may_not_see() -> None:
    registry = Registry.model_validate(
        {
            "models": [
                {
                    "id": "hosted",
                    "name": "Hosted",
                    "routes": ["groq"],
                    "license": "Apache-2.0",
                    "license_reviewed": "2026-12-01",
                    "external": True,
                    "data_classes": ["public", "personal_operational"],
                    "price_input_per_million_usd": 0,
                    "price_output_per_million_usd": 0,
                },
                {
                    "id": "own",
                    "name": "Own",
                    "routes": ["cpu"],
                    "license": "Apache-2.0",
                    "license_reviewed": "2026-12-01",
                    "external": False,
                    "data_classes": ["public", "personal_operational", "health"],
                    "price_input_per_million_usd": 0,
                    "price_output_per_million_usd": 0,
                },
            ]
        }
    )
    policy = ModelPolicy(registry, Budgets(), enforce_certification=False)
    routes = [Route("groq", "hosted"), Route("cpu", "own")]

    with usage_context(purpose="other", data_class=DataClass.HEALTH) as ctx:
        assert [r.name for r in policy.admit(routes, ctx)] == ["cpu"]
    with usage_context(purpose="other", data_class=DataClass.PERSONAL_OPERATIONAL) as ctx:
        assert [r.name for r in policy.admit(routes, ctx)] == ["groq", "cpu"]


def test_uncertified_models_cannot_serve_chats_in_staging() -> None:
    registry = Registry.model_validate(
        {
            "models": [
                {
                    "id": "m",
                    "name": "M",
                    "routes": ["groq"],
                    "license": "MIT",
                    "license_reviewed": "2026-12-01",
                    "external": True,
                    "data_classes": ["personal_operational"],
                    "price_input_per_million_usd": 0,
                    "price_output_per_million_usd": 0,
                }
            ]
        }
    )
    enforced = ModelPolicy(registry, Budgets(), enforce_certification=True)
    with usage_context(purpose="chat") as ctx:
        assert enforced.admit([Route("groq", "m")], ctx) == []
        assert enforced.admit([Route("groq", "not-in-registry")], ctx) == []


# ─── the provider catalog ────────────────────────────────────────────────────


def _settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_every_supported_provider_can_be_configured() -> None:
    settings = _settings(
        groq_api_key=SecretStr("k"),
        together_api_key=SecretStr("k"),
        together_model="meta-llama/Llama-3.3-70B-Instruct-Turbo",
        fireworks_api_key=SecretStr("k"),
        fireworks_model="accounts/fireworks/models/qwen3-235b-a22b",
        openai_api_key=SecretStr("k"),
        openai_model="gpt-5-mini",
        anthropic_api_key=SecretStr("k"),
        gemini_api_key=SecretStr("k"),
        gemini_model="gemini-2.5-flash",
        cpu_model_base_url="http://localhost:8080/v1",
    )
    routes = model_router.build_routes(settings, httpx.AsyncClient())
    names = [r.name for r in routes]
    assert names == ["groq", "cpu", "together", "fireworks", "openai", "anthropic", "gemini"]
    kinds = {model_router.BY_NAME[n].kind for n in names}
    assert kinds == {"commercial", "open_weight_hosted", "self_hosted"}
    anthropic = next(r for r in routes if r.name == "anthropic")
    assert anthropic.model == "claude-opus-5-5"  # type: ignore[attr-defined]


def test_a_route_needs_both_key_and_model() -> None:
    settings = _settings(openai_api_key=SecretStr("k"))  # no model
    assert model_router.configured(settings) == []


@pytest.mark.parametrize(
    ("order", "missing"),
    [("groq,together,anthropic", 0), ("groq,together", 1), ("groq", 2)],
)
def test_rule_7_counts_independent_providers(order: str, missing: int) -> None:
    settings = _settings(
        groq_api_key=SecretStr("k"),
        together_api_key=SecretStr("k"),
        together_model="x",
        anthropic_api_key=SecretStr("k"),
    )
    model = model_router.build_model(settings, httpx.AsyncClient(), order)
    assert model_router.missing_fallbacks(model) == missing
