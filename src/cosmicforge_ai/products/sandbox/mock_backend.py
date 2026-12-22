"""A pretend product backend for the ``sandbox`` test product. Development and tests only.

It behaves the way every connected product's API must (the five capabilities):

- **Per-user access:** ``GET /me`` with ``Authorization: Bearer sandbox:<name>``.
- **Idempotent writes:** ``POST /orders`` and ``POST /orders/{id}/cancel`` need an
  ``Idempotency-Key``. The same key with the same body returns the original result and
  never creates a second order; the same key with a different body is refused (422).
- **Status lookup:** ``GET /orders?idempotency_key=…`` says whether that write happened.

Two things to buy: test **orders** (parcel, envelope, box) and **rides** between a few Lagos
places (``GET /places``, ``GET /rides/quote``, ``POST /rides``, ``GET /rides/{id}``,
``POST /rides/{id}/cancel``). The product computes every price; ``/_control/surge``
changes ride fares to test a price change between the card and the confirmation.

Control endpoints (``/_control/…``) let tests break it on purpose: hold the next write
until released (to kill a worker mid-call), fail the next writes, count what happened.

    uv run uvicorn cosmicforge_ai.products.sandbox.mock_backend:app --port 8190

State is in memory: restarting this service forgets every order and ride.
"""

import asyncio
import hashlib
import json
import math
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

TOKEN_PREFIX = "sandbox:"  # noqa: S105 - a format, not a secret


# The product owns prices (principle 1): kobo per unit.
PRICES = {"parcel": 150_000, "envelope": 50_000, "box": 300_000}


class OrderIn(BaseModel):
    item: str = Field(min_length=1, max_length=100)
    quantity: int = Field(ge=1, le=1_000)


def price(item: str, quantity: int) -> int:
    if item not in PRICES:
        raise error(422, "unknown_item", f"We don't sell {item!r}. Try: {', '.join(PRICES)}.")
    return PRICES[item] * quantity


@dataclass(frozen=True)
class Place:
    id: str
    name: str
    aliases: tuple[str, ...]
    lat: float
    lon: float


PLACES = {
    p.id: p
    for p in (
        Place(
            "mmia",
            "Lagos Airport (Murtala Muhammed International)",
            ("airport", "mmia", "murtala", "international airport"),
            6.5774,
            3.3212,
        ),
        Place("lekki-phase-1", "Lekki Phase 1", ("lekki", "lekki phase 1"), 6.4478, 3.4723),
        Place("ikeja-city-mall", "Ikeja City Mall", ("ikeja", "city mall", "icm"), 6.6142, 3.3581),
        Place("victoria-island", "Victoria Island", ("victoria island", "vi"), 6.4281, 3.4219),
        Place("yaba", "Yaba", ("yaba", "unilag"), 6.5095, 3.3711),
        Place(
            "lagos-island",
            "Lagos Island (Marina)",
            ("lagos island", "marina", "cms"),
            6.4531,
            3.3958,
        ),
    )
}
DRIVERS = (
    ("Tunde A.", "Toyota Corolla, LND 482 KJ"),
    ("Ngozi O.", "Honda Accord, KJA 117 AB"),
    ("Musa B.", "Toyota Camry, EKY 903 LG"),
)
RIDE_BASE_MINOR = 150_000  # ₦1,500
RIDE_PER_KM_MINOR = 18_000  # ₦180 per km on the road


class RideIn(BaseModel):
    pickup: str = Field(min_length=1, max_length=64)
    destination: str = Field(min_length=1, max_length=64)


def place(place_id: str) -> Place:
    if place_id not in PLACES:
        raise error(422, "unknown_place", f"We don't know the place {place_id!r}.")
    return PLACES[place_id]


def road_km(a: Place, b: Place) -> float:
    """Straight-line distance × 1.3 for the roads, to one decimal."""
    dlat, dlon = math.radians(b.lat - a.lat), math.radians(b.lon - a.lon)
    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(a.lat)) * math.cos(math.radians(b.lat)) * math.sin(dlon / 2) ** 2
    )
    return round(2 * 6371 * math.asin(math.sqrt(h)) * 1.3, 1)


def ride_quote(pickup_id: str, destination_id: str) -> dict[str, Any]:
    pickup, destination = place(pickup_id), place(destination_id)
    if pickup.id == destination.id:
        raise error(422, "same_place", "Pickup and destination are the same place.")
    km = road_km(pickup, destination)
    fare = (RIDE_BASE_MINOR + km * RIDE_PER_KM_MINOR) * world.surge
    return {
        "pickup": {"id": pickup.id, "name": pickup.name},
        "destination": {"id": destination.id, "name": destination.name},
        "distance_km": km,
        "fare_minor": int(round(fare / 5_000) * 5_000),  # to the nearest ₦50
        "pickup_eta_minutes": 4 + sum(map(ord, pickup.id)) % 6,
        "trip_minutes": max(round(km * 2.5), 5),
    }


