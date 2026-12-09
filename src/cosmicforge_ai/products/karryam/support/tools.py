"""Support tools: list the customer's complaints and report a new problem.

Emergencies are never filed here. SOS is a separate control in the app that calls
the SOS service directly and never depends on the assistant.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.karryam.hauling import adapter as hauling_adapter
from cosmicforge_ai.products.karryam.product import PRODUCT, KarryamServices
from cosmicforge_ai.products.karryam.support import adapter
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.schemas import Money
from cosmicforge_ai.tools.registry import (
    CardLine,
    ConfirmationLevel,
    ExecutionResult,
    Proposal,
    ReadTool,
    ToolDefinition,
    ToolKind,
    WriteTool,
)

CATEGORY_LABELS = {
    "incorrect_delivery": "Wrong delivery",
    "delayed_arrival": "Late arrival",
    "payment": "Payment",
    "damaged_goods": "Damaged goods",
    "provider_misconduct": "Driver behaviour",
    "fraud": "Fraud",
    "other": "Other",
}
Category = Literal[
    "incorrect_delivery",
    "delayed_arrival",
    "payment",
    "damaged_goods",
    "provider_misconduct",
    "fraud",
    "other",
]
RECONCILE_SKEW = timedelta(minutes=2)


class ListComplaintsInput(BaseModel):
    limit: int = Field(default=5, ge=1, le=20)


class ReportProblemInput(BaseModel):
    category: Category
    subject: str = Field(min_length=3, max_length=200, examples=["Driver arrived 2 hours late"])
    description: str = Field(min_length=10, max_length=2000)
    booking_id: str | None = Field(default=None, max_length=64)
    service_type: Literal["hauling", "wallet", "platform"] = "hauling"


def support_tools(services: KarryamServices) -> list[ReadTool | WriteTool]:
    support, hauling = services.support, services.hauling

    async def list_complaints(
        principal: ProductPrincipal, args: ListComplaintsInput
    ) -> adapter.ComplaintList:
        raw = await adapter.list_complaints_raw(support, principal.access_token, limit=args.limit)
        return adapter.ComplaintList(complaints=[adapter.to_complaint(item) for item in raw])

    async def prepare_report(principal: ProductPrincipal, args: ReportProblemInput) -> Proposal:
        lines = [
            CardLine(label="Topic", value=args.subject),
            CardLine(label="Category", value=CATEGORY_LABELS[args.category]),
        ]
        if args.booking_id:
            # Only the customer's own bookings can be referenced (KarryGo returns 404 otherwise).
            try:
                booking = await hauling_adapter.get_booking(
                    hauling, principal.access_token, args.booking_id
                )
            except ProductError as exc:
                if exc.code is ErrorCode.NOT_FOUND:
                    raise ProductError(
                        ErrorCode.NOT_FOUND, product=PRODUCT, message="That booking was not found."
                    ) from exc
                raise
            lines.append(
                CardLine(
                    label="Booking", value=f"{booking.pickup_address} → {booking.dropoff_address}"
                )
            )
        lines.append(CardLine(label="Details", value=_shorten(args.description, 200)))
        return Proposal(
            title="Report a problem",
            lines=lines,
            payload={
                "service_type": args.service_type,
                "booking_reference": args.booking_id or "",
                "category": args.category,
                "subject": args.subject,
                "description": args.description,
            },
        )

    async def execute_report(
        principal: ProductPrincipal, payload: dict[str, Any], execution_id: str, _: Money | None
    ) -> ExecutionResult:
        token = principal.access_token
        created = await adapter.create_complaint(
            support, token, payload, idempotency_key=execution_id
        )
        complaint_id = str(created["id"])
        try:
            complaint = await adapter.get_complaint(support, token, complaint_id)
            warnings: list[str] = []
        except ProductError:
            complaint = adapter.to_complaint(created)
            warnings = ["Filed, but it could not be re-read to verify it yet."]
        return ExecutionResult(reference=complaint_id, result=complaint, warnings=warnings)

    async def reconcile_report(
        principal: ProductPrincipal, payload: dict[str, Any], attempted_at: datetime
    ) -> ExecutionResult | None:
        for raw in await adapter.list_complaints_raw(support, principal.access_token, limit=10):
            complaint = adapter.to_complaint(raw)
            created = complaint.created_at.astimezone(UTC)
            if (
                complaint.subject == payload["subject"]
                and raw.get("description") == payload["description"]
                and created >= attempted_at - RECONCILE_SKEW
            ):
                return ExecutionResult(reference=complaint.id, result=complaint)
        return None

    def definition(
        name: str,
        description: str,
        kind: ToolKind,
        input_model: type[BaseModel],
        output_model: type[BaseModel],
        level: ConfirmationLevel,
    ) -> ToolDefinition:
        return ToolDefinition(
            name=f"{PRODUCT}.support.{name}",
            version=1,
            kind=kind,
            description=description,
            product=PRODUCT,
            roles=frozenset({"customer"}),
            scopes=frozenset({f"karryam:support:{kind.value}"}),
            input_model=input_model,
            output_model=output_model,
            confirmation_level=level,
            data_class_out=DataClass.PERSONAL_OPERATIONAL,
            timeout_ms=10_000 if kind is ToolKind.READ else 20_000,
        )

    return [
        ReadTool(
            definition(
                "list_complaints",
                "List the customer's support complaints and their status.",
                ToolKind.READ,
                ListComplaintsInput,
                adapter.ComplaintList,
                ConfirmationLevel.L0,
            ),
            list_complaints,
        ),
        WriteTool(
            definition=definition(
                "report_problem",
                "File a support complaint after the user confirms it. Not for emergencies: "
                "point the user to the SOS button in the app instead.",
                ToolKind.WRITE,
                ReportProblemInput,
                adapter.Complaint,
                ConfirmationLevel.L2,
            ),
            prepare=prepare_report,
            execute=execute_report,
            reconcile=reconcile_report,
        ),
    ]


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
