"""Turns one assistant answer (a "turn") into stream events.

Text pieces are grouped (about every 100 ms, or 600 characters) so a typical answer
stays well under the 30 KB per turn the PDR sets for weak mobile networks.
"""

import time
from collections.abc import Callable
from typing import Any

from cosmicforge_ai.gateway.streaming import EventLog
from cosmicforge_ai.tools.confirmations import ConfirmationCard

FLUSH_SECONDS = 0.1
FLUSH_CHARS = 600

# What the app can show while a tool runs. Unknown tools get a neutral label.
LABELS = {
    "quote": "Checking the price",
    "get": "Looking it up",
    "list": "Looking it up",
    "estimate_fare": "Checking the fare",
    "check_availability": "Checking availability",
    "get_balance": "Checking your balance",
    "search": "Searching",
}


def label_for(tool: str) -> str:
    action = tool.rsplit(".", 1)[-1]
    if action in LABELS:
        return LABELS[action]
    if action.startswith(("create", "book", "cancel", "file", "place")):
        return "Preparing it for you to confirm"
    return "Working on it"


class TurnRecorder:
    def __init__(
        self,
        log: EventLog,
        session_id: str,
        turn_id: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._log = log
        self._session = session_id
        self._turn = turn_id
        self._clock = clock
        self._buffer: list[str] = []
        self._flushed_at = clock()
        self.first_seq: int | None = None

    async def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        event = await self._log.append(self._session, event_type, data, turn_id=self._turn)
        if self.first_seq is None:
            self.first_seq = event.seq

    async def _flush(self) -> None:
        if self._buffer:
            text, self._buffer = "".join(self._buffer), []
            await self._emit("message.delta", {"text": text})
        self._flushed_at = self._clock()

    # ─── called by the session around the turn ───────────────────────────────

    async def started(self, user_message: str) -> None:
        await self._emit("message.started", {"turn_id": self._turn, "user_message": user_message})

    async def completed(self, reply: dict[str, Any]) -> None:
        await self._flush()
        await self._emit("message.completed", reply)

    async def error(self, code: str, message: str) -> None:
        await self._flush()
        await self._emit("error", {"code": code, "message": message})

    # ─── TurnEvents: called by the assistant loop ────────────────────────────

    async def delta(self, text: str) -> None:
        self._buffer.append(text)
        size = sum(len(t) for t in self._buffer)
        if size >= FLUSH_CHARS or self._clock() - self._flushed_at >= FLUSH_SECONDS:
            await self._flush()

    async def tool_started(self, tool: str) -> None:
        await self._flush()
        await self._emit("tool.started", {"tool": tool, "label": label_for(tool)})

    async def tool_finished(self, tool: str, error: tuple[str, str] | None) -> None:
        if error is None:
            await self._emit("tool.completed", {"tool": tool})
        else:
            await self._emit("tool.failed", {"tool": tool, "code": error[0], "message": error[1]})

    async def card(self, card: ConfirmationCard) -> None:
        await self._flush()
        await self._emit("confirmation.required", card.model_dump(mode="json"))
