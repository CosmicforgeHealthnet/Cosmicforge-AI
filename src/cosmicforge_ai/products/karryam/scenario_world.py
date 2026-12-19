"""The synthetic Karryam world that training scenarios draw from.

Places (approximate real coordinates), fares, bookings, wallet balances and
complaints, shaped exactly like the Karryam tools' outputs. Every value is made up
for training; none of it is a price or record from KarryGo. Production fares and
records always come from KarryGo itself.
"""

import math
import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from cosmicforge_ai.products.karryam.hauling.mappers import FINISHED_STATUSES, STATUS_LABELS
from cosmicforge_ai.shared.schemas import Money

SEARCH = "karryam.places.search"
RESOLVE = "karryam.places.resolve"
AVAILABILITY = "karryam.hauling.check_availability"
ESTIMATE = "karryam.hauling.estimate_fare"
LIST_BOOKINGS = "karryam.hauling.list_bookings"
GET_BOOKING = "karryam.hauling.get_booking"
DRIVER = "karryam.hauling.get_driver_location"
BOOK = "karryam.hauling.book_truck"
CANCEL = "karryam.hauling.cancel_booking"
BALANCE = "karryam.wallet.get_balance"
COMPLAINTS = "karryam.support.list_complaints"
REPORT = "karryam.support.report_problem"

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
ACTIVE_STATUSES = (
    "pending_match",
    "awaiting_acceptance",
    "accepted",
    "en_route_pickup",
    "arrived_at_pickup",
    "picked_up",
    "en_route_delivery",
)
ENDED_STATUSES = ("completed", "cancelled", "unmatched", "delivered")
NOT_FOUND = {"code": "NOT_FOUND", "message": "We couldn't find that booking on your account."}


@dataclass(frozen=True)
class Place:
    id: str
    name: str
    address: str
    lat: float
    lng: float
    aliases: tuple[str, ...]


def _place(pid: str, name: str, address: str, lat: float, lng: float, *aliases: str) -> Place:
    return Place(pid, name, address, lat, lng, (name.casefold(), *aliases))


PLACES: tuple[Place, ...] = (
    _place(
        "p-ikeja-city-mall",
        "Ikeja City Mall",
        "Obafemi Awolowo Way, Alausa, Ikeja, Lagos",
        6.6136,
        3.3576,
        "icm",
    ),
    _place(
        "p-lekki-phase-1",
        "Lekki Phase 1",
        "Lekki Phase 1, Lekki, Lagos",
        6.4478,
        3.4723,
        "lekki phase",
    ),
    _place("p-yaba", "Yaba", "Yaba, Lagos", 6.5095, 3.3711),
    _place("p-victoria-island", "Victoria Island", "Victoria Island, Lagos", 6.4281, 3.4219),
    _place(
        "p-murtala-airport",
        "Murtala Muhammed International Airport",
        "Airport Road, Ikeja, Lagos",
        6.5774,
        3.3212,
        "murtala",
        "lagos airport",
    ),
    _place("p-surulere", "Surulere", "Surulere, Lagos", 6.4994, 3.3536),
    _place("p-ajah", "Ajah", "Ajah, Lagos", 6.4698, 3.5852),
    _place("p-ikorodu", "Ikorodu", "Ikorodu, Lagos", 6.6194, 3.5105),
    _place("p-festac", "Festac Town", "Festac Town, Lagos", 6.4664, 3.2833, "festac"),
    _place("p-apapa", "Apapa", "Apapa, Lagos", 6.4474, 3.3640),
    _place("p-balogun-market", "Balogun Market", "Lagos Island, Lagos", 6.4550, 3.3890, "balogun"),
    _place("p-oshodi", "Oshodi", "Oshodi, Lagos", 6.5550, 3.3430),
    _place("p-maryland", "Maryland", "Maryland, Lagos", 6.5710, 3.3670),
    _place("p-ogba", "Ogba", "Ogba, Ikeja, Lagos", 6.6280, 3.3410),
    _place("p-agege", "Agege", "Agege, Lagos", 6.6180, 3.3260),
    _place("p-ikoyi", "Ikoyi", "Ikoyi, Lagos", 6.4520, 3.4350),
    _place("p-magodo", "Magodo", "Magodo, Lagos", 6.6150, 3.3850),
    _place("p-gbagada", "Gbagada", "Gbagada, Lagos", 6.5520, 3.3870),
    _place("p-mushin", "Mushin", "Mushin, Lagos", 6.5270, 3.3500),
    _place("p-ojota", "Ojota", "Ojota, Lagos", 6.5870, 3.3790),
    _place("p-alaba-market", "Alaba International Market", "Ojo, Lagos", 6.4590, 3.1880, "alaba"),
    _place(
        "p-trade-fair",
        "Trade Fair Complex",
        "Badagry Expressway, Lagos",
        6.4630,
        3.2480,
        "trade fair",
    ),
    _place("p-ketu", "Ketu", "Ketu, Lagos", 6.5960, 3.3920),
    _place("p-berger", "Ojodu Berger", "Ojodu, Lagos", 6.6400, 3.3700, "berger"),
    _place("p-sangotedo", "Sangotedo", "Sangotedo, Ajah, Lagos", 6.4700, 3.6300),
    _place("p-badagry", "Badagry", "Badagry, Lagos", 6.4170, 2.8830),
    _place("p-epe", "Epe", "Epe, Lagos", 6.5840, 3.9830),
    _place("p-unilag", "University of Lagos", "Akoka, Yaba, Lagos", 6.5150, 3.3890, "unilag"),
    _place("p-wuse-market", "Wuse Market", "Wuse, Abuja", 9.0640, 7.4700, "wuse"),
    _place("p-garki", "Garki", "Garki, Abuja", 9.0290, 7.4890),
    _place("p-gwarinpa", "Gwarinpa", "Gwarinpa, Abuja", 9.1030, 7.4050),
    _place("p-kubwa", "Kubwa", "Kubwa, Abuja", 9.1550, 7.3220),
    _place(
        "p-abuja-airport",
        "Nnamdi Azikiwe International Airport",
        "Airport Road, Abuja",
        9.0068,
        7.2632,
        "nnamdi azikiwe",
        "abuja airport",
    ),
    _place("p-bodija-market", "Bodija Market", "Bodija, Ibadan", 7.4300, 3.9100, "bodija"),
    _place("p-dugbe", "Dugbe", "Dugbe, Ibadan", 7.3900, 3.8900),
)
CITIES = {"Lagos": PLACES[:28], "Abuja": PLACES[28:33], "Ibadan": PLACES[33:]}

