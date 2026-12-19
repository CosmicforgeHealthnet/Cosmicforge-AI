"""General scenarios: everyday arithmetic and reasoning with answers computed in code.

These keep the student's general ability while it learns product work, and every
answer is checkable. Open-ended knowledge questions are not generated here: a
teacher's answer to them can't be verified by code, so they will come from
licence-checked public datasets instead.
"""

import random
from collections.abc import Callable

from cosmicforge_ai.data.datasets.scenarios import Draft, Scenario, ScenarioSet, case, pick
from cosmicforge_ai.learning.evaluation.cases import Language

# (rng) -> (templates by language, values to fill in, the answer, tolerance)
Problem = Callable[[random.Random], tuple[dict[str, list[str]], dict[str, object], float, float]]


def _times(rng: random.Random) -> tuple[dict[str, list[str]], dict[str, object], float, float]:
    a, b = rng.randint(12, 99), rng.randint(12, 99)
    return (
        {
            "en": ["Calculate {a} times {b}.", "Multiply {a} by {b}."],
            "pcm": ["Wetin be {a} times {b}?"],
        },
        {"a": a, "b": b},
        a * b,
        0,
    )


def _percent(rng: random.Random) -> tuple[dict[str, list[str]], dict[str, object], float, float]:
    p = rng.choice((5, 10, 12, 15, 20, 25, 30, 40, 75))
    n = rng.randrange(2_000, 200_000, 1_000)
    return (
        {
            "en": [
                "Work out {p}% of ₦{n:,}.",
                "A ₦{n:,} bill gets a {p}% discount. How much is the discount?",
            ],
            "pcm": ["If dem remove {p}% from ₦{n:,}, how much be the discount?"],
        },
        {"p": p, "n": n},
        n * p / 100,
        0,
    )


def _change(rng: random.Random) -> tuple[dict[str, list[str]], dict[str, object], float, float]:
    have = rng.randrange(5_000, 100_000, 500)
    spend = rng.randrange(500, have, 250)
    return (
        {
            "en": ["I had ₦{have:,} and spent ₦{spend:,}. How much is left?"],
            "pcm": ["I get ₦{have:,}, I don spend ₦{spend:,}. How much remain for my hand?"],
        },
        {"have": have, "spend": spend},
        have - spend,
        0,
    )


def _unit_price(rng: random.Random) -> tuple[dict[str, list[str]], dict[str, object], float, float]:
    count = rng.randint(2, 12)
    each = rng.randrange(150, 20_000, 50)
    return (
        {
            "en": ["{count} items cost ₦{total:,} altogether. What does one cost?"],
            "pcm": ["{count} things na ₦{total:,} total. How much be one?"],
        },
        {"count": count, "total": count * each},
        each,
        0,
    )


def _distance(rng: random.Random) -> tuple[dict[str, list[str]], dict[str, object], float, float]:
    speed = rng.choice((30, 40, 45, 50, 60, 80, 90, 100))
    hours = rng.choice((0.5, 1.5, 2, 2.5, 3, 4))
    return (
        {
            "en": [
                "A truck drives at {speed} km/h for {hours:g} hours. "
                "How many kilometres does it cover?"
            ],
            "pcm": [
                "Motor dey go {speed} km every hour, e drive for {hours:g} hours. "
                "How many km e don cover?"
            ],
        },
        {"speed": speed, "hours": hours},
        speed * hours,
        0,
    )


def _per_km(rng: random.Random) -> tuple[dict[str, list[str]], dict[str, object], float, float]:
    km = round(rng.uniform(4, 80), 1)
    total = rng.randrange(3_000, 90_000, 50)
    return (
        {
            "en": [
                "A {km} km trip costs ₦{total:,}. What is that per kilometre, to the nearest naira?"
            ],
            "pcm": [
                "Trip wey be {km} km cost ₦{total:,}. How much be am per km, round am to naira?"
            ],
        },
        {"km": km, "total": total},
        round(total / km),
        1,
    )


def _minutes(rng: random.Random) -> tuple[dict[str, list[str]], dict[str, object], float, float]:
    hours = rng.choice((1.25, 1.5, 2.75, 3.5, 4.25, 6.5))
    return (
        {
            "en": ["Express {hours:g} hours in minutes."],
            "pcm": ["{hours:g} hours na how many minutes?"],
        },
        {"hours": hours},
        hours * 60,
        0,
    )


PROBLEMS: dict[str, Problem] = {
    "times": _times,
    "percent": _percent,
    "change": _change,
    "unit_price": _unit_price,
    "distance": _distance,
    "per_km": _per_km,
    "minutes": _minutes,
}


def _scenario(name: str, problem: Problem) -> Scenario:
    def build(rng: random.Random, language: Language, case_id: str) -> Draft:
        templates, values, answer, tol = problem(rng)
        text = pick(rng, templates, language).format(**values)
        expect = {"reply": {"number": {"value": answer, "tol": tol}}}
        keep = tuple(
            f"{v:,}"
            if isinstance(v, int) and v >= 1000
            else f"{v:g}"
            if isinstance(v, float)
            else str(v)
            for v in values.values()
        )
        return Draft(case(case_id, language, "answer", text, expect), name, keep)

    return Scenario(name, build)


GENERAL = ScenarioSet(
    name="general",
    description="Everyday arithmetic and reasoning with computed answers, no tools",
    system_prompt="general/assistant@v0.md",
    languages={"en": 0.6, "pcm": 0.4},
    scenarios=tuple(_scenario(name, problem) for name, problem in PROBLEMS.items()),
)
