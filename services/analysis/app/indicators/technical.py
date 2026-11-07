"""技术指标计算引擎（Phase 2B-2A）。

```text
DailyQuote[]  →  compute_technical_metrics  →  TechnicalMetrics
```

本模块是**纯计算**：不访问网络、不读配置、不写数据库、不调用大模型、
不做任何主观判断。给定同一份输入，输出永远一致。

刻意与筛选引擎完全解耦：**这里的指标没有被接进 `ScreeningEngine`**，
`screening/domain/fields.py` 里技术字段的 `executable` 仍然是 false。
指标与筛选的连接是后续阶段的事 —— 先把数学做对、测透，再接。

固定参数（不做成可配置项，避免出现"同一只股票两套指标"的歧义）：

| 指标 | 参数 |
| --- | --- |
| MA | 5 / 10 / 20 / 60 / 120 日简单移动平均 |
| MACD | fast 12 / slow 26 / signal 9 |
| RSI | 14，Wilder 平滑 |
| 成交量均线 | 20 日简单移动平均 |

价格口径：`raw`（未复权）。本模块不读取复权因子。
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise

from app.domain.quote import DailyQuote
from app.indicators.family import FAMILY_FIELDS, NXX_FIELDS, family_series
from app.indicators.models import (
    ConsecutiveWindow,
    CrossingWindow,
    IndicatorInputError,
    MacdSignal,
    PriceBasis,
    TechnicalMetrics,
)
from app.indicators.series import (
    detect_macd_signals,
    detect_moving_average_cross,
    difference_series,
    exponential_moving_average,
    last_defined,
    macd_histogram_series,
    simple_moving_average_tail,
    trend_of,
    wilder_rsi,
)

__all__ = [
    "MACD_FAST_PERIOD",
    "MACD_READY_BARS",
    "MACD_SIGNAL_BARS",
    "MACD_SIGNAL_PERIOD",
    "MACD_SLOW_PERIOD",
    "MA20_PERIOD",
    "MA60_PERIOD",
    "MA120_PERIOD",
    "RSI_PERIOD",
    "VOLUME_MA_PERIOD",
    "compute_technical_metrics",
    "prepare_quotes",
]

# ---------------------------------------------------------------- 固定参数

MA20_PERIOD = 20
MA60_PERIOD = 60
MA120_PERIOD = 120
MACD_FAST_PERIOD = 12
MACD_SLOW_PERIOD = 26
MACD_SIGNAL_PERIOD = 9
RSI_PERIOD = 14
VOLUME_MA_PERIOD = 20

#: 形成**完整 MACD** 所需的最少 K 线数。
#: 慢线 26 根时 DIF 才出现（第 26 根是 EMA26 的种子位置），
#: 信号线 DEA 又需要 9 个 DIF 值作为种子 → 26 + 9 - 1 = 34。
#: 不足这个数量时 DIF / DEA / Histogram / signal **一起**为 None，
#: 不把只算到一半的 DIF 透出去（半成品的指标比没有指标更危险）。
MACD_READY_BARS = MACD_SLOW_PERIOD + MACD_SIGNAL_PERIOD - 1

#: 判断金叉 / 死叉还需要"前一个交易日"的 DIF 与 DEA。
MACD_SIGNAL_BARS = MACD_READY_BARS + 1


# ---------------------------------------------------------------- 输入准备


def prepare_quotes(quotes: Sequence[DailyQuote]) -> list[DailyQuote]:
    """校验并规范化行情输入，返回按交易日**升序**排列的 K 线列表。

    做四件事：

    1. 空输入直接报错（"没有数据"不是一个可以算出来的指标）；
    2. 按 `trade_date` 升序排列（**乱序输入是允许的**，会被规范化）；
    3. 拒绝重复交易日 —— 重复会让"最近 N 个交易日"的语义失去意义；
    4. 拒绝混入多只标的 —— 否则会算出一条跨股票的均线，而且毫无提示。

    **不补齐缺失交易日、不把缺口当 0**：K 线里没有哪一天，就是没有哪一天。
    """
    if not quotes:
        raise IndicatorInputError("行情数据为空，无法计算技术指标。")

    ordered = sorted(quotes, key=lambda bar: bar.trade_date)

    symbols = {bar.symbol for bar in ordered}
    if len(symbols) > 1:
        raise IndicatorInputError(
            f"行情数据包含多只标的（{'、'.join(sorted(symbols))}），技术指标只能针对单只标的计算。"
        )

    for previous, current in pairwise(ordered):
        if previous.trade_date == current.trade_date:
            raise IndicatorInputError(f"行情数据存在重复交易日：{current.trade_date.isoformat()}")

    for bar in ordered:
        _validate_bar(bar)

    return ordered


def _validate_bar(bar: DailyQuote) -> None:
    """单根 K 线的合法性。

    这里是**防御性校验**：`DailyQuote` 在构造时已经做过同样的检查，
    但技术指标不应该假设上游一定会用这个模型（也不该假设它没被绕过）。
    宁可多查一遍，也不要算出一个"看起来合理"的错误结果。

    日期前缀通过 `_stamp` **惰性**取得：`isoformat()` 只在真的要报错时才算。
    全市场一轮要校验 60 万根 K 线，为一条不会抛出的异常消息付出这个开销
    并不值得（报错文案完全不变）。
    """
    if bar.close <= 0:
        raise IndicatorInputError(f"{_stamp(bar)} 的收盘价必须大于 0，当前为 {bar.close}")
    if bar.high < max(bar.open, bar.close):
        raise IndicatorInputError(
            f"{_stamp(bar)} 的最高价 {bar.high} 小于开盘价与收盘价的最大值"
            f"（开盘 {bar.open}、收盘 {bar.close}）"
        )
    if bar.low > min(bar.open, bar.close):
        raise IndicatorInputError(
            f"{_stamp(bar)} 的最低价 {bar.low} 大于开盘价与收盘价的最小值"
            f"（开盘 {bar.open}、收盘 {bar.close}）"
        )
    if bar.volume < 0:
        raise IndicatorInputError(f"{_stamp(bar)} 的成交量不能为负，当前为 {bar.volume}")


def _stamp(bar: DailyQuote) -> str:
    """错误消息里的日期前缀，只在报错路径上求值。"""
    return bar.trade_date.isoformat()


# ---------------------------------------------------------------- 计算入口


def compute_technical_metrics(
    quotes: Sequence[DailyQuote], *,
    required_fields: frozenset[str] | None = None,
    crossing_windows: tuple[CrossingWindow, ...] = (),
    consecutive_windows: tuple[ConsecutiveWindow, ...] = (),
    nxx_history: Sequence[DailyQuote] | None = None,
) -> TechnicalMetrics:
    """计算最新交易日上的技术指标快照。

    输出的是**标量**（不是序列）：每个指标取最后一个有效值。
    数据不足以计算某个指标时该字段为 None，具体门槛见各常量与 `TechnicalMetrics` 文档。
    """
    bars = prepare_quotes(quotes)
    closes = [bar.close for bar in bars]
    volumes = [bar.volume for bar in bars]
    def needs(name: str) -> bool:
        return required_fields is None or name in required_fields
    window_fields = {
        name for request in (*crossing_windows, *consecutive_windows)
        for name in (request.left, request.right)
    }
    tail_count = max([2, *(request.days + 1 for request in crossing_windows),
                      *(request.days for request in consecutive_windows)])

    # 输出是**最新交易日上的快照**（标量），所以 SMA 只需要末尾两个位置：
    # `last_defined` 读最后一个值、`trend_of` 读最后两个。结果与
    # 「先算完整数列再取尾部」逐位相同（见 `simple_moving_average_tail`），
    # 只是前面那些位置没有被算出来。
    ma_tails = {
        f"ma{period}": simple_moving_average_tail(closes, period, tail_count)
        for period in (5, 10, MA20_PERIOD, MA60_PERIOD, MA120_PERIOD)
        if needs(f"ma{period}") or needs(f"ma{period}_trend")
        or f"ma{period}" in window_fields
    }
    ma20_tail = ma_tails.get("ma20", [])
    ma60_tail = ma_tails.get("ma60", [])
    ma120_tail = ma_tails.get("ma120", [])
    family_fields = FAMILY_FIELDS if required_fields is None else (
        (required_fields | window_fields) & FAMILY_FIELDS
    )
    extras = family_series(
        bars, family_fields if nxx_history is None else family_fields - NXX_FIELDS, tail_count,
    )
    if nxx_history is not None and family_fields & NXX_FIELDS:
        history = prepare_quotes(nxx_history)
        if (history[-1].symbol, history[-1].trade_date) != (bars[-1].symbol, bars[-1].trade_date):
            raise IndicatorInputError("NXX 历史必须与当前行情属于同一股票并截至同一有效交易日。")
        extras.update(family_series(history, family_fields & NXX_FIELDS, tail_count))
    ma_crosses = {
        f"_cross_{left}_{right}": detect_moving_average_cross(left_tail, right_tail)
        for left, left_tail in ma_tails.items()
        for right, right_tail in ma_tails.items()
        if left != right
    }
    for right, right_tail in ma_tails.items():
        ma_crosses[f"_cross_close_{right}"] = detect_moving_average_cross(
            closes[-tail_count:], right_tail,
        )
    all_tails = {**ma_tails, **extras}
    for left, right in (("nxx_decision", "nxx_bull"), ("expma12", "expma50"), ("close", "bbi")):
        if right in all_tails:
            ma_crosses[f"_cross_{left}_{right}"] = detect_moving_average_cross(
                closes[-tail_count:] if left == "close" else all_tails[left], all_tails[right],
            )
    volume_ma_tail = simple_moving_average_tail(volumes, VOLUME_MA_PERIOD) if (
        needs("volume_ma20")
    ) else []

    wants_macd = required_fields is None or any(
        name.startswith("macd") for name in required_fields
    ) or "macd_dif" in window_fields
    dif, dea, signals = _macd_series(closes) if wants_macd else ([], [], [])
    macd_dif = last_defined(dif) if len(closes) >= MACD_READY_BARS else None
    macd_dea = last_defined(dea)
    macd_histogram = 2 * (macd_dif - macd_dea) if (
        macd_dif is not None and macd_dea is not None
    ) else None
    macd_signal = signals[-1] if signals else None
    rsi_series = wilder_rsi(closes, RSI_PERIOD) if needs("rsi") else []
    for request in crossing_windows:
        if request.left == "macd_dif":
            events = [signal.value if signal is not None else None for signal in signals]
        else:
            left = closes[-tail_count:] if request.left == "close" else all_tails[request.left]
            right = all_tails[request.right]
            events = [None] + [
                detect_moving_average_cross(left[index - 1:index + 1], right[index - 1:index + 1])
                for index in range(1, len(left))
            ]
        actual, complete = crossing_in_window(events, request.direction, request.days)
        ma_crosses[request.key] = actual
        ma_crosses[request.coverage_key] = "complete" if complete else None

    for state_request in consecutive_windows:
        left = (closes[-tail_count:] if state_request.left == "close"
                else all_tails[state_request.left])
        right = all_tails[state_request.right]
        actual, complete = consecutive_in_window(
            left, right, state_request.direction, state_request.days,
        )
        ma_crosses[state_request.key] = actual
        ma_crosses[state_request.coverage_key] = "complete" if complete else None

    latest = bars[-1]

    return TechnicalMetrics(
        symbol=latest.symbol,
        trade_date=latest.trade_date,
        bar_count=len(bars),
        price_basis=PriceBasis.RAW,
        ma5=last_defined(ma_tails.get("ma5", [])),
        ma10=last_defined(ma_tails.get("ma10", [])),
        close=latest.close,
        ma_crosses=ma_crosses,
        ma20=last_defined(ma20_tail),
        ma60=last_defined(ma60_tail),
        ma120=last_defined(ma120_tail),
        ma120_trend=trend_of(ma120_tail),
        **{name: last_defined(extras.get(name, [])) for name in FAMILY_FIELDS},
        ma20_trend=trend_of(ma20_tail),
        ma60_trend=trend_of(ma60_tail),
        macd=macd_histogram,
        macd_dif=macd_dif,
        macd_dea=macd_dea,
        macd_signal=macd_signal,
        rsi=last_defined(rsi_series),
        volume=latest.volume,
        volume_ma20=last_defined(volume_ma_tail),
    )


def consecutive_in_window(
    left: Sequence[float | None], right: Sequence[float | None], direction: str, days: int,
) -> tuple[str | None, bool]:
    """连续 N 根都严格满足；缺失任何指标即沿用指标不足语义。"""
    if len(left) < days or len(right) < days:
        return None, False
    pairs = list(zip(left[-days:], right[-days:], strict=True))
    if any(a is None or b is None for a, b in pairs):
        return None, False
    above = direction == "consecutive_above"
    matched = all((a > b if above else a < b) for a, b in pairs
                  if a is not None and b is not None)
    return (direction if matched else "not_satisfied"), True


def crossing_in_window(
    events: Sequence[str | None], direction: str, days: int,
) -> tuple[str | None, bool]:
    """已知交叉可命中；未命中且有未知位置返回 None，完整性独立记录。"""
    window = events[-days:]
    complete = len(window) == days and all(event is not None for event in window)
    if direction in window:
        return direction, complete
    return ("none" if complete else None), complete


def _macd_series(
    closes: Sequence[float],
) -> tuple[list[float | None], list[float | None], list[MacdSignal | None]]:
    """沿用现有种子、递推和交叉边界；一次计算供快照及窗口复用。"""
    if len(closes) < MACD_READY_BARS:
        return [], [], []
    ema_fast = exponential_moving_average(closes, MACD_FAST_PERIOD)
    ema_slow = exponential_moving_average(closes, MACD_SLOW_PERIOD)
    dif = difference_series(ema_fast, ema_slow)
    dea = exponential_moving_average(dif, MACD_SIGNAL_PERIOD)
    return dif, dea, detect_macd_signals(dif, dea)


def _compute_macd(
    closes: Sequence[float],
) -> tuple[float | None, float | None, float | None, MacdSignal | None]:
    """计算 MACD 的四个输出：`(DIF, DEA, Histogram, signal)`。

    数据不足 `MACD_READY_BARS` 时四个一起返回 None。
    `signal` 还额外需要前一个交易日的 DIF / DEA（`MACD_SIGNAL_BARS`），
    因此恰好 34 根 K 线时 DIF / DEA / Histogram 有值而 signal 为 None。
    """
    if len(closes) < MACD_READY_BARS:
        return None, None, None, None

    dif, dea, signals = _macd_series(closes)
    # Histogram = 2 × (DIF - DEA)
    histogram = macd_histogram_series(dif, dea)

    return (
        last_defined(dif),
        last_defined(dea),
        last_defined(histogram),
        signals[-1],
    )
