"""Liveness and readiness endpoints.

Readiness grows with the platform: model-route availability is added when that
component is built (weeks 1–2).
"""

from fastapi import APIRouter, Request, Response, status

from cosmicforge_ai.observability.health import check_dependencies
from cosmicforge_ai.shared.config.settings import get_settings

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    settings = get_settings()
    return {"status": "ok", "service": settings.app_name, "version": settings.app_version}


@router.get("/ready")
async def ready(request: Request, response: Response) -> dict[str, object]:
    """503 until the database and Valkey both answer."""
    results = await check_dependencies(request.app.state.engine, request.app.state.valkey)
    ok = all(results.values())
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ok" if ok else "degraded",
        "checks": {name: "ok" if passed else "unavailable" for name, passed in results.items()},
    }
