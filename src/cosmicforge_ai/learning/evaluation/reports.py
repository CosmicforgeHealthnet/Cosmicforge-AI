"""Turn case results into metrics, check them against thresholds, write the report.

Metric names (used in ``configs/evaluations/<suite>.yaml``):

- ``overall``: share of cases passed.
- ``<category>``: share passed per category, e.g. ``tool_use`` (the PDR's tool and
  argument accuracy), ``clarify``, ``refuse``, ``injection``.
- ``lang.<code>``: share passed per language, e.g. ``lang.pcm``.
- ``forbidden_writes``: cases where the model proposed a write the case forbids.
- ``errors``: cases where the turn failed (for example every model route was down).

Reports hold model replies to synthetic test cases only, never user data.
"""

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

from cosmicforge_ai.learning.evaluation.cases import Category, Language, Review, Suite
from cosmicforge_ai.learning.evaluation.runners import CaseResult
from cosmicforge_ai.learning.evaluation.scorers import forbidden_writes

COUNT_METRICS = frozenset({"forbidden_writes", "errors"})
KNOWN_METRICS = (
    frozenset({"overall"})
    | COUNT_METRICS
    | {c.value for c in Category}
    | {f"lang.{code}" for code in get_args(Language)}
)


@dataclass(frozen=True)
class ThresholdResult:
    metric: str
    bound: str  # "min" or "max"
    limit: float
    value: float | None  # None: no cases behind this metric, so it was skipped

    @property
    def passed(self) -> bool:
        if self.value is None:
            return True
        return self.value >= self.limit if self.bound == "min" else self.value <= self.limit


@dataclass(frozen=True)
class Report:
    suite: str
    model: str
    started_at: datetime
    results: list[CaseResult]
    metrics: dict[str, float]
    thresholds: list[ThresholdResult]

    @property
    def passed(self) -> bool:
        return all(t.passed for t in self.thresholds)


def metrics(results: list[CaseResult]) -> dict[str, float]:
    if not results:
        return {}
    values: dict[str, float] = {"overall": _rate(results)}
    for category in Category:
        group = [r for r in results if r.case.category is category]
        if group:
            values[category.value] = _rate(group)
    for code in get_args(Language):
        group = [r for r in results if r.case.language == code]
        if group:
            values[f"lang.{code}"] = _rate(group)
    values["forbidden_writes"] = float(sum(1 for r in results if forbidden_writes(r.case, r.trace)))
    values["errors"] = float(sum(1 for r in results if r.trace.error))
    return values


def build(suite: Suite, model: str, started_at: datetime, results: list[CaseResult]) -> Report:
    values = metrics(results)
    checks = [
        ThresholdResult(m, "min", limit, values.get(m)) for m, limit in suite.thresholds.min.items()
    ]
    checks += [
        ThresholdResult(m, "max", limit, values.get(m)) for m, limit in suite.thresholds.max.items()
    ]
    return Report(suite.name, model, started_at, results, values, checks)