class CancelIn(BaseModel):
    reason: str = Field(default="", max_length=200)


class Surge(BaseModel):
    multiplier: float = Field(default=1.0, ge=0.5, le=5.0)


class FailNext(BaseModel):
    count: int = Field(default=1, ge=1)
    status: int = Field(default=500, ge=400, le=599)


@dataclass
class World:
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    rides: dict[str, dict[str, Any]] = field(default_factory=dict)
    surge: float = 1.0
    # idempotency key -> (owner, request hash, response)
    keys: dict[str, tuple[str, str, dict[str, Any]]] = field(default_factory=dict)
    in_progress: set[str] = field(default_factory=set)
    hold_writes: bool = False
    released: asyncio.Event = field(default_factory=asyncio.Event)
    held: int = 0
    fail_next: int = 0
    fail_status: int = 500
    write_requests: int = 0
    created: int = 0  # orders created
    rides_created: int = 0

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]


world = World()
app = FastAPI(title="Sandbox product (mock backend)", docs_url="/docs")


def error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
    detail = (
        exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": exc.detail}
    )
    return JSONResponse(status_code=exc.status_code, content={"error": detail})


def user(authorization: str | None) -> str:
    token = (authorization or "").removeprefix("Bearer ").strip()
    account = token.removeprefix(TOKEN_PREFIX)
    if not token.startswith(TOKEN_PREFIX) or not account.isalnum():
        raise error(401, "unauthorized", "Sign in again.")
    return account


