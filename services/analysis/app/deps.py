"""依赖装配。

根据配置创建数据源 Provider 与仓库，并向路由层暴露取用入口。
所有依赖都通过这里集中构造，便于在测试中替换成假数据源。
"""

from __future__ import annotations

from fastapi import Request

from app.config import Settings, StockProviderName
from app.datasource.base import StockProvider
from app.datasource.financial_provider import FinancialProvider
from app.datasource.local import LocalSeedProvider
from app.datasource.local_financials import LocalSeedFinancialProvider
from app.datasource.local_market import LocalSeedMarketProvider
from app.datasource.local_quotes import LocalSeedQuoteProvider
from app.datasource.local_valuations import LocalSeedValuationProvider
from app.datasource.market_provider import MarketProvider
from app.datasource.quote_provider import QuoteProvider
from app.datasource.tushare import TushareProvider
from app.datasource.tushare_financials import TushareFinancialProvider
from app.datasource.tushare_market import TushareMarketProvider
from app.datasource.tushare_quotes import TushareDailyQuoteProvider
from app.datasource.tushare_valuations import TushareValuationProvider
from app.datasource.valuation_provider import ValuationProvider
from app.repository import StockRepository
from app.screening.parser.base import ScreeningParser
from app.screening.parser.llm import LLMScreeningParser
from app.screening.parser.llm_transport import OpenAICompatibleTransport
from app.screening.parser.mock import MockScreeningParser

REPOSITORY_STATE_KEY = "stock_repository"
SCREENING_PARSER_STATE_KEY = "screening_parser"
QUOTE_PROVIDER_STATE_KEY = "quote_provider"
FINANCIAL_PROVIDER_STATE_KEY = "financial_provider"
VALUATION_PROVIDER_STATE_KEY = "valuation_provider"
MARKET_PROVIDER_STATE_KEY = "market_provider"


def create_screening_parser(settings: Settings) -> ScreeningParser:
    """按配置创建自然语言 → 筛选规则 的解析器。

    | `SCREENING_PARSER` | 实现 | 说明 |
    | --- | --- | --- |
    | `mock`（默认） | `MockScreeningParser` | 确定性词表，无外部依赖 |
    | `llm` | `LLMScreeningParser` | 调用 OpenAI 兼容模型服务 |

    默认仍是 `mock`：没有配置 LLM 的环境完全不受影响。
    选了 `llm` 但没配 `LLM_API_KEY` 时**不会退回 mock** ——
    那会让调用方误以为拿到的是模型结果；改为在 `/screening/parse` 上返回
    一个可诊断的 `LLM_NOT_CONFIGURED`。
    """
    if settings.screening_parser == "llm":
        return LLMScreeningParser(
            OpenAICompatibleTransport(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                model=settings.llm_model,
                timeout=settings.llm_timeout,
            )
        )
    return MockScreeningParser()


def create_provider(name: StockProviderName, settings: Settings) -> StockProvider:
    """按名称创建股票基础信息数据源。"""
    if name == "tushare":
        return TushareProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedProvider()


def create_repository(settings: Settings) -> StockRepository:
    """按配置创建股票仓库，包含可选的降级数据源。"""
    provider = create_provider(settings.stock_provider, settings)
    fallback_name = settings.fallback_provider
    fallback = create_provider(fallback_name, settings) if fallback_name else None
    return StockRepository(provider, fallback)


def create_quote_provider(settings: Settings) -> QuoteProvider:
    """按配置创建日线行情数据源。

    行情数据源跟随 `stock_provider`，避免出现「股票列表来自 Tushare、
    行情来自本地样本」这种半真半假的组合。

    与 `create_repository` 不同，这里**不装配降级数据源**：
    真实行情不可用时返回 503，绝不回落到样本行情（那等于伪造行情）。
    """
    if settings.stock_provider == "tushare":
        return TushareDailyQuoteProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedQuoteProvider()


def create_financial_provider(settings: Settings) -> FinancialProvider:
    """按配置创建财务数据源。

    与行情一致，数据源跟随 `stock_provider`，避免出现
    「股票列表来自 Tushare、财务来自本地样本」这种半真半假的组合；
    同样**不装配降级数据源** —— 真实财务拿不到时宁可 503，
    也不回落到样本报表。
    """
    if settings.stock_provider == "tushare":
        return TushareFinancialProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedFinancialProvider()


def create_valuation_provider(settings: Settings) -> ValuationProvider:
    """按配置创建估值数据源。

    与行情 / 财务一致，数据源跟随 `stock_provider`：
    避免出现「股票列表来自 Tushare、估值来自本地样本」这种半真半假的组合。
    同样**不装配降级数据源** —— 真实估值拿不到时宁可 503，
    也不回落到样本估值。
    """
    if settings.stock_provider == "tushare":
        return TushareValuationProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedValuationProvider()


def create_market_provider(settings: Settings) -> MarketProvider:
    """按配置创建当日行情指标数据源（涨跌幅 / 换手率 / 量比）。

    与行情 / 财务 / 估值一致，数据源跟随 `stock_provider`：
    避免出现「股票列表来自 Tushare、行情指标来自本地样本」这种半真半假的组合。
    同样**不装配降级数据源** —— 真实行情指标拿不到时宁可 503，
    也不回落到样本数据。
    """
    if settings.stock_provider == "tushare":
        return TushareMarketProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedMarketProvider()


def get_repository(request: Request) -> StockRepository:
    """从应用状态取出股票仓库（由 lifespan 装载）。"""
    repository = getattr(request.app.state, REPOSITORY_STATE_KEY, None)
    if not isinstance(repository, StockRepository):
        raise RuntimeError("股票仓库尚未初始化，请检查应用 lifespan 是否执行。")
    return repository


def get_quote_provider(request: Request) -> QuoteProvider:
    """从应用状态取出行情数据源（由 lifespan 装配）。"""
    provider = getattr(request.app.state, QUOTE_PROVIDER_STATE_KEY, None)
    if not isinstance(provider, QuoteProvider):
        raise RuntimeError("行情数据源尚未初始化，请检查应用 lifespan 是否执行。")
    return provider


def get_financial_provider(request: Request) -> FinancialProvider:
    """从应用状态取出财务数据源（由 lifespan 装配）。"""
    provider = getattr(request.app.state, FINANCIAL_PROVIDER_STATE_KEY, None)
    if not isinstance(provider, FinancialProvider):
        raise RuntimeError("财务数据源尚未初始化，请检查应用 lifespan 是否执行。")
    return provider


def get_valuation_provider(request: Request) -> ValuationProvider:
    """从应用状态取出估值数据源（由 lifespan 装配）。"""
    provider = getattr(request.app.state, VALUATION_PROVIDER_STATE_KEY, None)
    if not isinstance(provider, ValuationProvider):
        raise RuntimeError("估值数据源尚未初始化，请检查应用 lifespan 是否执行。")
    return provider


def get_market_provider(request: Request) -> MarketProvider:
    """从应用状态取出当日行情指标数据源（由 lifespan 装配）。"""
    provider = getattr(request.app.state, MARKET_PROVIDER_STATE_KEY, None)
    if not isinstance(provider, MarketProvider):
        raise RuntimeError("行情指标数据源尚未初始化，请检查应用 lifespan 是否执行。")
    return provider
