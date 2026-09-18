"""InvestBox 分析服务入口。

Phase 0 只提供服务骨架与健康检查，
不包含任何股票数据接入、指标计算或选股逻辑。
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routers import health

SERVICE_VERSION = "0.1.0"


def create_app() -> FastAPI:
    """装配 FastAPI 应用，便于测试时独立构造实例。"""
    settings = get_settings()

    app = FastAPI(
        title="InvestBox Analysis Service",
        description="InvestBox 分析引擎骨架（Phase 0）",
        version=SERVICE_VERSION,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.analysis_cors_origin],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)

    @app.get("/", tags=["meta"], summary="服务信息")
    async def root() -> dict[str, object]:
        return {
            "name": "InvestBox",
            "phase": "phase-0",
            "service": "analysis",
            "version": SERVICE_VERSION,
            "endpoints": ["/health", "/docs"],
        }

    return app


app = create_app()
