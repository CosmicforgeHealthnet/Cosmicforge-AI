"""Tool manifests: every tool the AI can call, per product, as a reviewed contract file.

    python -m cosmicforge_ai.products.framework.manifest --write   # regenerate contracts/tools/
    python -m cosmicforge_ai.products.framework.manifest --check   # CI: valid and up to date

The manifest is generated from the tool definitions in code (never written by hand), so
it always matches what a model is offered. It records, for each tool: name and version,
read or write, who may use it (roles, scopes), its confirmation level (L0–L3), the data
class of its output, timeout, whether it moves money, the input and output JSON Schemas,
and for writes whether the product supports read-back verification and status lookup.

``--check`` fails when a tool breaks a rule below or when the committed manifest differs
from the code: a tool change is then visible, and reviewed, in the pull request.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx

from cosmicforge_ai.products.catalog import build_tools
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.tools.registry import (
    AnyTool,
    ConfirmationLevel,
    ToolKind,
    ToolRegistry,
    WriteTool,
)

MANIFEST_DIR = Path("contracts/tools")
MANIFEST_VERSION = 1
NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,3}$")
MAX_TIMEOUT_MS = 120_000


def entry(tool: AnyTool) -> dict[str, Any]:
    d = tool.definition
    out: dict[str, Any] = {
        "name": d.name,
        "version": d.version,
        "kind": d.kind.value,
        "description": d.description,
        "status": d.status.value,
        "roles": sorted(d.roles),
        "scopes": sorted(d.scopes),
        "confirmation_level": d.confirmation_level.value,
        "data_class_out": d.data_class_out.value,
        "timeout_ms": d.timeout_ms,
        "moves_money": d.moves_money,
        "input_schema": d.input_model.model_json_schema(),
        "output_schema": d.output_model.model_json_schema(),
    }
    if isinstance(tool, WriteTool):
        out["write"] = {
            "idempotency_key": True,  # always sent (tools/idempotency)
            "verify": tool.verify is not None,
            "status_lookup": tool.status_lookup is not None,
        }
    return out


def manifests(registry: ToolRegistry) -> dict[str, dict[str, Any]]:
    by_product: dict[str, list[AnyTool]] = {}
    for tool in registry.all():
        by_product.setdefault(tool.definition.product, []).append(tool)
    return {
        product: {
            "product": product,
            "manifest_version": MANIFEST_VERSION,
            "generated_by": "python -m cosmicforge_ai.products.framework.manifest --write",
            "tools": [entry(t) for t in sorted(tools, key=lambda t: t.definition.name)],
        }
        for product, tools in sorted(by_product.items())
    }


def problems(registry: ToolRegistry) -> list[str]:
    """Rules every tool must meet (AGENTS.md principles 2, 3 and 6)."""
    found: list[str] = []
    for tool in registry.all():
        d = tool.definition
        where = f"{d.name} v{d.version}"
        if not NAME.match(d.name) or not d.name.startswith(d.product + "."):
            found.append(f"{where}: name must be <product>.<module>.<action> in lower case")
        if len(d.description.strip()) < 10:
            found.append(f"{where}: description too short for a model to use it well")
        if not d.roles:
            found.append(f"{where}: no roles may use it")
        if not 0 < d.timeout_ms <= MAX_TIMEOUT_MS:
            found.append(f"{where}: timeout_ms must be 1..{MAX_TIMEOUT_MS}")
        schema = d.input_model.model_json_schema()
        if schema.get("type") != "object":
            found.append(f"{where}: input schema must be a JSON object")
        if d.kind is ToolKind.READ:
            if isinstance(tool, WriteTool):
                found.append(f"{where}: declared read but implemented as a write")
            if d.confirmation_level is not ConfirmationLevel.L0:
                found.append(f"{where}: read tools are L0")
        else:
            if not isinstance(tool, WriteTool):
                found.append(f"{where}: declared write but implemented as a read")
            if d.confirmation_level is ConfirmationLevel.L0:
                found.append(f"{where}: a write needs confirmation (L1-L3), never L0")
            if d.moves_money and d.confirmation_level not in (
                ConfirmationLevel.L2,
                ConfirmationLevel.L3,
            ):
                found.append(f"{where}: moving money needs L2 or L3")
    return found


def _registry() -> ToolRegistry:
    # Development settings: every product, including the sandbox test product. Building
    # tools makes no network call.
    settings = Settings(app_env="ci", _env_file=None)  # type: ignore[call-arg]
    registry, _ = build_tools(settings, httpx.AsyncClient())
    return registry


def render(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2, sort_keys=False, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.products.framework.manifest")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    parser.add_argument("--dir", type=Path, default=MANIFEST_DIR)
    args = parser.parse_args(argv)
    registry = _registry()
    broken = problems(registry)
    for line in broken:
        print(f"ERROR  {line}")
    wanted = {f"{p}.json": render(m) for p, m in manifests(registry).items()}
    if args.write:
        args.dir.mkdir(parents=True, exist_ok=True)
        for name, text in wanted.items():
            (args.dir / name).write_text(text, encoding="utf-8")
        print(f"wrote {len(wanted)} manifest(s) to {args.dir}")
        return 1 if broken else 0
    stale = [
        name
        for name, text in wanted.items()
        if not (args.dir / name).is_file() or (args.dir / name).read_text(encoding="utf-8") != text
    ]
    extra = [p.name for p in args.dir.glob("*.json") if p.name not in wanted]
    for name in stale:
        print(f"ERROR  {args.dir / name} is out of date: run with --write and commit it")
    for name in extra:
        print(f"ERROR  {args.dir / name} has no tools in code: remove it")
    ok = not (broken or stale or extra)
    print("tool manifests valid and up to date" if ok else "tool manifests need attention")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
