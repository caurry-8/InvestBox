"""InvestBox 分析服务入口。

Phase 1：A 股股票基础信息与确定性搜索。
Phase 2A：确定性筛选引擎（Screening DSL + 校验 + 执行 + 自然语言解析接口）。

不包含行情、财务数据库、技术指标计算、综合评分、真实 LLM 等后续阶段能力。
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.deps import (
    REPOSITORY_STATE_KEY,
    SCREENING_PARSER_STATE_KEY,
    create_repository,
    create_screening_parser,
)
from app.errors import register_error_handlers
from app.repository import StockRepository
from app.routers import health, screening, stocks

SERVICE_VERSION = "0.1.0"
SERVICE_PHASE = "phase-2a"


def create_app(repository: StockRepository | None = None) -> FastAPI:
    """装配 FastAPI 应用。

    `repository` 用于测试时注入自定义数据源；传入时仍会走完整的装载流程，
    以便覆盖数据源降级等行为。生产路径由 `create_repository` 按配置构造。
    """
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_repository = repository or create_repository(settings)
        await active_repository.load()
        setattr(app.state, REPOSITORY_STATE_KEY, active_repository)
        setattr(app.state, SCREENING_PARSER_STATE_KEY, create_screening_parser())
        yield

    app = FastAPI(
        title="InvestBox Analysis Service",
        description="InvestBox 分析引擎：A 股股票基础信息、搜索与确定性筛选",
        version=SERVICE_VERSION,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.analysis_cors_origin],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_error_handlers(app)

    app.include_router(health.router)
    app.include_router(stocks.router)
    app.include_router(screening.router)

    @app.get("/", tags=["meta"], summary="服务信息")
    async def root() -> dict[str, object]:
        return {
            "name": "InvestBox",
            "phase": SERVICE_PHASE,
            "service": "analysis",
            "version": SERVICE_VERSION,
            "endpoints": [
                "/health",
                "/stocks/search",
                "/stocks/{symbol}",
                "/screening/fields",
                "/screening/validate",
                "/screening/run",
                "/screening/parse",
                "/docs",
            ],
        }

    return app


app = create_app()
