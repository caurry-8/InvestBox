"""InvestBox 分析服务入口。

Phase 1：A 股股票基础信息与确定性搜索。
Phase 2A：确定性筛选引擎（Screening DSL + 校验 + 执行 + 自然语言解析接口）。
Phase 2B-1：A 股日线行情数据层（可替换的 QuoteProvider + 日线行情接口）。
Phase 2B-2A：纯技术指标计算层（MA / MACD / RSI / 成交量）。
Phase 2B-3：A 股行情进入筛选股票池（`universe=a_share` 可执行技术条件）。
Phase 2B-4A：A 股财务数据层（FinancialProvider + FinancialMetrics），
`universe=a_share` 同时具备技术能力与财务能力。
Phase 2B-4B：A 股估值数据层（ValuationProvider + ValuationMetrics），
`universe=a_share` 同时具备技术 / 财务 / 估值三路能力。
Phase 2B-5：Screening 全链路验收与稳定化（DSL 全面回归 / 三维按需取数 /
缺失值与异常值 / 数据源失败与熔断 / API 契约 / 业务级回归）。
Phase 3.1：LLM Screening Parser —— 自然语言 → Screening DSL → Validator。
默认仍为 mock；`SCREENING_PARSER=llm` 时改走 OpenAI 兼容模型服务。
LLM **只做翻译**：不参与筛选计算、不接触股票池、不产生推荐或买卖建议。
Phase 3.2：把上面那条链路接成用户闭环 —— 前端「解析 → 展示条件 → 用户确认
→ 执行 → 结果」。解析与执行是两个明确步骤，**不确认就不执行**。
Phase 4.1：单股研究页 —— `GET /stocks/{symbol}/research` 把已有的
行情 / 技术指标 / 财务 / 估值装配成一页，并逐域标注数据可用性。
只装配不新增计算：指标仍由 `app.indicators` 算出，财务 / 估值仍走各自 Provider。
Phase 4.2：把 `/screening` 做成核心产品页（前端展示层改造）。
后端**未做任何改动** —— 本阶段只把已有的 parse / run 结果重新组织成
「条件卡片 + 命中表 + 数据覆盖情况」，并补齐空结果等状态。
Phase Real Data V1：全 A 股真实数据底座。
- 新增 `app.storage`（SQLite schema / 连接 / Repository）与 `app.sync`（orchestrator
  + 6 类同步 + CLI），由 `python -m app.sync.cli bootstrap` 把 Tushare 真实数据
  落到本地 SQLite；
- 新增 `app.datasource.sqlite`（5 个 SQLite-backed Provider），生产配置
  `STOCK_PROVIDER=sqlite` 时筛选引擎直接读 SQLite，**不再实时调 Tushare**；
- 新增 `GET /data/status` 暴露本地同步状态，前端展示在首页 / /screening 顶部。

不包含：复权处理、股票评分、买卖建议、AI 研究结论等后续阶段能力。
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.datasource.financial_provider import FinancialProvider
from app.datasource.market_provider import MarketProvider
from app.datasource.quote_provider import QuoteProvider
from app.datasource.valuation_provider import ValuationProvider
from app.deps import (
    FINANCIAL_PROVIDER_STATE_KEY,
    MARKET_PROVIDER_STATE_KEY,
    QUOTE_PROVIDER_STATE_KEY,
    REPOSITORY_STATE_KEY,
    SCREENING_PARSER_STATE_KEY,
    VALUATION_PROVIDER_STATE_KEY,
    create_financial_provider,
    create_market_provider,
    create_quote_provider,
    create_repository,
    create_screening_parser,
    create_valuation_provider,
)
from app.errors import register_error_handlers
from app.repository import StockRepository
from app.routers import data, health, screening, stocks
from app.screening.parser.base import ScreeningParser

SERVICE_VERSION = "0.1.0"
SERVICE_PHASE = "phase-real-data-v1"


def create_app(
    repository: StockRepository | None = None,
    quote_provider: QuoteProvider | None = None,
    financial_provider: FinancialProvider | None = None,
    valuation_provider: ValuationProvider | None = None,
    market_provider: MarketProvider | None = None,
    screening_parser: ScreeningParser | None = None,
) -> FastAPI:
    """装配 FastAPI 应用。

    `repository` / `quote_provider` / `financial_provider` / `valuation_provider` /
    `market_provider` / `screening_parser` 用于测试时注入自定义实现；
    传入时仍会走完整的装载流程，以便覆盖数据源降级等行为。
    生产路径由 `create_repository` / `create_quote_provider` /
    `create_financial_provider` / `create_valuation_provider` /
    `create_market_provider` / `create_screening_parser` 按配置构造。
    """
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_repository = repository or create_repository(settings)
        await active_repository.load()
        setattr(app.state, REPOSITORY_STATE_KEY, active_repository)
        setattr(
            app.state,
            SCREENING_PARSER_STATE_KEY,
            screening_parser or create_screening_parser(settings),
        )
        # 行情 / 行情指标 / 财务 / 估值都**不做启动期全量装载**：
        # 按代码按需拉取，全市场 5000+ 标的的日线行情与报表不可能
        # （也不应该）在启动时载入内存。
        setattr(
            app.state,
            QUOTE_PROVIDER_STATE_KEY,
            quote_provider or create_quote_provider(settings),
        )
        setattr(
            app.state,
            MARKET_PROVIDER_STATE_KEY,
            market_provider or create_market_provider(settings),
        )
        setattr(
            app.state,
            FINANCIAL_PROVIDER_STATE_KEY,
            financial_provider or create_financial_provider(settings),
        )
        setattr(
            app.state,
            VALUATION_PROVIDER_STATE_KEY,
            valuation_provider or create_valuation_provider(settings),
        )
        yield

    app = FastAPI(
        title="InvestBox Analysis Service",
        description=(
            "InvestBox 分析引擎：A 股股票基础信息、搜索、单股研究、确定性筛选"
            "（技术 / 财务 / 估值 / 行情四路股票池）与日线行情"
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
    app.include_router(data.router)

    @app.get("/", tags=["meta"], summary="服务信息")
    async def root() -> dict[str, object]:
        return {
            "name": "InvestBox",
            "phase": SERVICE_PHASE,
            "service": "analysis",
            "version": SERVICE_VERSION,
            "endpoints": [
                "/health",
                "/data/status",
                "/stocks/search",
                "/stocks/{symbol}",
                "/stocks/{symbol}/daily",
                "/stocks/{symbol}/research",
                "/screening/fields",
                "/screening/validate",
                "/screening/run",
                "/screening/parse",
                "/docs",
            ],
        }

    return app


app = create_app()
