"""Liveness and readiness endpoints.

Readiness covers the database and Valkey; `/health/workers` covers the durable-workflow
workers. Model routes are not part of either: the
API stays ready while a model provider is down (failover handles that).
"""

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from cosmicforge_ai.observability.health import check_dependencies
from cosmicforge_ai.observability.health.workers import live_workers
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


class WorkerOut(BaseModel):
    worker_id: str
    workflow_version: str
    seconds_since_heartbeat: float


class WorkerReadiness(BaseModel):
    status: str  # "ok", "no_workers" or "inline"
    orchestrator: str
    workers: list[WorkerOut]


@router.get(
    "/workers",
    summary="Is a durable-workflow worker running?",
    operation_id="health_workers",
    response_model=WorkerReadiness,
    responses={503: {"model": WorkerReadiness, "description": "No worker has a fresh heartbeat."}},
)
async def workers(request: Request, response: Response) -> WorkerReadiness:
    """`200` when at least one worker wrote a heartbeat in the last 30 seconds, otherwise
    `503`. Confirmed actions wait for a worker, so monitoring alerts on this. With
    `ORCHESTRATOR=inline` (development only) there is no worker and this is always `200`."""
    settings = get_settings()
    if settings.orchestrator == "inline":
        return WorkerReadiness(status="inline", orchestrator="inline", workers=[])
    try:
        beats = await live_workers(request.app.state.valkey)
    except Exception:  # Valkey down: readiness already reports it
        beats = []
    if not beats:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return WorkerReadiness(
        status="ok" if beats else "no_workers",
        orchestrator=settings.orchestrator,
        workers=[
            WorkerOut(
                worker_id=b.worker_id,
                workflow_version=b.workflow_version,
                seconds_since_heartbeat=round(b.age_seconds, 1),
            )
            for b in beats
        ],
    )
