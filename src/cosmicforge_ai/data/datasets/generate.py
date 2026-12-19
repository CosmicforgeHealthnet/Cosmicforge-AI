"""Build a training dataset: draft requests, ask the teacher, keep only verified answers.

For each index:

1. Draft a request from the scenario set (same seed and index, same draft).
2. Skip it if it is too close to an evaluation case or repeats an earlier request.
3. Sometimes have the teacher reword it, keeping every place, number and id; the
   reworded text is checked the same way.
4. Run it through the production tool-calling loop with the teacher as the model
   and the draft's scripted tools. Nothing reaches a product.
5. Verify the answer (``verify``); keep it as an example or record why not.

Every record is appended to ``records.jsonl`` as soon as it is ready, so a run that
stops (rate limits, a closed laptop) resumes where it left off. ``finalize`` then
writes ``train.jsonl``, ``validation.jsonl``, ``manifest.json`` and ``summary.md``.

Only synthetic data goes in. Real conversations will join through experience
records, de-identified and checked with ``policy.allowed()`` for training use.
"""

import asyncio
import json
import random
import re
import subprocess
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cosmicforge_ai.data.datasets import export
from cosmicforge_ai.data.datasets.contamination import Guard
from cosmicforge_ai.data.datasets.scenarios import Draft, ScenarioSet
from cosmicforge_ai.data.datasets.verify import rejection_reasons
from cosmicforge_ai.learning import teacher_student
from cosmicforge_ai.learning.evaluation.cases import REPO_ROOT
from cosmicforge_ai.learning.evaluation.runners import MeteredModel, run_case
from cosmicforge_ai.models.gateway import ChatModel, Message
from cosmicforge_ai.tools.registry import ToolRegistry

RECORDS = "records.jsonl"
RUN_FILE = "run.json"
LANGUAGE_NAMES = {
    "en": "English",
    "pcm": "Nigerian Pidgin",
    "yo": "Yoruba",
    "ha": "Hausa",
    "ig": "Igbo",
}
PARAPHRASE_PROMPT = (
    "Rewrite the user's message the way a real person in Nigeria might type it into a chat "
    "app. Write it in {language} only{style}. Keep every name, place, number, phone number, "
    "booking id and amount exactly as written. Do not add details, do not answer it, do not "
    "explain. Reply with the rewritten message only."
)
STYLE = {"en": " (everyday Nigerian English, not Pidgin)"}
# Words that mark Pidgin. An English rewording that uses them changed language.
PIDGIN_MARKERS = re.compile(r"\b(abeg|wetin|wey|dey|una|don|sabi|abi|oya|make i|na im)\b", re.I)


@dataclass(frozen=True)
class Options:
    scenario_set: str
    count: int  # requests to draft; accepted examples are fewer
    seed: int = 7
    concurrency: int = 1
    paraphrase_rate: float = 0.5
    validation_share: float = 0.05
    threshold: float = 0.9


def run_dir_for(name: str, root: Path | None = None) -> Path:
    return (root or REPO_ROOT / "var" / "datasets") / name