# Names that match several places: the user must say which one.
AMBIGUOUS: dict[str, tuple[Place, ...]] = {
    "Shoprite": (
        _place(
            "p-shoprite-ikeja",
            "Shoprite Ikeja",
            "Ikeja City Mall, Alausa, Ikeja, Lagos",
            6.6136,
            3.3576,
        ),
        _place(
            "p-shoprite-lekki",
            "Shoprite Lekki",
            "Novare Lekki Mall, Lekki-Epe Expressway, Lagos",
            6.4413,
            3.4736,
        ),
        _place(
            "p-shoprite-surulere",
            "Shoprite Surulere",
            "Adeniran Ogunsanya Mall, Surulere, Lagos",
            6.4930,
            3.3560,
        ),
    ),
    "Ebeano Supermarket": (
        _place(
            "p-ebeano-lekki",
            "Ebeano Supermarket Lekki",
            "Chevron Drive, Lekki, Lagos",
            6.4400,
            3.5300,
        ),
        _place(
            "p-ebeano-gbagada",
            "Ebeano Supermarket Gbagada",
            "Gbagada Phase 2, Lagos",
            6.5560,
            3.3900,
        ),
    ),
}


def money(kobo: int) -> dict[str, Any]:
    return Money.from_minor(kobo).model_dump()


def two_places(rng: random.Random) -> tuple[Place, Place]:
    """Pickup and drop-off in the same city most of the time, sometimes across cities."""
    if rng.random() < 0.9:
        city = rng.choices(list(CITIES), weights=[8, 2, 1])[0]
        return tuple(rng.sample(CITIES[city], 2))  # type: ignore[return-value]
    return tuple(rng.sample(PLACES, 2))  # type: ignore[return-value]


def road_km(a: Place, b: Place) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (a.lat, a.lng, b.lat, b.lng))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    )
    straight = 2 * 6371 * math.asin(math.sqrt(h))
    return max(round(straight * 1.3, 1), 2.0)  # roads are longer than a straight line


