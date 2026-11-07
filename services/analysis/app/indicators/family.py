"""家庭版固定参数指标。EMA 初始化完全复用现有 SMA 种子实现。"""

from collections.abc import Sequence

from app.domain.quote import DailyQuote
from app.indicators.series import exponential_moving_average, simple_moving_average_tail

# EXPMA 保留既有尾部范围；NXX 必须从可用历史起点递推，不能滚动重置种子。
EMA_HISTORY_BARS = 120
NXX_FIELDS = frozenset({"nxx_decision", "nxx_bull"})
FAMILY_FIELDS = NXX_FIELDS | frozenset({"bbi", "expma12", "expma50"})


def jcx_series(bars: Sequence[DailyQuote]) -> list[float]:
    return [(bar.high + bar.low + bar.open + 2 * bar.close) / 5 for bar in bars]


def family_series(
    bars: Sequence[DailyQuote], fields: frozenset[str], tail_count: int,
) -> dict[str, list[float | None]]:
    """NXX 使用完整有效历史；EXPMA 保留原范围，BBI 仅计算窗口尾部。"""
    result: dict[str, list[float | None]] = {}
    if fields & NXX_FIELDS:
        values = jcx_series(bars)
        for name, period in (("nxx_decision", 39), ("nxx_bull", 99)):
            result[name] = exponential_moving_average(values, period)[-tail_count:]
    if fields & {"expma12", "expma50"}:
        closes = [bar.close for bar in bars[-EMA_HISTORY_BARS:]]
        for name, period in (("expma12", 12), ("expma50", 50)):
            result[name] = exponential_moving_average(closes, period)[-tail_count:]
    if "bbi" in fields:
        closes = [bar.close for bar in bars]
        averages = [simple_moving_average_tail(closes, period, tail_count)
                    for period in (3, 6, 12, 24)]
        result["bbi"] = [
            None if any(value is None for value in values) else sum(values) / 4
            for values in zip(*averages, strict=True)
        ]
    return result
