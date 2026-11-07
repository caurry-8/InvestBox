"""把行情数据接到筛选引擎上的适配层（Phase 2B-2B）。

```text
DailyQuote[]
    ↓  app.indicators.compute_technical_metrics
TechnicalMetrics
    ↓  本模块（字段映射，唯一的职责）
ScreeningTarget.technical
    ↓
ScreeningEngine   ← 只做「取值 → operator 判断」
```

**职责刻意只有一个：映射。**

- 指标算法唯一来源是 `app.indicators` —— 本模块不计算任何指标，
  执行器（`ScreeningEngine`）也不会自己去算 MA / EMA / MACD / RSI；
- 本模块也不做条件判断，不读配置、不访问网络、不落库。

取值语义（与 `TechnicalMetrics` 一致）：

| 情况 | 映射结果 | 筛选行为 |
| --- | --- | --- |
| 有值 | 数值 | 按 operator 做数值比较 |
| 状态字段 | 字符串（`rising` / `golden_cross` / …） | 按字符串比较 |
| 数据不足 | `None` | 该条件**不满足**，`actual` 为 `null` |
| 完全没有行情 | 字段全部缺失 | 同上（标的仍参与筛选，不会被悄悄丢掉） |
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import NamedTuple

from app._compat import StrEnum
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.indicators.family import EMA_HISTORY_BARS, FAMILY_FIELDS
from app.indicators.models import ConsecutiveWindow, CrossingWindow, TechnicalMetrics
from app.indicators.technical import compute_technical_metrics
from app.screening.domain.operators import CONSECUTIVE_OPERATORS
from app.screening.domain.rules import (
    Condition,
    consecutive_coverage_key,
    consecutive_value_key,
    event_coverage_key,
    event_value_key,
    field_reference_name,
    is_cross_event,
)
from app.screening.models import ScreeningTarget

__all__ = [
    "TECHNICAL_FIELD_SOURCES",
    "QuoteInput",
    "build_technical_target",
    "build_technical_targets",
    "technical_values",
]

#: 筛选字段名 -> `TechnicalMetrics` 上的属性名。
#: 目前两边同名，仍然显式写出来：这张表就是两个模块之间的**契约**，
#: 让「登记了字段却忘了接线」变成一眼可见的事，而不是靠命名巧合。
TECHNICAL_FIELD_SOURCES: Mapping[str, str] = MappingProxyType(
    {
        "close": "close",
        "ma5": "ma5",
        "ma10": "ma10",
        "ma20": "ma20",
        "ma60": "ma60",
        "ma120": "ma120",
        "nxx_decision": "nxx_decision",
        "nxx_bull": "nxx_bull",
        "bbi": "bbi",
        "expma12": "expma12",
        "expma50": "expma50",
        "ma120_trend": "ma120_trend",
        "ma20_trend": "ma20_trend",
        "ma60_trend": "ma60_trend",
        "macd_dif": "macd_dif",
        "macd_dea": "macd_dea",
        "macd": "macd",
        "macd_signal": "macd_signal",
        "rsi": "rsi",
        "volume": "volume",
        "volume_ma20": "volume_ma20",
    }
)

#: 没有技术取值时的空映射（不可变，可安全共享）
_EMPTY_TECHNICAL: Mapping[str, object] = MappingProxyType({})


class QuoteInput(NamedTuple):
    """一只标的的静态信息 + 它的行情序列。"""

    stock: Stock
    quotes: Sequence[DailyQuote]


def technical_values(metrics: TechnicalMetrics) -> dict[str, object]:
    """把 `TechnicalMetrics` 摊平成「筛选字段名 → 取值」。

    状态类字段（趋势、MACD 事件）转成字符串，数值字段保持 `float`，
    缺失值保持 `None`。执行器不对这里的结果做二次加工。
    """
    values: dict[str, object] = {}

    for field_name, attribute in TECHNICAL_FIELD_SOURCES.items():
        value = getattr(metrics, attribute)
        values[field_name] = value.value if isinstance(value, StrEnum) else value

    return values


def build_technical_target(
    stock: Stock,
    quotes: Sequence[DailyQuote],
    *, conditions: tuple[Condition, ...] | None = None,
    nxx_history: Sequence[DailyQuote] | None = None,
) -> ScreeningTarget:
    """由标的静态信息 + 行情序列构造一个带技术取值的筛选标的。

    - `quotes` 为空时**不报错**，而是构造一个没有技术取值的标的：
      它仍然参与筛选，只是所有技术条件都判定为不满足（`actual` 为 null）。
      这样一只标的没有行情不会让整轮筛选失败，也不会把它从股票池里悄悄删掉。
    - 只填技术取值，`financial` / `valuation` 留空 —— 本函数不管财务数据源，
      需要财务取值时由 `app.screening.target_adapter` 在组合时补上。
    """
    technical: Mapping[str, object] = _EMPTY_TECHNICAL
    if quotes:
        fields = None if conditions is None else frozenset(
            name for condition in conditions
            for name in (condition.field, field_reference_name(condition.value))
            if name is not None
        )
        windows = tuple({
            event_value_key(condition): CrossingWindow(
                left="macd_dif" if condition.field == "macd_signal" else condition.field,
                right="macd_dea" if condition.field == "macd_signal" else (
                    field_reference_name(condition.value) or ""
                ),
                direction=str(condition.value) if condition.field == "macd_signal" else (
                    condition.operator.value
                ),
                days=condition.lookback_days or 1,
                key=event_value_key(condition), coverage_key=event_coverage_key(condition),
            ) for condition in (conditions or ())
            if is_cross_event(condition) and (condition.lookback_days or 1) > 1
        }.values())
        states = tuple({
            consecutive_value_key(condition): ConsecutiveWindow(
                left=condition.field, right=field_reference_name(condition.value) or "",
                direction=condition.operator.value, days=condition.consecutive_days or 3,
                key=consecutive_value_key(condition),
                coverage_key=consecutive_coverage_key(condition),
            ) for condition in (conditions or ()) if condition.operator in CONSECUTIVE_OPERATORS
        }.values())
        metrics = compute_technical_metrics(
            quotes, required_fields=fields, crossing_windows=windows,
            consecutive_windows=states, nxx_history=nxx_history,
        )
        technical = MappingProxyType({
            **technical_values(metrics),
            **metrics.ma_crosses,
            "_trade_date": metrics.trade_date.isoformat(),
        })

    return ScreeningTarget(
        symbol=stock.symbol,
        name=stock.name,
        market=stock.market,
        exchange=stock.exchange,
        technical=technical,
    )


def required_quote_days(conditions: tuple[Condition, ...], seed_days: int) -> int:
    """MA 按周期及窗口取尾部；递推型 MACD/RSI 保留现有读取起点。"""
    days = 1
    for condition in conditions:
        names = (condition.field, field_reference_name(condition.value))
        for name in names:
            if not name:
                continue
            if name in FAMILY_FIELDS:
                days = max(days, (24 + ((condition.consecutive_days or 3) - 1
                                  if condition.operator in CONSECUTIVE_OPERATORS
                                  else (condition.lookback_days or 1)))
                           if name == "bbi" else EMA_HISTORY_BARS)
            elif name.startswith("macd") or name == "rsi":
                # 不缩短 EMA/Wilder 的种子历史；MACD 还须覆盖窗口最早日的前值。
                days = max(days, seed_days, 34 + (condition.lookback_days or 1))
            elif name in (
                "ma5", "ma10", "ma20", "ma60", "ma120",
                "ma20_trend", "ma60_trend", "ma120_trend",
            ):
                period = int(name[2:].split("_")[0])
                extra = (condition.lookback_days or 1) if is_cross_event(condition) else (
                    1 if name.endswith("_trend") else 0
                )
                days = max(days, period + extra)
            elif name == "volume_ma20":
                days = max(days, 20)
    return days


def build_technical_targets(inputs: Iterable[QuoteInput]) -> list[ScreeningTarget]:
    """批量构造筛选标的（顺序与输入一致）。"""
    return [build_technical_target(item.stock, item.quotes) for item in inputs]
