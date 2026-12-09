"""Liveness and readiness endpoints.

Readiness covers the database and Valkey. Model routes are not part of it: the
API stays ready while a model provider is down (failover handles that).
"""

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from cosmicforge_ai.observability.health import check_dependencies
from cosmicforge_ai.shared.config.settings import get_settings

router = APIRouter(prefix="/health", tags=["health"])


class Liveness(BaseModel):
    status: str
    service: str
    version: str


class Readiness(BaseModel):
    status: str  # "ok" or "degraded"
    checks: dict[str, str]  # dependency -> "ok" or "unavailable"


@router.get(
    "/live",
    summary="Is the API process running?",
    operation_id="health_live",
    response_model=Liveness,
)
async def live() -> Liveness:
    settings = get_settings()
    return Liveness(status="ok", service=settings.app_name, version=settings.app_version)


@router.get(
    "/ready",
    summary="Can the API serve requests?",
    operation_id="health_ready",
    response_model=Readiness,
    responses={503: {"model": Readiness, "description": "The database or Valkey is down."}},
)
async def ready(request: Request, response: Response) -> Readiness:
    """`200` when the database and Valkey both answer, otherwise `503` with each check."""
    results = await check_dependencies(request.app.state.engine, request.app.state.valkey)
    ok = all(results.values())
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Readiness(
        status="ok" if ok else "degraded",
        checks={name: "ok" if passed else "unavailable" for name, passed in results.items()},
    )
