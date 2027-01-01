"""Infisical secrets at start-up, Langfuse tracing without content, HQ alerts, and the
configuration check."""

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from cosmicforge_ai.models.usage import UsageRecord
from cosmicforge_ai.models.usage.context import UsageContext
from cosmicforge_ai.observability import config_check
from cosmicforge_ai.observability.tracing import LangfuseTracer, Tee, events_for
from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.shared.config import secrets
from cosmicforge_ai.shared.config.settings import Settings

IDENTITY = {
    "INFISICAL_CLIENT_ID": "id",
    "INFISICAL_CLIENT_SECRET": "secret",
    "INFISICAL_PROJECT_ID": "proj",
    "INFISICAL_ENVIRONMENT": "staging",
}


def infisical(status: int = 200) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/universal-auth/login":
            assert json.loads(request.content) == {"clientId": "id", "clientSecret": "secret"}
            return httpx.Response(status, json={"accessToken": "tok"})
        assert request.url.path == "/api/v3/secrets/raw"
        assert request.headers["Authorization"] == "Bearer tok"
        assert request.url.params["workspaceId"] == "proj"
        assert request.url.params["environment"] == "staging"
        return httpx.Response(
            200,
            json={
                "secrets": [
                    {"secretKey": "GROQ_API_KEY", "secretValue": "from-infisical"},
                    {"secretKey": "DATABASE_URL", "secretValue": "postgresql://infisical"},
                ],
                "imports": [{"secrets": [{"secretKey": "SHARED", "secretValue": "imported"}]}],
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_secrets_are_loaded_and_the_process_environment_wins() -> None:
    env = {**IDENTITY, "DATABASE_URL": "postgresql://compose"}

    added = secrets.load_into_environ(env, infisical())

    assert added == 2
    assert env["GROQ_API_KEY"] == "from-infisical"
    assert env["SHARED"] == "imported"
    assert env["DATABASE_URL"] == "postgresql://compose"  # set by Compose: kept


def test_nothing_happens_without_a_machine_identity() -> None:
    env: dict[str, str] = {}
    assert secrets.load_into_environ(env, infisical()) == 0
    assert env == {}


def test_staging_refuses_to_start_without_its_secrets() -> None:
    env = {**IDENTITY, "APP_ENV": "staging"}
    with pytest.raises(secrets.SecretsUnavailable):
        secrets.load_into_environ(env, infisical(status=401))


def test_development_carries_on_when_infisical_is_down() -> None:
    env = {**IDENTITY, "APP_ENV": "development"}
    assert secrets.load_into_environ(env, infisical(status=503)) == 0


# ─── Langfuse ────────────────────────────────────────────────────────────────


def record(**context: Any) -> UsageRecord:
    return UsageRecord(
        at=datetime(2027, 1, 1, tzinfo=UTC),
        request_id="req-1",
        context=UsageContext(**context),
        route="groq",
        model="openai/gpt-oss-120b",
        streamed=True,
        outcome="ok",
        error=None,
        input_tokens=1200,
        output_tokens=80,
        tokens_estimated=False,
        duration_ms=900,
        cost_micro_usd=453,
    )


def test_a_trace_carries_numbers_and_ids_but_no_user_id_or_text() -> None:
    events = events_for(
        record(purpose="chat", product="sandbox", account_id="ada", turn_id="turn-9"), "staging"
    )
    trace, generation = events[0]["body"], events[1]["body"]

    assert trace["id"] == generation["traceId"] == "turn-9"
    assert trace["userId"] and "ada" not in trace["userId"]  # a one-way pseudonym
    assert generation["usageDetails"] == {"input": 1200, "output": 80}
    assert generation["costDetails"] == {"total": 0.000453}
    assert generation["model"] == "openai/gpt-oss-120b"
    assert "input" not in generation and "output" not in generation  # no prompt or reply


def test_health_traffic_carries_no_user_or_session() -> None:
    events = events_for(
        record(account_id="p-1", session_id="s-1", data_class=DataClass.HEALTH), "production"
    )
    assert events[0]["body"]["userId"] is None
    assert events[0]["body"]["sessionId"] is None


async def test_the_tracer_sends_batches_with_basic_auth() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(207, json={"successes": [], "errors": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        tracer = LangfuseTracer(
            host="https://lf.example",
            public_key="pk",
            secret_key="sk",  # noqa: S106 - test value
            http=http,
        )
        Tee(tracer).record(record())
        await tracer.flush()

    [request] = seen
    assert request.url.path == "/api/public/ingestion"
    assert request.headers["Authorization"].startswith("Basic ")
    assert len(json.loads(request.content)["batch"]) == 2
    assert tracer.sent == 1


async def test_langfuse_down_never_raises() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        tracer = LangfuseTracer(
            host="https://lf.example",
            public_key="pk",
            secret_key="sk",  # noqa: S106 - test value
            http=http,
        )
        tracer.record(record())
        await tracer.flush()
    assert tracer.sent == 0


# ─── configuration check ─────────────────────────────────────────────────────


def _settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_staging_without_keys_routes_or_signing_key_fails_the_check() -> None:
    found = config_check.check(_settings(app_env="staging", orchestrator="dbos"))
    text = "\n".join(found.errors)
    assert "ASSISTANT_TOKEN_SIGNING_KEY" in text
    assert "independent providers" in text
    assert "hosted open-weight providers" in text


def test_development_only_warns() -> None:
    found = config_check.check(_settings(app_env="development"))
    assert found.errors == []
    assert found.warnings


def test_routes_missing_from_the_registry_or_budgets_are_refused_in_staging() -> None:
    found = config_check.check(
        _settings(
            app_env="staging",
            together_api_key=SecretStr("k"),
            together_model="unreviewed/model",
        )
    )
    text = "\n".join(found.errors)
    assert "route together: model unreviewed/model is in the registry" in text
    assert "route together: has a daily budget" in text
