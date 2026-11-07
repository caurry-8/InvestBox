"""把各维度取值组装成一个 `ScreeningTarget`（Phase 2B-4A / 2B-4B）。

```text
DailyQuote[] ──→ compute_technical_metrics ──→ TechnicalMetrics ─┐
                                                                  │
FinancialMetrics ────────────────────────────────────────────────┤
                                                                  ├─→ ScreeningTarget
ValuationMetrics ────────────────────────────────────────────────┤
                                                                  │
MarketMetrics ───────────────────────────────────────────────────┘
```

**为什么单独一个模块。** 股票池层（`app/screening/universes/`）需要同时拿到
技术 / 财务 / 估值 / 行情四路取值，但它**不应该** import `app.indicators` ——
指标算法的唯一来源是 `app.indicators`，接线只允许出现在适配层。
把组合动作固定在这一个地方，股票池就只需要搬数据：

| 谁 | 负责 |
| --- | --- |
| `technical_adapter` | `DailyQuote[]` → 技术取值（调用指标引擎） |
| `financial_adapter` | `FinancialMetrics` → 财务取值（纯映射） |
| `valuation_adapter` | `ValuationMetrics` → 估值取值（纯映射） |
| `market_adapter` | `MarketMetrics` → 当日行情取值（纯映射） |
| **本模块** | 把四者装进同一个 `ScreeningTarget` |

本模块不做计算、不做条件判断、不读配置、不访问网络。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from types import MappingProxyType
from typing import NamedTuple

from app.domain.financial import FinancialMetrics
from app.domain.market import MarketMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.domain.valuation import ValuationMetrics
from app.screening.domain.rules import Condition
from app.screening.financial_adapter import financial_values
from app.screening.market_adapter import market_values
from app.screening.models import ScreeningTarget
from app.screening.technical_adapter import build_technical_target
from app.screening.valuation_adapter import valuation_values

__all__ = [
    "TargetInput",
    "build_target",
    "build_targets",
]


class TargetInput(NamedTuple):
    """一只标的的静态信息 + 它在各维度上的原始数据。

    四个维度里任何一个为 `None` 都表示「数据源没有这只标的的这一路数据」，
    与「有记录但字段缺失」是两件事：前者是命名空间整个为空，
    后者只是个别字段没有值。
    """

    stock: Stock
    #: 日线行情；为空表示没有行情，技术条件一律判定为不满足
    quotes: Sequence[DailyQuote] = ()
    #: 某个报告期的财务数据；None 表示数据源没有这只标的的财务数据
    financials: FinancialMetrics | None = None
    #: 某个交易日的估值数据；None 表示数据源没有这只标的的估值数据
    valuations: ValuationMetrics | None = None
    #: 某个交易日的当日行情指标；None 表示数据源没有这只标的的行情指标
    market: MarketMetrics | None = None
    #: 仅 NXX 使用完整有效历史；quotes 保持其他技术指标原有的尾部读取范围
    nxx_history: Sequence[DailyQuote] | None = None


def build_target(
    stock: Stock,
    *,
    quotes: Sequence[DailyQuote] = (),
    financials: FinancialMetrics | None = None,
    valuations: ValuationMetrics | None = None,
    markets: MarketMetrics | None = None,
    technical_conditions: tuple[Condition, ...] | None = None,
    nxx_history: Sequence[DailyQuote] | None = None,
) -> ScreeningTarget:
    """组合出完整的筛选标的。

    四个维度都可以缺：缺哪一维就只是哪一维的条件不满足，**不抛异常**，
    也**不把缺失当成 0** —— 缺失就保持缺失，由执行器统一按
    「不满足且 `actual` 为 null」处理。
    """
    target = build_technical_target(
        stock, quotes, conditions=technical_conditions, nxx_history=nxx_history,
    )

    financial_payload = financial_values(financials)
    valuation_payload = valuation_values(valuations)
    market_payload = market_values(markets)

    if not financial_payload and not valuation_payload and not market_payload:
        # 三个非技术维度都为空：保持 target 上原来的空命名空间，
        # 避免无谓地复制一份空 MappingProxyType
        return target

    return ScreeningTarget(
        symbol=target.symbol,
        name=target.name,
        market=target.market,
        exchange=target.exchange,
        financial=MappingProxyType(financial_payload) if financial_payload else target.financial,
        valuation=MappingProxyType(valuation_payload) if valuation_payload else target.valuation,
        market_data=MappingProxyType(market_payload) if market_payload else target.market_data,
        technical=target.technical,
    )


def build_targets(
    inputs: Iterable[TargetInput], *, technical_conditions: tuple[Condition, ...] | None = None,
) -> list[ScreeningTarget]:
    """批量组合（顺序与输入一致）。"""
    return [
        build_target(
            item.stock,
            quotes=item.quotes,
            financials=item.financials,
            valuations=item.valuations,
            markets=item.market,
            technical_conditions=technical_conditions,
            nxx_history=item.nxx_history,
        )
        for item in inputs
    ]
