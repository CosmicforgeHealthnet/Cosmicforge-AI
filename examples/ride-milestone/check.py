"""Live check of milestone 25.1 ("Book me a ride to the airport") against your running
API, worker and sandbox mock backend, with real models. Development only.

    uv run python examples/ride-milestone/check.py
    uv run python examples/ride-milestone/check.py --block-primary     # answers from the fallback
    uv run python examples/ride-milestone/check.py --restart-worker    # restart it mid-booking

It talks to the API exactly like an app would (the development sign-in header for a
sandbox user), then prints PASS or FAIL for each requirement of spec 25.1. Which model
answered each message is read from the usage records. Real models phrase things their own
way, so the conversation allows up to two extra nudges before a card appears.
"""

import argparse
import asyncio
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import select

from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.infrastructure.messaging import create_valkey
from cosmicforge_ai.models.usage.models import UsageRecordRow
from cosmicforge_ai.security.auditing import Actor
from cosmicforge_ai.security.kill_switches import signals, store
from cosmicforge_ai.security.kill_switches.board import Scope
from cosmicforge_ai.shared.config.settings import get_settings

NUDGES = ("Pick me up at Lekki Phase 1.", "Yes, please book it.")


@dataclass
class Result:
    checks: list[tuple[str, bool, str]] = field(default_factory=list)

    def check(self, what: str, passed: bool, detail: str = "") -> bool:
        self.checks.append((what, passed, detail))
        mark = "PASS" if passed else "FAIL"
        print(f"  [{mark}] {what}" + (f"  ({detail})" if detail else ""), flush=True)
        return passed


