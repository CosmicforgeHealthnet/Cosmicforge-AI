"""The model registry and policy: data classes, certification (enforced outside
development), provider and product budgets."""

import asyncio
from datetime import date
from pathlib import Path

import pytest

from cosmicforge_ai.models.registry import (
    Certification,
    ModelEntry,
    Registry,
    RegistryError,
    load,
)
from cosmicforge_ai.models.registry.policy import Budgets, ModelPolicy, Totals, load_budgets
from cosmicforge_ai.models.usage.context import UsageContext
from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.shared.errors import PlatformError

CERT = Certification(run="r1", on=date(2026, 12, 21), adr="docs/adr/0004.md")


def entry(
    model_id: str,
    *,
    external: bool = True,
    health: bool = False,
    certified: tuple[str, ...] = ("assistant", "brain"),
) -> ModelEntry:
    classes = {DataClass.PUBLIC, DataClass.PERSONAL_OPERATIONAL}
    if health:
        classes.add(DataClass.HEALTH)
    return ModelEntry(
        id=model_id,
        name=model_id,
        routes=["r"],
        license="Apache-2.0",
        license_reviewed=date(2026, 12, 21),
        external=external,
        data_classes=frozenset(classes),
        price_input_per_million_usd=1,
        price_output_per_million_usd=2,
        certified={t: CERT for t in certified},
    )


class Route:
    def __init__(self, name: str, model: str) -> None:
        self.name, self.model = name, model


GROQ, CPU = Route("groq", "big"), Route("cpu", "small")
CHAT = UsageContext(purpose="chat", product="sandbox")


def names(routes: list[Route]) -> list[str]:
    return [r.name for r in routes]


def test_health_data_never_goes_to_a_model_not_allowed_it() -> None:
    policy = ModelPolicy(
        Registry(models=[entry("big"), entry("small", external=False, health=True)]), Budgets()
    )
    health_chat = UsageContext(purpose="chat", product="healthnet", data_class=DataClass.HEALTH)
    assert names(policy.admit([GROQ, CPU], health_chat)) == ["cpu"]
    assert names(policy.admit([GROQ, CPU], CHAT)) == ["groq", "cpu"]


def test_uncertified_models_are_refused_in_staging_and_allowed_in_development() -> None:
    models = Registry(models=[entry("big"), entry("small", certified=("brain",))])
    enforced = ModelPolicy(models, Budgets(), enforce_certification=True)
    development = ModelPolicy(models, Budgets(), enforce_certification=False)
    assert names(enforced.admit([GROQ, CPU], CHAT)) == ["groq"]
    assert names(development.admit([GROQ, CPU], CHAT)) == ["groq", "cpu"]
    # Certified for the brain, so the brain may use it.
    brain = UsageContext(purpose="brain", data_class=DataClass.PUBLIC)
    assert names(enforced.admit([GROQ, CPU], brain)) == ["groq", "cpu"]


def test_unregistered_models_are_refused_when_enforced() -> None:
    policy = ModelPolicy(Registry(models=[entry("big")]), Budgets(), enforce_certification=True)
    assert names(policy.admit([GROQ, Route("x", "unknown")], CHAT)) == ["groq"]


def test_evaluations_may_run_uncertified_models() -> None:
    policy = ModelPolicy(Registry(models=[entry("big", certified=())]), Budgets())
    assert names(policy.admit([GROQ], UsageContext(purpose="evaluation"))) == ["groq"]


async def test_a_provider_over_budget_is_skipped_and_hq_is_told_once() -> None:
    alerts: list[tuple[str, str]] = []

    async def alert(kind: str, key: str) -> None:
        alerts.append((kind, key))

    async def totals() -> Totals:
        return Totals(provider_micro_usd={"groq": 20_000_000})

    policy = ModelPolicy(
        Registry(models=[entry("big"), entry("small")]),
        Budgets.model_validate({"providers": {"groq": {"daily_usd": 20}}}),
        totals=totals,
        alert=alert,
    )
    await policy.refresh()
    assert names(policy.admit([GROQ, CPU], CHAT)) == ["cpu"]
    assert names(policy.admit([GROQ, CPU], CHAT)) == ["cpu"]
    await asyncio.sleep(0)
    assert alerts == [("provider", "groq")]


async def test_a_product_over_budget_is_refused_until_tomorrow() -> None:
    async def totals() -> Totals:
        return Totals(product_tokens={"sandbox": 2_000_000})

    policy = ModelPolicy(
        Registry(models=[]),
        Budgets.model_validate({"products": {"sandbox": {"daily_tokens": 2_000_000}}}),
        totals=totals,
    )
    with pytest.raises(PlatformError) as refused:
        await policy.ensure_product_budget("sandbox")
    assert (refused.value.code, refused.value.status) == ("PRODUCT_BUDGET_REACHED", 429)
    await policy.ensure_product_budget("karryam")  # no budget set: no limit


async def test_budgets_keep_working_when_totals_are_unavailable() -> None:
    async def down() -> Totals:
        raise ConnectionError("database down")

    policy = ModelPolicy(
        Registry(models=[entry("big")]),
        Budgets.model_validate({"providers": {"groq": {"daily_usd": 1}}}),
        totals=down,
    )
    await policy.refresh()
    assert names(policy.admit([GROQ], CHAT)) == ["groq"]


def test_the_committed_registry_and_budgets_load() -> None:
    models = load()
    gpt = models.get("groq:openai/gpt-oss-120b")
    assert gpt is not None and gpt.training_use and gpt.license == "Apache-2.0"
    assert DataClass.HEALTH not in gpt.data_classes  # external: never health data
    assert all(m.price_input_per_million_usd >= 0 for m in models.models)
    load_budgets()


def test_a_broken_registry_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text("models:\n  - id: a\n", encoding="utf-8")
    with pytest.raises(RegistryError):
        load(path)


def test_cost_is_in_millionths_of_a_dollar() -> None:
    assert entry("big").cost_micro_usd(1_000_000, 500_000) == 2_000_000
