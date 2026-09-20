"""筛选股票池（Phase 2B-3）。

当前提供两个股票池，能力互不重叠 —— 这不是巧合，而是现状的如实反映：

| 股票池 | 数据来源 | 能力 | 说明 |
| --- | --- | --- | --- |
| `mock` | 本地模拟指标文件 | 财务、估值 | 回归测试用；**没有行情**，算不出技术指标 |
| `a_share` | 股票列表 + 日线行情 | 技术 | 真实链路；**没有真实财务数据**，财务条件会被明确拒绝 |

需要「技术条件」用 `a_share`，需要「财务条件」用 `mock`。
两者都不可用的字段（支撑位 / 压力位）在校验阶段就会被 `UNSUPPORTED_CONDITION` 拦下。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.config import Settings
from app.datasource.quote_provider import QuoteProvider
from app.repository import StockRepository
from app.screening.universes.a_share import AShareUniverseProvider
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
    "universe_capabilities",
    "universe_names",
]

#: 股票池名称 -> 实现类。
#: 新增股票池只需要在这里登记一个实现，路由与执行器都不用改。
UNIVERSE_PROVIDERS: Mapping[str, type[ScreeningUniverseProvider]] = MappingProxyType(
    {
        MockUniverseProvider.name: MockUniverseProvider,
        AShareUniverseProvider.name: AShareUniverseProvider,
    }
)


def universe_names() -> tuple[str, ...]:
    """全部可用股票池名称。"""
    return tuple(UNIVERSE_PROVIDERS)


def universe_capabilities(name: str) -> frozenset[UniverseCapability] | None:
    """查询某个股票池的能力；未知股票池返回 None。

    刻意做成**静态查询**：能力闸门必须在拉取行情**之前**执行，
    否则一个注定无法执行的规则会先白白请求上千只标的的行情。
    """
    provider = UNIVERSE_PROVIDERS.get(name)
    return None if provider is None else provider.capabilities


def create_universe_provider(
    name: str,
    *,
    settings: Settings,
    repository: StockRepository,
    quote_provider: QuoteProvider,
) -> ScreeningUniverseProvider:
    """按名称创建股票池实现。

    未知名称抛出 `KeyError`；调用方应当**先**用 `universe_names()` 校验并给出
    明确的 400，而不是等构造失败。
    """
    provider = UNIVERSE_PROVIDERS[name]
    if provider is AShareUniverseProvider:
        return AShareUniverseProvider(
            repository,
            quote_provider,
            quote_days=settings.screening_quote_days,
            failure_threshold=settings.screening_quote_failure_threshold,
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
