"""Usage end to end: a chat answer is metered with its product, user, chat and answer;
Central Admin sees usage across products; a product sees only its own; budgets read
today's totals; benchmark runs are stored."""

import asyncio
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures import sandbox
from tests.fixtures.auth import assertion, public_pem
from tests.fixtures.models import ScriptedModel, say
from tests.integration.conftest import TEST_DATABASE_URL, needs_database
from tests.integration.test_central_admin import PEM, make_staff, sign_in
from tests.integration.test_durable_writes import _register_sandbox

from cosmicforge_ai.learning.evaluation import store as evaluation_store
from cosmicforge_ai.learning.evaluation.cases import Case, Suite, SuiteConfig, Thresholds
from cosmicforge_ai.learning.evaluation.models import EvaluationResultRow, EvaluationRunRow
from cosmicforge_ai.learning.evaluation.reports import build
from cosmicforge_ai.learning.evaluation.runners import CaseResult
from cosmicforge_ai.learning.evaluation.scorers import Check, Trace
from cosmicforge_ai.main import create_app
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.registry import policy as model_policy
from cosmicforge_ai.models.registry.policy import Budgets
from cosmicforge_ai.models.usage import MeteredRoute, UsageRecord
from cosmicforge_ai.models.usage import store as usage_store
from cosmicforge_ai.models.usage.context import UsageContext
from cosmicforge_ai.models.usage.models import UsageRecordRow
from cosmicforge_ai.products import registry as products
from cosmicforge_ai.products.sandbox import mock_backend
from cosmicforge_ai.security import auditing
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = needs_database

Db = async_sessionmaker[AsyncSession]
ADA = {
    "Authorization": f"Bearer {sandbox.ADA_LOGIN}",
    "X-CF-Product": "sandbox",
    "Accept": "application/json",
}
SANDBOX_KEY = Ed25519PrivateKey.generate()


@pytest.fixture
def api(sessions: Db) -> Iterator[TestClient]:
    mock_backend.world.reset()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        assistant_token_signing_key=PEM,
        orchestrator="inline",
        kill_switch_cache_seconds=0,
        staff_login_per_minute=1000,
    )
    # Metered like a production route (models/router wraps every route this way).
    model = FailoverModel([MeteredRoute(ScriptedModel(say("Hello Ada"), repeat_last=True))])
    with TestClient(create_app(settings, http=sandbox.http(), model=model)) as client:
        yield client


async def rows(db: Db, wanted: int) -> list[UsageRecordRow]:
    """Usage is written in the background: wait briefly for it."""
    deadline = time.monotonic() + 5
    while True:
        async with db() as session:
            found = list(await session.scalars(select(UsageRecordRow).order_by(UsageRecordRow.id)))
        if len(found) >= wanted or time.monotonic() > deadline:
            return found
        await asyncio.sleep(0.05)


async def test_a_chat_answer_is_metered_and_reported(api: TestClient, sessions: Db) -> None:
    await _register_sandbox(sessions)
    chat = api.post("/v1/sessions", headers=ADA).json()["session_id"]
    answer = api.post(f"/v1/sessions/{chat}/messages", headers=ADA, json={"message": "hi"})
    assert answer.status_code == 200, answer.text

    [row] = await rows(sessions, 1)
    assert (row.purpose, row.product, row.session_id) == ("chat", "sandbox", chat)
    assert row.turn_id == answer.json()["turn_id"]
    assert row.account_id and row.outcome == "ok" and row.tokens_estimated
    assert row.input_tokens > 0 and row.output_tokens > 0

    # Central Admin: across products (R0).
    owner = await sign_in(api, sessions, await make_staff(sessions, "owner@cosmicforge.test"))
    report = api.get("/v1/admin/usage", params={"group_by": "product"}, headers=owner.auth)
    assert report.status_code == 200, report.text
    [line] = report.json()["lines"]
    assert (line["key"], line["calls"], line["answers"]) == ("sandbox", 1, 1)
    assert line["tokens_per_answer"] == row.input_tokens + row.output_tokens
    assert api.get("/v1/admin/usage").status_code == 401

    # The product's backend: only its own usage, per user.
    await products.add_key(sessions, "sandbox", "k1", public_pem(SANDBOX_KEY), by="test")
    mine = api.get(
        "/v1/usage",
        params={"group_by": "account"},
        headers={"Authorization": f"Bearer {assertion(SANDBOX_KEY, product='sandbox')}"},
    )
    assert mine.status_code == 200, mine.text
    assert mine.json()["product"] == "sandbox"
    assert [ln["key"] for ln in mine.json()["lines"]] == [row.account_id]


