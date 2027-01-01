"""Tool manifests: generated from code, validated, and committed up to date."""

import json
from pathlib import Path

from pydantic import BaseModel

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.framework import manifest
from cosmicforge_ai.products.framework.events import ProductEvent
from cosmicforge_ai.tools.registry import (
    ConfirmationLevel,
    ReadTool,
    ToolDefinition,
    ToolKind,
    ToolRegistry,
)


def test_committed_manifests_are_valid_and_up_to_date() -> None:
    assert manifest.main(["--check"]) == 0, (
        "Regenerate with: uv run python -m cosmicforge_ai.products.framework.manifest --write"
    )


def test_every_write_is_confirmed_idempotent_and_never_l0() -> None:
    for path in Path("contracts/tools").glob("*.json"):
        for tool in json.loads(path.read_text(encoding="utf-8"))["tools"]:
            if tool["kind"] == "write":
                assert tool["confirmation_level"] in ("L1", "L2", "L3"), tool["name"]
                assert tool["write"]["idempotency_key"] is True
            else:
                assert tool["confirmation_level"] == "L0", tool["name"]


class Empty(BaseModel):
    pass


async def _read(_: object, __: Empty) -> Empty:
    return Empty()


def _tool(**overrides: object) -> ReadTool:
    values: dict[str, object] = {
        "name": "sandbox.orders.peek",
        "version": 1,
        "kind": ToolKind.READ,
        "description": "Look at an order quickly",
        "product": "sandbox",
        "roles": frozenset({"user"}),
        "scopes": frozenset(),
        "input_model": Empty,
        "output_model": Empty,
        "confirmation_level": ConfirmationLevel.L0,
        "data_class_out": DataClass.PERSONAL_OPERATIONAL,
        "timeout_ms": 5_000,
    }
    values.update(overrides)
    return ReadTool(ToolDefinition(**values), _read)  # type: ignore[arg-type]


def test_rule_breaking_tools_are_reported() -> None:
    registry = ToolRegistry()
    registry.register(
        [
            _tool(name="Sandbox.Orders"),
            _tool(name="sandbox.a.b", description="x"),
            _tool(name="sandbox.c.d", confirmation_level=ConfirmationLevel.L2),
            _tool(name="sandbox.e.f", roles=frozenset()),
            _tool(name="sandbox.g.h", timeout_ms=0),
            _tool(name="sandbox.i.j", kind=ToolKind.WRITE),
        ]
    )
    found = "\n".join(manifest.problems(registry))
    assert "Sandbox.Orders v1: name must be" in found
    assert "sandbox.a.b v1: description too short" in found
    assert "sandbox.c.d v1: read tools are L0" in found
    assert "sandbox.e.f v1: no roles" in found
    assert "sandbox.g.h v1: timeout_ms" in found
    assert "sandbox.i.j v1: declared write but implemented as a read" in found


def test_the_product_event_contract_matches_the_code() -> None:
    committed = json.loads(
        Path("contracts/events/product-event.v1.schema.json").read_text(encoding="utf-8")
    )
    generated = ProductEvent.model_json_schema()
    assert committed["properties"] == generated["properties"]
    assert committed["required"] == generated["required"]
    assert committed["additionalProperties"] is False
