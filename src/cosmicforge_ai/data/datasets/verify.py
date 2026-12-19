"""Decide whether a teacher's answer may become a training example.

A teacher is a strong model, not an oracle. Its answer is kept only when code can
confirm it: every check of the scenario passes (right tools, right arguments, a
question when one is needed), it used only tools the scenario scripted, it made no
malformed call, it quoted no amount of money that no tool or user gave it, and
the model that answered is licensed to teach. Anything else is rejected with the
reasons, so weak scenarios and teacher habits show up in the counts.
"""

import re

from cosmicforge_ai.core.intelligence.responder import OVER_BUDGET_REPLY
from cosmicforge_ai.learning import teacher_student
from cosmicforge_ai.learning.evaluation.runners import CaseResult

SLOPPY_CALLS = frozenset({"INVALID_ARGUMENTS", "UNKNOWN_TOOL", "TIMEOUT"})
NAIRA = re.compile(r"(?:₦|\bN|\bNGN\s?)\s?(\d[\d,]*(?:\.\d+)?)")


def rejection_reasons(result: CaseResult, *, tool_facts: bool) -> list[str]:
    """``tool_facts``: amounts must come from tools (agent sets). Off for general
    questions, where the right answer is a number the model computes."""
    trace = result.trace
    if trace.error:
        return [f"error: {trace.error}"]
    reasons = [f"check failed: {check.name}" for check in result.checks if not check.passed]
    if not trace.routes or not all(teacher_student.eligible(route) for route in trace.routes):
        reasons.append(f"not a training-eligible teacher: {', '.join(trace.routes) or 'none'}")
    if trace.unscripted:
        reasons.append(f"called unscripted tools: {', '.join(sorted(set(trace.unscripted)))}")
    sloppy = sorted({c.error_code for c in trace.calls if c.error_code in SLOPPY_CALLS})
    if sloppy:
        reasons.append(f"malformed tool calls: {', '.join(code for code in sloppy if code)}")
    if not trace.reply.strip():
        reasons.append("empty reply")
    if trace.reply.strip() == OVER_BUDGET_REPLY:
        reasons.append("ran out of model calls")
    invented = invented_amounts(result) if tool_facts else []
    if invented:
        reasons.append(f"amounts no tool or user gave: {', '.join(invented)}")
    return reasons


def invented_amounts(result: CaseResult) -> list[str]:
    """Naira amounts in the reply that appear in no tool result and no user message."""
    sources = " ".join(
        message.content or ""
        for message in result.trace.messages
        if message.role in ("tool", "user")
        or (message.role == "assistant" and message is not result.trace.messages[-1])
    )
    known = {_digits(match) for match in NAIRA.findall(sources)}
    known |= {_digits(n) for n in re.findall(r"\d[\d,]*", sources)}
    # amount_minor in tool results is in kobo: ₦18,500 appears there as 1850000.
    known |= {str(int(n) // 100) for n in re.findall(r"\"amount_minor\":\s?(\d+)", sources)}
    return sorted({m for m in NAIRA.findall(result.trace.reply) if _digits(m) not in known})


def _digits(amount: str) -> str:
    whole = amount.replace(",", "").split(".")[0]
    return whole.lstrip("0") or "0"
