"""Tools of the ``sandbox`` test product (development and tests only).

They talk to ``mock_backend`` through the same adapter framework as every real product,
and they are written the way every product's tools should be: the product computes
prices, writes send an ``Idempotency-Key``, results are verified by reading them back,
and unclear outcomes are reconciled through the product's status lookup.
"""

from datetime import datetime
from typing import Any

import httpx
from pydantic import BaseModel, Field

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.framework.client import ErrorDetails, ProductClient
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.sandbox import PRODUCT
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import (
    CardLine,
    ConfirmationLevel,
    ExecutionResult,
    Proposal,
    ReadTool,
    ToolDefinition,
    ToolKind,
    Verification,
    VerifyStatus,
    WriteTool,
)

_CODES = {
    "unauthorized": ErrorCode.UNAUTHORIZED,
    "not_found": ErrorCode.NOT_FOUND,
    "unknown_item": ErrorCode.VALIDATION_FAILED,
    "unknown_place": ErrorCode.VALIDATION_FAILED,
    "same_place": ErrorCode.VALIDATION_FAILED,
    "idempotency_key_reused": ErrorCode.CONFLICT,
    "request_in_progress": ErrorCode.CONFLICT,
    "internal_error": ErrorCode.INTERNAL,
}


class SandboxFormat:
    """Success: the JSON body itself. Error: ``{"error": {"code", "message"}}``."""

    def data(self, body: Any) -> Any:
        return body

    def error(self, body: Any) -> ErrorDetails:
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            return ErrorDetails(None, None, None)
        return ErrorDetails(_CODES.get(str(error.get("code"))), error.get("message"), None)


def create_client(base_url: str, http: httpx.AsyncClient) -> ProductClient:
    return ProductClient(
        product=PRODUCT, base_url=base_url, http=http, response_format=SandboxFormat()
    )


# ─── what the model sees ──────────────────────────────────────────────────────


class OrderRequest(BaseModel):
    item: str = Field(description="What to order: parcel, envelope or box.", max_length=100)
    quantity: int = Field(default=1, ge=1, le=100)


class OrderId(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)


class NoInput(BaseModel):
    pass


class Quote(BaseModel):
    item: str
    quantity: int
    price: Money


class Order(BaseModel):
    id: str
    item: str
    quantity: int
    price: Money
    status: str


class Orders(BaseModel):
    orders: list[Order]


def _order(raw: dict[str, Any]) -> Order:
    return Order(
        id=str(raw["id"]),
        item=str(raw["item"]),
        quantity=int(raw["quantity"]),
        price=Money.from_minor(int(raw["amount_minor"])),
        status=str(raw["status"]),
    )


def _definition(
    name: str,
    kind: ToolKind,
    description: str,
    input_model: type[BaseModel],
    output_model: type[BaseModel],
    *,
    level: ConfirmationLevel = ConfirmationLevel.L0,
    moves_money: bool = False,
) -> ToolDefinition:
    return ToolDefinition(
        name=f"{PRODUCT}.orders.{name}",
        version=1,
        kind=kind,
        description=description,
        product=PRODUCT,
        roles=frozenset({"user"}),
        scopes=frozenset(),
        input_model=input_model,
        output_model=output_model,
        confirmation_level=level,
        data_class_out=DataClass.PERSONAL_OPERATIONAL,
        timeout_ms=20_000 if kind is ToolKind.WRITE else 10_000,
        moves_money=moves_money,
    )


