"""Assemble what the model sees: the product's prompt, the user's tools, recent history.

The model only ever sees tools this user may use (their own product, their role,
active) whose output policy allows into a model's context.
"""

from functools import cache
from pathlib import Path

from cosmicforge_ai import policy
from cosmicforge_ai.models.gateway import Message, ToolSpec
from cosmicforge_ai.security import kill_switches
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.tools.registry import AnyTool, ToolRegistry, WriteTool

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
# Versioned prompt per product (configs/agents/<product>.yaml names the same version).
PROMPTS = {"karryam": "karryam/agent@v0.md", "sandbox": "sandbox/agent@v0.md"}

WRITE_NOTE = (
    " This only prepares a confirmation card for the user to approve; it does not do the action."
)


@cache
def system_prompt(product: str) -> str | None:
    name = PROMPTS.get(product)
    return (PROMPTS_DIR / name).read_text(encoding="utf-8").strip() if name else None


def wire_name(tool_name: str) -> str:
    """Function names may not contain dots.

    ``karryam.hauling.book_truck`` -> ``karryam__hauling__book_truck``
    """
    return tool_name.replace(".", "__")


def usable_tools(registry: ToolRegistry, principal: ProductPrincipal) -> dict[str, AnyTool]:
    """By wire name. Role, product and status checks come from the registry."""
    return {
        wire_name(tool.definition.name): tool
        for tool in registry.available_to(principal)
        if policy.allowed(tool.definition.data_class_out, policy.Use.MODEL_CONTEXT)
        and not kill_switches.board().tool_off(tool.definition.name)
    }


def tool_specs(tools: dict[str, AnyTool]) -> list[ToolSpec]:
    return [
        ToolSpec(
            name=name,
            description=tool.definition.description
            + (WRITE_NOTE if isinstance(tool, WriteTool) else ""),
            parameters=tool.definition.input_schema,
        )
        for name, tool in tools.items()
    ]


def with_grounding(prompt: str, grounding: str | None) -> str:
    return f"{prompt}\n\n{grounding}" if grounding else prompt


def recent_history(history: list[Message], max_messages: int) -> list[Message]:
    """The last messages, starting at a user message so no tool result is orphaned."""
    recent = history[-max_messages:] if max_messages > 0 else []
    while recent and recent[0].role != "user":
        recent = recent[1:]
    return recent