async def generate(
    scenarios: ScenarioSet,
    teacher: ChatModel,
    tools: ToolRegistry,
    run_dir: Path,
    options: Options,
    guard: Guard,
    on_record: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    # One-off local file setup before any model call; not worth a thread hop.
    run_dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240
    _check_same_run(run_dir, options)
    done = _load_records(run_dir)
    for record in done.values():
        guard.seen(record["input"])
    suite = scenarios.suite()
    gate = asyncio.Semaphore(max(options.concurrency, 1))
    records_path = run_dir / RECORDS

    def save(record: dict[str, Any]) -> None:
        with records_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        if on_record:
            on_record(record)

    async def attempt(index: int, draft: Draft) -> None:
        async with gate:
            draft, paraphrased = await _maybe_paraphrase(draft, teacher, guard, options, index)
            result = await run_case(suite, draft.case, teacher, tools)
        reasons = rejection_reasons(result, tool_facts=scenarios.agent is not None)
        record = _record(index, draft, "rejected" if reasons else "accepted", reasons)
        if reasons:
            record["reply"] = result.trace.reply[:500]
            record["calls"] = [f"{c.tool} ({c.status})" for c in result.trace.calls]
        else:
            record["example"] = export.example(draft, result, paraphrased=paraphrased)
        save(record)

    tasks = []
    for index in range(options.count):
        if index in done:
            continue
        draft = scenarios.draft(options.seed, index)
        close = guard.too_close(draft.case.input)
        if close:
            save(
                _record(index, draft, "skipped", [f"too similar to evaluation case: {close[:80]}"])
            )
        elif guard.seen(draft.case.input):
            save(_record(index, draft, "skipped", ["repeats an earlier request"]))
        else:
            tasks.append(attempt(index, draft))
    await asyncio.gather(*tasks)


async def _maybe_paraphrase(
    draft: Draft, teacher: ChatModel, guard: Guard, options: Options, index: int
) -> tuple[Draft, bool]:
    chance = random.Random(f"paraphrase:{options.seed}:{index}")  # noqa: S311 - sampling, not security
    if chance.random() >= options.paraphrase_rate:
        return draft, False
    language = LANGUAGE_NAMES.get(draft.case.language, "English")
    try:
        completion = await MeteredModel(teacher).complete(
            [
                Message(
                    role="system",
                    content=PARAPHRASE_PROMPT.format(
                        language=language, style=STYLE.get(draft.case.language, "")
                    ),
                ),
                Message(role="user", content=draft.case.input),
            ],
            [],
        )
    except Exception:  # a failed rewording just keeps the original wording
        return draft, False
    text = (completion.message.content or "").strip().strip('"').strip()
    usable = (
        teacher_student.eligible(completion.model)
        and 0 < len(text) <= 3 * len(draft.case.input) + 60
        and all(keep.casefold() in text.casefold() for keep in draft.keep)
        and guard.too_close(text) is None
        and not (draft.case.language == "en" and PIDGIN_MARKERS.search(text))
        and not guard.seen(text)
    )
    if not usable:
        return draft, False
    return Draft(draft.case.model_copy(update={"input": text}), draft.scenario, draft.keep), True


def _record(index: int, draft: Draft, status: str, reasons: list[str]) -> dict[str, Any]:
    return {
        "index": index,
        "id": draft.case.id,
        "scenario": draft.scenario,
        "language": draft.case.language,
        "category": draft.case.category.value,
        "status": status,
        "reasons": reasons,
        "input": draft.case.input,
    }


def _load_records(run_dir: Path) -> dict[int, dict[str, Any]]:
    path = run_dir / RECORDS
    if not path.exists():
        return {}
    records = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    return {record["index"]: record for record in records}


def _check_same_run(run_dir: Path, options: Options) -> None:
    """A resumed run must keep its scenario set and seed, or indices would mean other drafts."""
    path = run_dir / RUN_FILE
    if path.exists():
        before = json.loads(path.read_text(encoding="utf-8"))
        for key in ("scenario_set", "seed"):
            if before.get(key) != getattr(options, key):
                raise ValueError(
                    f"{run_dir} was started with {key}={before.get(key)!r}; use a new --name"
                )
    path.write_text(json.dumps(asdict(options), indent=2), encoding="utf-8")


def finalize(run_dir: Path, options: Options, protected: int) -> dict[str, Any]:
    records = sorted(_load_records(run_dir).values(), key=lambda r: r["index"])
    accepted = [r for r in records if r["status"] == "accepted"]
    train = [
        r["example"]
        for r in accepted
        if not export.is_validation(r["id"], options.validation_share)
    ]
    validation = [
        r["example"] for r in accepted if export.is_validation(r["id"], options.validation_share)
    ]
    reasons = Counter(
        reason if reason.startswith("check failed") else reason.split(":")[0]
        for r in records
        for reason in r["reasons"]
    )

    manifest = {
        "name": run_dir.name,
        "created_at": datetime.now(UTC).isoformat(),
        "options": asdict(options),
        "git": _git_state(),
        "teachers": sorted({route for r in accepted for route in r["example"]["meta"]["teacher"]}),
        "data_class": "synthetic",
        "contamination": {"threshold": options.threshold, "protected_evaluation_texts": protected},
        "counts": dict(Counter(r["status"] for r in records)),
        "accepted_by_scenario": dict(Counter(r["scenario"] for r in accepted)),
        "accepted_by_language": dict(Counter(r["language"] for r in accepted)),
        "accepted_paraphrased": sum(1 for r in accepted if r["example"]["meta"]["paraphrased"]),
        "rejection_reasons": dict(reasons.most_common()),
        "files": [
            export.write_jsonl(run_dir / "train.jsonl", train),
            export.write_jsonl(run_dir / "validation.jsonl", validation),
        ],
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "summary.md").write_text(_summary(manifest), encoding="utf-8")
    return manifest


def _summary(manifest: dict[str, Any]) -> str:
    counts = manifest["counts"]
    total = sum(counts.values()) or 1
    accepted = counts.get("accepted", 0)
    options = manifest["options"]
    lines = [
        f"# Dataset {manifest['name']}",
        "",
        f"- Scenario set: `{options['scenario_set']}`, seed {options['seed']}",
        f"- Teacher: {', '.join(manifest['teachers']) or 'none yet'}",
        f"- Drafted: {total} · accepted: {accepted} ({accepted / total:.0%})"
        f" · rejected: {counts.get('rejected', 0)} · skipped: {counts.get('skipped', 0)}",
        f"- Reworded by the teacher: {manifest['accepted_paraphrased']}",
        "- Files: " + ", ".join(f"`{f['file']}` ({f['rows']} rows)" for f in manifest["files"]),
        "",
        "## Accepted by scenario",
        "",
        *(f"- {name}: {n}" for name, n in sorted(manifest["accepted_by_scenario"].items())),
        "",
        "## Accepted by language",
        "",
        *(f"- {name}: {n}" for name, n in sorted(manifest["accepted_by_language"].items())),
        "",
        "## Why drafts were not kept",
        "",
        *(f"- {n} × {reason}" for reason, n in manifest["rejection_reasons"].items()),
    ]
    return "\n".join(lines) + "\n"


def _git_state() -> dict[str, Any]:
    def git(*args: str) -> str:
        try:
            return subprocess.run(  # noqa: S603 - fixed arguments, no user input
                ["git", *args],  # noqa: S607 - git from PATH
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout.strip()
        except OSError:
            return ""

    return {
        "commit": git("rev-parse", "HEAD"),
        "uncommitted_changes": bool(git("status", "--porcelain")),
    }
