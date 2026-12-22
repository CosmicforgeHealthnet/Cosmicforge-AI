"""/v1/usage: a product's own model usage, so it can charge for AI on its own terms
(PDR 1.3). Called by the product's **backend** with a signed assertion; no business logic
here. Central Admin's view across all products is ``GET /v1/admin/usage``."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from cosmicforge_ai.gateway.api.dependencies import auth_error, central_auth
from cosmicforge_ai.models.usage import store
from cosmicforge_ai.security.authentication import AuthenticationError
from cosmicforge_ai.shared.errors import ErrorResponse, PlatformError

router = APIRouter(prefix="/v1/usage", tags=["usage"])

MAX_RANGE = timedelta(days=93)
product_assertion = HTTPBearer(auto_error=False, description="The product's signed assertion")


class UsageLineOut(BaseModel):
    key: str = Field(description="The group: a product, route, model, account, day or purpose.")
    calls: int = Field(description="Model calls, including failed and stopped ones.")
    failed_calls: int
    input_tokens: int
    output_tokens: int
    estimated_calls: int = Field(
        description="Calls whose token counts were estimated (the provider didn't report "
        "them, or the call failed or was stopped)."
    )
    cost_usd: float = Field(description="At the provider's list price (registry).")
    average_ms: int
    answers: int = Field(description="Distinct chat answers these calls served.")
    actions: int = Field(description="Distinct actions (workflows) these calls served.")
    tokens_per_answer: int | None


class UsageReport(BaseModel):
    group_by: str
    since: datetime
    until: datetime
    product: str | None = None
    lines: list[UsageLineOut]


ProductGroup = Literal["account", "day", "model", "purpose"]


def time_range(since: datetime | None, until: datetime | None) -> tuple[datetime, datetime]:
    """Default: the last 7 days. At most 93 days at a time."""
    until = (until or datetime.now(UTC)).astimezone(UTC)
    since = (since or until - timedelta(days=7)).astimezone(UTC)
    if since >= until or until - since > MAX_RANGE:
        raise PlatformError(
            "INVALID_RANGE",
            "`since` must be before `until`, at most 93 days apart.",
            status=422,
        )
    return since, until


def to_report(
    group_by: str,
    since: datetime,
    until: datetime,
    product: str | None,
    lines: list[store.UsageLine],
) -> UsageReport:
    return UsageReport(
        group_by=group_by,
        since=since,
        until=until,
        product=product,
        lines=[UsageLineOut(**line.__dict__) for line in lines],
    )


@router.get(
    "",
    response_model=UsageReport,
    summary="This product's model usage (for charging its users)",
    operation_id="product_usage",
    responses={
        401: {"model": ErrorResponse, "description": "`INVALID_PRODUCT_CREDENTIAL`."},
        422: {"model": ErrorResponse, "description": "`INVALID_RANGE`."},
    },
    description="Called by the **product's backend** with a fresh signed assertion in "
    "`Authorization: Bearer <assertion>` (the same kind used for `POST /v1/auth/token`; "
    "single use, 60 seconds). Only that product's usage is returned.\n\n"
    "Group by `account` to charge each user, `day` for a trend, `model` or `purpose`. "
    "Cost is at the provider's list price; how much to charge is the product's decision.",
)
async def product_usage(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(product_assertion)],
    group_by: ProductGroup = "day",
    since: Annotated[datetime | None, Query(description="Default: 7 days ago.")] = None,
    until: Annotated[datetime | None, Query(description="Default: now.")] = None,
) -> UsageReport:
    if credentials is None:
        raise PlatformError(
            "INVALID_PRODUCT_CREDENTIAL", "Send the product's signed assertion.", status=401
        )
    try:
        product = await central_auth(request).product(credentials.credentials)
    except AuthenticationError as exc:
        raise auth_error(exc) from exc
    start, end = time_range(since, until)
    lines = await store.report(
        request.app.state.session_factory, group_by, start, end, product=product
    )
    return to_report(group_by, start, end, product, lines)