def sandbox_tools(client: ProductClient) -> list[ReadTool | WriteTool]:
    # ─── reads ───────────────────────────────────────────────────────────────

    async def quote(principal: ProductPrincipal, args: OrderRequest) -> Quote:
        data = await client.get(
            "/quote",
            token=principal.access_token,
            params={"item": args.item, "quantity": args.quantity},
        )
        return Quote(
            item=data["item"],
            quantity=data["quantity"],
            price=Money.from_minor(int(data["amount_minor"])),
        )

    async def list_orders(principal: ProductPrincipal, _: NoInput) -> Orders:
        data = await client.get("/orders", token=principal.access_token)
        return Orders(orders=[_order(raw) for raw in data or []])

    async def get_order(principal: ProductPrincipal, args: OrderId) -> Order:
        data = await client.get(f"/orders/{args.order_id}", token=principal.access_token)
        return _order(data)

    # ─── place an order ──────────────────────────────────────────────────────

    async def prepare_order(principal: ProductPrincipal, args: OrderRequest) -> Proposal:
        priced = await quote(principal, args)
        return Proposal(
            title="Place a test order",
            lines=[
                CardLine(label="Item", value=args.item),
                CardLine(label="Quantity", value=str(args.quantity)),
                CardLine(label="Price", value=priced.price.display),
            ],
            payload={"item": args.item, "quantity": args.quantity},
            amount=priced.price,
        )

    async def send_order(
        principal: ProductPrincipal, payload: dict[str, Any], key: str, _: Money | None
    ) -> ExecutionResult:
        try:
            raw = await client.post(
                "/orders", token=principal.access_token, json=payload, idempotency_key=key
            )
        except ProductError as exc:
            if exc.status == 409:  # the same write is still being processed there
                raise ProductError(
                    exc.code, product=PRODUCT, message=exc.message, outcome_unknown=True
                ) from exc
            raise
        return ExecutionResult(reference=str(raw["id"]), result=_order(raw))

    async def verify_order(
        principal: ProductPrincipal, payload: dict[str, Any], reference: str
    ) -> Verification:
        try:
            order = await get_order(principal, OrderId(order_id=reference))
        except ProductError as exc:
            if exc.code is ErrorCode.NOT_FOUND:
                return Verification(VerifyStatus.UNVERIFIED)
            raise
        same = order.item == payload["item"] and order.quantity == payload["quantity"]
        if not same:
            return Verification(
                VerifyStatus.MISMATCH,
                order,
                [f"The product recorded {order.quantity} × {order.item}."],
            )
        return Verification(VerifyStatus.VERIFIED, order)

    async def find_order(
        principal: ProductPrincipal, _: dict[str, Any], key: str
    ) -> ExecutionResult | None:
        found = await client.get(
            "/orders", token=principal.access_token, params={"idempotency_key": key}
        )
        if not found:
            return None
        return ExecutionResult(reference=str(found[0]["id"]), result=_order(found[0]))

    # ─── cancel an order ─────────────────────────────────────────────────────

    async def prepare_cancel(principal: ProductPrincipal, args: OrderId) -> Proposal:
        order = await get_order(principal, args)
        if order.status == "cancelled":
            raise ProductError(
                ErrorCode.CONFLICT, product=PRODUCT, message="This order is already cancelled."
            )
        return Proposal(
            title="Cancel a test order",
            lines=[
                CardLine(label="Order", value=order.id),
                CardLine(label="Item", value=f"{order.quantity} × {order.item}"),
            ],
            payload={"order_id": order.id},
        )

    async def send_cancel(
        principal: ProductPrincipal, payload: dict[str, Any], key: str, _: Money | None
    ) -> ExecutionResult:
        raw = await client.post(
            f"/orders/{payload['order_id']}/cancel",
            token=principal.access_token,
            json={"reason": "cancelled through the assistant"},
            idempotency_key=key,
        )
        return ExecutionResult(reference=str(raw["id"]), result=_order(raw))

    async def verify_cancel(
        principal: ProductPrincipal, _: dict[str, Any], reference: str
    ) -> Verification:
        order = await get_order(principal, OrderId(order_id=reference))
        if order.status != "cancelled":
            return Verification(VerifyStatus.UNVERIFIED)
        return Verification(VerifyStatus.VERIFIED, order)

    async def find_cancel(
        principal: ProductPrincipal, payload: dict[str, Any], _: str
    ) -> ExecutionResult | None:
        order = await get_order(principal, OrderId(order_id=payload["order_id"]))
        return ExecutionResult(order.id, order) if order.status == "cancelled" else None

    return [
        ReadTool(
            _definition("quote", ToolKind.READ, "Price of a test order.", OrderRequest, Quote),
            quote,
        ),
        ReadTool(
            _definition("list", ToolKind.READ, "The user's test orders.", NoInput, Orders),
            list_orders,
        ),
        ReadTool(
            _definition("get", ToolKind.READ, "One test order by id.", OrderId, Order),
            get_order,
        ),
        WriteTool(
            _definition(
                "create",
                ToolKind.WRITE,
                "Place a test order (parcel, envelope or box).",
                OrderRequest,
                Order,
                level=ConfirmationLevel.L2,
                moves_money=True,
            ),
            prepare=prepare_order,
            execute=send_order,
            reconcile=_no_guessing,
            verify=verify_order,
            status_lookup=find_order,
        ),
        WriteTool(
            _definition(
                "cancel",
                ToolKind.WRITE,
                "Cancel one of the user's test orders.",
                OrderId,
                Order,
                level=ConfirmationLevel.L2,
            ),
            prepare=prepare_cancel,
            execute=send_cancel,
            reconcile=_no_guessing,
            verify=verify_cancel,
            status_lookup=find_cancel,
        ),
    ]


async def _no_guessing(
    _: ProductPrincipal, __: dict[str, Any], ___: datetime
) -> ExecutionResult | None:
    """This product has a status lookup, so it never needs to match by guesswork."""
    return None
