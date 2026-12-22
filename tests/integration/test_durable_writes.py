"""Durable writes on a real database, through the sandbox test product: the write
workflow, verification, reconciliation, crash re-runs, expiry and inbound idempotency."""

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures import sandbox
from tests.fixtures.auth import FakeStore
from tests.fixtures.models import ScriptedModel, say
from tests.fixtures.sandbox import ADA, BAYO
from tests.integration.conftest import TEST_DATABASE_URL, needs_database

from cosmicforge_ai.core.orchestration import store as workflows
from cosmicforge_ai.core.orchestration.inline import InlineOrchestrator, _Wakeable
from cosmicforge_ai.core.orchestration.states import WorkflowState
from cosmicforge_ai.core.orchestration.write_flow import write_flow
from cosmicforge_ai.core.orchestration.write_steps import CardWriteSteps
from cosmicforge_ai.main import create_app
from cosmicforge_ai.products.sandbox import mock_backend
from cosmicforge_ai.products.sandbox.tools import OrderRequest, sandbox_tools
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.delegation import DelegationVault, vault_key
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.tools import confirmations, idempotency
from cosmicforge_ai.tools.confirmations.models import CardStatus
from cosmicforge_ai.tools.execution.models import ExecutionRow, ExecutionStatus
from cosmicforge_ai.tools.registry import ToolRegistry, WriteTool

pytestmark = needs_database

Db = async_sessionmaker[AsyncSession]
POLICY = confirmations.ConfirmationPolicy(
    ttl=timedelta(minutes=5),
    limits=SpendingLimits(per_action_minor=2_000_000, daily_minor=5_000_000),
    wait_seconds=5,
)
NO_WAIT = replace(POLICY, wait_seconds=0)


class HandOverOnly:
    """An orchestrator that never runs workflows: for driving the steps by hand, as a
    worker would after a crash."""

    def __init__(self, vault: DelegationVault) -> None:
        self.vault = vault

    async def start_write(self, card_id: str) -> None:
        return None

    async def wake(self, card_id: str, principal: ProductPrincipal | None = None) -> None:
        if principal is not None:
            await self.vault.put(card_id, principal)

    async def close(self) -> None:
        return None


@pytest.fixture
def world() -> Iterator[mock_backend.World]:
    yield from sandbox.fresh_world()


@pytest.fixture
async def registry(world: mock_backend.World) -> AsyncIterator[ToolRegistry]:
    async with sandbox.http() as http:
        registry = ToolRegistry()
        registry.register(sandbox_tools(sandbox.client(http)))
        yield registry


@pytest.fixture
def vault() -> DelegationVault:
    return DelegationVault(FakeStore(), vault_key(Ed25519PrivateKey.generate()))


@pytest.fixture
def steps(sessions: Db, registry: ToolRegistry, vault: DelegationVault) -> CardWriteSteps:
    return CardWriteSteps(db=sessions, registry=registry, vault=vault)


@pytest.fixture
async def runner(
    steps: CardWriteSteps, vault: DelegationVault
) -> AsyncIterator[InlineOrchestrator]:
    orchestrator = InlineOrchestrator(steps, vault)
    yield orchestrator
    await orchestrator.close()


def order_tool(registry: ToolRegistry, name: str = "create") -> WriteTool:
    tool = registry.get(f"sandbox.orders.{name}")
    assert isinstance(tool, WriteTool)
    return tool


async def card_for(
    sessions: Db, registry: ToolRegistry, orchestrator: object, **policy: object
) -> confirmations.ConfirmationCard:
    chosen = replace(POLICY, **policy) if policy else POLICY  # type: ignore[arg-type]
    return await confirmations.create(
        sessions,
        order_tool(registry),
        ADA,
        OrderRequest(item="parcel", quantity=2),
        chosen,
        orchestrator=orchestrator,  # type: ignore[arg-type]
    )


async def eventually(check: object, within: float = 10) -> None:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if await check():  # type: ignore[operator]
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached in time")


async def state_of(sessions: Db, card_id: str) -> WorkflowState:
    found = await workflows.get(sessions, card_id)
    assert found is not None
    return found.state


# ─── the workflow, end to end ─────────────────────────────────────────────────


