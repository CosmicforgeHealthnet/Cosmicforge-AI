"""HTTP side of streaming: choose JSON or Server-Sent Events, and send SSE correctly."""

from collections.abc import AsyncIterator
from typing import Any

from fastapi import Request
from fastapi.responses import StreamingResponse

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",  # nginx: pass events through at once
    "Connection": "keep-alive",
}


class EventStreamResponse(StreamingResponse):
    """Documents an endpoint as ``text/event-stream`` only (OpenAPI)."""

    media_type = "text/event-stream"


def wants_json(request: Request) -> bool:
    """Streams by default. ``Accept: application/json`` (and not ``text/event-stream``)
    asks for the whole answer as one JSON response instead (Swagger, servers, tests)."""
    accept = request.headers.get("accept", "").lower()
    return "application/json" in accept and "text/event-stream" not in accept


def event_stream(body: AsyncIterator[str], *, status_code: int = 200) -> StreamingResponse:
    return StreamingResponse(
        body, status_code=status_code, media_type="text/event-stream", headers=SSE_HEADERS
    )


def sse_example(*lines: str) -> dict[int | str, dict[str, Any]]:
    """OpenAPI: document a ``text/event-stream`` response next to the JSON one."""
    return {
        200: {
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "example": "\n".join(lines),
                }
            },
            "description": "By default a stream of Server-Sent Events. Send "
            "`Accept: application/json` for the whole answer as one JSON object.",
        }
    }
