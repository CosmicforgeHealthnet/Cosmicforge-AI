"""Training-data builder: valid drafts, no evaluation leaks, only verified answers kept."""

import json
import random
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.fixtures.models import ScriptedModel, call, say

from cosmicforge_ai.data.datasets import export, general
from cosmicforge_ai.data.datasets.contamination import Guard, evaluation_texts
from cosmicforge_ai.data.datasets.generate import (
    Options,
    _maybe_paraphrase,
    finalize,
    generate,
)
from cosmicforge_ai.data.datasets.scenarios import Draft, ScenarioSet
from cosmicforge_ai.data.datasets.sets import SCENARIO_SETS
from cosmicforge_ai.data.datasets.verify import rejection_reasons
from cosmicforge_ai.learning.evaluation.cases import Suite
from cosmicforge_ai.learning.evaluation.runners import run_case
from cosmicforge_ai.learning.evaluation.validation import suite_problems
from cosmicforge_ai.models.gateway import ChatModel, Completion, Message, ToolSpec
from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.products.karryam import scenarios as karryam_scenarios
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.tools.registry import ToolRegistry

TEACHER_MODEL = "openai/gpt-oss-120b"
DRAFTS = 300


class AsTeacher:
    """Reports the wrapped scripted model's answers as coming from an eligible teacher."""

    def __init__(self, inner: ChatModel, model: str = TEACHER_MODEL) -> None:
        self.inner = inner
        self.name = "groq"
        self.model = model

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completion:
        completion = await self.inner.complete(messages, tools)
        return Completion(message=completion.message, route="groq", model=self.model)


@pytest.fixture
async def tools() -> AsyncIterator[ToolRegistry]:
    async with httpx.AsyncClient() as http:
        registry, _ = build_tools(Settings(google_maps_api_key=None), http)
        yield registry


def find(scenario_set: ScenarioSet, scenario: str, seed: int = 7) -> Draft:
    return next(
        d for d in (scenario_set.draft(seed, i) for i in range(DRAFTS)) if d.scenario == scenario
    )


# ─── drafts ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", sorted(SCENARIO_SETS))
async def test_drafts_are_valid_cases_for_the_real_tools(name: str, tools: ToolRegistry) -> None:
    scenario_set = SCENARIO_SETS[name]
    drafts = [scenario_set.draft(7, i) for i in range(DRAFTS)]
    suite = Suite(
        config=scenario_set.suite().config,
        cases=[d.case for d in drafts],
        thresholds=scenario_set.suite().thresholds,
    )

    assert suite_problems(suite, tools) == []
    for draft in drafts:  # a paraphrase can only keep what the request contains
        assert all(k.casefold() in draft.case.input.casefold() for k in draft.keep), (
            draft.case.input
        )
    active = {s.name for s in scenario_set.scenarios if s.weight > 0}
    assert {d.scenario for d in drafts} == active


@pytest.mark.parametrize("name", sorted(SCENARIO_SETS))
def test_drafts_are_reproducible_and_mixed(name: str) -> None:
    scenario_set = SCENARIO_SETS[name]
    first = [scenario_set.draft(7, i).case for i in range(50)]
    again = [scenario_set.draft(7, i).case for i in range(50)]
    other_seed = [scenario_set.draft(8, i).case for i in range(50)]

    assert first == again
    assert first != other_seed
    pidgin = sum(1 for i in range(DRAFTS) if scenario_set.draft(7, i).case.language == "pcm")
    assert 0.3 <= pidgin / DRAFTS <= 0.5


def test_karryam_facts_vary_between_examples() -> None:
    fares = {
        json.dumps(find(SCENARIO_SETS["karryam"], "fare", seed).case.expect.reply.model_dump())  # type: ignore[union-attr]
        for seed in range(10)
    }
    assert len(fares) >= 8  # not one memorisable fare


# ─── contamination ───────────────────────────────────────────────────────────


def test_evaluation_cases_are_protected() -> None:
    texts = evaluation_texts()
    guard = Guard(texts)

    assert guard.too_close(texts[0])
    assert guard.too_close(texts[0].upper() + "!!")  # case and punctuation don't hide it
    assert guard.too_close("Please quote 70 sacks of yam from Kano to Aba by rail.") is None
    assert not guard.seen("Book a truck now.")
    assert guard.seen("book a truck NOW")


# ─── verification ────────────────────────────────────────────────────────────


