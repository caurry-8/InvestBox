"""筛选股票池（Phase 2B-3 起）。

当前提供两个股票池，能力**互补但都不完整** —— 这不是巧合，而是现状的如实反映：

| 股票池 | 数据来源 | 能力 | 说明 |
| --- | --- | --- | --- |
| `mock` | 本地模拟指标文件 | 财务、估值 | 回归测试用；**没有行情**，算不出技术指标 |
| `a_share` | 股票列表 + 行情 + 行情指标 + 估值 | 技术、估值、行情 | 真实链路；沪深、无财务 |

`a_share` 的两条口径都有明确原因（见 `a_share.SCREENING_EXCHANGES` /
`a_share.ASHARE_CAPABILITIES`）：北交所读取路径尚有代码前缀缺陷，暂不纳入；
当前 Tushare 账号没有 `fina_indicator` 权限、本地财务表恒为空，
声明财务能力只会给出「0 只符合」这种看起来像结论的假结果。

两个池子都没有的字段（支撑位 / 压力位）在校验阶段就会被 `UNSUPPORTED_CONDITION` 拦下。

`a_share` 按规则实际需要的能力取数（`required_capabilities`）：纯技术条件不会
去拉估值与行情指标，纯估值条件也不会去拉行情。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.config import Settings
from app.datasource.financial_provider import FinancialProvider
from app.datasource.market_provider import MarketProvider
from app.datasource.quote_provider import QuoteProvider
from app.datasource.valuation_provider import ValuationProvider
from app.indicators.family import FAMILY_FIELDS
from app.repository import StockRepository
from app.screening.domain.rules import Condition, field_reference_name
from app.screening.technical_adapter import required_quote_days
from app.screening.universes.a_share import AllAShareUniverseProvider, AShareUniverseProvider
from app.screening.universes.base import (
    DEFAULT_UNIVERSE,
    UNIVERSE_PROVIDER_NAMES,
    ScreeningUniverse,
    ScreeningUniverseProvider,
    TargetDataStatus,
    UniverseCapability,
    UniverseUnavailableError,
    classify_target,
    field_capability,
    missing_capabilities,
    required_capabilities,
)
from app.screening.universes.mock import MockUniverseProvider

__all__ = [
    "DEFAULT_UNIVERSE",
    "UNIVERSE_PROVIDERS",
    "UNIVERSE_PROVIDER_NAMES",
    "AShareUniverseProvider",
    "MockUniverseProvider",
    "ScreeningUniverse",
    "ScreeningUniverseProvider",
    "TargetDataStatus",
    "UniverseCapability",
    "UniverseUnavailableError",
    "classify_target",
    "create_universe_provider",
    "describe_universes",
    "field_capability",
    "missing_capabilities",
    "required_capabilities",
    "universe_capabilities",
    "universe_names",
]

#: 股票池名称 -> 实现类。
#: 新增股票池只需要在这里登记一个实现，路由与执行器都不用改。
UNIVERSE_PROVIDERS: Mapping[str, type[ScreeningUniverseProvider]] = MappingProxyType(
    {
        MockUniverseProvider.name: MockUniverseProvider,
        AShareUniverseProvider.name: AShareUniverseProvider,
        AllAShareUniverseProvider.name: AllAShareUniverseProvider,
    }
)


def universe_names() -> tuple[str, ...]:
    """全部可用股票池名称。"""
    return tuple(UNIVERSE_PROVIDERS)


def universe_capabilities(name: str) -> frozenset[UniverseCapability] | None:
    """查询某个股票池的能力；未知股票池返回 None。

    刻意做成**静态查询**：能力闸门必须在拉取数据**之前**执行，
    否则一个注定无法执行的规则会先白白请求上千只标的的行情与财务数据。
    """
    provider = UNIVERSE_PROVIDERS.get(name)
    return None if provider is None else provider.capabilities


def create_universe_provider(
    name: str,
    *,
    settings: Settings,
    repository: StockRepository,
    quote_provider: QuoteProvider,
    financial_provider: FinancialProvider,
    valuation_provider: ValuationProvider,
    market_provider: MarketProvider,
    technical_conditions: tuple[Condition, ...] | None = None,
) -> ScreeningUniverseProvider:
    """按名称创建股票池实现。

    未知名称抛出 `KeyError`；调用方应当**先**用 `universe_names()` 校验并给出
    明确的 400，而不是等构造失败。
    """
    provider = UNIVERSE_PROVIDERS[name]
    if issubclass(provider, AShareUniverseProvider):
        quote_days = settings.screening_quote_days
        if technical_conditions and any(
            condition.lookback_days is not None
            or condition.field in ("close", "ma120", "ma120_trend")
            or field_reference_name(condition.value) == "ma120"
            or condition.field in FAMILY_FIELDS
            or field_reference_name(condition.value) in FAMILY_FIELDS
            for condition in technical_conditions
        ):
            quote_days = required_quote_days(technical_conditions, quote_days)
        return provider(
            repository,
            quote_provider,
            financial_provider,
            valuation_provider,
            market_provider,
            quote_days=quote_days,
            technical_conditions=technical_conditions,
            quote_failure_threshold=settings.screening_quote_failure_threshold,
            financial_failure_threshold=settings.screening_financial_failure_threshold,
            valuation_failure_threshold=settings.screening_valuation_failure_threshold,
            market_failure_threshold=settings.screening_market_failure_threshold,
        )
    return provider()


def describe_universes() -> list[dict[str, object]]:
    """给 `/screening/fields` 用的股票池说明。"""
    return [
        {
            "name": name,
            "capabilities": sorted(capability.value for capability in provider.capabilities),
        }
        for name, provider in UNIVERSE_PROVIDERS.items()
    ]
