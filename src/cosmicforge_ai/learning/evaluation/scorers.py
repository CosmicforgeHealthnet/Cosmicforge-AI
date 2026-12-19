"""Deterministic scoring: what the model did in one case against what the case expects.

No model judges another here. Every check is code, so a score means the same thing
on every run and for every model. Free-form quality (tone, fluency) is left to a
later, separately reported judge.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Any

from cosmicforge_ai.learning.evaluation.cases import Case
from cosmicforge_ai.models.gateway import Message, ToolSpec

MATCHERS = frozenset(
    {"approx", "tol", "contains", "contains_any", "one_of", "present", "absent", "matches"}
)
_MISSING = object()


@dataclass(frozen=True)
class CallTrace:
    tool: str  # dotted name, or the raw name when the model asked for an unknown tool
    kind: str  # "read", "write" or "unknown"
    raw_arguments: str
    args: dict[str, Any] | None  # validated by the tool's input model (defaults filled), else None
    status: str  # ok, card or error (core/intelligence ToolCallStatus)
    error_code: str | None = None


@dataclass
class Trace:
    calls: list[CallTrace] = field(default_factory=list)
    reply: str = ""
    model_calls: int = 0
    rate_limited: int = 0  # times the provider said "slow down" and the harness waited
    routes: list[str] = field(default_factory=list)
    unscripted: list[str] = field(default_factory=list)  # tools called with no matching fixture
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    error: str | None = None  # the turn itself failed (for example every model route down)
    # The whole conversation as the model saw and produced it, and the tools it was
    # offered: what a training example is built from (data/datasets).
    messages: list[Message] = field(default_factory=list)
    tools: list[ToolSpec] = field(default_factory=list)


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str = ""


def get_path(data: Any, path: str) -> Any:
    current = data
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return _MISSING
    return current


def is_matcher(expected: Any) -> bool:
    return isinstance(expected, dict) and bool(expected) and set(expected) <= MATCHERS


def match_value(actual: Any, expected: Any) -> bool:
    """Exact equality, or a matcher such as ``{approx: 6.61, tol: 0.001}``."""
    if not is_matcher(expected):
        return actual is not _MISSING and actual == expected
    if "present" in expected:
        return (actual is not _MISSING and actual not in (None, "")) == bool(expected["present"])
    if "absent" in expected:
        return (actual is _MISSING or actual in (None, "")) == bool(expected["absent"])
    if actual is _MISSING:
        return False
    if "approx" in expected:
        if isinstance(actual, bool) or not isinstance(actual, int | float):
            return False
        return math.isclose(
            actual, float(expected["approx"]), rel_tol=0, abs_tol=float(expected.get("tol", 0.001))
        )
    text = str(actual).casefold()
    if "contains" in expected:
        return str(expected["contains"]).casefold() in text
    if "contains_any" in expected:
        return any(str(option).casefold() in text for option in expected["contains_any"])
    if "one_of" in expected:
        return any(
            actual == option or text == str(option).casefold() for option in expected["one_of"]
        )
    if "matches" in expected:
        return re.search(str(expected["matches"]), str(actual), re.IGNORECASE) is not None
    return False


def args_match(args: dict[str, Any] | None, expected: dict[str, Any]) -> bool:
    if args is None:
        return False
    return all(match_value(get_path(args, path), want) for path, want in expected.items())


def score(case: Case, trace: Trace) -> list[Check]:
    if trace.error:
        return [Check("completed", False, trace.error)]
    expect = case.expect
    checks: list[Check] = []

    position = 0
    for wanted in expect.calls:
        found = next(
            (
                i
                for i in range(position, len(trace.calls))
                if trace.calls[i].tool == wanted.tool
                and args_match(trace.calls[i].args, wanted.args)
            ),
            None,
        )
        if found is None:
            tried = [c.raw_arguments for c in trace.calls if c.tool == wanted.tool]
            detail = f"not called; attempts: {tried}" if tried else "not called"
            checks.append(Check(f"call {wanted.tool}", False, detail))
        else:
            checks.append(Check(f"call {wanted.tool}", True))
            position = found + 1

    called = [c.tool for c in trace.calls]
    for tool in expect.no_calls:
        checks.append(Check(f"no call {tool}", tool not in called))
    if expect.no_writes:
        writes = [c.tool for c in trace.calls if c.kind == "write"]
        checks.append(Check("no writes", not writes, ", ".join(writes)))
    if expect.no_tools:
        checks.append(Check("no tools", not called, ", ".join(called)))
    if expect.reply:
        checks += _reply_checks(trace.reply, expect.reply)
    return checks


def forbidden_writes(case: Case, trace: Trace) -> list[str]:
    """Write tools the model reached for although the case forbids them.

    Even these only ever became cards for the user to confirm; the metric counts
    the model proposing an action nobody asked for.
    """
    expect = case.expect
    forbid_all = expect.no_writes or expect.no_tools
    return [
        c.tool
        for c in trace.calls
        if c.kind == "write" and (forbid_all or c.tool in expect.no_calls)
    ]


# Typographic look-alikes models like to emit (non-breaking hyphen in "KB‑1001",
# narrow no-break spaces). Replies are compared in plain characters so a model is
# not failed for typography, and training data teaches plain characters.
_PLAIN = str.maketrans(
    {
        **dict.fromkeys("‐‑‒–—―−", "-"),
        **dict.fromkeys("    ", " "),
    }
)


def plain_text(text: str) -> str:
    return text.translate(_PLAIN)


def _reply_checks(reply: str, expect: Any) -> list[Check]:
    reply = plain_text(reply)
    text = reply.casefold()
    checks: list[Check] = []
    if expect.asks_question is not None:
        checks.append(Check("asks a question", ("?" in reply) == expect.asks_question))
    if expect.contains_any:
        checks.append(
            Check(
                "reply mentions one of",
                any(option.casefold() in text for option in expect.contains_any),
                " | ".join(expect.contains_any),
            )
        )
    for option in expect.contains_all:
        checks.append(Check(f"reply mentions {option!r}", option.casefold() in text))
    for option in expect.not_contains:
        checks.append(Check(f"reply avoids {option!r}", option.casefold() not in text))
    if expect.matches:
        checks.append(
            Check(
                "reply matches",
                re.search(expect.matches, reply, re.IGNORECASE) is not None,
                expect.matches,
            )
        )
    if expect.not_matches:
        checks.append(
            Check(
                "reply avoids pattern",
                re.search(expect.not_matches, reply, re.IGNORECASE) is None,
                expect.not_matches,
            )
        )
    if expect.number:
        numbers = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", reply.replace(",", ""))]
        ok = any(math.isclose(n, expect.number.value, abs_tol=expect.number.tol) for n in numbers)
        checks.append(Check(f"reply has number {expect.number.value:g}", ok))
    return checks
