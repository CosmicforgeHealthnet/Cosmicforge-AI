"""Milestone 25.1 acceptance (spec section 25.1), end to end through the public API:

    "Book me a ride to the airport."

The platform identifies the missing pickup, gets a quote from the (mock) product, shows an
exact confirmation card, executes the approved booking in the durable worker, verifies it,
and returns a booking reference. It survives the worker being killed mid-booking and
repeated confirmations without a duplicate ride, and the whole conversation runs on the
fallback model because the primary provider is switched off.

Real processes: the DBOS worker and the sandbox mock backend. Models are scripted (no
provider is called). Mock execution establishes foundation readiness only; production
certification needs the real Karryam APIs. Needs TEST_DATABASE_URL and TEST_VALKEY_URL.
"""

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures import sandbox
from tests.fixtures.models import ScriptedModel, call, say
from tests.integration.conftest import TEST_DATABASE_URL
from tests.integration.test_dbos_gate import (
    TEST_VALKEY_URL,
    Processes,
    free_port,
    wait_until,
)
from tests.integration.test_durable_writes import _register_sandbox

from cosmicforge_ai.main import create_app
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.usage import MeteredRoute
from cosmicforge_ai.security import auditing
from cosmicforge_ai.security.kill_switches import Scope
from cosmicforge_ai.security.kill_switches import store as switches
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = pytest.mark.skipif(
    not (TEST_DATABASE_URL and TEST_VALKEY_URL),
    reason="needs TEST_DATABASE_URL and TEST_VALKEY_URL (real worker process)",
)

Db = async_sessionmaker[AsyncSession]
ADA = {
    "Authorization": f"Bearer {sandbox.ADA_LOGIN}",
    "X-CF-Product": "sandbox",
    "Accept": "application/json",
}
AIRPORT = "Lagos Airport (Murtala Muhammed International)"


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[tuple[Settings, Processes]]:
    """The worker and the mock product as real processes (as in the week-1 gate)."""
    pem = (
        Ed25519PrivateKey.generate()
        .private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        .decode()
        .replace("\n", "\\n")
    )
    mock_port = free_port()
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url=TEST_DATABASE_URL or "",
        valkey_url=TEST_VALKEY_URL or "",
        assistant_token_signing_key=pem,
        sandbox_backend_url=f"http://127.0.0.1:{mock_port}",
        worker_id="milestone-worker",
        # The same version as the week-1 gate: DBOS lets only the newest registered version
        # take queued work, so a second version here would stop the gate's worker.
        workflow_version="gate",
        kill_switch_cache_seconds=0,
        confirm_wait_seconds=1,
    )
    env = {
        **os.environ,
        "APP_ENV": "development",
        "DATABASE_URL": settings.database_url,
        "VALKEY_URL": settings.valkey_url,
        "ASSISTANT_TOKEN_SIGNING_KEY": pem,
        "SANDBOX_BACKEND_URL": settings.sandbox_backend_url,
        "WORKER_ID": settings.worker_id,
        "WORKFLOW_VERSION": settings.workflow_version,
    }
    processes = Processes(tmp_path, env, mock_port)
    try:
        processes.start_mock()
        processes.start_worker()
        yield settings, processes
    finally:
        processes.stop()


def execution(api: TestClient, card_id: str) -> dict[str, Any]:
    card = api.get(f"/v1/confirmations/{card_id}", headers=ADA)
    assert card.status_code == 200, card.text
    return card.json().get("execution") or {}


def poll(api: TestClient, card_id: str, status: str, within: float = 90) -> dict[str, Any]:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        found = execution(api, card_id)
        if found.get("status") == status:
            return found
        time.sleep(0.3)
    raise AssertionError(f"execution never reached {status}: {execution(api, card_id)}")


async def test_book_me_a_ride_to_the_airport(
    stack: tuple[Settings, Processes], sessions: Db
) -> None:
    settings, processes = stack
    await _register_sandbox(sessions)

    # The primary provider is blocked: every model call must go to the fallback.
    primary = ScriptedModel(name="groq")  # no steps: any call to it fails the test
    fallback = ScriptedModel(
        # Turn 1: the pickup is missing, so it looks up the airport and asks.
        call("sandbox.places.search", {"query": "the airport"}),
        say("Where should the driver pick you up?"),
        # Turn 2: the user answers; it finds the pickup and prepares the booking.
        call("sandbox.places.search", {"query": "Lekki Phase 1"}, call_id="call-2"),
        call(
            "sandbox.rides.book",
            {"pickup_place_id": "lekki-phase-1", "destination_place_id": "mmia"},
            call_id="call-3",
        ),
        say("Here is your ride to the airport. Tap Confirm to book it."),
        name="cpu",
    )
    model = FailoverModel([MeteredRoute(primary), MeteredRoute(fallback)])
    await switches.turn_on(
        sessions,
        Scope.PROVIDER,
        "groq",
        reason="milestone 25.1: primary provider blocked",
        actor=auditing.Actor("cli", "milestone-test"),
    )

    async with httpx.AsyncClient() as http:
        with TestClient(create_app(settings, http=http, model=model)) as api:
            chat = api.post("/v1/sessions", headers=ADA).json()["session_id"]

            # 1. "Book me a ride to the airport": the missing pickup is asked for.
            first = api.post(
                f"/v1/sessions/{chat}/messages",
                headers=ADA,
                json={"message": "Book me a ride to the airport."},
            )
            assert first.status_code == 200, first.text
            assert first.json()["cards"] == []
            assert "pick you up" in first.json()["reply"]

            # 2. The pickup: a quote from the product and an exact confirmation card.
            second = api.post(
                f"/v1/sessions/{chat}/messages", headers=ADA, json={"message": "Lekki Phase 1"}
            )
            assert second.status_code == 200, second.text
            [card] = second.json()["cards"]
            assert card["tool"] == "sandbox.rides.book"
            lines = {line["label"]: line["value"] for line in card["lines"]}
            assert (lines["From"], lines["To"]) == ("Lekki Phase 1", AIRPORT)
            assert lines["Fare"] == "₦6,650" == card["amount"]["display"]
            assert (processes.stats() or {})["rides_created"] == 0  # nothing booked yet

            # 3. Approved; the worker is killed while the booking is at the product.
            processes.control("hold")
            confirmed = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA)
            assert confirmed.status_code in (200, 202), confirmed.text
            wait_until(lambda: (processes.stats() or {}).get("held", 0) >= 1, "booking sent")
            processes.kill_worker()
            processes.control("release")  # the product completes the booking anyway
            processes.start_worker()

            # 4. Executed, verified, and a booking reference returned.
            done = poll(api, card["card_id"], "succeeded")
            reference = done["reference"]
            assert reference and reference.startswith("RIDE-")
            assert done["result"]["destination"]["id"] == "mmia"

            # 5. Repeated confirmation: the same ride, never a second one.
            for _ in range(3):
                again = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA)
                assert again.status_code == 200, again.text
                assert again.json()["execution"]["reference"] == reference
            stats = processes.stats() or {}
            assert stats["rides_created"] == 1, stats
            assert stats["write_requests"] == 1, stats  # found by status lookup, not resent

            # 6. The chat is told the reference too (its live stream).
            events = api.get(
                f"/v1/sessions/{chat}/stream",
                params={"after": 0, "follow": "false"},
                headers={**ADA, "Accept": "text/event-stream"},
            ).text
            assert "workflow.completed" in events and reference in events

    # 7. Every answer came from the fallback; the blocked primary was never called.
    assert primary.calls == 0
    assert fallback.calls == 5
