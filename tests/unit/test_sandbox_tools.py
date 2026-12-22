"""The sandbox test product's tools against its mock backend: priced by the product,
idempotent writes, read-back verification and status lookup."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime

import pytest
from tests.fixtures import sandbox
from tests.fixtures.sandbox import ADA, BAYO

from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.sandbox import mock_backend
from cosmicforge_ai.products.sandbox.tools import OrderId, OrderRequest, sandbox_tools
from cosmicforge_ai.tools.registry import ReadTool, VerifyStatus, WriteTool

KEY = "card-0001"


@pytest.fixture
def world() -> Iterator[mock_backend.World]:
    yield from sandbox.fresh_world()


@pytest.fixture
async def tools(world: mock_backend.World) -> AsyncIterator[dict[str, ReadTool | WriteTool]]:
    async with sandbox.http() as http:
        yield {t.definition.name: t for t in sandbox_tools(sandbox.client(http))}


def write(tools: dict[str, ReadTool | WriteTool], name: str) -> WriteTool:
    tool = tools[f"sandbox.orders.{name}"]
    assert isinstance(tool, WriteTool)
    return tool


async def test_the_price_comes_from_the_product(tools: dict) -> None:
    proposal = await write(tools, "create").prepare(ADA, OrderRequest(item="parcel", quantity=2))

    assert proposal.amount and proposal.amount.display == "₦3,000"
    assert proposal.payload == {"item": "parcel", "quantity": 2}  # no amount sent by us


async def test_the_same_key_places_one_order(tools: dict, world: mock_backend.World) -> None:
    create = write(tools, "create")
    first = await create.execute(ADA, {"item": "box", "quantity": 1}, KEY, None)
    again = await create.execute(ADA, {"item": "box", "quantity": 1}, KEY, None)

    assert first.reference == again.reference
    assert world.created == 1 and world.write_requests == 2


async def test_the_same_key_with_a_different_order_is_refused(tools: dict) -> None:
    create = write(tools, "create")
    await create.execute(ADA, {"item": "box", "quantity": 1}, KEY, None)

    with pytest.raises(ProductError) as caught:
        await create.execute(ADA, {"item": "box", "quantity": 9}, KEY, None)

    assert caught.value.code is ErrorCode.CONFLICT and not caught.value.outcome_unknown


async def test_verify_and_status_lookup(tools: dict) -> None:
    create = write(tools, "create")
    assert create.verify and create.status_lookup
    sent = await create.execute(ADA, {"item": "parcel", "quantity": 1}, KEY, None)

    verified = await create.verify(ADA, {"item": "parcel", "quantity": 1}, sent.reference)
    found = await create.status_lookup(ADA, {}, KEY)
    missing = await create.status_lookup(ADA, {}, "never-sent")
    other_user = await create.status_lookup(BAYO, {}, KEY)

    assert verified.status is VerifyStatus.VERIFIED
    assert found and found.reference == sent.reference
    assert missing is None and other_user is None


async def test_a_mismatch_is_reported_not_hidden(tools: dict) -> None:
    create = write(tools, "create")
    assert create.verify
    sent = await create.execute(ADA, {"item": "parcel", "quantity": 1}, KEY, None)

    checked = await create.verify(ADA, {"item": "parcel", "quantity": 5}, sent.reference)

    assert checked.status is VerifyStatus.MISMATCH and checked.warnings


async def test_a_product_failure_on_a_write_is_an_unknown_outcome(
    tools: dict, world: mock_backend.World
) -> None:
    world.fail_next, world.fail_status = 1, 500

    with pytest.raises(ProductError) as caught:
        await write(tools, "create").execute(ADA, {"item": "parcel", "quantity": 1}, KEY, None)

    assert caught.value.outcome_unknown  # never resent; reconciled instead


async def test_cancel_and_its_verification(tools: dict) -> None:
    sent = await write(tools, "create").execute(ADA, {"item": "box", "quantity": 1}, KEY, None)
    cancel = write(tools, "cancel")
    proposal = await cancel.prepare(ADA, OrderId(order_id=sent.reference))

    done = await cancel.execute(ADA, proposal.payload, "card-0002", None)

    assert cancel.verify
    assert (await cancel.verify(ADA, proposal.payload, done.reference)).status is (
        VerifyStatus.VERIFIED
    )
    with pytest.raises(ProductError):
        await cancel.prepare(ADA, OrderId(order_id=sent.reference))  # already cancelled
    assert await cancel.reconcile(ADA, proposal.payload, datetime.now(UTC)) is None


async def test_users_only_see_their_own_orders(tools: dict) -> None:
    sent = await write(tools, "create").execute(ADA, {"item": "box", "quantity": 1}, KEY, None)
    get = tools["sandbox.orders.get"]
    assert isinstance(get, ReadTool)

    with pytest.raises(ProductError) as caught:
        await get.handler(BAYO, OrderId(order_id=sent.reference))

    assert caught.value.code is ErrorCode.NOT_FOUND
