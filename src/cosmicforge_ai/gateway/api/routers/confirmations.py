"""/v1/sessions/{id}/confirmations/{cardId}."""

from fastapi import APIRouter

router = APIRouter(prefix="/v1/sessions", tags=["confirmations"])
