"""/v1/sessions/{id}/stream (SSE, replay)."""

from fastapi import APIRouter

router = APIRouter(prefix="/v1/sessions", tags=["stream"])