async def test_correct_teacher_answer_is_accepted_and_exported(tools: ToolRegistry) -> None:
    scenario_set = SCENARIO_SETS["karryam"]
    draft = find(scenario_set, "wallet")
    digits = draft.case.expect.reply.contains_any[0]  # type: ignore[union-attr]
    teacher = AsTeacher(
        ScriptedModel(call("karryam.wallet.get_balance"), say(f"You have ₦{digits} available."))
    )

    result = await run_case(scenario_set.suite(), draft.case, teacher, tools)

    assert rejection_reasons(result, tool_facts=True) == []
    row = export.example(draft, result, paraphrased=False)
    roles = [m["role"] for m in row["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    assert row["messages"][2]["tool_calls"][0]["function"]["name"] == "karryam__wallet__get_balance"
    assert {t["function"]["name"] for t in row["tools"]} >= {"karryam__wallet__get_balance"}
    assert row["meta"]["data_class"] == "synthetic"


async def test_invented_amount_and_ineligible_teacher_are_rejected(tools: ToolRegistry) -> None:
    scenario_set = SCENARIO_SETS["karryam"]
    draft = find(scenario_set, "wallet")
    digits = draft.case.expect.reply.contains_any[0]  # type: ignore[union-attr]
    script = (
        call("karryam.wallet.get_balance"),
        say(f"You have ₦{digits}, plus a ₦999,999 bonus."),
    )

    invented = await run_case(
        scenario_set.suite(), draft.case, AsTeacher(ScriptedModel(*script)), tools
    )
    other = await run_case(
        scenario_set.suite(),
        draft.case,
        AsTeacher(ScriptedModel(*script), "some/closed-model"),
        tools,
    )

    assert any("999,999" in r for r in rejection_reasons(invented, tool_facts=True))
    assert any(
        "not a training-eligible teacher" in r for r in rejection_reasons(other, tool_facts=True)
    )


async def test_paraphrase_must_keep_every_fact() -> None:
    draft = find(SCENARIO_SETS["karryam"], "fare")
    options = Options(scenario_set="karryam", count=1, paraphrase_rate=1.0)
    kept = "Abeg " + draft.case.input.lower()
    dropped = "how much to move my things?"

    same, reworded = await _maybe_paraphrase(
        draft, AsTeacher(ScriptedModel(say(dropped))), Guard([]), options, 0
    )
    new, used = await _maybe_paraphrase(
        draft, AsTeacher(ScriptedModel(say(kept))), Guard([]), options, 0
    )

    assert (same.case.input, reworded) == (draft.case.input, False)
    assert (new.case.input, used) == (kept, True)


# ─── the build loop ──────────────────────────────────────────────────────────


def answering_teacher(scenario_set: ScenarioSet, count: int) -> tuple[AsTeacher, list[int]]:
    """Answers each general question correctly, from the drafts' own expectations."""
    answers = {}
    for i in range(count):
        item = scenario_set.draft(7, i).case
        answers[item.input] = item.expect.reply.number.value  # type: ignore[union-attr]
    asked: list[int] = []

    def reply(messages: list[Message]) -> Message:
        asked.append(1)
        return say(f"The answer is {answers[messages[-1].content or '']:g}.")

    return AsTeacher(ScriptedModel(reply, repeat_last=True)), asked


async def test_generate_resume_and_finalize(tmp_path: Path, tools: ToolRegistry) -> None:
    scenario_set = SCENARIO_SETS["general"]
    teacher, asked = answering_teacher(scenario_set, 10)
    seen: list[dict[str, Any]] = []
    options = Options(scenario_set="general", count=6, paraphrase_rate=0.0, validation_share=0.2)

    await generate(
        scenario_set, teacher, tools, tmp_path, options, Guard([]), on_record=seen.append
    )
    first_calls = len(asked)
    longer = Options(scenario_set="general", count=10, paraphrase_rate=0.0, validation_share=0.2)
    await generate(scenario_set, teacher, tools, tmp_path, longer, Guard([]), on_record=seen.append)
    manifest = finalize(tmp_path, longer, protected=0)

    assert len(seen) == 10 and len(asked) - first_calls <= 4  # only new indices ran
    assert manifest["counts"].get("accepted", 0) + manifest["counts"].get("skipped", 0) == 10
    rows = sum(f["rows"] for f in manifest["files"])
    assert rows == manifest["counts"]["accepted"]
    line = json.loads((tmp_path / "train.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert [m["role"] for m in line["messages"]] == ["system", "user", "assistant"]
    assert (tmp_path / "summary.md").exists()


async def test_resume_refuses_a_different_seed(tmp_path: Path, tools: ToolRegistry) -> None:
    scenario_set = SCENARIO_SETS["general"]
    teacher, _ = answering_teacher(scenario_set, 2)
    await generate(
        scenario_set, teacher, tools, tmp_path, Options("general", 1, paraphrase_rate=0), Guard([])
    )

    with pytest.raises(ValueError, match="seed"):
        await generate(
            scenario_set, teacher, tools, tmp_path, Options("general", 1, seed=99), Guard([])
        )


async def test_english_rewording_that_switches_to_pidgin_is_not_used() -> None:
    draft = next(
        d
        for d in (SCENARIO_SETS["karryam"].draft(7, i) for i in range(DRAFTS))
        if d.scenario == "fare" and d.case.language == "en"
    )
    options = Options(scenario_set="karryam", count=1, paraphrase_rate=1.0)
    pidgin = "Abeg " + draft.case.input + " Wetin e go cost?"

    same, used = await _maybe_paraphrase(
        draft, AsTeacher(ScriptedModel(say(pidgin))), Guard([]), options, 0
    )

    assert (same.case.input, used) == (draft.case.input, False)


# Common Pidgin words. A "pcm" template without any of them is probably English.
PIDGIN_WORDS = re.compile(
    r"\b(abeg|wetin|wey|dey|una|don|make|na|go|fit|dem|wan|am|e|reach|remain|carry)\b", re.I
)


def pidgin_templates(value: object) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "pcm" and isinstance(item, list):
                # Whole sentences only; item and time phrases ("my fridge") are slotted in.
                found += [
                    t
                    for t in item
                    if isinstance(t, str) and ("{" in t or t.rstrip().endswith((".", "?", "!")))
                ]
            else:
                found += pidgin_templates(item)
    return found


def test_pidgin_templates_are_pidgin() -> None:
    templates = [
        t
        for name in dir(karryam_scenarios)
        if name.isupper()
        for t in pidgin_templates(getattr(karryam_scenarios, name))
    ]
    rng = random.Random(1)  # noqa: S311 - test data, not security
    for problem in general.PROBLEMS.values():
        templates += pidgin_templates(problem(rng)[0])

    assert len(templates) > 40
    assert [t for t in templates if not PIDGIN_WORDS.search(t)] == []
