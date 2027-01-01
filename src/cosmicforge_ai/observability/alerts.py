"""Operational alerts for HQ.

An alert is an audit event ``alert.<kind>`` (append-only, hash-chained, listed in Central
Admin) and, when ``ALERT_WEBHOOK_URL`` is set, a JSON POST to it (a chat channel or an
on-call tool). Alerts carry identifiers and codes only, never message content or
personal data (AGENTS.md code rule 9). Sending is best effort: an alert must never break
the work that raised it, but a failure to record one is logged as an error.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.security import auditing

logger = logging.getLogger(__name__)

UNRESOLVED_EXECUTION = "execution_unresolved"


@dataclass(frozen=True)
class Alerts:
    db: async_sessionmaker[AsyncSession]
    http: httpx.AsyncClient | None = None
    webhook_url: str | None = None
    source: str = "platform"

    async def raise_alert(
        self, kind: str, *, target_type: str, target_id: str, details: dict[str, Any]
    ) -> None:
        try:
            await auditing.record_alone(
                self.db,
                auditing.Actor("system", self.source),
                f"alert.{kind}",
                outcome="open",
                target_type=target_type,
                target_id=target_id,
                details=details,
            )
        except Exception as exc:
            logger.error(
                "ALERT not recorded: kind=%s target=%s (%s)", kind, target_id, type(exc).__name__
            )
        logger.error("ALERT %s: %s=%s %s", kind, target_type, target_id, details)
        if self.http is None or not self.webhook_url:
            return
        body = {
            "alert": kind,
            "target_type": target_type,
            "target_id": target_id,
            "details": details,
            "at": datetime.now(UTC).isoformat(),
            "source": self.source,
        }
        try:
            response = await self.http.post(self.webhook_url, json=body, timeout=10.0)
            if response.status_code >= 300:
                logger.error("alert webhook refused: HTTP %d", response.status_code)
        except httpx.HTTPError as exc:
            logger.error("alert webhook unreachable: %s", type(exc).__name__)
