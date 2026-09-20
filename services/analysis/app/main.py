"""InvestBox 分析服务入口。

Phase 1：A 股股票基础信息与确定性搜索。
Phase 2A：确定性筛选引擎（Screening DSL + 校验 + 执行 + 自然语言解析接口）。
Phase 2B-1：A 股日线行情数据层（可替换的 QuoteProvider + 日线行情接口）。
Phase 2B-2A：纯技术指标计算层（MA / MACD / RSI / 成交量）。
Phase 2B-3：A 股行情进入筛选股票池（`universe=a_share` 可执行技术条件）。

不包含：真实财务数据层、复权处理、AI 解析、股票评分、买卖建议等后续阶段能力。
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.datasource.quote_provider import QuoteProvider
from app.deps import (
    QUOTE_PROVIDER_STATE_KEY,
    REPOSITORY_STATE_KEY,
    SCREENING_PARSER_STATE_KEY,
    create_quote_provider,
    create_repository,
    create_screening_parser,
)
from app.errors import register_error_handlers
from app.repository import StockRepository
from app.routers import health, screening, stocks

SERVICE_VERSION = "0.1.0"
SERVICE_PHASE = "phase-2b-3"


def create_app(
    repository: StockRepository | None = None,
    quote_provider: QuoteProvider | None = None,
) -> FastAPI:
    """装配 FastAPI 应用。

    `repository` / `quote_provider` 用于测试时注入自定义数据源；
    传入时仍会走完整的装载流程，以便覆盖数据源降级等行为。
    生产路径由 `create_repository` / `create_quote_provider` 按配置构造。
    """
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_repository = repository or create_repository(settings)
        await active_repository.load()
        setattr(app.state, REPOSITORY_STATE_KEY, active_repository)
        setattr(app.state, SCREENING_PARSER_STATE_KEY, create_screening_parser())
        # 行情不做启动期全量装载：按代码、按时间窗按需拉取，
        # 全市场 5000+ 标的的历史行情不可能（也不应该）在启动时载入内存。
        setattr(
            app.state,
            QUOTE_PROVIDER_STATE_KEY,
            quote_provider or create_quote_provider(settings),
        )
        yield

    app = FastAPI(
        title="InvestBox Analysis Service",
        description=(
            "InvestBox 分析引擎：A 股股票基础信息、搜索、确定性筛选（含技术指标股票池）与日线行情"
        ),
        version=SERVICE_VERSION,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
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
                "/stocks/{symbol}/daily",
                "/screening/fields",
                "/screening/validate",
                "/screening/run",
                "/screening/parse",
                "/docs",
            ],
        }

    return app


app = create_app()
