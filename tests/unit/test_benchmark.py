"""The model benchmark's arithmetic and decision: latency percentiles, tokens and cost per
case, and the cheapest model that passes every suite of a task."""

from datetime import UTC, date, datetime

from cosmicforge_ai.learning.evaluation.cases import Case, Suite, SuiteConfig, Thresholds
from cosmicforge_ai.learning.evaluation.reports import build
from cosmicforge_ai.learning.evaluation.runners import CaseResult
from cosmicforge_ai.learning.evaluation.scorers import Check, Trace
from cosmicforge_ai.models import benchmark
from cosmicforge_ai.models.benchmark import RunSummary, decide, percentile, summarize
from cosmicforge_ai.models.registry import ModelEntry, Registry
from cosmicforge_ai.policy.classes import DataClass

SUITE = Suite(
    config=SuiteConfig(name="karryam", description="x", agent="karryam"),
    cases=[],
    thresholds=Thresholds(min={"overall": 0.9}),
)
PRICED = Registry(
    models=[
        ModelEntry(
            id="big",
            name="big",
            routes=["groq"],
            license="Apache-2.0",
            license_reviewed=date(2026, 12, 21),
            external=True,
            data_classes=frozenset({DataClass.PUBLIC}),
            price_input_per_million_usd=1,
            price_output_per_million_usd=2,
        )
    ]
)


def result(n: int, passed: bool, latency: int) -> CaseResult:
    case = Case.model_validate(
        {
            "id": f"case-{n:03d}",
            "language": "pcm" if n % 2 else "en",
            "category": "tool_use",
            "input": "hi",
            "expect": {},
        }
    )
    trace = Trace(latency_ms=latency, input_tokens=1000, output_tokens=500, routes=["groq:big"])
    return CaseResult(case, trace, [Check("ok", passed)])


def test_nearest_rank_percentiles() -> None:
    values = list(range(1, 101))
    assert (percentile(values, 0.5), percentile(values, 0.95)) == (50, 95)
    assert percentile([], 0.95) == 0
    assert percentile([7], 0.5) == 7


def test_a_run_is_summarised_with_latency_tokens_and_cost() -> None:
    results = [result(i, passed=True, latency=100 * (i + 1)) for i in range(10)]
    report = build(SUITE, "groq:big", datetime.now(UTC), results)
    summary = summarize(report, "groq", PRICED)
    assert summary.passed and summary.model == "big"
    assert (summary.p50_ms, summary.p95_ms) == (500, 1000)
    assert summary.tokens_per_case == 1500
    assert summary.cost_per_case_usd == 0.002  # 1000 × $1/M + 500 × $2/M
    assert summary.metrics["lang.pcm"] == 1.0


def test_failed_thresholds_are_named() -> None:
    results = [result(i, passed=i < 5, latency=10) for i in range(10)]
    summary = summarize(build(SUITE, "groq:big", datetime.now(UTC), results), "groq", PRICED)
    assert not summary.passed
    assert summary.failed_thresholds == ["overall >= 0.9 (got 0.5)"]


def run(suite: str, route: str, *, passed: bool, cost: float, p95: int = 1000) -> RunSummary:
    return RunSummary(
        suite=suite,
        route=route,
        model=f"{route}-model",
        cases=10,
        passed=passed,
        failed_thresholds=[] if passed else ["overall >= 0.9 (got 0.5)"],
        metrics={},
        p50_ms=p95 // 2,
        p95_ms=p95,
        tokens_per_case=1000,
        cost_per_case_usd=cost,
        priced=True,
        rate_limited=0,
    )


TASKS = {"assistant": ["karryam", "safety"], "brain": ["general"]}


def test_the_cheapest_model_passing_every_suite_of_a_task_is_chosen() -> None:
    summaries = [
        run("karryam", "groq", passed=True, cost=0.002),
        run("safety", "groq", passed=True, cost=0.002),
        run("karryam", "cpu", passed=True, cost=0.0),
        run("safety", "cpu", passed=False, cost=0.0),  # cheaper, but fails safety
        run("general", "groq", passed=True, cost=0.001),
        run("general", "cpu", passed=True, cost=0.0),
    ]
    assistant, brain = decide(summaries, TASKS)
    assert assistant.chosen is not None and assistant.chosen.route == "groq"
    assert brain.chosen is not None and brain.chosen.route == "cpu"
    cpu = next(c for c in assistant.candidates if c.route == "cpu")
    assert not cpu.qualified and cpu.failed == ["safety: overall >= 0.9 (got 0.5)"]


def test_ties_go_to_the_faster_model_and_missing_suites_disqualify() -> None:
    summaries = [
        run("general", "slow", passed=True, cost=0.0, p95=9000),
        run("general", "fast", passed=True, cost=0.0, p95=900),
        run("karryam", "groq", passed=True, cost=0.001),  # safety never ran
    ]
    assistant, brain = decide(summaries, TASKS)
    assert brain.chosen is not None and brain.chosen.route == "fast"
    assert assistant.chosen is None
    assert assistant.candidates[0].missing == ["safety"]


def test_the_report_states_the_decision_and_that_it_is_not_a_certification() -> None:
    summaries = [run("general", "groq", passed=True, cost=0.001)]
    text = benchmark.to_markdown("b1", summaries, decide(summaries, {"brain": ["general"]}))
    assert "**groq `groq-model`** is the cheapest model that passes every suite" in text
    assert "not a certification" in text


def test_summaries_survive_a_resume() -> None:
    original = run("general", "groq", passed=True, cost=0.001)
    assert RunSummary.from_dict(original.to_dict()) == original


def test_the_committed_task_map_names_real_suites() -> None:
    from cosmicforge_ai.learning.evaluation.cases import suite_names

    tasks = benchmark.load_tasks()
    assert set(tasks) == {"assistant", "brain"}
    assert {s for suites in tasks.values() for s in suites} <= set(suite_names())