async def test_a_confirmed_order_is_sent_once_verified_and_completed(
    sessions: Db, registry: ToolRegistry, runner: InlineOrchestrator, world: mock_backend.World
) -> None:
    card = await card_for(sessions, registry, runner)
    assert card.amount and card.amount.display == "₦3,000"  # priced by the product
    assert await state_of(sessions, card.card_id) is WorkflowState.AWAITING_CONFIRMATION

    done = await confirmations.confirm(
        sessions, registry, ADA, card.card_id, POLICY, orchestrator=runner
    )

    assert done.execution and done.execution.status is ExecutionStatus.SUCCEEDED
    assert done.execution.reference and done.execution.reference.startswith("ord_")
    await eventually(
        lambda: _is(sessions, card.card_id, WorkflowState.COMPLETED)  # type: ignore[arg-type]
    )
    found = await workflows.get(sessions, card.card_id)
    assert found and [h["state"] for h in found.history] == [
        "awaiting_confirmation",
        "executing",
        "completed",
    ]
    assert world.created == 1 and world.write_requests == 1


async def test_an_unclear_write_is_reconciled_without_sending_again(
    sessions: Db, registry: ToolRegistry, runner: InlineOrchestrator, world: mock_backend.World
) -> None:
    world.fail_next, world.fail_status = 1, 500  # the product answers 500: unclear
    card = await card_for(sessions, registry, runner)

    first = await confirmations.confirm(
        sessions, registry, ADA, card.card_id, POLICY, orchestrator=runner
    )

    assert first.execution and first.execution.status is ExecutionStatus.UNKNOWN
    await eventually(
        lambda: _is(sessions, card.card_id, WorkflowState.RECONCILING)  # type: ignore[arg-type]
    )
    assert world.write_requests == 1 and world.created == 0  # never sent a second time


async def test_a_rerun_after_an_unrecorded_send_asks_the_product_instead_of_resending(
    sessions: Db,
    registry: ToolRegistry,
    vault: DelegationVault,
    steps: CardWriteSteps,
    world: mock_backend.World,
) -> None:
    """A worker died after calling the product but before recording the answer."""
    hand = HandOverOnly(vault)
    card = await card_for(sessions, registry, hand)
    await confirmations.confirm(
        sessions,
        registry,
        ADA,
        card.card_id,
        NO_WAIT,
        orchestrator=hand,  # type: ignore[arg-type]
    )
    # What the dead worker did: marked it sent, and the product made the order.
    async with sessions() as session, session.begin():
        await session.execute(
            update(ExecutionRow)
            .where(ExecutionRow.id == card.card_id)
            .values(sent_at=ExecutionRow.started_at)
        )
    await order_tool(registry).execute(ADA, {"item": "parcel", "quantity": 2}, card.card_id, None)

    result = await write_flow(_Wakeable(), steps, card.card_id)  # the restarted worker

    assert result == "succeeded"
    assert world.created == 1 and world.write_requests == 1  # found, not sent again
    assert await state_of(sessions, card.card_id) is WorkflowState.COMPLETED


async def test_without_the_users_login_nothing_is_sent_and_it_says_so(
    sessions: Db,
    registry: ToolRegistry,
    vault: DelegationVault,
    steps: CardWriteSteps,
    world: mock_backend.World,
) -> None:
    hand = HandOverOnly(vault)
    card = await card_for(sessions, registry, hand)
    await confirmations.confirm(
        sessions,
        registry,
        ADA,
        card.card_id,
        NO_WAIT,
        orchestrator=hand,  # type: ignore[arg-type]
    )
    await vault.delete(card.card_id)  # the login expired before the worker got to it

    assert await write_flow(_Wakeable(), steps, card.card_id) == "failed"
    after = await confirmations.get(sessions, registry, ADA, card.card_id)
    assert after.execution and after.execution.error_code == "LOGIN_EXPIRED"
    assert world.write_requests == 0


async def test_an_unanswered_card_expires_by_itself(
    sessions: Db, registry: ToolRegistry, runner: InlineOrchestrator, world: mock_backend.World
) -> None:
    card = await card_for(sessions, registry, runner, ttl=timedelta(seconds=1))

    await eventually(
        lambda: _is(sessions, card.card_id, WorkflowState.EXPIRED)  # type: ignore[arg-type]
    )
    after = await confirmations.get(sessions, registry, ADA, card.card_id)
    assert after.status is CardStatus.EXPIRED and world.write_requests == 0


async def test_a_cancelled_card_ends_its_workflow(
    sessions: Db, registry: ToolRegistry, runner: InlineOrchestrator
) -> None:
    card = await card_for(sessions, registry, runner)

    await confirmations.cancel(sessions, ADA, card.card_id, orchestrator=runner)

    await eventually(
        lambda: _is(sessions, card.card_id, WorkflowState.CANCELLED)  # type: ignore[arg-type]
    )


