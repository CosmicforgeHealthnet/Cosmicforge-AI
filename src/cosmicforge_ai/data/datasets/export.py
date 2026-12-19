"""Training examples in the chat format fine-tuning tools read.

One JSON object per line: ``messages`` (system, user, assistant with tool calls,
tool results, final reply) and ``tools`` (the function definitions the model was
offered), in the OpenAI chat shape. Hugging Face chat templates accept exactly
this with ``apply_chat_template(messages, tools=tools)``, which Unsloth and TRL use.

Tool names are the production wire names (``karryam__hauling__estimate_fare``), so
the student learns to call tools exactly as production offers them.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

from cosmicforge_ai.data.datasets.scenarios import Draft
from cosmicforge_ai.learning.evaluation.runners import CaseResult
from cosmicforge_ai.learning.evaluation.scorers import plain_text
from cosmicforge_ai.models.gateway import Message, ToolSpec


def wire_message(message: Message) -> dict[str, Any]:
    content = message.content or ""
    if message.role == "assistant":
        content = plain_text(content)  # teach "KB-1001", not a look-alike hyphen
    wire: dict[str, Any] = {"role": message.role, "content": content}
    if message.tool_calls:
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        wire["tool_call_id"] = message.tool_call_id
    return wire


def wire_tool(spec: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }


def example(draft: Draft, result: CaseResult, *, paraphrased: bool) -> dict[str, Any]:
    trace = result.trace
    return {
        "id": draft.case.id,
        "messages": [wire_message(m) for m in trace.messages],
        "tools": [wire_tool(t) for t in trace.tools],
        "meta": {
            "scenario": draft.scenario,
            "category": draft.case.category.value,
            "language": draft.case.language,
            "teacher": trace.routes,
            "paraphrased": paraphrased,
            "data_class": "synthetic",
            "model_calls": trace.model_calls,
        },
    }


def is_validation(example_id: str, share: float) -> bool:
    """A stable split: the same id always lands on the same side."""
    bucket = int(hashlib.sha256(example_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return bucket < share


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {
        "file": path.name,
        "rows": len(rows),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
