"""Final answer, result cards, follow-ups: what one assistant turn returns."""

from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import BaseModel

from cosmicforge_ai.core.intelligence.grounding import SourceRef
from cosmicforge_ai.models.gateway import Message
from cosmicforge_ai.tools.confirmations import ConfirmationCard

OVER_BUDGET_REPLY = (
    "Sorry, I couldn't finish that in one go. Could you ask for one thing at a time?"
)
CARD_REPLY = "Please review the details below and confirm or cancel."


class ToolCallStatus(StrEnum):
    OK = "ok"  # a read tool returned data
    CARD = "card"  # a write tool prepared a confirmation card; nothing happened yet
    ERROR = "error"  # refused, invalid arguments, or the product reported an error


class ToolCallRecord(BaseModel):
    tool: str
    status: ToolCallStatus
    error_code: str | None = None


@dataclass(frozen=True)
class Turn:
    reply: str
    tool_calls: list[ToolCallRecord]
    cards: list[ConfirmationCard]
    # Every message this turn added (user, assistant, tool), to keep as history.
    messages: list[Message]
    route: str | None = None
    # What was looked up before answering (knowledge, the user's earlier chats) and cited.
    sources: list[SourceRef] = field(default_factory=list)
    # The looked-up text added to the system prompt, if any.
    grounding: str | None = None


def final_reply(content: str | None, cards: list[ConfirmationCard]) -> str:
    text = (content or "").strip()
    if text:
        return text
    return CARD_REPLY if cards else "Sorry, I don't have an answer for that."
