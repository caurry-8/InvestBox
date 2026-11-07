"""依赖装配。

根据配置创建数据源 Provider 与仓库，并向路由层暴露取用入口。
所有依赖都通过这里集中构造，便于在测试中替换成假数据源。

`stock_provider` 三种取值对应的 Provider：

| `stock_provider` | 筛选引擎读取 | 说明 |
| --- | --- | --- |
| `local`（默认） | `LocalSeedProvider` + `LocalSeed*` 系列 | 本地样本，开发 / 单测 |
| `sqlite`（推荐生产） | `SqliteStockProvider` + `Sqlite*` 系列 | 本地 SQLite 缓存 |
| `tushare`（已废弃） | `TushareProvider` + `Tushare*` 系列 | 旧版本行为，保留兼容 |

新增 `data_source="sqlite"` 后，**筛选请求不再直接依赖 Tushare 网络请求**，
Tushare 仅在 `app.sync` 子系统中作为数据来源被使用。
"""

from __future__ import annotations

import os
from pathlib import Path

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
from app.datasource.sqlite import (
    SqliteFinancialProvider,
    SqliteMarketProvider,
    SqliteQuoteProvider,
    SqliteStockProvider,
    SqliteValuationProvider,
)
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
from app.storage.connection import Database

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


def _resolve_database(settings: Settings) -> Database:
    """根据 `settings.sqlite_path` 或环境变量构造 `Database`。"""
    if settings.sqlite_path:
        return Database(
            path=Path(settings.sqlite_path).expanduser().resolve(),
            read_only=settings.sqlite_read_only,
        )
    env = os.environ.get("INVESTBOX_DB_PATH", "").strip()
    if env:
        return Database(path=Path(env).expanduser().resolve(), read_only=settings.sqlite_read_only)
    return Database(read_only=settings.sqlite_read_only)


def create_provider(name: StockProviderName, settings: Settings) -> StockProvider:
    """按名称创建股票基础信息数据源。

    - `local` → 本地样本
    - `sqlite` → 本地 SQLite（**生产推荐**，需先跑 sync）
    - `tushare` → 已废弃；保留用于单测 Tushare 直连场景
    """
    if name == "sqlite":
        return SqliteStockProvider(_resolve_database(settings))
    if name == "tushare":
        return TushareProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedProvider()


def create_repository(settings: Settings) -> StockRepository:
    """按配置创建股票仓库，包含可选的降级数据源。

    `sqlite` 模式下**不装配降级** —— SQLite 是缓存，"降级到缓存"没有意义；
    `tushare` 模式下保留旧的 local 降级行为（向后兼容旧测试 / 旧配置）。
    """
    provider = create_provider(settings.stock_provider, settings)
    fallback_name = settings.fallback_provider
    fallback = create_provider(fallback_name, settings) if fallback_name else None
    return StockRepository(provider, fallback)


def create_quote_provider(settings: Settings) -> QuoteProvider:
    """按配置创建日线行情数据源。

    行情数据源**严格跟随 `stock_provider`**：
    - `local` → 本地样本行情（开发 / 单测）
    - `sqlite` → 本地 SQLite 行情（生产推荐）
    - `tushare` → Tushare 直连（已废弃）

    三种模式都不做"行情源额外降级" —— 真实行情不可用时返回 503，绝不回落到样本。
    """
    if settings.stock_provider == "sqlite":
        return SqliteQuoteProvider(_resolve_database(settings))
    if settings.stock_provider == "tushare":
        return TushareDailyQuoteProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedQuoteProvider()


def create_financial_provider(settings: Settings) -> FinancialProvider:
    """按配置创建财务数据源。"""
    if settings.stock_provider == "sqlite":
        return SqliteFinancialProvider(_resolve_database(settings))
    if settings.stock_provider == "tushare":
        return TushareFinancialProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedFinancialProvider()


def create_valuation_provider(settings: Settings) -> ValuationProvider:
    """按配置创建估值数据源。"""
    if settings.stock_provider == "sqlite":
        return SqliteValuationProvider(_resolve_database(settings))
    if settings.stock_provider == "tushare":
        return TushareValuationProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedValuationProvider()


def create_market_provider(settings: Settings) -> MarketProvider:
    """按配置创建当日行情指标数据源（涨跌幅 / 换手率 / 量比）。"""
    if settings.stock_provider == "sqlite":
        return SqliteMarketProvider(_resolve_database(settings))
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
