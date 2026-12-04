"""/v1/ingest/events and product webhooks."""

from fastapi import APIRouter

router = APIRouter(prefix="/v1/ingest", tags=["ingest"])
