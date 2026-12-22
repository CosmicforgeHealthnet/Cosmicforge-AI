"""/v1/status: is the assistant available in an app? No sign-in; reveals the state only."""

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from cosmicforge_ai.gateway.api.dependencies import central_auth
from cosmicforge_ai.shared.errors import ErrorResponse

router = APIRouter(prefix="/v1", tags=["status"])


class AssistantStatus(BaseModel):
    product: str
    assistant: Literal["available", "read_only", "paused", "unavailable"] = Field(
        description="`available`: everything works. `read_only`: answers work but actions "
        "are paused (hide or grey out action buttons). `paused`: the assistant is switched "
        "off in this app (hide it). `unavailable`: it can't be checked right now."
    )
    checked_at: datetime


@router.get(
    "/status",
    summary="Is the assistant available in this app?",
    operation_id="assistant_status",
    response_model=AssistantStatus,
    responses={401: {"model": ErrorResponse, "description": "`UNKNOWN_PRODUCT`."}},
    description="Apps call this before showing the assistant, to hide it when it is paused "
    "or to grey out actions when it is read-only. Shows only the state: never why, who, or "
    "which other switches are on. Changes appear within about 10 seconds.",
)
async def status(
    request: Request,
    product: str = Query(min_length=1, max_length=40, examples=["karryam"]),
) -> AssistantStatus:
    state = await central_auth(request).serving_state(product)
    return AssistantStatus(product=product, assistant=state, checked_at=datetime.now(UTC))  # type: ignore[arg-type]