def request_hash(kind: str, body: BaseModel, target: str = "") -> str:
    raw = json.dumps([kind, target, body.model_dump()], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


async def idempotent_write(
    account: str, key: str | None, fingerprint: str, write: Any
) -> dict[str, Any]:
    """Run ``write`` once per idempotency key, whatever happens to the caller."""
    if not key or len(key) > 200:
        raise error(400, "idempotency_key_required", "Send an Idempotency-Key header.")
    scoped = f"{account}:{key}"
    world.write_requests += 1
    if scoped in world.keys:
        owner, seen_hash, response = world.keys[scoped]
        if seen_hash != fingerprint:
            raise error(422, "idempotency_key_reused", "This key was used for another request.")
        return response
    if scoped in world.in_progress:
        raise error(409, "request_in_progress", "The same request is still being processed.")
    if world.fail_next > 0:
        world.fail_next -= 1
        raise error(world.fail_status, "internal_error", "Failed on purpose (control).")
    world.in_progress.add(scoped)
    try:
        if world.hold_writes:
            world.held += 1
            await world.released.wait()  # finishes even if the caller has gone away
        response = write()
        world.keys[scoped] = (account, fingerprint, response)
        return response
    finally:
        world.in_progress.discard(scoped)


def public(order: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in order.items() if k != "account"}


def owned(account: str, order_id: str) -> dict[str, Any]:
    order = world.orders.get(order_id)
    if order is None or order["account"] != account:
        raise error(404, "not_found", "No such order.")
    return order


# ─── the product API ──────────────────────────────────────────────────────────


@app.get("/me")
async def me(authorization: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    account = user(authorization)
    return {"id": account, "status": "active", "role": "user"}


@app.get("/quote")
async def quote(
    item: str, quantity: int = 1, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    user(authorization)
    return {"item": item, "quantity": quantity, "amount_minor": price(item, quantity)}


@app.post("/orders", status_code=201)
async def create_order(
    body: OrderIn,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    account = user(authorization)
    amount = price(body.item, body.quantity)

    def write() -> dict[str, Any]:
        order_id = "ord_" + secrets.token_hex(6)
        order = {
            "id": order_id,
            "account": account,
            "status": "placed",
            "idempotency_key": idempotency_key,
            "created_at": datetime.now(UTC).isoformat(),
            "amount_minor": amount,
            **body.model_dump(),
        }
        world.orders[order_id] = order
        world.created += 1
        return public(order)

    return await idempotent_write(account, idempotency_key, request_hash("create", body), write)


@app.get("/orders")
async def find_orders(
    authorization: Annotated[str | None, Header()] = None, idempotency_key: str | None = None
) -> list[dict[str, Any]]:
    """Status lookup: the orders made with this idempotency key (zero or one)."""
    account = user(authorization)
    return [
        public(o)
        for o in world.orders.values()
        if o["account"] == account
        and (idempotency_key is None or o["idempotency_key"] == idempotency_key)
    ]


@app.get("/orders/{order_id}")
async def get_order(
    order_id: str, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    return public(owned(user(authorization), order_id))


@app.post("/orders/{order_id}/cancel")
async def cancel_order(
    order_id: str,
    body: CancelIn,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    account = user(authorization)
    order = owned(account, order_id)

    def write() -> dict[str, Any]:
        order["status"] = "cancelled"
        order["cancel_reason"] = body.reason
        return public(order)

    fingerprint = request_hash("cancel", body, order_id)
    return await idempotent_write(account, idempotency_key, fingerprint, write)


# ─── rides ────────────────────────────────────────────────────────────────────


@app.get("/places")
async def search_places(
    q: str, authorization: Annotated[str | None, Header()] = None
) -> list[dict[str, Any]]:
    """Places matching the words the user used ("the airport", "Lekki")."""
    user(authorization)
    text = " ".join(q.lower().split())

    def matches(p: Place) -> bool:
        # Whole words only, so "vi" (Victoria Island) doesn't match "drive".
        return bool(text) and (
            text in p.name.lower()
            or any(re.search(rf"\b{re.escape(a)}\b", text) for a in p.aliases)
        )

    return [{"id": p.id, "name": p.name} for p in PLACES.values() if matches(p)]


@app.get("/rides/quote")
async def quote_ride(
    pickup: str, destination: str, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    user(authorization)
    return ride_quote(pickup, destination)


def ride_public(ride: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in ride.items() if k != "account"}


def owned_ride(account: str, ride_id: str) -> dict[str, Any]:
    ride = world.rides.get(ride_id)
    if ride is None or ride["account"] != account:
        raise error(404, "not_found", "No such ride.")
    return ride


@app.post("/rides", status_code=201)
async def book_ride(
    body: RideIn,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    account = user(authorization)
    quoted = ride_quote(body.pickup, body.destination)

    def write() -> dict[str, Any]:
        ride_id = "RIDE-" + secrets.token_hex(3).upper()
        driver, car = DRIVERS[len(world.rides) % len(DRIVERS)]
        ride = {
            "id": ride_id,
            "account": account,
            "status": "driver_assigned",
            "idempotency_key": idempotency_key,
            "created_at": datetime.now(UTC).isoformat(),
            "driver": driver,
            "car": car,
            **quoted,
        }
        world.rides[ride_id] = ride
        world.rides_created += 1
        return ride_public(ride)

    return await idempotent_write(account, idempotency_key, request_hash("ride", body), write)


@app.get("/rides")
async def find_rides(
    authorization: Annotated[str | None, Header()] = None, idempotency_key: str | None = None
) -> list[dict[str, Any]]:
    """Status lookup: the rides booked with this idempotency key (zero or one)."""
    account = user(authorization)
    return [
        ride_public(r)
        for r in world.rides.values()
        if r["account"] == account
        and (idempotency_key is None or r["idempotency_key"] == idempotency_key)
    ]


@app.get("/rides/{ride_id}")
async def get_ride(
    ride_id: str, authorization: Annotated[str | None, Header()] = None
) -> dict[str, Any]:
    return ride_public(owned_ride(user(authorization), ride_id))


@app.post("/rides/{ride_id}/cancel")
async def cancel_ride(
    ride_id: str,
    body: CancelIn,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    account = user(authorization)
    ride = owned_ride(account, ride_id)

    def write() -> dict[str, Any]:
        ride["status"] = "cancelled"
        ride["cancel_reason"] = body.reason
        return ride_public(ride)

    fingerprint = request_hash("cancel-ride", body, ride_id)
    return await idempotent_write(account, idempotency_key, fingerprint, write)


# ─── control (tests only) ─────────────────────────────────────────────────────


@app.post("/_control/hold")
async def hold() -> dict[str, Any]:
    """Hold every write until /_control/release (simulates a slow or hung product)."""
    world.hold_writes = True
    world.released.clear()
    return {"holding": True}


@app.post("/_control/release")
async def release() -> dict[str, Any]:
    world.hold_writes = False
    world.released.set()
    return {"holding": False}


@app.post("/_control/fail")
async def fail(body: FailNext) -> dict[str, Any]:
    world.fail_next, world.fail_status = body.count, body.status
    return {"failing_next": body.count, "status": body.status}


@app.post("/_control/surge")
async def surge(body: Surge) -> dict[str, Any]:
    """Multiply ride fares from now on (a price change between card and confirm)."""
    world.surge = body.multiplier
    return {"surge": world.surge}


@app.get("/_control/stats")
async def stats() -> dict[str, Any]:
    return {
        "orders": len(world.orders),
        "created": world.created,
        "rides": len(world.rides),
        "rides_created": world.rides_created,
        "write_requests": world.write_requests,
        "held": world.held,
        "in_progress": len(world.in_progress),
    }


@app.post("/_control/reset")
async def reset() -> dict[str, Any]:
    world.released.set()  # free anything still held
    world.reset()
    return {"reset": True}
