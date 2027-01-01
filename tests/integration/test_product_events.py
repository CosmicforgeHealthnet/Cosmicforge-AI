# ruff: noqa: F811 - pytest fixtures imported from test_auth_api
"""Product events through the API (capability 6): signed identity revocations end a user's
assistant tokens at once; events are accepted once; the contract is enforced. Also the
worker readiness endpoint."""

import os
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.auth import assertion
from tests.integration.test_auth_api import (  # noqa: F401 - fixtures
    KARRYAM_KEY,
    api,
    bearer,
    db,
    karrygo,
    model,
)

from cosmicforge_ai.observability.health.workers import PREFIX

pytestmark = pytest.mark.skipif(
    not (os.environ.get("TEST_DATABASE_URL") and os.environ.get("TEST_VALKEY_URL")),
    reason="needs TEST_DATABASE_URL and TEST_VALKEY_URL",
)


def event(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "event_id": f"evt-{time.time_ns()}",
        "type": "identity.account_blocked",
        "occurred_at": datetime.now(UTC).isoformat(),
        "user_id": "c-42",
    }
    body.update(overrides)
    return body


def post(api: TestClient, body: dict[str, object], signed: bool = True):  # type: ignore[no-untyped-def]
    headers = {"Authorization": f"Bearer {assertion(KARRYAM_KEY)}"} if signed else {}
    return api.post("/v1/products/events", json=body, headers=headers)


def test_a_blocked_account_loses_its_assistant_tokens_at_once(api: TestClient) -> None:
    headers = bearer(api)
    assert api.get("/v1/sessions", headers=headers).status_code == 200

    response = post(api, event())

    assert response.status_code == 202
    assert response.json() == {"status": "accepted", "action": "tokens_revoked"}
    assert api.get("/v1/sessions", headers=headers).status_code == 401


def test_each_event_is_processed_once(api: TestClient) -> None:
    body = event(type="identity.signed_out")
    assert post(api, body).json()["status"] == "accepted"
    assert post(api, body).json() == {"status": "duplicate", "action": "ignored"}


def test_events_need_the_products_signature_and_the_contract(api: TestClient) -> None:
    assert post(api, event(), signed=False).status_code == 401
    assert post(api, event(type="identity.hacked")).status_code == 422
    assert post(api, event(message="free text")).status_code == 422  # unknown field


def test_an_outcome_not_started_by_the_assistant_is_only_recorded(api: TestClient) -> None:
    response = post(api, event(type="operation.completed", operation_id="trip-1"))
    assert response.json()["action"] == "recorded"


def test_worker_readiness_follows_the_heartbeat(api: TestClient) -> None:
    import asyncio

    from redis.asyncio import Redis

    from cosmicforge_ai.observability.health.workers import beat

    url = os.environ["VALKEY_URL"] if os.environ.get("VALKEY_URL") else "redis://localhost:6379/0"

    async def set_beat() -> None:
        valkey = Redis.from_url(url)
        await beat(valkey, "worker-test", "1")
        await valkey.aclose()

    async def clear() -> None:
        valkey = Redis.from_url(url)
        keys = [k async for k in valkey.scan_iter(match=PREFIX + "*")]
        if keys:
            await valkey.delete(*keys)
        await valkey.aclose()

    asyncio.run(clear())
    none = api.get("/health/workers")
    assert none.status_code == 503
    assert none.json()["status"] == "no_workers"

    asyncio.run(set_beat())
    up = api.get("/health/workers")
    assert up.status_code == 200
    assert [w["worker_id"] for w in up.json()["workers"]] == ["worker-test"]
    asyncio.run(clear())
