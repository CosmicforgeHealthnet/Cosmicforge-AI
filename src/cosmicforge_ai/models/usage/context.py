"""Who and what a model call is for. Set once by the caller (a chat turn, the brain, an
evaluation run); every model call inside picks it up, so metering, budgets and the data
class rule need no extra parameters threaded through the assistant loop."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace

from cosmicforge_ai.policy.classes import DataClass

# What a call was for. The registry maps chat and brain to the task a model is certified for.
PURPOSES = ("chat", "brain", "evaluation", "dataset", "other")


@dataclass(frozen=True)
class UsageContext:
    purpose: str = "other"
    product: str | None = None
    tenant: str | None = None
    account_id: str | None = None
    session_id: str | None = None
    turn_id: str | None = None
    workflow_id: str | None = None
    # The most sensitive data the request may carry: decides which models may see it.
    data_class: DataClass = DataClass.PERSONAL_OPERATIONAL


_current: ContextVar[UsageContext] = ContextVar("usage_context", default=UsageContext())  # noqa: B039


def current() -> UsageContext:
    return _current.get()


@contextmanager
def usage_context(**fields: object) -> Iterator[UsageContext]:
    """``with usage_context(purpose="chat", product="karryam", ...):`` around the work."""
    previous = current()
    context = replace(previous, **fields)  # type: ignore[arg-type]
    token = _current.set(context)
    try:
        yield context
    finally:
        try:
            _current.reset(token)
        except ValueError:  # a generator closed from another context (client went away)
            _current.set(previous)
