"""技术指标的纯数列计算。

这一层只做数学，输入是一串数值（或含前导 None 的数列），输出是等长的数列。
它不知道 `DailyQuote`、不知道股票、不知道日期 —— 因此可以被逐条断言。

三条贯穿全模块的纪律：

1. **前导不足就是 None，不补、不猜。** 少于窗口长度的位置一律为 None，
   绝不用不足 N 个值去冒充 N 日指标。
2. **不引入黑盒库。** 所有初始化规则都显式写在代码里（见 `exponential_moving_average`），
   避免"换个库结果就变了"这种无法解释的差异。
3. **不做逐步 round。** 全程使用完整浮点精度，精度处理留给展示层。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.indicators.models import MacdSignal, TrendState

__all__ = [
    "detect_macd_signals",
    "difference_series",
    "exponential_moving_average",
    "last_defined",
    "macd_histogram_series",
    "simple_moving_average",
    "simple_moving_average_tail",
    "trend_of",
    "wilder_rsi",
]


def _check_period(period: int, name: str) -> None:
    if period < 1:
        raise ValueError(f"{name} 必须是正整数，当前为 {period}")


def simple_moving_average(
    values: Sequence[float],
    window: int,
) -> list[float | None]:
    """简单移动平均（SMA），返回与输入等长的数列。

    位置 `i` 的值是 `values[i-window+1 .. i]` 的算术平均；
    `i < window - 1` 的位置为 None。

    刻意每个窗口**重新求和**，而不是维护一个滚动累加值：
    滚动累加会累积浮点误差，导致"窗口内数值完全相同"时两个窗口的平均值
    也可能不相等（趋势判断用的是严格相等比较，那会算错）。
    """
    _check_period(window, "SMA 窗口")
    result: list[float | None] = [None] * len(values)

    for index in range(window - 1, len(values)):
        chunk = values[index - window + 1 : index + 1]
        result[index] = sum(chunk) / window

    return result


def simple_moving_average_tail(
    values: Sequence[float],
    window: int,
    count: int = 2,
) -> list[float | None]:
    """只算 SMA 数列**末尾**最多 `count` 个位置，返回长度 `min(count, len(values))`。

    与 `simple_moving_average(values, window)[-count:]` **逐位相同** ——
    每个位置用的是同一个切片、同一个 `sum()`、同一个除法，位模式完全一致。
    这不是近似，也不是抽样：算的是同一批数，只是前面那些位置没被算出来。

    存在的理由是**筛选路径只读末尾**：`last_defined(series)` 要最后一个值、
    `trend_of(series)` 要最后两个，其余位置算了就扔。全市场一轮少算的部分
    是实打实的（实测 3 条 SMA 从 ≈ 0.55 s 降到 ≈ 0.02 s）。

    仍然**不**用滚动累加：精度纪律与 `simple_moving_average` 一字不改。
    """
    _check_period(window, "SMA 窗口")
    if count < 1:
        raise ValueError(f"SMA 尾部长度必须是正整数，当前为 {count}")

    start = max(0, len(values) - count)
    result: list[float | None] = []
    for index in range(start, len(values)):
        if index < window - 1:
            result.append(None)
        else:
            chunk = values[index - window + 1 : index + 1]
            result.append(sum(chunk) / window)

    return result


def exponential_moving_average(
    values: Sequence[float | None],
    period: int,
) -> list[float | None]:
    """指数移动平均（EMA），返回与输入等长的数列。

    **初始化规则（必须与测试一致，不要改成其它写法）：**

    - 取**第一组完整的 `period` 个有效值**的简单平均作为初始 EMA，
      落在第 `period` 个有效值所在的位置；
    - 之后按递推式 `EMA_t = v_t × k + EMA_{t-1} × (1 - k)`，其中 `k = 2 / (period + 1)`。

    刻意**不**用"第一个值作为 EMA 初值"的常见写法：那种初始化会让前若干个数
    严重偏离真实水平，且前期数值完全取决于从哪一天开始取数 —— 同一个指标
    换个起点就变一个值，无法解释也无法测试。

    `values` 允许含 None（例如 DIF 数列的前 26 位）：

    - **前导 None** 直接跳过，不影响种子与后续递推（这是 DIF 的正常形态）；
    - 序列中间的 None 视为数据缺口，跳过该位置但**不重置** EMA。
    """
    _check_period(period, "EMA 周期")
    result: list[float | None] = [None] * len(values)
    smoothing = 2.0 / (period + 1)
    seed: list[float] = []
    ema: float | None = None

    for index, value in enumerate(values):
        if value is None:
            continue

        if ema is None:
            seed.append(value)
            if len(seed) < period:
                continue
            ema = sum(seed) / period
        else:
            ema = value * smoothing + ema * (1.0 - smoothing)

        result[index] = ema

    return result


def difference_series(
    left: Sequence[float | None],
    right: Sequence[float | None],
) -> list[float | None]:
    """逐位相减 `left - right`；任一为空则结果为空。"""
    return [None if (a is None or b is None) else a - b for a, b in zip(left, right, strict=True)]


def macd_histogram_series(
    dif: Sequence[float | None],
    dea: Sequence[float | None],
) -> list[float | None]:
    """MACD 柱（Histogram）：`2 × (DIF − DEA)`。

    项目里的 `macd` 数值字段始终表示这个 Histogram，
    不会有时表示 DIF、有时表示柱。
    """
    return [
        None if (d is None or e is None) else 2.0 * (d - e) for d, e in zip(dif, dea, strict=True)
    ]


def detect_moving_average_cross(
    left: Sequence[float | None], right: Sequence[float | None]
) -> str | None:
    """比较同一最新行情日与前一行情日；不足两个完整均线值时无值。"""
    if len(left) < 2 or len(right) < 2:
        return None
    previous_left, current_left = left[-2:]
    previous_right, current_right = right[-2:]
    if (
        previous_left is None or current_left is None
        or previous_right is None or current_right is None
    ):
        return None
    if previous_left <= previous_right and current_left > current_right:
        return "crosses_above"
    if previous_left >= previous_right and current_left < current_right:
        return "crosses_below"
    return "none"


def detect_macd_signals(
    dif: Sequence[float | None],
    dea: Sequence[float | None],
) -> list[MacdSignal | None]:
    """逐日判断 MACD 金叉 / 死叉。

    定义（比较的是 `DIF - DEA` 的符号变化，而不是 DIF 与 0 的关系）：

    - 前一日 `DIF <= DEA` 且当日 `DIF > DEA` → `golden_cross`
    - 前一日 `DIF >= DEA` 且当日 `DIF < DEA` → `death_cross`
    - 两者都不满足 → `none`

    因此 **DIF 连续多日位于 DEA 上方时，只有穿越当天是金叉**，
    之后每天都是 `none` —— 否则"金叉"会变成一个持续状态而不是一个事件。

    历史不足以比较两个交易日的位置为 None（与"已比较过、结果为 none"区分开）。
    """
    gaps = difference_series(dif, dea)
    result: list[MacdSignal | None] = [None] * len(gaps)

    for index in range(1, len(gaps)):
        previous = gaps[index - 1]
        current = gaps[index]
        if previous is None or current is None:
            continue

        if previous <= 0.0 < current:
            result[index] = MacdSignal.GOLDEN_CROSS
        elif previous >= 0.0 > current:
            result[index] = MacdSignal.DEATH_CROSS
        else:
            result[index] = MacdSignal.NONE

    return result


def last_defined(series: Sequence[float | None]) -> float | None:
    """返回最后一个非 None 的值；全为空时返回 None。"""
    for value in reversed(series):
        if value is not None:
            return value
    return None


def _last_defined_pair(series: Sequence[float | None]) -> tuple[float, float] | None:
    """返回最后两个非 None 的值 `(前一个, 最新一个)`；不足两个时返回 None。"""
    found: list[float] = []
    for value in reversed(series):
        if value is not None:
            found.append(value)
            if len(found) == 2:
                return found[1], found[0]
    return None


def trend_of(series: Sequence[float | None]) -> TrendState | None:
    """按**最新两个有效值**判断趋势方向。

    只做三种确定性判断：变大 → `rising`，变小 → `falling`，相等 → `stable`。
    不引入斜率阈值、百分比阈值或任何主观判断。
    不足两个有效值（例如只有 20 根 K 线时的 MA20，只有一个有效值）返回 None。
    """
    pair = _last_defined_pair(series)
    if pair is None:
        return None

    previous, current = pair
    if current > previous:
        return TrendState.RISING
    if current < previous:
        return TrendState.FALLING
    return TrendState.STABLE


def wilder_rsi(values: Sequence[float], period: int) -> list[float | None]:
    """RSI（Wilder 平滑），返回与输入等长的数列。

    计算步骤：

    1. 取相邻收盘价之差得到涨跌幅；
    2. 用**前 `period` 个涨跌幅**的算术平均建立初始平均涨幅 / 平均跌幅
       （落在第 `period + 1` 个价格的位置）；
    3. 之后按 Wilder 平滑递推：
       `avg_t = (avg_{t-1} × (period - 1) + 今日值) / period`；
    4. `RSI = 100 - 100 / (1 + avg_gain / avg_loss)`。

    边界情况（都必须显式处理，不允许出现 NaN / Infinity / 除零）：

    - 平均跌幅为 0 且平均涨幅 > 0 → `100`
    - 平均涨幅与平均跌幅**都**为 0（完全平盘）→ `50`
    - 平均涨幅为 0 且平均跌幅 > 0 → `0`

    价格变化不足 `period` 个时，整列为 None —— 不用不足的数据硬算。
    """
    _check_period(period, "RSI 周期")
    result: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return result

    total_gain = 0.0
    total_loss = 0.0
    for index in range(1, period + 1):
        delta = values[index] - values[index - 1]
        total_gain += max(delta, 0.0)
        total_loss += max(-delta, 0.0)

    average_gain = total_gain / period
    average_loss = total_loss / period
    result[period] = _rsi_from_averages(average_gain, average_loss)

    for index in range(period + 1, len(values)):
        delta = values[index] - values[index - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        average_gain = (average_gain * (period - 1) + gain) / period
        average_loss = (average_loss * (period - 1) + loss) / period
        result[index] = _rsi_from_averages(average_gain, average_loss)

    return result


def _rsi_from_averages(average_gain: float, average_loss: float) -> float:
    """由平均涨幅 / 平均跌幅得到 RSI，并保证落在 0-100 闭区间内。"""
    if average_loss == 0.0:
        # 完全平盘时两者同为 0，此时 RSI 没有方向，约定为中性值 50
        return 50.0 if average_gain == 0.0 else 100.0

    rs = average_gain / average_loss
    rsi = 100.0 - 100.0 / (1.0 + rs)
    return min(max(rsi, 0.0), 100.0)
