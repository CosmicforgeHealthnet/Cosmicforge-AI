"""The steps of the write workflow, built on confirmations, execution and verification.

Each method takes only the card id and returns a plain value, so an engine can record
it. Each is safe to run again after a crash: it reads the database first and never
repeats something already done.
"""

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai.core.orchestration import store
from cosmicforge_ai.core.orchestration.states import WorkflowState
from cosmicforge_ai.core.orchestration.write_flow import CardDecision, Decision, Outcome
from cosmicforge_ai.gateway.streaming import EventLog
from cosmicforge_ai.observability.alerts import UNRESOLVED_EXECUTION, Alerts
from cosmicforge_ai.security import kill_switches
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.delegation import DelegationVault
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.tools import confirmations, execution
from cosmicforge_ai.tools.confirmations.models import CardStatus
from cosmicforge_ai.tools.execution.models import ExecutionStatus
from cosmicforge_ai.tools.registry import ToolRegistry, WriteTool

logger = logging.getLogger(__name__)

LOGIN_EXPIRED = "LOGIN_EXPIRED"
OUTCOME_UNCONFIRMED = "OUTCOME_UNCONFIRMED"
TOOL_CHANGED = "TOOL_CHANGED"


@dataclass(frozen=True)
class CardWriteSteps:
    db: async_sessionmaker[AsyncSession]
    registry: ToolRegistry
    vault: DelegationVault
    # Streams progress to the chat the card came from (``gateway/streaming``).
    events: EventLog | None = None
    # Tells HQ about writes whose outcome could never be confirmed (``observability``).
    alerts: Alerts | None = None

    # ─── waiting for the user ────────────────────────────────────────────────

    async def decision(self, card_id: str) -> CardDecision:
        status, seconds_left, replaced = await confirmations.decision_of(self.db, card_id)
        if status is CardStatus.PENDING and seconds_left <= 0:
            if await confirmations.expire_if_due(self.db, card_id):
                return CardDecision(Decision.EXPIRED, 0)
        decision = {
            CardStatus.PENDING: Decision.PENDING,
            CardStatus.CONFIRMED: Decision.CONFIRMED,
            CardStatus.CANCELLED: Decision.CANCELLED,
            CardStatus.EXPIRED: Decision.EXPIRED,
            CardStatus.VOID: Decision.REPLACED if replaced else Decision.CANCELLED,
        }[status]
        return CardDecision(decision, max(seconds_left, 0))

    async def close(self, card_id: str, decision: Decision) -> None:
        if decision is Decision.EXPIRED:
            await store.move(self.db, card_id, WorkflowState.EXPIRED)
            await self._tell(card_id, "confirmation.expired", {"card_id": card_id})
        else:
            code = "CARD_REPLACED" if decision is Decision.REPLACED else None
            await store.move(self.db, card_id, WorkflowState.CANCELLED, error_code=code)

    # ─── doing it ────────────────────────────────────────────────────────────

    async def begin(self, card_id: str) -> None:
        await store.move(self.db, card_id, WorkflowState.EXECUTING)
        await self._tell(
            card_id, "workflow.progress", {"state": "executing", "message": "Doing it now…"}
        )

    async def send(self, card_id: str) -> Outcome:
        tool, principal = await self._resolve(card_id)
        if tool is None or principal is None:
            if await execution.was_sent(self.db, card_id):
                return Outcome.UNKNOWN
            # Never sent and can't be sent now: nothing happened, so it is safe to say so.
            if tool is None:
                code, message = TOOL_CHANGED, "This action is no longer available. Nothing "
                message += "was changed; please start again."
            else:
                code = LOGIN_EXPIRED
                message = "Your session ended before this could be done. Nothing was "
                message += "changed; please try again."
            await execution.give_up(self.db, None, card_id, code=code, message=message)
            return Outcome.FAILED
        if not await execution.was_sent(self.db, card_id):
            # A switch turned on after Confirm still stops what hasn't left yet.
            try:
                await kill_switches.board().ensure_writes(tool.definition.name)
            except PlatformError as exc:
                await execution.give_up(self.db, None, card_id, code=exc.code, message=exc.message)
                return Outcome.FAILED
        return Outcome((await execution.send(self.db, tool, principal, card_id)).value)

    async def verify(self, card_id: str) -> Outcome:
        found = await self._tool_and_user(card_id)
        if found is None:
            return Outcome.UNKNOWN
        tool, principal = found
        step = await execution.confirm_verified(self.db, tool, principal, card_id)
        return Outcome(step.value)

    async def start_reconciling(self, card_id: str) -> None:
        await store.move(self.db, card_id, WorkflowState.RECONCILING)
        await self._tell(
            card_id,
            "workflow.progress",
            {
                "state": "reconciling",
                "message": "Sent. Checking with the service that it went through…",
            },
        )

    async def reconcile(self, card_id: str) -> Outcome:
        status = await execution.status_of(self.db, card_id)
        if status is ExecutionStatus.SUCCEEDED or status is ExecutionStatus.FAILED:
            return Outcome(status.value)  # settled meanwhile (for example by the user's app)
        found = await self._tool_and_user(card_id)
        if found is None:
            return Outcome.UNKNOWN  # wait for the user's login to be handed over again
        tool, principal = found
        result = await execution.reconcile(self.db, tool, principal, card_id)
        return (
            Outcome(result.status.value)
            if result.status
            in (
                ExecutionStatus.SUCCEEDED,
                ExecutionStatus.FAILED,
            )
            else Outcome.UNKNOWN
        )

    async def finish(self, card_id: str, outcome: Outcome) -> None:
        if outcome is Outcome.SUCCEEDED:
            await store.move(self.db, card_id, WorkflowState.COMPLETED)
        else:
            if outcome is Outcome.UNKNOWN:
                await execution.give_up(
                    self.db,
                    None,
                    card_id,
                    code=OUTCOME_UNCONFIRMED,
                    message="We couldn't confirm whether this went through. Please check "
                    "in the app before trying again.",
                )
                await self._alert_unresolved(card_id)
            code = await execution.error_code_of(self.db, card_id)
            await store.move(self.db, card_id, WorkflowState.FAILED, error_code=code)
        await self.vault.delete(card_id)
        result = await execution.summary(self.db, card_id)
        if result is not None and outcome is Outcome.SUCCEEDED:
            await self._tell(
                card_id,
                "workflow.completed",
                {
                    "reference": result.reference,
                    "result": result.result,
                    "warnings": result.warnings,
                },
            )
        elif result is not None:
            await self._tell(
                card_id, "workflow.failed", {"code": result.error_code, "message": result.message}
            )

    # ─── helpers ─────────────────────────────────────────────────────────────

    async def _alert_unresolved(self, card_id: str) -> None:
        """A write that may or may not have happened needs a person: HQ checks it with
        the product (spec 12.2: unknown outcomes are never silently dropped)."""
        if self.alerts is None:
            logger.error("write %s unresolved and no alert sink is configured", card_id)
            return
        try:
            card = await confirmations.owner_of(self.db, card_id)
            details = {
                "product": card.product,
                "tool": card.tool_name,
                "code": OUTCOME_UNCONFIRMED,
            }
        except Exception:
            details = {"code": OUTCOME_UNCONFIRMED}
        await self.alerts.raise_alert(
            UNRESOLVED_EXECUTION, target_type="execution", target_id=card_id, details=details
        )

    async def _tell(self, card_id: str, event_type: str, data: dict[str, Any]) -> None:
        """Best effort: progress is a courtesy; the database already holds the truth."""
        if self.events is None:
            return
        try:
            card = await confirmations.owner_of(self.db, card_id)
            if card.session_id:
                await self.events.append(card.session_id, event_type, data, workflow_id=card_id)
        except Exception as exc:
            logger.warning("progress event not recorded: card=%s %s", card_id, type(exc).__name__)

    async def _tool_and_user(self, card_id: str) -> tuple[WriteTool, ProductPrincipal] | None:
        tool, principal = await self._resolve(card_id)
        return (tool, principal) if tool and principal else None

    async def _resolve(self, card_id: str) -> tuple[WriteTool | None, ProductPrincipal | None]:
        """The card's tool (None if gone or changed) and the user's login (None if not
        available, or not the card owner's)."""
        card = await confirmations.owner_of(self.db, card_id)
        tool = self.registry.get(card.tool_name)
        if not isinstance(tool, WriteTool) or tool.definition.version != card.tool_version:
            logger.error("write %s: tool %s is gone or changed", card_id, card.tool_name)
            tool = None
        principal = await self.vault.get(card_id)
        if principal is None:
            logger.warning("write %s: no user login available right now", card_id)
        elif (principal.product, principal.account_id) != (card.product, card.account_id):
            logger.error("write %s: login belongs to someone else; refused", card_id)
            principal = None
        return (tool if isinstance(tool, WriteTool) else None), principal
