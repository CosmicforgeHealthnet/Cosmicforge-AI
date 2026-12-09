"""Calls to KarryGo support-dispute-service, as the signed-in customer."""

from datetime import datetime
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel

from cosmicforge_ai.products.framework.client import ProductClient

STATUS_LABELS = {
    "open": "Open",
    "under_review": "Under review",
    "awaiting_evidence": "Waiting for your evidence",
    "resolved": "Resolved",
    "closed": "Closed",
    "escalated": "Escalated",
}


class Complaint(BaseModel):
    id: str
    subject: str
    category: str | None
    service_type: str
    booking_reference: str | None
    status: str
    status_label: str
    resolution_note: str | None
    unread_messages: int
    created_at: datetime


class ComplaintList(BaseModel):
    complaints: list[Complaint]


def to_complaint(data: dict[str, Any]) -> Complaint:
    status = str(data.get("status", ""))
    return Complaint(
        id=data["id"],
        subject=data.get("subject", ""),
        category=data.get("category"),
        service_type=data.get("service_type", ""),
        booking_reference=data.get("booking_reference"),
        status=status,
        status_label=STATUS_LABELS.get(status, status.replace("_", " ").capitalize()),
        resolution_note=data.get("resolution_note"),
        unread_messages=int(data.get("unread_count", 0)),
        created_at=data["created_at"],
    )


async def list_complaints_raw(
    client: ProductClient, token: str, *, limit: int
) -> list[dict[str, Any]]:
    data = await client.get("/complaints", token=token, params={"limit": limit, "offset": 0})
    return list((data or {}).get("complaints") or [])


async def get_complaint(client: ProductClient, token: str, complaint_id: str) -> Complaint:
    data = await client.get(f"/complaints/{quote(complaint_id, safe='')}", token=token)
    return to_complaint(data)


async def create_complaint(
    client: ProductClient, token: str, payload: dict[str, Any], *, idempotency_key: str
) -> dict[str, Any]:
    data: dict[str, Any] = await client.post(
        "/complaints", token=token, json=payload, idempotency_key=idempotency_key
    )
    return data
