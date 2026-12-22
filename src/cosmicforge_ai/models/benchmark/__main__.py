"""Command line for the model benchmark.

    python -m cosmicforge_ai.models.benchmark run --routes groq,cpu
    python -m cosmicforge_ai.models.benchmark run --routes groq --tasks brain
    python -m cosmicforge_ai.models.benchmark run --routes groq,cpu --resume <benchmark id>

Each (route, suite) result is saved as soon as it finishes, under
``var/benchmarks/<benchmark id>/``, so an interrupted run resumes where it stopped.
Runs are also stored in ``evaluation_runs`` when the database is reachable
(``--no-store`` skips that). Exit code: 0 when every task has a qualifying model,
1 when one has none, 2 on bad input.
"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.learning.evaluation import reports, store
from cosmicforge_ai.learning.evaluation.cases import REPO_ROOT, Suite, load_suite
from cosmicforge_ai.learning.evaluation.reports import Report
from cosmicforge_ai.learning.evaluation.runners import CaseResult, run_suite
from cosmicforge_ai.learning.evaluation.validation import suite_problems
from cosmicforge_ai.models import benchmark
from cosmicforge_ai.models.registry import registry
from cosmicforge_ai.models.router import build_routes
from cosmicforge_ai.models.usage import usage_context
from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.shared.config.settings import Settings, get_settings

DEFAULT_OUT = REPO_ROOT / "var" / "benchmarks"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.models.benchmark")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="benchmark routes on every task's suites")
    run.add_argument("--routes", required=True, help="comma-separated, e.g. groq,cpu")
    run.add_argument("--tasks", default="all", help="comma-separated tasks, or all")
    run.add_argument("--concurrency", type=int, default=1)
    run.add_argument("--resume", help="continue an earlier benchmark by its id")
    run.add_argument("--out", type=Path, default=DEFAULT_OUT)
    run.add_argument("--no-store", action="store_true", help="don't save runs to the database")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    tasks = benchmark.load_tasks()
    if args.tasks != "all":
        wanted = [t.strip() for t in args.tasks.split(",")]
        unknown = [t for t in wanted if t not in tasks]
        if unknown:
            print(f"Unknown tasks {unknown}; known: {sorted(tasks)}", file=sys.stderr)
            return 2
        tasks = {t: tasks[t] for t in wanted}
    suites = list(dict.fromkeys(s for names in tasks.values() for s in names))
    benchmark_id = args.resume or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = args.out / benchmark_id
    folder.mkdir(parents=True, exist_ok=True)
    db = _database(settings) if not args.no_store else None

    summaries: list[benchmark.RunSummary] = []
    async with httpx.AsyncClient() as http:
        tools, _ = build_tools(settings, http)
        routes = {r.name: r for r in build_routes(settings, http)}
        names = [n.strip() for n in args.routes.split(",") if n.strip()]
        missing = [n for n in names if n not in routes]
        if missing:
            print(f"Routes not configured: {missing} (see .env.example)", file=sys.stderr)
            return 2
        for name in suites:
            if suite_problems(load_suite(name), tools):
                print(f"{name}: invalid suite; run the evaluation `validate`", file=sys.stderr)
                return 2

        for route in names:
            for name in suites:
                saved = folder / f"{name}--{route}.json"
                if saved.exists():
                    summary = benchmark.RunSummary.from_dict(json.loads(saved.read_text("utf-8")))
                    print(f"{route} {name}: already done ({'PASS' if summary.passed else 'FAIL'})")
                    summaries.append(summary)
                    continue
                suite = load_suite(name)
                print(f"{route} {name}: {len(suite.cases)} cases", flush=True)
                started = reports.utc_now()
                with usage_context(purpose="evaluation"):
                    results = await run_suite(
                        suite,
                        routes[route],
                        tools,
                        concurrency=args.concurrency,
                        on_result=_progress,
                    )
                report = reports.build(suite, _model(results, route), started, results)
                reports.write(report, folder / "reports")
                summary = benchmark.summarize(report, route, registry())
                saved.write_text(json.dumps(summary.to_dict(), indent=2), encoding="utf-8")
                summaries.append(summary)
                if db is not None:
                    await _store(db, report, route, suite, summary, benchmark_id)
                print(
                    f"{route} {name}: {'PASS' if summary.passed else 'FAIL'}  "
                    f"overall {summary.metrics.get('overall', 0):.1%}  "
                    f"p95 {summary.p95_ms} ms",
                    flush=True,
                )

    decisions = benchmark.decide(summaries, tasks)
    markdown = benchmark.to_markdown(benchmark_id, summaries, decisions)
    (folder / "benchmark.md").write_text(markdown, encoding="utf-8")
    print()
    print(markdown)
    print(f"Saved: {folder / 'benchmark.md'}")
    return 0 if all(d.chosen for d in decisions) else 1


def _model(results: list[CaseResult], route: str) -> str:
    for result in results:
        if result.trace.routes:
            return result.trace.routes[0]
    return route


def _progress(result: CaseResult) -> None:
    mark = "pass" if result.passed else ("ERROR" if result.trace.error else "fail")
    print(f"  {mark:<5} {result.case.id}", flush=True)


def _database(settings: Settings) -> async_sessionmaker[AsyncSession] | None:
    try:
        return create_session_factory(create_engine(settings))
    except Exception as exc:
        print(f"Database unavailable, runs kept in files only ({type(exc).__name__})")
        return None


async def _store(
    db: async_sessionmaker[AsyncSession],
    report: Report,
    route: str,
    suite: Suite,
    summary: benchmark.RunSummary,
    benchmark_id: str,
) -> None:
    try:
        await store.save_run(
            db,
            report,
            route=route,
            suite_hash=benchmark.suite_hash(suite),
            finished_at=datetime.now(UTC),
            benchmark_id=_uuid_for(benchmark_id),
            extra_metrics={
                "p50_ms": summary.p50_ms,
                "p95_ms": summary.p95_ms,
                "tokens_per_case": summary.tokens_per_case,
                "cost_per_case_usd": summary.cost_per_case_usd,
            },
        )
    except Exception as exc:
        print(f"  (not stored in the database: {type(exc).__name__})")


def _uuid_for(benchmark_id: str) -> str:
    """A stable 36-character id for the benchmark folder name."""
    return str(uuid5(NAMESPACE_URL, f"cosmicforge-benchmark:{benchmark_id}"))


if __name__ == "__main__":
    sys.exit(main())
