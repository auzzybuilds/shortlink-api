import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.deps import get_app_settings
from app.errors import error_payload, request_id_for
from app.schemas import HealthOut

logger = logging.getLogger("shortlink.health")
router = APIRouter(tags=["health"])


@router.get("/", include_in_schema=False)
async def index(settings: Annotated[Settings, Depends(get_app_settings)]) -> dict[str, str]:
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "docs": "/docs",
        "health": "/healthz",
    }


@router.get("/healthz", response_model=HealthOut)
async def healthz(settings: Annotated[Settings, Depends(get_app_settings)]) -> HealthOut:
    return HealthOut(status="ok", service=settings.app_name, version=settings.app_version)


@router.get("/readyz", include_in_schema=False, response_model=None)
async def readyz(request: Request) -> Any:
    try:
        async with request.app.state.pool.connection(timeout=2.0) as conn:
            await conn.execute("SELECT 1")
    except Exception:
        logger.warning("readiness_check_failed", exc_info=True)
        return JSONResponse(
            status_code=503,
            content=error_payload(request_id_for(request), "not_ready", "Service is not ready."),
        )
    return {"status": "ready"}