def main() -> int:
    parser = argparse.ArgumentParser(description="Live check of milestone 25.1")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--product", default="http://127.0.0.1:8190", help="sandbox mock")
    parser.add_argument("--user", default="ada" + uuid.uuid4().hex[:6])
    parser.add_argument(
        "--block-primary",
        action="store_true",
        help="switch the groq provider off for the run (kill switch)",
    )
    parser.add_argument(
        "--restart-worker",
        action="store_true",
        help="pause mid-booking so you can stop and start the worker",
    )
    args = parser.parse_args()
    return asyncio.run(run(args))


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = create_engine(settings)
    db = create_session_factory(engine)
    valkey = create_valkey(settings)
    result = Result()
    switch_id: str | None = None
    headers = {
        "Authorization": f"Bearer sandbox:{args.user}",
        "X-CF-Product": "sandbox",
        "Accept": "application/json",
    }
    actor = Actor("cli", "milestone-check")

    async def notify() -> None:
        await signals.publish(valkey)

    async def route_of(turn_id: str) -> str:
        """Which route answered, from the usage records (written in the background)."""
        for _ in range(20):
            async with db() as session:
                rows = list(
                    await session.scalars(
                        select(UsageRecordRow).where(UsageRecordRow.turn_id == turn_id)
                    )
                )
            if rows:
                ok = [r.route for r in rows if r.outcome == "ok"]
                return ",".join(dict.fromkeys(ok)) or "none answered"
            await asyncio.sleep(0.25)
        return "unknown (no usage records yet)"

    timeout = httpx.Timeout(300.0)
    try:
        async with (
            httpx.AsyncClient(base_url=args.api, timeout=timeout) as api,
            httpx.AsyncClient(base_url=args.product, timeout=30) as product,
        ):
            print("Milestone 25.1: Book me a ride to the airport\n")
            try:
                (await api.get("/health/ready")).raise_for_status()
                (await product.get("/_control/stats")).raise_for_status()
            except httpx.HTTPError as exc:
                print(
                    f"Not running: {exc}. Start the API, the worker and the mock backend "
                    "(see examples/ride-milestone/README.md)."
                )
                return 2
            await product.post("/_control/release")
            before = (await product.get("/_control/stats")).json()

            if args.block_primary:
                switch = await store.turn_on(
                    db,
                    Scope.PROVIDER,
                    "groq",
                    reason="milestone 25.1 live check",
                    actor=actor,
                    notify=notify,
                )
                switch_id = switch.id
                print("Primary provider (groq) switched OFF for this run.\n")
                await asyncio.sleep(1)

            chat = (await api.post("/v1/sessions", headers=headers)).json()["session_id"]

            # 1. The request, without a pickup.
            print('You: "Book me a ride to the airport."')
            first = await say(api, chat, headers, "Book me a ride to the airport.")
            print(f"AI:  {first['reply']}")
            print(f"     answered by: {await route_of(first['turn_id'])}")
            result.check(
                "Missing information is identified (asks, no card yet)",
                not first["cards"] and "?" in first["reply"],
            )

            # 2. The pickup, then a card (with up to two nudges for real models).
            card = None
            for message in NUDGES:
                print(f'You: "{message}"')
                reply = await say(api, chat, headers, message)
                print(f"AI:  {reply['reply']}")
                print(f"     answered by: {await route_of(reply['turn_id'])}")
                rides = [c for c in reply["cards"] if c["tool"] == "sandbox.rides.book"]
                if rides:
                    card = rides[0]
                    break
            if not result.check("A confirmation card is presented", card is not None):
                return finish(result)
            assert card is not None
            lines = {line["label"]: line["value"] for line in card["lines"]}
            print("\n     ┌ " + card["title"])
            for label, value in lines.items():
                print(f"     │ {label}: {value}")
            print("     └ [Confirm]  [Cancel]\n")
            quote = (
                await product.get(
                    "/rides/quote",
                    params={"pickup": "lekki-phase-1", "destination": "mmia"},
                    headers={"Authorization": f"Bearer sandbox:{args.user}"},
                )
            ).json()
            fare = f"₦{quote['fare_minor'] // 100:,}"
            result.check(
                "The quote comes from the product (mock)",
                card["amount"]["display"] == fare,
                f"card {card['amount']['display']}, product {fare}",
            )
            result.check(
                "The card is exact (from, to, fare)",
                lines.get("From") == "Lekki Phase 1"
                and "Airport" in lines.get("To", "")
                and lines.get("Fare") == fare,
            )

            # 3. Approve (optionally with a worker restart in the middle).
            if args.restart_worker:
                await product.post("/_control/hold")
            confirmed = await api.post(
                f"/v1/confirmations/{card['card_id']}/confirm", headers=headers
            )
            result.check(
                "The booking is approved",
                confirmed.status_code in (200, 202),
                f"HTTP {confirmed.status_code}",
            )
            if args.restart_worker:
                print("\n  The booking is now at the product, held mid-call.")
                print("  Stop the worker (Ctrl+C in its terminal), start it again, wait for")
                await asyncio.to_thread(input, "  'worker ready', then press Enter here... ")
                await product.post("/_control/release")

            # 4. Executed, verified, booking reference.
            done = await wait_for_execution(api, card["card_id"], headers)
            reference = done.get("reference") or ""
            result.check(
                "Executed and verified by reading it back",
                done.get("status") == "succeeded",
                done.get("status", "none"),
            )
            result.check(
                "A booking reference is returned",
                reference.startswith("RIDE-"),
                reference or "none",
            )

            # 5. Repeated confirmation: no duplicate.
            same = []
            for _ in range(3):
                again = await api.post(
                    f"/v1/confirmations/{card['card_id']}/confirm", headers=headers
                )
                same.append((again.json().get("execution") or {}).get("reference"))
            after = (await product.get("/_control/stats")).json()
            new_rides = after["rides_created"] - before["rides_created"]
            result.check(
                "Repeated confirmation books nothing twice",
                set(same) == {reference} and new_rides == 1,
                f"rides created: {new_rides}",
            )
            if args.restart_worker:
                result.check("Survived the worker restart", done.get("status") == "succeeded")
            return finish(result)
    finally:
        if switch_id is not None:
            await store.turn_off(
                db, switch_id, reason="milestone 25.1 live check done", actor=actor, notify=notify
            )
            print("Primary provider (groq) switched back ON.")
        await valkey.aclose()
        await engine.dispose()


async def say(
    api: httpx.AsyncClient, chat: str, headers: dict[str, str], message: str
) -> dict[str, Any]:
    response = await api.post(
        f"/v1/sessions/{chat}/messages", headers=headers, json={"message": message}
    )
    if response.status_code != 200:
        print(f"     HTTP {response.status_code}: {response.text[:300]}")
        response.raise_for_status()
    return response.json()


async def wait_for_execution(
    api: httpx.AsyncClient, card_id: str, headers: dict[str, str]
) -> dict[str, Any]:
    deadline = time.monotonic() + 120
    found: dict[str, Any] = {}
    while time.monotonic() < deadline:
        card = (await api.get(f"/v1/confirmations/{card_id}", headers=headers)).json()
        found = card.get("execution") or {}
        if found.get("status") in ("succeeded", "failed"):
            return found
        await asyncio.sleep(0.5)
    return found


def finish(result: Result) -> int:
    passed = sum(1 for _, ok, _ in result.checks if ok)
    total = len(result.checks)
    print(
        f"\n{passed}/{total} checks passed. "
        + ("Milestone 25.1 (mock): PASS" if passed == total else "Milestone 25.1: FAIL")
    )
    print(
        "Mock execution shows foundation readiness only; production certification needs "
        "the real Karryam APIs."
    )
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
