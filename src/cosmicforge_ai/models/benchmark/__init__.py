"""(C05/C22) The model benchmark: every candidate model on the same suites, compared per
task, and the cheapest model that reaches every target recommended (spec 14.1; PDR C05).

    python -m cosmicforge_ai.models.benchmark run --routes groq,cpu
    python -m cosmicforge_ai.models.benchmark run --routes groq,cpu --resume <benchmark id>

It is built on the evaluation harness (``learning/evaluation``): the same cases, scorers
and thresholds, with scripted tools so nothing is ever written to a product. On top it
measures latency (median and 95th percentile), tokens and cost per completed task, and
decides per task. The result is a recommendation for an ADR; nothing certifies itself.
"""

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from cosmicforge_ai.learning.evaluation.cases import Suite
from cosmicforge_ai.learning.evaluation.reports import Report
from cosmicforge_ai.models.registry import Registry

TASKS_PATH = Path("configs/models/benchmark.yaml")


def load_tasks(path: Path = TASKS_PATH) -> dict[str, list[str]]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    tasks = raw.get("tasks") or {}
    return {str(task): [str(s) for s in suites] for task, suites in tasks.items()}


def suite_hash(suite: Suite) -> str:
    """Identifies the exact cases and thresholds a run used."""
    payload = json.dumps(
        {
            "cases": [c.model_dump(mode="json") for c in suite.cases],
            "thresholds": suite.thresholds.model_dump(mode="json"),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def percentile(values: list[int], share: float) -> int:
    """Nearest-rank percentile; 0 for no values."""
    if not values:
        return 0
    ordered = sorted(values)
    rank = max(math.ceil(share * len(ordered)), 1)
    return ordered[rank - 1]


@dataclass(frozen=True)
class RunSummary:
    """One suite on one route: what the comparison and the decision need."""

    suite: str
    route: str
    model: str
    cases: int
    passed: bool
    failed_thresholds: list[str]
    metrics: dict[str, float]
    p50_ms: int
    p95_ms: int
    tokens_per_case: int
    cost_per_case_usd: float
    priced: bool  # False: the model isn't in the registry, so cost is unknown (shown as 0)
    rate_limited: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunSummary":
        return cls(**data)


def summarize(report: Report, route: str, models: Registry) -> RunSummary:
    traces = [r.trace for r in report.results]
    latencies = [t.latency_ms for t in traces if not t.error]
    tokens = [t.input_tokens + t.output_tokens for t in traces]
    entry = models.get(report.model)
    costs = [entry.cost_micro_usd(t.input_tokens, t.output_tokens) if entry else 0 for t in traces]
    n = len(traces) or 1
    return RunSummary(
        suite=report.suite,
        route=route,
        model=report.model.split(":", 1)[-1],
        cases=len(traces),
        passed=report.passed,
        failed_thresholds=[
            f"{t.metric} {'>=' if t.bound == 'min' else '<='} {t.limit:g} (got {t.value:.3g})"
            for t in report.thresholds
            if not t.passed and t.value is not None
        ],
        metrics=dict(report.metrics),
        p50_ms=percentile(latencies, 0.5),
        p95_ms=percentile(latencies, 0.95),
        tokens_per_case=sum(tokens) // n,
        cost_per_case_usd=round(sum(costs) / n / 1_000_000, 6),
        priced=entry is not None,
        rate_limited=sum(t.rate_limited for t in traces),
    )


@dataclass(frozen=True)
class Candidate:
    route: str
    model: str
    qualified: bool
    missing: list[str]  # suites not run on this route
    failed: list[str]  # "suite: threshold" that failed
    cost_per_task_usd: float  # average over the task's suites
    p95_ms: int


@dataclass(frozen=True)
class Decision:
    task: str
    suites: list[str]
    candidates: list[Candidate] = field(default_factory=list)
    chosen: Candidate | None = None


def decide(summaries: list[RunSummary], tasks: dict[str, list[str]]) -> list[Decision]:
    decisions: list[Decision] = []
    routes = list(dict.fromkeys(s.route for s in summaries))
    for task, suites in tasks.items():
        candidates: list[Candidate] = []
        for route in routes:
            runs = {s.suite: s for s in summaries if s.route == route and s.suite in suites}
            if not runs:
                continue
            missing = [name for name in suites if name not in runs]
            failed = [
                f"{name}: {why}" for name, run in runs.items() for why in run.failed_thresholds
            ]
            failed += [
                f"{name}: failed"
                for name, run in runs.items()
                if not run.passed and not run.failed_thresholds
            ]
            candidates.append(
                Candidate(
                    route=route,
                    model=next(iter(runs.values())).model,
                    qualified=not missing and all(run.passed for run in runs.values()),
                    missing=missing,
                    failed=failed,
                    cost_per_task_usd=round(
                        sum(r.cost_per_case_usd for r in runs.values()) / len(runs), 6
                    ),
                    p95_ms=max(r.p95_ms for r in runs.values()),
                )
            )
        qualified = [c for c in candidates if c.qualified]
        chosen = min(qualified, key=lambda c: (c.cost_per_task_usd, c.p95_ms), default=None)
        decisions.append(Decision(task, suites, candidates, chosen))
    return decisions


def to_markdown(benchmark_id: str, summaries: list[RunSummary], decisions: list[Decision]) -> str:
    lines = [
        f"# Model benchmark {benchmark_id}",
        "",
        "Every model on the same suites (spec 14.1). Cost is the provider's list price for "
        "the tokens used, per case. Latency is per case, end to end.",
        "",
        "## Decision per task",
        "",
    ]
    for d in decisions:
        if d.chosen:
            lines.append(
                f"- **{d.task}** ({', '.join(d.suites)}): **{d.chosen.route} "
                f"`{d.chosen.model}`** is the cheapest model that passes every suite "
                f"(${d.chosen.cost_per_task_usd:.6f} per task, p95 {d.chosen.p95_ms} ms)."
            )
        else:
            lines.append(f"- **{d.task}** ({', '.join(d.suites)}): **no model qualifies yet.**")
        for c in d.candidates:
            if c.qualified:
                continue
            why = "; ".join(c.failed[:4] + [f"{s}: not run" for s in c.missing]) or "failed"
            lines.append(f"  - {c.route} `{c.model}`: {why}")
    lines += [
        "",
        "## Results",
        "",
        "| Suite | Route | Model | Cases | Pass | Overall | Pidgin | p50 ms | p95 ms "
        "| Tokens/case | $/case |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in sorted(summaries, key=lambda s: (s.suite, s.route)):
        pcm = s.metrics.get("lang.pcm")
        lines.append(
            f"| {s.suite} | {s.route} | `{s.model}` | {s.cases} | "
            f"{'PASS' if s.passed else 'FAIL'} | {s.metrics.get('overall', 0):.1%} | "
            f"{'-' if pcm is None else f'{pcm:.1%}'} | {s.p50_ms} | {s.p95_ms} | "
            f"{s.tokens_per_case} | "
            f"{f'{s.cost_per_case_usd:.6f}' if s.priced else 'unpriced'} |"
        )
    lines += [
        "",
        "A recommendation, not a certification: record it in an ADR and add "
        "`certified` to `configs/models/registry.yaml` in a reviewed change.",
        "",
    ]
    return "\n".join(lines)