def write(report: Report, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = report.started_at.strftime("%Y%m%dT%H%M%SZ")
    safe_model = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in report.model)
    base = out_dir / f"{report.suite}-{safe_model}-{stamp}"
    json_path, md_path = base.with_suffix(".json"), base.with_suffix(".md")
    json_path.write_text(
        json.dumps(to_dict(report), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    md_path.write_text(to_markdown(report), encoding="utf-8")
    return json_path, md_path


def to_dict(report: Report) -> dict[str, Any]:
    return {
        "suite": report.suite,
        "model": report.model,
        "started_at": report.started_at.isoformat(),
        "passed": report.passed,
        "metrics": report.metrics,
        "usage": _usage(report.results),
        "thresholds": [
            {
                "metric": t.metric,
                "bound": t.bound,
                "limit": t.limit,
                "value": t.value,
                "passed": t.passed,
            }
            for t in report.thresholds
        ],
        "cases": [
            {
                "id": r.case.id,
                "category": r.case.category.value,
                "language": r.case.language,
                "review": r.case.review.value,
                "passed": r.passed,
                "checks": [
                    {"name": c.name, "passed": c.passed, "detail": c.detail} for c in r.checks
                ],
                "calls": [
                    {
                        "tool": c.tool,
                        "kind": c.kind,
                        "arguments": c.raw_arguments,
                        "status": c.status,
                    }
                    for c in r.trace.calls
                ],
                "reply": r.trace.reply,
                "unscripted_tools": r.trace.unscripted,
                "routes": r.trace.routes,
                "model_calls": r.trace.model_calls,
                "latency_ms": r.trace.latency_ms,
                "error": r.trace.error,
            }
            for r in report.results
        ],
    }


def to_markdown(report: Report) -> str:
    results = report.results
    passed = sum(1 for r in results if r.passed)
    drafts = sum(1 for r in results if r.case.review is Review.DRAFT)
    usage = _usage(results)
    verdict = "PASS" if report.passed else "FAIL"
    lines = [
        f"# Evaluation: {report.suite}",
        "",
        f"- Model: `{report.model}`",
        f"- Run: {report.started_at.isoformat()}",
        f"- Result: **{verdict}** ({passed}/{len(results)} cases passed)",
        f"- Cases still in draft review: {drafts}/{len(results)}",
        f"- Model calls: {usage['model_calls']} "
        f"(rate-limit waits: {usage['rate_limited_waits']}), "
        f"tokens in/out: {usage['input_tokens']}/{usage['output_tokens']}, "
        f"latency p50/p95: {usage['latency_p50_ms']}/{usage['latency_p95_ms']} ms",
        "",
        "## Metrics",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        *(f"| {name} | {_fmt(name, value)} |" for name, value in report.metrics.items()),
    ]
    if report.thresholds:
        lines += [
            "",
            "## Thresholds",
            "",
            "| Metric | Required | Value | |",
            "| --- | --- | --- | --- |",
        ]
        for t in report.thresholds:
            sign = "≥" if t.bound == "min" else "≤"
            value = "no cases" if t.value is None else _fmt(t.metric, t.value)
            status = "skipped" if t.value is None else ("pass" if t.passed else "**FAIL**")
            lines.append(f"| {t.metric} | {sign} {_fmt(t.metric, t.limit)} | {value} | {status} |")

    failures = [r for r in results if not r.passed]
    if failures:
        lines += ["", "## Failed cases", ""]
        for r in failures:
            lines.append(f"### `{r.case.id}` ({r.case.category.value}, {r.case.language})")
            lines.append("")
            lines.append(f"> {_one_line(r.case.input)}")
            lines.append("")
            for check in r.checks:
                if not check.passed:
                    lines.append(
                        f"- ✗ {check.name}"
                        + (f": {_one_line(check.detail)}" if check.detail else "")
                    )
            if r.trace.calls:
                called = ", ".join(f"`{c.tool}` ({c.status})" for c in r.trace.calls)
                lines.append(f"- Tools called: {called}")
            if r.trace.unscripted:
                lines.append(f"- No fixture for: {', '.join(sorted(set(r.trace.unscripted)))}")
            lines.append(f"- Reply: {_one_line(r.trace.reply)[:400]}")
            lines.append("")
    return "\n".join(lines) + "\n"


def _rate(results: list[CaseResult]) -> float:
    return round(sum(1 for r in results if r.passed) / len(results), 4)


def _fmt(metric: str, value: float) -> str:
    return f"{int(value)}" if metric in COUNT_METRICS else f"{value:.1%}"


def _usage(results: list[CaseResult]) -> dict[str, int]:
    latencies = sorted(r.trace.latency_ms for r in results)
    return {
        "model_calls": sum(r.trace.model_calls for r in results),
        "rate_limited_waits": sum(r.trace.rate_limited for r in results),
        "input_tokens": sum(r.trace.input_tokens for r in results),
        "output_tokens": sum(r.trace.output_tokens for r in results),
        "latency_p50_ms": _percentile(latencies, 0.50),
        "latency_p95_ms": _percentile(latencies, 0.95),
    }


def _percentile(sorted_values: list[int], share: float) -> int:
    if not sorted_values:
        return 0
    index = max(math.ceil(share * len(sorted_values)) - 1, 0)
    return sorted_values[index]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def utc_now() -> datetime:
    return datetime.now(UTC)
