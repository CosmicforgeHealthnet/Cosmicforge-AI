"""Liveness and readiness endpoints.

Readiness grows with the platform: database, Valkey and model-route availability
checks are added as those components are built (weeks 1–2).
"""

from fastapi import APIRouter

from cosmicforge_ai.shared.config.settings import get_settings

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    settings = get_settings()
    return {"status": "ok", "service": settings.app_name, "version": settings.app_version}


@router.get("/ready")
async def ready() -> dict[str, object]:
    checks: dict[str, str] = {}
    return {
        "status": "ok" if all(v == "ok" for v in checks.values()) else "degraded",
        "checks": checks,
    }