def test_the_product_report_needs_a_valid_assertion(api: TestClient) -> None:
    assert api.get("/v1/usage").status_code == 401
    forged = assertion(Ed25519PrivateKey.generate(), product="sandbox")
    assert api.get("/v1/usage", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


async def test_a_range_over_93_days_is_refused(api: TestClient, sessions: Db) -> None:
    await _register_sandbox(sessions)
    await products.add_key(sessions, "sandbox", "k1", public_pem(SANDBOX_KEY), by="test")
    key = assertion(SANDBOX_KEY, product="sandbox")
    response = api.get(
        "/v1/usage",
        params={"since": "2026-01-01T00:00:00Z", "until": "2026-12-01T00:00:00Z"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "INVALID_RANGE"


def record(
    product: str | None, route: str, cost: int, tokens: int, at: datetime | None = None
) -> UsageRecord:
    return UsageRecord(
        at=at or datetime.now(UTC),
        request_id=None,
        context=UsageContext(purpose="chat", product=product),
        route=route,
        model="m",
        streamed=True,
        outcome="ok",
        error=None,
        input_tokens=tokens,
        output_tokens=0,
        tokens_estimated=False,
        duration_ms=10,
        cost_micro_usd=cost,
    )


async def test_todays_totals_feed_the_budgets(sessions: Db) -> None:
    recorder = usage_store.UsageRecorder(sessions)
    yesterday = usage_store.start_of_day() - timedelta(minutes=1)
    for r in (
        record("sandbox", "groq", 100, 10),
        record("sandbox", "groq", 50, 5),
        record("karryam", "cpu", 0, 7),
        record("sandbox", "groq", 999, 999, yesterday),
    ):
        recorder.record(r)
    await recorder.flush()

    totals = await usage_store.today_totals(sessions)
    assert totals.provider_micro_usd == {"groq": 150, "cpu": 0}
    assert totals.product_tokens == {"sandbox": 15, "karryam": 7}


async def test_the_recorder_writes_in_the_background_and_flushes_on_stop(sessions: Db) -> None:
    recorder = usage_store.UsageRecorder(sessions)
    recorder.start()
    for _ in range(3):
        recorder.record(record("sandbox", "groq", 1, 1))
    await recorder.stop()
    assert len(await rows(sessions, 3)) == 3


async def test_benchmark_runs_are_stored_without_reply_text(sessions: Db) -> None:
    suite = Suite(
        config=SuiteConfig(
            name="general", description="x", system_prompt="general/assistant@v0.md"
        ),
        cases=[],
        thresholds=Thresholds(),
    )
    case = Case.model_validate(
        {"id": "gen-001", "language": "en", "category": "tool_use", "input": "hi", "expect": {}}
    )
    trace = Trace(reply="a private reply", latency_ms=120, input_tokens=10, output_tokens=5)
    report = build(
        suite, "groq:big", datetime.now(UTC), [CaseResult(case, trace, [Check("reply", False)])]
    )
    run_id = await evaluation_store.save_run(
        sessions,
        report,
        route="groq",
        suite_hash="h",
        finished_at=datetime.now(UTC),
        extra_metrics={"p95_ms": 120},
    )
    async with sessions() as session:
        run = await session.get(EvaluationRunRow, run_id)
        [result] = list(await session.scalars(select(EvaluationResultRow)))
    assert run is not None and run.model == "big" and run.metrics["p95_ms"] == 120
    assert (result.case_id, result.passed, result.failed_checks) == ("gen-001", False, ["reply"])
    assert "private" not in repr(result.__dict__)


async def test_a_product_over_todays_budget_gets_429_and_hq_is_told(
    sessions: Db, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        model_policy,
        "load_budgets",
        lambda: Budgets.model_validate({"products": {"sandbox": {"daily_tokens": 10}}}),
    )
    recorder = usage_store.UsageRecorder(sessions)
    recorder.record(record("sandbox", "groq", 1, 10))
    await recorder.flush()
    await _register_sandbox(sessions)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        orchestrator="inline",
        kill_switch_cache_seconds=0,
    )
    with TestClient(create_app(settings, http=sandbox.http(), model=ScriptedModel())) as api:
        chat = api.post("/v1/sessions", headers=ADA).json()["session_id"]
        refused = api.post(f"/v1/sessions/{chat}/messages", headers=ADA, json={"message": "hi"})
    assert refused.status_code == 429, refused.text
    assert refused.json()["detail"]["code"] == "PRODUCT_BUDGET_REACHED"
    events = await auditing.recent(sessions, limit=5, action_prefix="budget.")
    assert [(e.action, e.target_id) for e in events] == [("budget.reached", "sandbox")]
