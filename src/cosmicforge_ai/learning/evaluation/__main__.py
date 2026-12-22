"""Command line: list, validate and run evaluation suites.

    python -m cosmicforge_ai.learning.evaluation list
    python -m cosmicforge_ai.learning.evaluation validate
    python -m cosmicforge_ai.learning.evaluation run --suite karryam --route groq
    python -m cosmicforge_ai.learning.evaluation run --suite all --route cpu --concurrency 1

``--route`` is a configured model route (``groq``, ``cpu``, ``openrouter``) or
``failover`` for the production routing profile. Exit code: 0 when every
threshold passes, 1 when one fails, 2 when a suite is invalid or the route is
not configured.
"""

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

import httpx

from cosmicforge_ai.learning.evaluation import reports
from cosmicforge_ai.learning.evaluation.cases import REPO_ROOT, load_suite, suite_names
from cosmicforge_ai.learning.evaluation.runners import CaseResult, run_suite
from cosmicforge_ai.learning.evaluation.validation import suite_problems
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import ChatModel
from cosmicforge_ai.models.router import build_routes
from cosmicforge_ai.models.usage import usage_context
from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.shared.config.settings import Settings, get_settings

DEFAULT_OUT = REPO_ROOT / "var" / "evaluations"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.learning.evaluation")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list suites and case counts")
    check = commands.add_parser("validate", help="check suites without calling a model")
    check.add_argument("--suite", default="all")
    run = commands.add_parser("run", help="run suites against a model route")
    run.add_argument("--suite", default="all")
    run.add_argument("--route", required=True, help="groq, cpu, openrouter or failover")
    run.add_argument(
        "--case", action="append", default=[], help="run only this case id (repeatable)"
    )
    run.add_argument("--concurrency", type=int, default=2)
    run.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    if args.command == "list":
        for name in suite_names():
            suite = load_suite(name)
            print(f"{name:<12} {len(suite.cases):>4} cases  {suite.config.description}")
        return 0
    if args.command == "validate":
        return asyncio.run(_validate(_selected(args.suite)))
    return asyncio.run(_run(args))


def _selected(name: str) -> list[str]:
    return suite_names() if name == "all" else [name]


async def _validate(names: list[str]) -> int:
    settings = get_settings()
    async with httpx.AsyncClient() as http:
        tools, _ = build_tools(settings, http)
        failed = False
        for name in names:
            problems = suite_problems(load_suite(name), tools)
            print(f"{name}: {'ok' if not problems else f'{len(problems)} problem(s)'}")
            for problem in problems:
                print(f"  - {problem}")
            failed = failed or bool(problems)
    return 2 if failed else 0


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    exit_code = 0
    async with httpx.AsyncClient() as http:
        tools, _ = build_tools(settings, http)
        model = _model(settings, http, args.route)
        if model is None:
            print(f"Route {args.route!r} is not configured (see .env.example).", file=sys.stderr)
            return 2
        for name in _selected(args.suite):
            suite = load_suite(name)
            problems = suite_problems(suite, tools)
            if problems:
                print(f"{name}: invalid suite, run `validate` for details", file=sys.stderr)
                return 2
            selected = [c for c in suite.cases if not args.case or c.id in args.case]
            print(f"{name}: {len(selected)} of {len(suite.cases)} cases on {args.route}")
            started = reports.utc_now()
            with usage_context(purpose="evaluation"):
                results = await run_suite(
                    suite,
                    model,
                    tools,
                    concurrency=args.concurrency,
                    case_ids=args.case,
                    on_result=_progress,
                )
            report = reports.build(suite, _label(results, args.route), started, results)
            _, md_path = reports.write(report, args.out)
            verdict = "PASS" if report.passed else "FAIL"
            overall = report.metrics.get("overall", 0.0)
            print(f"{name}: {verdict}  overall {overall:.1%}  report {md_path}")
            if not report.passed:
                exit_code = 1
    return exit_code


def _model(settings: Settings, http: httpx.AsyncClient, route: str) -> ChatModel | None:
    routes = build_routes(settings, http)
    if route == "failover":
        return FailoverModel(routes) if routes else None
    return next((r for r in routes if r.name == route), None)


def _label(results: list[CaseResult], route: str) -> str:
    seen = Counter(r for result in results for r in result.trace.routes)
    return seen.most_common(1)[0][0] if seen else route


def _progress(result: CaseResult) -> None:
    mark = "pass" if result.passed else ("ERROR" if result.trace.error else "fail")
    print(f"  {mark:<5} {result.case.id}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
