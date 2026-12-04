"""/v1/sessions and /messages."""

from fastapi import APIRouter

router = APIRouter(prefix="/v1/sessions", tags=["sessions"])
