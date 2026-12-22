"""Command line for building training datasets.

    python -m cosmicforge_ai.data.datasets sets
    python -m cosmicforge_ai.data.datasets preview --set karryam --count 20
    python -m cosmicforge_ai.data.datasets generate --set karryam --count 200 --route groq \
        --name karryam-v1
    python -m cosmicforge_ai.data.datasets finalize --name karryam-v1

``preview`` needs no model: it shows the drafted requests and what a correct
answer must do, for reviewing templates (especially Pidgin). ``generate`` resumes
an existing ``--name`` where it stopped; raise ``--count`` to extend it.
"""

import argparse
import asyncio
import io
import json
import sys
from typing import Any

import httpx

from cosmicforge_ai.data.datasets.contamination import Guard, evaluation_texts
from cosmicforge_ai.data.datasets.generate import Options, finalize, generate, run_dir_for
from cosmicforge_ai.data.datasets.sets import SCENARIO_SETS
from cosmicforge_ai.learning import teacher_student
from cosmicforge_ai.models.router import build_routes
from cosmicforge_ai.models.usage import usage_context
from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.shared.config.settings import Settings, get_settings


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # ₦ and Pidgin text on Windows consoles
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.data.datasets")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("sets", help="list scenario sets")

    preview = commands.add_parser("preview", help="show drafted requests without calling a model")
    preview.add_argument("--set", required=True, choices=sorted(SCENARIO_SETS))
    preview.add_argument("--count", type=int, default=20)
    preview.add_argument("--seed", type=int, default=7)

    gen = commands.add_parser("generate", help="build (or resume) a dataset with a teacher model")
    gen.add_argument("--set", required=True, choices=sorted(SCENARIO_SETS))
    gen.add_argument(
        "--count", type=int, required=True, help="requests to draft (accepted will be fewer)"
    )
    gen.add_argument("--route", required=True, help="teacher route: groq, cpu or openrouter")
    gen.add_argument("--name", required=True, help="dataset name; reuse it to resume")
    gen.add_argument("--seed", type=int, default=7)
    gen.add_argument("--concurrency", type=int, default=1)
    gen.add_argument("--paraphrase-rate", type=float, default=0.5)
    gen.add_argument("--validation-share", type=float, default=0.05)

    fin = commands.add_parser("finalize", help="rewrite the split and manifest of a dataset")
    fin.add_argument("--name", required=True)

    args = parser.parse_args(argv)
    if args.command == "sets":
        for name, scenario_set in sorted(SCENARIO_SETS.items()):
            active = [s.name for s in scenario_set.scenarios if s.weight > 0]
            print(f"{name:<10} {len(active):>2} scenarios  {scenario_set.description}")
        return 0
    if args.command == "preview":
        return _preview(args.set, args.count, args.seed)
    if args.command == "finalize":
        return _finalize(args.name)
    with usage_context(purpose="dataset"):
        return asyncio.run(_generate(args))


def _preview(set_name: str, count: int, seed: int) -> int:
    scenario_set = SCENARIO_SETS[set_name]
    guard = Guard(evaluation_texts())
    for index in range(count):
        draft = scenario_set.draft(seed, index)
        item = draft.case
        print(f"[{item.id}] {draft.scenario} · {item.language} · {item.category.value}")
        for turn in item.history:
            print(f"  ({turn.role}) {turn.content}")
        print(f"  > {item.input}")
        print(f"  expect: {_short(item.expect.model_dump(exclude_defaults=True))}")
        close = guard.too_close(item.input)
        if close:
            print(f"  ! skipped: too similar to evaluation case: {close}")
    return 0


async def _generate(args: argparse.Namespace) -> int:
    settings = get_settings()
    model_id = _route_model(settings, args.route)
    if model_id is None:
        print(f"Route {args.route!r} is not configured (see .env.example).", file=sys.stderr)
        return 2
    if not teacher_student.eligible(model_id):
        print(
            f"{model_id} is not a training-eligible teacher (learning/teacher_student).",
            file=sys.stderr,
        )
        return 2
    options = Options(
        scenario_set=args.set,
        count=args.count,
        seed=args.seed,
        concurrency=args.concurrency,
        paraphrase_rate=args.paraphrase_rate,
        validation_share=args.validation_share,
    )
    protected = evaluation_texts()
    run_dir = run_dir_for(args.name)
    async with httpx.AsyncClient() as http:
        tools, _ = build_tools(settings, http)
        teacher = next(r for r in build_routes(settings, http) if r.name == args.route)
        print(f"{args.name}: drafting {args.count} requests from '{args.set}' with {model_id}")
        await generate(
            SCENARIO_SETS[args.set],
            teacher,
            tools,
            run_dir,
            options,
            Guard(protected, options.threshold),
            on_record=_progress,
        )
    manifest = finalize(run_dir, options, len(protected))
    _print_counts(manifest, run_dir)
    return 0


def _finalize(name: str) -> int:
    run_dir = run_dir_for(name)
    run_file = run_dir / "run.json"
    if not run_file.exists():
        print(f"No dataset named {name!r} in {run_dir.parent}", file=sys.stderr)
        return 2
    options = Options(**json.loads(run_file.read_text(encoding="utf-8")))
    manifest = finalize(run_dir, options, len(evaluation_texts()))
    _print_counts(manifest, run_dir)
    return 0


def _route_model(settings: Settings, route: str) -> str | None:
    configured = {
        "groq": settings.groq_model if settings.groq_api_key else None,
        "cpu": settings.cpu_model_name if settings.cpu_model_base_url else None,
        "openrouter": settings.openrouter_model if settings.openrouter_api_key else None,
    }
    return configured.get(route)


def _progress(record: dict[str, Any]) -> None:
    mark = {"accepted": "keep", "rejected": "drop", "skipped": "skip"}[record["status"]]
    why = f"  {record['reasons'][0][:90]}" if record["reasons"] else ""
    print(f"  {mark} {record['id']} {record['scenario']}{why}", flush=True)


def _print_counts(manifest: dict[str, Any], run_dir: Any) -> None:
    counts = manifest["counts"]
    print(
        f"accepted {counts.get('accepted', 0)}, rejected {counts.get('rejected', 0)}, "
        f"skipped {counts.get('skipped', 0)} -> {run_dir}"
    )


def _short(value: Any, limit: int = 220) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


if __name__ == "__main__":
    sys.exit(main())
