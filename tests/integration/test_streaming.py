"""Streaming end to end: messages stream by default, events are numbered and replayable,
a dropped connection loses nothing, replay never repeats an action, and confirmed actions
report their progress on the chat's stream."""

import json
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures import sandbox
from tests.fixtures.models import ScriptedModel, call, say
from tests.integration.conftest import TEST_DATABASE_URL, needs_database
from tests.integration.test_durable_writes import _register_sandbox

from cosmicforge_ai.gateway.streaming import EventLog
from cosmicforge_ai.main import create_app
from cosmicforge_ai.products.sandbox import mock_backend
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = needs_database

Db = async_sessionmaker[AsyncSession]
ADA = {"Authorization": f"Bearer {sandbox.ADA_LOGIN}", "X-CF-Product": "sandbox"}
BAYO = {"Authorization": f"Bearer {sandbox.BAYO_LOGIN}", "X-CF-Product": "sandbox"}


def events(body: str) -> list[dict[str, Any]]:
    """Parse an SSE body into its events (heartbeats are comments and are skipped)."""
    found = []
    for block in body.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.split("\n") if line and not line.startswith(":")
        )
        if "event" in fields:
            found.append(
                {
                    "id": fields.get("id"),
                    "event": fields["event"],
                    "data": json.loads(fields["data"]),
                }
            )
    return found


@pytest.fixture
def model() -> ScriptedModel:
    return ScriptedModel()


@pytest.fixture
def api(sessions: Db, model: ScriptedModel) -> Iterator[TestClient]:
    mock_backend.world.reset()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        orchestrator="inline",
        kill_switch_cache_seconds=0,
        confirm_wait_seconds=10,
    )
    with TestClient(create_app(settings, http=sandbox.http(), model=model)) as client:
        yield client


@pytest.fixture
async def chat(api: TestClient, sessions: Db) -> str:
    await _register_sandbox(sessions)
    response = api.post("/v1/sessions", headers={**ADA, "Accept": "application/json"})
    return response.json()["session_id"]


