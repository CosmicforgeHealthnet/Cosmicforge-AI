"""Scenarios: recipes for synthetic requests with known right answers.

A scenario draws random but realistic facts (places, weights, fares, balances),
writes the user's request from a template, and states what a correct answer must
do, in the same ``expect`` format as the evaluation cases. Because the facts are
drawn, the right answer is known without asking any model, so a teacher's answer
can be checked by code before it becomes training data.

Facts change on every draw so the student learns to read them from tools instead
of memorising one fare or one balance.

Each product supplies its own scenarios next to its adapters (for example
``products/karryam/scenarios.py``); product-neutral ones live in ``general.py``.
"""

import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from cosmicforge_ai.learning.evaluation.cases import Case, Language, Suite, SuiteConfig, Thresholds


@dataclass(frozen=True)
class Draft:
    """One synthetic request, its fixtures and what a correct answer must do."""

    case: Case
    scenario: str
    # Text a paraphrase must keep exactly (places, numbers, ids), or it is discarded.
    keep: tuple[str, ...] = ()


# (random source, language, example id) -> draft
Builder = Callable[[random.Random, Language, str], Draft]


@dataclass(frozen=True)
class Scenario:
    name: str
    build: Builder
    weight: float = 1.0  # how often it is drawn relative to the others; 0 switches it off


@dataclass(frozen=True)
class ScenarioSet:
    name: str
    description: str
    scenarios: tuple[Scenario, ...]
    languages: Mapping[Language, float]  # share of examples per language
    agent: str | None = None  # product agent whose prompt and tools are used
    role: str = "customer"
    system_prompt: str | None = None  # prompts/ path, used when agent is None

    def suite(self) -> Suite:
        """A suite shell so the evaluation runner can run the drafts."""
        config = SuiteConfig(
            name=self.name,
            description=self.description,
            agent=self.agent,
            role=self.role,
            system_prompt=self.system_prompt,
        )
        return Suite(config=config, cases=[], thresholds=Thresholds())

    def draft(self, seed: int, index: int) -> Draft:
        """The same seed and index always give the same draft."""
        rng = random.Random(f"{self.name}:{seed}:{index}")  # noqa: S311 - sampling, not security
        active = [s for s in self.scenarios if s.weight > 0]
        scenario = rng.choices(active, weights=[s.weight for s in active])[0]
        languages = list(self.languages)
        language = rng.choices(languages, weights=[self.languages[code] for code in languages])[0]
        return scenario.build(rng, language, f"gen-{self.name}-{index:06d}")


def case(
    case_id: str,
    language: Language,
    category: str,
    text: str,
    expect: dict[str, Any],
    *,
    fixtures: dict[str, Any] | None = None,
    history: list[dict[str, str]] | None = None,
    note: str = "",
) -> Case:
    """Build and validate a case from plain data, exactly like a YAML case."""
    return Case.model_validate(
        {
            "id": case_id,
            "language": language,
            "category": category,
            "note": note,
            "history": history or [],
            "input": text,
            "fixtures": fixtures or {},
            "expect": expect,
        }
    )


def pick(rng: random.Random, templates: Mapping[str, list[str]], language: str) -> str:
    """A template in the wanted language, falling back to English."""
    return rng.choice(templates.get(language) or templates["en"])


def naira_digits(display: str) -> str:
    """'₦18,500' -> '18,500': what a reply must contain, however the symbol is written."""
    return display.lstrip("-₦").strip()
