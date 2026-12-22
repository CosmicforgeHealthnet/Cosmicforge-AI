"""Versioned tool definitions and the registry of tools the AI can call.

A tool is one product operation, named ``product.module.action``. Its definition is
declared in code next to its adapter (``products/<product>/<domain>/tools.py``) and
registered here at startup. Only ``active`` tools are ever offered.

Read tools run directly. Write tools never run directly: ``prepare`` reads the
authoritative facts from the product and proposes an exact action, the user
confirms the resulting card (``tools/confirmations``), and only then ``execute``
calls the product (``tools/execution``).
"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money


class ToolKind(StrEnum):
    READ = "read"
    WRITE = "write"


class ConfirmationLevel(StrEnum):
    L0 = "L0"  # authorized read
    L1 = "L1"  # reversible low-risk change
    L2 = "L2"  # explicit user confirmation
    L3 = "L3"  # confirmation plus reauthentication


class ToolStatus(StrEnum):
    ACTIVE = "active"
    DEPENDENCY_BLOCKED = "dependency_blocked"
    DEPRECATED = "deprecated"
    DISABLED = "disabled"


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    version: int
    kind: ToolKind
    description: str
    product: str
    roles: frozenset[str]
    scopes: frozenset[str]
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    confirmation_level: ConfirmationLevel
    data_class_out: DataClass
    timeout_ms: int
    status: ToolStatus = ToolStatus.ACTIVE
    moves_money: bool = False

    @property
    def input_schema(self) -> dict[str, Any]:
        return self.input_model.model_json_schema()


class CardLine(BaseModel):
    label: str
    value: str


@dataclass(frozen=True)
class Proposal:
    """The exact action a write tool will perform, built from product data.

    ``payload`` is sent to the product unchanged on confirmation. ``lines`` are
    what the user sees. The binding hash covers ``payload`` and ``amount``.
    """

    title: str
    lines: list[CardLine]
    payload: dict[str, Any]
    amount: Money | None = None


@dataclass(frozen=True)
class ExecutionResult:
    """A verified outcome: the product confirmed the action happened."""

    reference: str
    result: BaseModel
    warnings: list[str] = field(default_factory=list)


ReadHandler = Callable[[ProductPrincipal, Any], Awaitable[BaseModel]]
PrepareHandler = Callable[[ProductPrincipal, Any], Awaitable[Proposal]]
# (principal, payload, execution_id, confirmed amount) -> verified result
ExecuteHandler = Callable[
    [ProductPrincipal, dict[str, Any], str, Money | None], Awaitable[ExecutionResult]
]
# (principal, payload, attempted_at) -> result if the product shows it happened, else None
ReconcileHandler = Callable[
    [ProductPrincipal, dict[str, Any], datetime], Awaitable[ExecutionResult | None]
]


class VerifyStatus(StrEnum):
    VERIFIED = "verified"  # the product shows exactly what was asked for
    MISMATCH = "mismatch"  # it happened, but the product recorded something different
    UNVERIFIED = "unverified"  # can't be confirmed yet (not found, or no answer)


@dataclass(frozen=True)
class Verification:
    status: VerifyStatus
    result: BaseModel | None = None
    warnings: list[str] = field(default_factory=list)


# (principal, payload that was sent, the product's reference) -> what the product shows
VerifyHandler = Callable[[ProductPrincipal, dict[str, Any], str], Awaitable[Verification]]
# (principal, payload, idempotency key) -> the write if the product has it, else None.
# The product's own record of that key (capability 2), preferred over ``reconcile``.
StatusLookupHandler = Callable[
    [ProductPrincipal, dict[str, Any], str], Awaitable[ExecutionResult | None]
]


@dataclass(frozen=True)
class ReadTool:
    definition: ToolDefinition
    handler: ReadHandler


@dataclass(frozen=True)
class WriteTool:
    """``execute`` sends the write. With ``verify``, success is reported only after the
    product is read back (``core/verification``); without it, ``execute`` itself must
    confirm the result with the product before returning."""

    definition: ToolDefinition
    prepare: PrepareHandler
    execute: ExecuteHandler
    reconcile: ReconcileHandler
    verify: VerifyHandler | None = None
    status_lookup: StatusLookupHandler | None = None


AnyTool = ReadTool | WriteTool


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, AnyTool] = {}

    def register(self, tools: Iterable[AnyTool]) -> None:
        for tool in tools:
            name = tool.definition.name
            if name in self._tools:
                raise ValueError(f"Tool registered twice: {name}")
            self._tools[name] = tool

    def get(self, name: str) -> AnyTool | None:
        return self._tools.get(name)

    def all(self) -> list[AnyTool]:
        return list(self._tools.values())

    def allowed(self, tool: AnyTool, principal: ProductPrincipal) -> bool:
        """The caller's own product, a permitted role, and the tool is active."""
        definition = tool.definition
        return (
            definition.status is ToolStatus.ACTIVE
            and definition.product == principal.product
            and principal.role in definition.roles
        )

    def available_to(self, principal: ProductPrincipal) -> list[AnyTool]:
        return [tool for tool in self._tools.values() if self.allowed(tool, principal)]