def send(api: TestClient, chat: str, message: str, **headers: str) -> list[dict[str, Any]]:
    with api.stream(
        "POST",
        f"/v1/sessions/{chat}/messages",
        json={"message": message},
        headers={**ADA, **headers},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        return events(response.read().decode())


def stored(api: TestClient, chat: str, after: int = 0, who: dict | None = None) -> list[dict]:
    response = api.get(
        f"/v1/sessions/{chat}/stream?follow=false",
        headers={**(who or ADA), "Last-Event-ID": str(after)},
    )
    assert response.status_code == 200, response.text
    return events(response.text)


def test_a_message_streams_its_answer_by_default(
    api: TestClient, chat: str, model: ScriptedModel
) -> None:
    model.steps.append(say("Hello, tester."))

    found = send(api, chat, "Hi")

    assert [e["event"] for e in found] == ["message.started", "message.delta", "message.completed"]
    assert [e["data"]["seq"] for e in found] == [1, 2, 3]  # numbered, no gaps
    assert [e["id"] for e in found] == ["1", "2", "3"]
    first = found[0]["data"]
    assert {"seq", "event_id", "type", "at", "session_id", "turn_id", "workflow_id", "data"} <= set(
        first
    )
    done = found[-1]["data"]["data"]
    assert done["reply"] == "Hello, tester." and done["turn_id"] == first["turn_id"]


def test_tools_and_cards_appear_as_they_happen(
    api: TestClient, chat: str, model: ScriptedModel
) -> None:
    model.steps += [
        call("sandbox.orders.create", {"item": "parcel", "quantity": 2}),
        say("It's ₦3,000. Tap Confirm to place it."),
    ]

    found = send(api, chat, "Order 2 parcels")

    assert [e["event"] for e in found] == [
        "message.started",
        "tool.started",
        "tool.completed",
        "confirmation.required",
        "message.delta",
        "message.completed",
    ]
    assert found[1]["data"]["data"]["label"] == "Preparing it for you to confirm"
    card = found[3]["data"]["data"]
    assert card["amount"]["display"] == "₦3,000"  # priced by the product


def test_json_is_still_available(api: TestClient, chat: str, model: ScriptedModel) -> None:
    model.steps.append(say("Plain JSON."))

    reply = api.post(
        f"/v1/sessions/{chat}/messages",
        json={"message": "Hi"},
        headers={**ADA, "Accept": "application/json"},
    )

    assert reply.status_code == 200 and reply.json()["reply"] == "Plain JSON."
    assert reply.json()["turn_id"]
    assert stored(api, chat)[-1]["event"] == "message.completed"  # recorded all the same


def test_reconnecting_sends_exactly_what_was_missed(
    api: TestClient, chat: str, model: ScriptedModel
) -> None:
    model.steps += [say("First answer."), say("Second answer.")]
    send(api, chat, "one")
    send(api, chat, "two")

    missed = stored(api, chat, after=2)

    assert [e["data"]["seq"] for e in missed] == [3, 4, 5, 6]
    assert missed[-1]["data"]["data"]["reply"] == "Second answer."


def test_a_dropped_connection_loses_nothing(
    api: TestClient, chat: str, model: ScriptedModel
) -> None:
    model.steps.append(say("You still get this."))
    with api.stream(
        "POST", f"/v1/sessions/{chat}/messages", json={"message": "Hi"}, headers=ADA
    ) as response:
        next(response.iter_lines())  # the phone reads one line, then loses signal

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = stored(api, chat)
        if found and found[-1]["event"] == "message.completed":
            break
        time.sleep(0.1)
    assert found[-1]["data"]["data"]["reply"] == "You still get this."


def test_sending_again_with_the_same_key_replays_instead_of_asking_twice(
    api: TestClient, chat: str, model: ScriptedModel
) -> None:
    model.steps += [call("sandbox.orders.create", {"item": "box", "quantity": 1}), say("Ok.")]

    first = send(api, chat, "Order a box", **{"Idempotency-Key": "tap-7"})
    again = send(api, chat, "Order a box", **{"Idempotency-Key": "tap-7"})

    assert [e["data"]["seq"] for e in again] == [e["data"]["seq"] for e in first]
    assert model.calls == 2  # one turn: the tool call and the reply, never repeated
    cards = [e for e in stored(api, chat) if e["event"] == "confirmation.required"]
    assert len(cards) == 1  # replay never prepares a second card


def test_confirmed_actions_report_progress_on_the_chat_stream(
    api: TestClient, chat: str, model: ScriptedModel
) -> None:
    model.steps += [call("sandbox.orders.create", {"item": "parcel", "quantity": 1}), say("Ok")]
    card = next(
        e for e in send(api, chat, "Order a parcel") if e["event"] == "confirmation.required"
    )["data"]["data"]
    last = stored(api, chat)[-1]["data"]["seq"]

    api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA)

    progress = stored(api, chat, after=last)
    kinds = [e["event"] for e in progress]
    assert kinds[0] == "workflow.progress" and kinds[-1] == "workflow.completed"
    assert all(e["data"]["workflow_id"] == card["card_id"] for e in progress)
    assert progress[-1]["data"]["data"]["reference"].startswith("ord_")


def test_only_the_chat_owner_can_watch(api: TestClient, chat: str) -> None:
    response = api.get(f"/v1/sessions/{chat}/stream?follow=false", headers=BAYO)

    assert response.status_code == 404


def test_a_typical_answer_is_small_on_the_wire(
    api: TestClient, chat: str, model: ScriptedModel
) -> None:
    model.steps.append(say("A fairly typical answer. " * 24))  # ~600 characters

    with api.stream(
        "POST", f"/v1/sessions/{chat}/messages", json={"message": "Hi"}, headers=ADA
    ) as response:
        size = len(response.read())

    assert size < 30_000  # PDR: a typical turn under 30 KB on the wire


async def test_events_older_than_the_retention_are_removed(
    api: TestClient, chat: str, model: ScriptedModel, sessions: Db
) -> None:
    model.steps.append(say("Old news."))
    send(api, chat, "Hi")
    async with sessions.begin() as session:
        await session.execute(text("UPDATE stream_events SET at = at - interval '25 hours'"))

    removed = await EventLog(sessions, None).cleanup(timedelta(hours=24))

    assert removed == 3 and stored(api, chat) == []


# ─── the public brain ─────────────────────────────────────────────────────────


def test_the_public_brain_streams_too(api: TestClient, model: ScriptedModel) -> None:
    model.steps.append(say("Boil it for 9 to 12 minutes."))

    with api.stream(
        "POST", "/v1/brain/messages", json={"message": "How long to boil an egg?"}
    ) as r:
        found = events(r.read().decode())

    assert [e["event"] for e in found] == ["message.started", "message.delta", "message.completed"]
    assert found[-1]["data"]["reply"] == "Boil it for 9 to 12 minutes."
    assert all(e["id"] is None for e in found)  # nothing stored, nothing to replay
