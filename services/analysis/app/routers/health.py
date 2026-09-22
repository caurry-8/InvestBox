"""健康检查路由。"""

from datetime import datetime

from fastapi import APIRouter

from app._compat import UTC
from app.config import get_settings

router = APIRouter(tags=["health"])

SERVICE_NAME = "analysis"
SERVICE_VERSION = "0.1.0"


@router.get("/health", summary="健康检查")
async def health() -> dict[str, object]:
    """存活检查。

    返回结构与 `@investbox/shared` 中的 `HealthReport` 保持一致，
    便于前端用同一套逻辑展示各服务状态。
    """
    settings = get_settings()

    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "version": SERVICE_VERSION,
        "timestamp": datetime.now(UTC).isoformat(),
        "environment": settings.app_env,
    }