async def test_a_price_change_replaces_the_card_and_closes_the_old_workflow(
    sessions: Db,
    registry: ToolRegistry,
    runner: InlineOrchestrator,
    world: mock_backend.World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = await card_for(sessions, registry, runner)
    monkeypatch.setitem(mock_backend.PRICES, "parcel", 175_000)

    with pytest.raises(PlatformError) as caught:
        await confirmations.confirm(
            sessions, registry, ADA, card.card_id, POLICY, orchestrator=runner
        )

    assert caught.value.code == "CARD_CHANGED" and caught.value.data
    new_id = caught.value.data["card"]["card_id"]
    await eventually(
        lambda: _is(sessions, card.card_id, WorkflowState.CANCELLED)  # type: ignore[arg-type]
    )
    old = await workflows.get(sessions, card.card_id)
    assert old and old.error_code == "CARD_REPLACED"
    assert await state_of(sessions, new_id) is WorkflowState.AWAITING_CONFIRMATION
    assert world.write_requests == 0


async def _is(sessions: Db, card_id: str, state: WorkflowState) -> bool:
    return await state_of(sessions, card_id) is state


# ─── inbound idempotency ──────────────────────────────────────────────────────


async def test_idempotency_keys_replay_refuse_and_release(sessions: Db) -> None:
    fp = idempotency.request_hash("POST", "/x", b'{"a":1}')

    assert await idempotency.begin(sessions, ADA, "k1", fp) is None
    with pytest.raises(PlatformError) as busy:
        await idempotency.begin(sessions, ADA, "k1", fp)
    assert busy.value.code == "REQUEST_IN_PROGRESS"

    await idempotency.finish(sessions, ADA, "k1", 200, {"ok": True})
    replay = await idempotency.begin(sessions, ADA, "k1", fp)
    assert replay and replay.status_code == 200 and replay.body == {"ok": True}

    with pytest.raises(PlatformError) as reused:
        await idempotency.begin(sessions, ADA, "k1", idempotency.request_hash("POST", "/x", b"{}"))
    assert reused.value.code == "IDEMPOTENCY_KEY_REUSED"

    assert await idempotency.begin(sessions, BAYO, "k1", fp) is None  # per user
    assert await idempotency.begin(sessions, ADA, "k2", fp) is None
    await idempotency.abandon(sessions, ADA, "k2")
    assert await idempotency.begin(sessions, ADA, "k2", fp) is None  # failed: may retry


async def test_a_retried_message_is_answered_once(sessions: Db, world: mock_backend.World) -> None:
    model = ScriptedModel(say("Hello, tester."))
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        orchestrator="inline",
        kill_switch_cache_seconds=0,
    )
    await _register_sandbox(sessions)
    headers = {
        "Authorization": f"Bearer {sandbox.ADA_LOGIN}",
        "X-CF-Product": "sandbox",
        "Accept": "application/json",
    }
    app = create_app(settings, http=sandbox.http(), model=model)

    with TestClient(app) as api:
        session_id = api.post("/v1/sessions", headers=headers).json()["session_id"]
        keyed = {**headers, "Idempotency-Key": "tap-1"}
        first = api.post(
            f"/v1/sessions/{session_id}/messages", json={"message": "Hi"}, headers=keyed
        )
        again = api.post(
            f"/v1/sessions/{session_id}/messages", json={"message": "Hi"}, headers=keyed
        )
        other = api.post(
            f"/v1/sessions/{session_id}/messages", json={"message": "Yo"}, headers=keyed
        )

    assert first.status_code == again.status_code == 200
    assert again.json() == first.json() and again.headers.get("Idempotent-Replayed") == "true"
    assert model.calls == 1  # the assistant answered once
    assert other.status_code == 422 and other.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def _register_sandbox(sessions: Db) -> None:
    from cosmicforge_ai.products import registry as products

    if await products.get_state(sessions, "sandbox") is None:
        await products.add_product(sessions, "sandbox", by="test")
    await products.set_status(sessions, "sandbox", products.ProductStatus.ACTIVE, by="test")


def test_settings_refuse_inline_workflows_outside_development() -> None:
    with pytest.raises(RuntimeError, match="development"):
        create_app(
            Settings(  # type: ignore[call-arg]
                _env_file=None,
                app_env="staging",
                orchestrator="inline",
                assistant_token_signing_key="x",  # noqa: S106 - never used
            ),
            http=httpx.AsyncClient(),
        )