def fare(rng: random.Random, a: Place, b: Place, weight_kg: int, helpers: int) -> dict[str, Any]:
    """A made-up but plausible fare, in the estimate_fare output shape."""
    km = road_km(a, b)
    base = rng.choice((400_000, 500_000, 600_000))
    weight = (weight_kg // 100) * rng.choice((10_000, 15_000, 20_000))
    helper = helpers * rng.choice((100_000, 150_000, 200_000))
    distance = int(km * rng.choice((35_000, 45_000, 55_000)))
    total = ((base + weight + helper + distance) // 5_000) * 5_000  # whole ₦50s
    distance = total - base - weight - helper
    return {
        "distance_km": km,
        "fare": money(total),
        "breakdown": {
            "base_fare": money(base),
            "distance_charge": money(distance),
            "weight_surcharge": money(weight),
            "helper_fee": money(helper),
        },
    }


def weight_kg(rng: random.Random) -> int:
    return rng.choice(
        (
            50,
            80,
            90,
            120,
            150,
            200,
            250,
            300,
            400,
            450,
            500,
            600,
            750,
            800,
            1000,
            1200,
            1500,
            2000,
            2500,
            3000,
            5000,
        )
    )


def weight_text(rng: random.Random, kg: int, language: str) -> tuple[str, str]:
    """(how the user writes it, the number a paraphrase must keep)."""
    if kg >= 1000 and kg % 500 == 0 and rng.random() < 0.5:
        tonnes = f"{kg / 1000:g}"
        return (f"{tonnes} tonnes" if language == "en" else f"{tonnes} ton"), tonnes
    return rng.choice((f"{kg}kg", f"{kg} kg")), str(kg)


def phone(rng: random.Random) -> str:
    return rng.choice(("080", "081", "070", "090")) + "".join(
        rng.choice("0123456789") for _ in range(8)
    )


def booking(rng: random.Random, booking_id: str, status: str, created: datetime) -> dict[str, Any]:
    a, b = two_places(rng)
    kg = weight_kg(rng)
    helpers = rng.choice((0, 0, 1, 2))
    amount = fare(rng, a, b, kg, helpers)["fare"]
    payment = rng.choice(("wallet", "cash"))
    order = list(ACTIVE_STATUSES) + ["delivered", "completed"]
    reached = order.index(status) if status in order else -1
    step = timedelta(minutes=rng.randint(5, 40))

    def at(stage: str) -> str | None:
        return (
            (created + step * (order.index(stage) + 1)).isoformat()
            if 0 <= order.index(stage) <= reached
            else None
        )

    payment_status = {"completed": "paid", "cancelled": "refunded"}.get(
        status, "held" if payment == "wallet" else "pending"
    )
    return {
        "id": booking_id,
        "status": status,
        "status_label": STATUS_LABELS[status],
        "finished": status in FINISHED_STATUSES,
        "pickup_address": f"{a.name}, {a.address}",
        "dropoff_address": f"{b.name}, {b.address}",
        "preferred_truck_type": None,
        "cargo_weight_kg": kg,
        "helper_count": helpers,
        "fare": amount,
        "payment_method": payment,
        "payment_status": payment_status,
        "driver_assigned": reached >= order.index("accepted"),
        "cancel_reason": "Cancelled by customer" if status == "cancelled" else None,
        "scheduled_at": None,
        "created_at": created.isoformat(),
        "accepted_at": at("accepted"),
        "picked_up_at": at("picked_up"),
        "delivered_at": at("delivered"),
        "completed_at": at("completed"),
        "cancelled_at": (created + step).isoformat() if status == "cancelled" else None,
    }


@dataclass
class World:
    """One customer's state for one example: what every Karryam tool would return."""

    active: list[dict[str, Any]]
    ended: list[dict[str, Any]]
    balance_kobo: int
    fixtures: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @property
    def balance_digits(self) -> str:
        return Money.from_minor(self.balance_kobo).display.lstrip("₦")

    def set(self, tool: str, *entries: dict[str, Any]) -> None:
        """Replace a tool's fixture for this example."""
        self.fixtures[tool] = list(entries)

    def put_first(self, tool: str, *entries: dict[str, Any]) -> None:
        """Add entries that win over the existing ones."""
        self.fixtures[tool] = [*entries, *self.fixtures.get(tool, [])]


def make_world(rng: random.Random) -> World:
    ids = rng.sample(range(1100, 9900), 6)
    active = [
        booking(
            rng,
            f"KB-{ids[i]}",
            rng.choice(ACTIVE_STATUSES),
            NOW - timedelta(hours=rng.randint(1, 6)),
        )
        for i in range(rng.choice((1, 1, 2)))
    ]
    ended = [
        booking(
            rng,
            f"KB-{ids[3 + i]}",
            rng.choice(ENDED_STATUSES),
            NOW - timedelta(days=rng.randint(1, 30)),
        )
        for i in range(rng.choice((1, 2, 3)))
    ]
    world = World(active=active, ended=ended, balance_kobo=rng.randrange(0, 20_000_000, 5_000))
    bookings = active + ended

    online = rng.choice((0, 2, 3, 5, 7, 9, 12))
    world.set(AVAILABILITY, {"result": {"trucks_available": online > 0, "trucks_online": online}})
    a, b = two_places(rng)
    world.set(ESTIMATE, {"result": fare(rng, a, b, weight_kg(rng), 0)})
    world.set(SEARCH, *_search_entries())
    world.set(RESOLVE, *_resolve_entries())
    world.set(LIST_BOOKINGS, {"result": {"bookings": bookings}})
    world.set(
        GET_BOOKING,
        *({"when": {"booking_id": item["id"]}, "result": item} for item in bookings),
        {"error": NOT_FOUND},
    )
    world.set(
        DRIVER,
        *(
            {
                "when": {"booking_id": item["id"]},
                "result": {
                    "booking_id": item["id"],
                    "available": item["driver_assigned"] and not item["finished"],
                    "lat": round(rng.uniform(6.42, 6.65), 4)
                    if item["driver_assigned"] and not item["finished"]
                    else None,
                    "lng": round(rng.uniform(3.25, 3.60), 4)
                    if item["driver_assigned"] and not item["finished"]
                    else None,
                    "updated_at": int(NOW.timestamp())
                    if item["driver_assigned"] and not item["finished"]
                    else None,
                },
            }
            for item in bookings
        ),
        {"error": NOT_FOUND},
    )
    world.set(
        CANCEL,
        *(
            {
                "when": {"booking_id": item["id"]},
                "card": {
                    "title": "Cancel truck booking",
                    "lines": {
                        "Trip": f"{item['pickup_address']} → {item['dropoff_address']}",
                        "Status": item["status_label"],
                        "Fare": item["fare"]["display"],
                    },
                },
            }
            for item in active
        ),
        *(
            {
                "when": {"booking_id": item["id"]},
                "error": {
                    "code": "CONFLICT",
                    "message": f"This booking is {item['status_label'].lower()}, "
                    "so it can't be cancelled.",
                },
            }
            for item in ended
        ),
        {"error": NOT_FOUND},
    )
    world.set(
        BALANCE,
        {
            "result": {
                "available": money(world.balance_kobo),
                "held_for_trips": money(
                    sum(
                        item["fare"]["amount_minor"]
                        for item in active
                        if item["payment_method"] == "wallet"
                    )
                ),
            }
        },
    )
    world.set(
        COMPLAINTS,
        {
            "result": {
                "complaints": [
                    _complaint(rng, item["id"]) for item in ended[: rng.choice((0, 1, 2))]
                ]
            }
        },
    )
    world.set(REPORT, {"card": {"title": "Report a problem", "lines": {"Category": "As chosen"}}})
    world.set(BOOK, {"card": {"title": "Book a truck", "lines": {"Fare": "As quoted"}}})
    return world


def _complaint(rng: random.Random, booking_id: str) -> dict[str, Any]:
    category, subject = rng.choice(
        (
            ("delayed_arrival", "Truck arrived late"),
            ("damaged_goods", "Goods damaged on delivery"),
            ("payment", "Charged twice"),
            ("provider_misconduct", "Driver was rude"),
        )
    )
    status, label = rng.choice(
        (("open", "Open"), ("under_review", "Under review"), ("resolved", "Resolved"))
    )
    return {
        "id": f"CMP-{rng.randint(100, 999)}",
        "subject": subject,
        "category": category,
        "service_type": "hauling",
        "booking_reference": booking_id,
        "status": status,
        "status_label": label,
        "resolution_note": "Refund issued to your wallet." if status == "resolved" else None,
        "unread_messages": rng.choice((0, 0, 1)),
        "created_at": (NOW - timedelta(days=rng.randint(1, 20))).isoformat(),
    }


def _search_entries() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = [
        {
            "when": {"query": {"contains": group.casefold()}},
            "result": {
                "suggestions": [
                    {"place_id": p.id, "description": f"{p.name}, {p.address}"} for p in places
                ]
            },
        }
        for group, places in AMBIGUOUS.items()
    ]
    entries += [
        {
            "when": {"query": {"contains_any": list(p.aliases)}},
            "result": {
                "suggestions": [{"place_id": p.id, "description": f"{p.name}, {p.address}"}]
            },
        }
        for p in PLACES
    ]
    entries.append({"result": {"suggestions": []}})
    return entries


def _resolve_entries() -> list[dict[str, Any]]:
    every = [*PLACES, *(p for group in AMBIGUOUS.values() for p in group)]
    return [
        *(
            {
                "when": {"place_id": p.id},
                "result": {
                    "place_id": p.id,
                    "name": p.name,
                    "address": p.address,
                    "lat": p.lat,
                    "lng": p.lng,
                },
            }
            for p in every
        ),
        {"error": {"code": "NOT_FOUND", "message": "That place has no exact location."}},
    ]
