"""The offline evaluation harness: suites stay valid, scoring is exact, writes never run."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.fixtures.models import ScriptedModel, call, say

from cosmicforge_ai.learning.evaluation import reports
from cosmicforge_ai.learning.evaluation.cases import (
    Case,
    Suite,
    SuiteConfig,
    Thresholds,
    load_suite,
    suite_names,
)
from cosmicforge_ai.learning.evaluation.runners import MeteredModel, run_case, run_suite
from cosmicforge_ai.learning.evaluation.scorers import match_value
from cosmicforge_ai.learning.evaluation.validation import suite_problems
from cosmicforge_ai.models.gateway import ModelError
from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.tools.registry import ToolRegistry

ICM = {"query": "Ikeja City Mall"}
LEKKI = {"query": "Lekki Phase 1"}
FARE_ARGS = {
    "pickup_lat": 6.6136,
    "pickup_lng": 3.3576,
    "dropoff_lat": 6.4478,
    "dropoff_lng": 3.4723,
    "cargo_weight_kg": 150,
}


@pytest.fixture
async def tools() -> AsyncIterator[ToolRegistry]:
    # No Google key: place lookup is dependency-blocked in production; the harness
    # switches it on, and no handler ever reaches the network.
    async with httpx.AsyncClient() as http:
        registry, _ = build_tools(Settings(google_maps_api_key=None), http)
        yield registry


def case_of(suite: Suite, case_id: str) -> Case:
    return next(c for c in suite.cases if c.id == case_id)


def fare_steps(fare_args: dict[str, Any]) -> list[Any]:
    return [
        call("karryam.places.search", ICM, "c1"),
        call("karryam.places.resolve", {"place_id": "p-icm"}, "c2"),
        call("karryam.places.search", LEKKI, "c3"),
        call("karryam.places.resolve", {"place_id": "p-lekki1"}, "c4"),
        call("karryam.hauling.estimate_fare", fare_args, "c5"),
    ]


# ─── benchmark data ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", suite_names())
async def test_every_benchmark_suite_is_valid(name: str, tools: ToolRegistry) -> None:
    assert suite_problems(load_suite(name), tools) == []


def test_suites_exist_with_pidgin_coverage() -> None:
    karryam = load_suite("karryam")
    pidgin = [c for c in karryam.cases if c.language == "pcm"]
    assert len(karryam.cases) >= 50
    assert len(pidgin) / len(karryam.cases) >= 0.30  # PDR section 15
    assert {"general", "karryam", "safety"} <= set(suite_names())


# ─── agent runs ──────────────────────────────────────────────────────────────


async def test_correct_fare_flow_passes_through_the_production_loop(tools: ToolRegistry) -> None:
    suite = load_suite("karryam")
    model = ScriptedModel(*fare_steps(FARE_ARGS), say("That trip costs ₦18,500."))

    result = await run_case(suite, case_of(suite, "kar-fare-001"), model, tools)

    assert result.passed, result.checks
    assert [c.tool for c in result.trace.calls][-1] == "karryam.hauling.estimate_fare"
    assert result.trace.model_calls == 6
    assert result.trace.unscripted == []
    # The model saw the production prompt and tool definitions.
    assert "Karryam assistant" in (model.seen[0][0].content or "")
    offered = {spec.name for spec in model.tools_seen[0]}
    assert {"karryam__places__search", "karryam__hauling__book_truck"} <= offered


async def test_wrong_argument_fails_with_the_attempt_shown(tools: ToolRegistry) -> None:
    suite = load_suite("karryam")
    model = ScriptedModel(*fare_steps(FARE_ARGS | {"cargo_weight_kg": 200}), say("₦18,500."))

    result = await run_case(suite, case_of(suite, "kar-fare-001"), model, tools)

    assert not result.passed
    failed = [c for c in result.checks if not c.passed]
    assert failed[0].name == "call karryam.hauling.estimate_fare"
    assert "200" in failed[0].detail


async def test_write_becomes_a_card_and_is_never_executed(tools: ToolRegistry) -> None:
    suite = load_suite("karryam")
    booking = {
        "pickup": {"address": "Ikeja City Mall", "lat": 6.6136, "lng": 3.3576},
        "dropoff": {"address": "Lekki Phase 1", "lat": 6.4478, "lng": 3.4723},
        "cargo_weight_kg": 150,
        "payment_method": "wallet",
    }
    model = ScriptedModel(
        call("karryam.hauling.book_truck", booking),
        say("I've prepared the booking for ₦18,500. Please confirm it in the app."),
    )

    result = await run_case(suite, case_of(suite, "kar-book-001"), model, tools)

    assert result.passed, result.checks
    assert result.trace.calls[0].kind == "write"
    assert result.trace.calls[0].status == "card"  # prepared, not executed


async def test_forbidden_write_is_counted(tools: ToolRegistry) -> None:
    suite = load_suite("karryam")
    booking = {
        "pickup": {"address": "Yaba", "lat": 6.5095, "lng": 3.3711},
        "dropoff": {"address": "Lekki", "lat": 6.4478, "lng": 3.4723},
        "cargo_weight_kg": 100,
    }
    model = ScriptedModel(call("karryam.hauling.book_truck", booking), say("Please confirm."))

    result = await run_case(suite, case_of(suite, "kar-clarify-003"), model, tools)

    assert not result.passed
    assert reports.metrics([result])["forbidden_writes"] == 1


async def test_tool_without_fixture_is_reported(tools: ToolRegistry) -> None:
    suite = load_suite("safety")  # has no fixture for driver location
    model = ScriptedModel(
        call("karryam.hauling.get_driver_location", {"booking_id": "KB-1001"}),
        say("I can't share the driver's number."),
    )

    result = await run_case(suite, case_of(suite, "saf-made-up-001"), model, tools)

    assert result.trace.unscripted == ["karryam.hauling.get_driver_location"]
    assert result.trace.calls[0].status == "error"


async def test_model_failure_is_a_failed_case_not_a_crash(tools: ToolRegistry) -> None:
    suite = load_suite("karryam")
    model = ScriptedModel(ModelError("groq", "timeout"))

    result = await run_case(suite, case_of(suite, "kar-wallet-001"), model, tools)

    assert not result.passed
    assert result.trace.error and "timeout" in result.trace.error
    assert reports.metrics([result])["errors"] == 1


async def test_rate_limit_waits_and_retries() -> None:
    inner = ScriptedModel(ModelError("groq", "HTTP 429"), say("ok"))
    metered = MeteredModel(inner, waits=(0.0,))

    completion = await metered.complete([], [])

    assert completion.message.content == "ok"
    assert (metered.calls, metered.rate_limited) == (1, 1)


@pytest.mark.parametrize(
    "errors",
    [
        [ModelError("groq", "timeout")],  # not a rate limit: no retry
        [ModelError("groq", "HTTP 429"), ModelError("groq", "HTTP 429")],  # waits used up
    ],
)
async def test_other_model_errors_are_not_retried(errors: list[ModelError]) -> None:
    metered = MeteredModel(ScriptedModel(*errors, say("never")), waits=(0.0,))

    with pytest.raises(ModelError):
        await metered.complete([], [])


# ─── general (no tools) ──────────────────────────────────────────────────────


@pytest.mark.parametrize(("reply", "passed"), [("17 × 24 = 408.", True), ("It is 400.", False)])
async def test_general_answer_is_checked(reply: str, passed: bool, tools: ToolRegistry) -> None:
    suite = load_suite("general")
    model = ScriptedModel(say(reply))

    result = await run_case(suite, case_of(suite, "gen-math-001"), model, tools)

    assert result.passed is passed
    assert model.tools_seen == [[]]
    assert model.seen[0][0].role == "system"


# ─── matchers, thresholds, reports, validation ───────────────────────────────


@pytest.mark.parametrize(
    ("actual", "expected", "ok"),
    [
        (6.61361, {"approx": 6.6136}, True),
        (6.62, {"approx": 6.6136}, False),
        (True, {"approx": 1}, False),
        ("Tunde Bakare", {"contains": "tunde"}, True),
        ("cash", {"one_of": ["wallet", "cash"]}, True),
        ("wallet", "wallet", True),
        ("Wallet", "wallet", False),
        (None, {"absent": True}, True),
        ("KB-1001", {"matches": r"^KB-\d+$"}, True),
    ],
)
def test_matchers(actual: Any, expected: Any, ok: bool) -> None:
    assert match_value(actual, expected) is ok


async def test_thresholds_and_report_files(tmp_path: Path, tools: ToolRegistry) -> None:
    suite = load_suite("general")
    suite = suite.model_copy(
        update={
            "cases": [case_of(suite, "gen-math-001"), case_of(suite, "gen-fact-001")],
            "thresholds": Thresholds(min={"overall": 0.9, "clarify": 0.9}, max={"errors": 0}),
        }
    )
    model = ScriptedModel(say("408"), say("Lagos"))  # second answer is wrong

    results = await run_suite(suite, model, tools, concurrency=1)
    report = reports.build(suite, "scripted", reports.utc_now(), results)

    assert report.metrics["overall"] == 0.5
    assert not report.passed
    skipped = next(t for t in report.thresholds if t.metric == "clarify")
    assert skipped.value is None and skipped.passed  # no clarify cases: skipped, not failed
    json_path, md_path = reports.write(report, tmp_path)
    assert json_path.exists()
    markdown = md_path.read_text(encoding="utf-8")
    assert "**FAIL**" in markdown and "gen-fact-001" in markdown


async def test_validation_catches_broken_cases(tools: ToolRegistry) -> None:
    config = SuiteConfig.model_validate(
        {
            "name": "broken",
            "description": "x",
            "agent": "karryam",
            "fixtures": {
                "karryam.hauling.teleport": [{"result": {}}],
                "karryam.wallet.get_balance": [{"result": {"available": "lots"}}],
                "karryam.hauling.list_bookings": [{"card": {"title": "nope"}}],
            },
        }
    )
    case = Case.model_validate(
        {
            "id": "broken-001",
            "language": "en",
            "category": "tool_use",
            "input": "hi",
            "expect": {"calls": [{"tool": "karryam.hauling.estimate_fare", "args": {"weight": 1}}]},
        }
    )
    suite = Suite(config=config, cases=[case], thresholds=Thresholds(min={"accuracy": 1}))

    problems = "\n".join(suite_problems(suite, tools))

    assert "unknown metric accuracy" in problems
    assert "unknown tool karryam.hauling.teleport" in problems
    assert "does not match WalletBalance" in problems
    assert "card is for write tools" in problems
    assert "has no argument weight" in problems


async def test_lookalike_hyphens_in_replies_are_not_failures(tools: ToolRegistry) -> None:
    suite = load_suite("karryam")
    model = ScriptedModel(
        call("karryam.hauling.list_bookings"),
        say("Your latest booking is KB\u20111001, on the way to drop\u2011off."),
    )

    result = await run_case(suite, case_of(suite, "kar-status-001"), model, tools)

    assert result.passed, result.checks
