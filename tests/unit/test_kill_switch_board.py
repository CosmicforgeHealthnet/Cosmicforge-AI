"""The switchboard: what each switch stops, caching, and failing closed."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from tests.fixtures.sandbox import ADA

from cosmicforge_ai.core.intelligence.context import usable_tools
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import AllRoutesFailed, Completion, Message
from cosmicforge_ai.security import kill_switches
from cosmicforge_ai.security.kill_switches.board import Scope, Switch, Switchboard
from cosmicforge_ai.security.kill_switches.store import checked_target
from cosmicforge_ai.shared.errors import PlatformError


class Switches:
    def __init__(self) -> None:
        self.on: list[tuple[Scope, str]] = []
        self.down = False
        self.loads = 0

    async def __call__(self) -> list[Switch]:
        self.loads += 1
        if self.down:
            raise ConnectionError("database down")
        now = datetime.now(UTC)
        return [Switch(f"s{i}", s, t, "test", "cli:test", now) for i, (s, t) in enumerate(self.on)]


@pytest.fixture
def switches() -> Iterator[Switches]:
    found = Switches()
    previous = kill_switches.board()
    kill_switches.install(Switchboard(found, cache_seconds=0))
    yield found
    kill_switches.install(previous)


async def code_of(check: object) -> str | None:
    try:
        await check  # type: ignore[misc]
    except PlatformError as exc:
        return exc.code
    return None


async def test_each_switch_stops_exactly_its_scope(switches: Switches) -> None:
    board = kill_switches.board()
    assert await code_of(board.ensure_serving("karryam")) is None
    assert await code_of(board.ensure_writes("x.tool")) is None

    switches.on = [(Scope.WRITES, "")]
    assert await code_of(board.ensure_serving("karryam")) is None  # chat still works
    assert await code_of(board.ensure_writes("x.tool")) == "WRITES_PAUSED"
    assert board.state("karryam") == "read_only"

    switches.on = [(Scope.PRODUCT, "karryam")]
    assert await code_of(board.ensure_serving("karryam")) == "PRODUCT_PAUSED"
    assert await code_of(board.ensure_serving("sandbox")) is None
    assert board.state("karryam") == "paused" and board.state("sandbox") == "available"

    switches.on = [(Scope.TOOL, "x.tool")]
    assert await code_of(board.ensure_writes("x.tool")) == "TOOL_PAUSED"
    assert await code_of(board.ensure_writes("y.tool")) is None

    switches.on = [(Scope.PLATFORM, "")]
    assert await code_of(board.ensure_serving(None)) == "PLATFORM_PAUSED"
    assert await code_of(board.ensure_writes(None)) == "WRITES_PAUSED"


async def test_unreadable_switches_fail_closed(switches: Switches) -> None:
    switches.down = True

    assert await code_of(kill_switches.board().ensure_writes(None)) == "ASSISTANT_UNAVAILABLE"
    assert await code_of(kill_switches.board().ensure_serving("karryam")) == "ASSISTANT_UNAVAILABLE"


async def test_the_snapshot_is_cached_until_invalidated() -> None:
    found, now = Switches(), [0.0]
    board = Switchboard(found, cache_seconds=10, clock=lambda: now[0])
    await board.refresh()
    found.on = [(Scope.WRITES, "")]

    await board.refresh()
    assert not board.is_on(Scope.WRITES) and found.loads == 1  # cached
    board.invalidate()  # what a Valkey signal does
    await board.refresh()
    assert board.is_on(Scope.WRITES) and found.loads == 2
    found.on = []
    now[0] = 11  # the cache expires on its own too
    await board.refresh()
    assert not board.is_on(Scope.WRITES)


@pytest.mark.parametrize(
    ("scope", "target", "ok"),
    [
        (Scope.PLATFORM, "", True),
        (Scope.PLATFORM, "x", False),
        (Scope.PROVIDER, "groq", True),
        (Scope.PROVIDER, "", False),
        (Scope.TOOL, " ", False),
    ],
)
def test_targets(scope: Scope, target: str, ok: bool) -> None:
    if ok:
        checked_target(scope, target)
    else:
        with pytest.raises(PlatformError):
            checked_target(scope, target)


class Route:
    def __init__(self, name: str, model: str) -> None:
        self.name, self.model, self.calls = name, model, 0

    async def complete(self, messages: list[Message], tools: list) -> Completion:
        self.calls += 1
        reply = Message(role="assistant", content=self.name)
        return Completion(message=reply, route=self.name, model=self.model)


async def test_switched_off_providers_and_models_are_skipped(switches: Switches) -> None:
    groq, cpu = Route("groq", "gpt-oss"), Route("cpu", "qwen3-4b")
    failover = FailoverModel([groq, cpu])
    await kill_switches.board().refresh()

    switches.on = [(Scope.PROVIDER, "groq")]
    await kill_switches.board().refresh()
    assert (await failover.complete([], [])).route == "cpu"

    switches.on = [(Scope.PROVIDER, "groq"), (Scope.MODEL, "qwen3-4b")]
    await kill_switches.board().refresh()
    with pytest.raises(AllRoutesFailed):
        await failover.complete([], [])
    assert groq.calls == 0


async def test_a_switched_off_tool_is_not_offered(switches: Switches) -> None:
    from tests.fixtures import sandbox
    from tests.unit.test_sandbox_tools import sandbox_tools

    from cosmicforge_ai.tools.registry import ToolRegistry

    async with sandbox.http() as http:
        registry = ToolRegistry()
        registry.register(sandbox_tools(sandbox.client(http)))
        switches.on = [(Scope.TOOL, "sandbox.orders.create")]
        await kill_switches.board().refresh()

        offered = usable_tools(registry, ADA)

    assert "sandbox__orders__create" not in offered
    assert "sandbox__orders__quote" in offered
