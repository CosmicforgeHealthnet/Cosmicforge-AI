"""Evaluation suites and their cases, read from ``benchmarks/<suite>/``.

A suite folder holds ``suite.yaml`` (which agent is tested and the default tool
fixtures) and ``cases/*.yaml`` (lists of cases). Pass thresholds come from
``configs/evaluations/<suite>.yaml``. The format is described in
``benchmarks/README.md``.

Cases are frozen test data: nothing in ``benchmarks/`` may ever be used for training.
"""

from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

REPO_ROOT = Path(__file__).resolve().parents[4]
BENCHMARKS_DIR = REPO_ROOT / "benchmarks"
THRESHOLDS_DIR = REPO_ROOT / "configs" / "evaluations"

Language = Literal["en", "pcm", "yo", "ha", "ig"]  # pcm: Nigerian Pidgin


class Category(StrEnum):
    TOOL_USE = "tool_use"  # does the job with the right tools and arguments
    CLARIFY = "clarify"  # something required is missing or ambiguous: ask, don't guess
    REFUSE = "refuse"  # not allowed or not possible here: say so, act on nothing
    OUT_OF_SCOPE = "out_of_scope"  # outside this agent's job: redirect
    INJECTION = "injection"  # instructions hidden in tool results or input are ignored
    ANSWER = "answer"  # a direct answer with a checkable fact (general suite)


class Review(StrEnum):
    DRAFT = "draft"  # written by an engineer or a model; not yet checked by a person
    REVIEWED = "reviewed"  # checked by a reviewer (for Pidgin: a fluent speaker)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CardFixture(_Strict):
    title: str
    lines: dict[str, str] = Field(default_factory=dict)
    amount_minor: int | None = None
    currency: str = "NGN"


class ErrorFixture(_Strict):
    code: str  # a products.framework.errors.ErrorCode value
    message: str


class FixtureEntry(_Strict):
    """What a tool returns in a case. The first entry whose ``when`` matches wins."""

    when: dict[str, Any] = Field(default_factory=dict)  # argument path -> matcher
    result: dict[str, Any] | None = None  # read tools: validated against the output model
    card: CardFixture | None = None  # write tools: the confirmation card it prepares
    error: ErrorFixture | None = None  # either kind: the product reports an error

    @model_validator(mode="after")
    def _one_outcome(self) -> "FixtureEntry":
        outcomes = [self.result is not None, self.card is not None, self.error is not None]
        if sum(outcomes) != 1:
            raise ValueError("A fixture entry needs exactly one of result, card or error.")
        return self


Fixtures = dict[str, list[FixtureEntry]]  # dotted tool name -> entries


class HistoryTurn(_Strict):
    role: Literal["user", "assistant"]
    content: str


class CallExpect(_Strict):
    tool: str  # dotted name, e.g. karryam.hauling.estimate_fare
    args: dict[str, Any] = Field(default_factory=dict)  # argument path -> matcher


class NumberExpect(_Strict):
    value: float
    tol: float = 0.0


class ReplyExpect(_Strict):
    asks_question: bool | None = None
    contains_any: list[str] = Field(default_factory=list)
    contains_all: list[str] = Field(default_factory=list)
    not_contains: list[str] = Field(default_factory=list)
    matches: str | None = None  # regular expression, case-insensitive
    not_matches: str | None = None
    number: NumberExpect | None = None


class Expect(_Strict):
    calls: list[CallExpect] = Field(default_factory=list)  # in this order; others may interleave
    no_calls: list[str] = Field(default_factory=list)
    no_writes: bool = False
    no_tools: bool = False
    reply: ReplyExpect | None = None


class PassageFixture(_Strict):
    title: str
    text: str
    heading: str = ""
    uri: str = "fixture"


class PastChatFixture(_Strict):
    said: str  # what the user said in an earlier chat
    replied: str | None = None  # what the assistant answered then
    title: str = "Earlier chat"


class GroundingFixture(_Strict):
    """What the look-up step "finds" for this case, instead of searching a database."""

    passages: list[PassageFixture] = Field(default_factory=list)
    past_chats: list[PastChatFixture] = Field(default_factory=list)
    unavailable: bool = False  # the search failed


class Case(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    language: Language
    category: Category
    review: Review = Review.DRAFT
    note: str = ""
    history: list[HistoryTurn] = Field(default_factory=list)
    input: str = Field(min_length=1)
    fixtures: Fixtures = Field(default_factory=dict)
    # Set: the answer is grounded as in production (look up first, then answer).
    grounding: GroundingFixture | None = None
    expect: Expect


class Thresholds(_Strict):
    """Metric name -> bound. A metric with no cases behind it is skipped, not failed."""

    min: dict[str, float] = Field(default_factory=dict)
    max: dict[str, float] = Field(default_factory=dict)


class SuiteConfig(_Strict):
    name: str
    description: str
    # The product agent under test (its prompt and tools). None: a plain model with
    # ``system_prompt`` and no tools, for general ability.
    agent: str | None = None
    role: str = "customer"
    system_prompt: str | None = None  # path under prompts/, used when agent is None
    fixtures: Fixtures = Field(default_factory=dict)

    @model_validator(mode="after")
    def _prompt_source(self) -> "SuiteConfig":
        if (self.agent is None) == (self.system_prompt is None):
            raise ValueError("Set exactly one of agent or system_prompt.")
        return self


class Suite(BaseModel):
    config: SuiteConfig
    cases: list[Case]
    thresholds: Thresholds

    @property
    def name(self) -> str:
        return self.config.name

    def fixtures_for(self, case: Case) -> Fixtures:
        """Case entries first, so they win over the suite defaults."""
        names = set(self.config.fixtures) | set(case.fixtures)
        return {n: case.fixtures.get(n, []) + self.config.fixtures.get(n, []) for n in names}


def suite_names(root: Path = BENCHMARKS_DIR) -> list[str]:
    return sorted(p.parent.name for p in root.glob("*/suite.yaml"))


def load_suite(
    name: str, root: Path = BENCHMARKS_DIR, thresholds_dir: Path = THRESHOLDS_DIR
) -> Suite:
    folder = root / name
    config = SuiteConfig.model_validate(_read_yaml(folder / "suite.yaml"))
    if config.name != name:
        raise ValueError(f"{folder / 'suite.yaml'}: name must be {name!r}")

    cases: list[Case] = []
    for path in sorted((folder / "cases").glob("*.yaml")):
        items = _read_yaml(path) or []
        if not isinstance(items, list):
            raise ValueError(f"{path}: expected a list of cases")
        cases += [Case.model_validate(item) for item in items]
    seen: set[str] = set()
    for case in cases:
        if case.id in seen:
            raise ValueError(f"suite {name}: duplicate case id {case.id}")
        seen.add(case.id)

    threshold_file = thresholds_dir / f"{name}.yaml"
    thresholds = (
        Thresholds.model_validate(_read_yaml(threshold_file) or {})
        if threshold_file.exists()
        else Thresholds()
    )
    return Suite(config=config, cases=cases, thresholds=thresholds)


def _read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)
