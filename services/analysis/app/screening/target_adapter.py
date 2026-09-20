"""把各维度取值组装成一个 `ScreeningTarget`（Phase 2B-4A）。

```text
DailyQuote[] ──→ compute_technical_metrics ──→ TechnicalMetrics ─┐
                                                                  ├─→ ScreeningTarget
FinancialMetrics ────────────────────────────────────────────────┘
```

**为什么单独一个模块。** 股票池层（`app/screening/universes/`）需要同时拿到
技术取值与财务取值，但它**不应该** import `app.indicators` ——
指标算法的唯一来源是 `app.indicators`，接线只允许出现在适配层。
把组合动作固定在这一个地方，股票池就只需要搬数据：

| 谁 | 负责 |
| --- | --- |
| `technical_adapter` | `DailyQuote[]` → 技术取值（调用指标引擎） |
| `financial_adapter` | `FinancialMetrics` → 财务取值（纯映射） |
| **本模块** | 把两者装进同一个 `ScreeningTarget` |

本模块不做计算、不做条件判断、不读配置、不访问网络。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from types import MappingProxyType
from typing import NamedTuple

from app.domain.financial import FinancialMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.screening.financial_adapter import financial_values
from app.screening.models import ScreeningTarget
from app.screening.technical_adapter import build_technical_target

__all__ = [
    "TargetInput",
    "build_target",
    "build_targets",
]


class TargetInput(NamedTuple):
    """一只标的的静态信息 + 它在各维度上的原始数据。

    `financials` 为 `None` 表示「数据源没有这只标的的财务数据」，
    与「有记录但字段缺失」是两件事：前者命名空间整个为空，
    后者只是个别字段没有值。
    """

    stock: Stock
    #: 日线行情；为空表示没有行情，技术条件一律判定为不满足
    quotes: Sequence[DailyQuote] = ()
    #: 某个报告期的财务数据；None 表示数据源没有这只标的的财务数据
    financials: FinancialMetrics | None = None


def build_target(
    stock: Stock,
    *,
    quotes: Sequence[DailyQuote] = (),
    financials: FinancialMetrics | None = None,
) -> ScreeningTarget:
    """组合出完整的筛选标的。

    两个维度都可以缺：缺技术就只是技术条件不满足，缺财务就只是财务条件不满足。
    本函数**不抛异常**，也**不把缺失当成 0** —— 缺失就保持缺失，
    由执行器统一按「不满足且 `actual` 为 null」处理。
    """
    target = build_technical_target(stock, quotes)

    values = financial_values(financials)
    if not values:
        # 没有财务数据时保持空命名空间：`value_of` 对每个财务字段都返回 None，
        # 与「写满 None」完全等价，但不必分配一个字典
        return target

    return ScreeningTarget(
        symbol=target.symbol,
        name=target.name,
        market=target.market,
        exchange=target.exchange,
        financial=MappingProxyType(values),
        valuation=target.valuation,
        technical=target.technical,
    )


def build_targets(inputs: Iterable[TargetInput]) -> list[ScreeningTarget]:
    """批量组合（顺序与输入一致）。"""
    return [
        build_target(item.stock, quotes=item.quotes, financials=item.financials) for item in inputs
    ]
