"""技术指标的纯数列函数测试。

这一层是全部指标的数学地基（MA / EMA / MACD / RSI 都由这些函数搭起来），
因此断言尽量写成**可以手算核对**的小序列，而不是"跑起来不报错"。

几处刻意钉住的规则：

- EMA 的初始化必须是「前 N 个有效值的简单平均」，不是第一个值；
- MACD 比较的是 `DIF - DEA` 的**符号变化**，且金叉只在穿越当天出现一次；
- RSI 用 Wilder 平滑，且 0 / 50 / 100 三个边界值都有明确归属；
- 数列长度永远等于输入长度，不足窗口的位置是 None。
"""

from __future__ import annotations

import math

import pytest

from app.indicators.models import MacdSignal, TrendState
from app.indicators.series import (
    detect_macd_signals,
    difference_series,
    exponential_moving_average,
    last_defined,
    macd_histogram_series,
    simple_moving_average,
    simple_moving_average_tail,
    trend_of,
    wilder_rsi,
)


class TestSimpleMovingAverage:
    """简单移动平均。"""

    def test_length_matches_input_with_leading_none(self) -> None:
        result = simple_moving_average([1.0, 2.0, 3.0, 4.0], 3)

        assert result == [None, None, 2.0, 3.0]

    def test_window_equal_to_length_only_fills_last(self) -> None:
        result = simple_moving_average([1.0, 2.0, 3.0], 3)

        assert result[:2] == [None, None]
        assert result[2] == pytest.approx(2.0)

    def test_window_larger_than_input_is_all_none(self) -> None:
        assert simple_moving_average([1.0, 2.0], 3) == [None, None]
        assert simple_moving_average([], 20) == []

    def test_matches_naive_mean_for_every_window(self) -> None:
        values = [float(index) * 1.7 - 4.0 for index in range(50)]
        result = simple_moving_average(values, 7)

        for index in range(6, len(values)):
            naive = sum(values[index - 6 : index + 1]) / 7
            assert result[index] == pytest.approx(naive), index

    def test_flat_series_produces_exactly_equal_values(self) -> None:
        """窗口内数值完全相同时，两个窗口的均值必须**严格相等**。

        趋势判断用的是严格相等（`stable`），如果实现改成滚动累加，
        浮点误差会让这里变成不相等，进而把 flat 误判成 rising/falling。
        """
        result = simple_moving_average([0.1] * 6, 3)

        assert result[2] == result[3] == result[4] == result[5]

    def test_rejects_non_positive_window(self) -> None:
        for window in (0, -1):
            with pytest.raises(ValueError, match="SMA 窗口"):
                simple_moving_average([1.0, 2.0], window)


class TestSimpleMovingAverageTail:
    """SMA 尾部计算 —— 与「完整数列取尾」必须**逐位相同**。

    这个函数只算数列末尾 `count` 个位置（筛选路径只读最后一个值与最后两个值），
    它是一个**纯性能**改动：如果哪天它算出的数与完整版本有一个 bit 不同，
    筛选结果就会变。这里用「与完整版本逐位相等」把这条性质钉死。
    """

    def test_matches_full_series_tail_bit_for_bit(self) -> None:
        # 用一类不能精确表示的小数，确保比较的是真实的浮点结果而不是巧合
        for length in (0, 1, 2, 5, 19, 20, 21, 60, 61, 120, 137):
            values = [0.1 + index * 0.7 for index in range(length)]
            for window in (2, 3, 20, 60):
                full = simple_moving_average(values, window)
                for count in (1, 2, 3):
                    tail = simple_moving_average_tail(values, window, count)
                    expected = full[-count:] if count <= len(full) else full
                    assert tail == expected, (length, window, count)
                    # 不是 approx：位模式必须完全一致
                    assert [repr(v) for v in tail] == [repr(v) for v in expected]

    def test_default_count_is_two(self) -> None:
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        assert simple_moving_average_tail(values, 2) == simple_moving_average(values, 2)[-2:]

    def test_returns_at_most_count_positions(self) -> None:
        values = [float(index) for index in range(10)]
        assert len(simple_moving_average_tail(values, 3, 2)) == 2
        # 输入比 count 还短时返回与输入等长
        assert len(simple_moving_average_tail([1.0], 3, 2)) == 1
        assert len(simple_moving_average_tail([], 3, 2)) == 0

    def test_window_larger_than_input_is_all_none(self) -> None:
        assert simple_moving_average_tail([1.0, 2.0], 20, 2) == [None, None]

    def test_length_equal_to_window_only_last_position_has_value(self) -> None:
        tail = simple_moving_average_tail([1.0, 2.0, 3.0], 3, 2)

        assert tail[0] is None
        assert tail[1] == pytest.approx(2.0)

    def test_tail_feeds_last_defined_and_trend_like_the_full_series(self) -> None:
        """筛选路径的真实用法：末尾 2 个值足以支撑 `last_defined` 与 `trend_of`。"""
        values = [float(index) for index in range(30)]
        full = simple_moving_average(values, 20)
        tail = simple_moving_average_tail(values, 20)

        assert last_defined(tail) == last_defined(full)
        assert trend_of(tail) == trend_of(full)

    def test_flat_series_stays_exactly_stable(self) -> None:
        """与 `simple_moving_average` 同一精度纪律：不用滚动累加。"""
        tail = simple_moving_average_tail([0.1] * 6, 3, 2)

        assert tail[0] == tail[1]
        assert trend_of(tail) == TrendState.STABLE

    def test_rejects_non_positive_window(self) -> None:
        for window in (0, -1):
            with pytest.raises(ValueError, match="SMA 窗口"):
                simple_moving_average_tail([1.0, 2.0], window)

    def test_rejects_non_positive_count(self) -> None:
        for count in (0, -1):
            with pytest.raises(ValueError, match="SMA 尾部长度"):
                simple_moving_average_tail([1.0, 2.0], 2, count)


class TestExponentialMovingAverage:
    """指数移动平均 —— 重点是初始化规则。"""

    def test_period_12_seed_is_mean_of_first_12_values(self) -> None:
        values = [float(index) + 100.0 for index in range(30)]
        result = exponential_moving_average(values, 12)

        assert result[11] == pytest.approx(sum(values[:12]) / 12)

    def test_period_26_seed_is_mean_of_first_26_values(self) -> None:
        values = [float(index) * 2 + 50.0 for index in range(40)]
        result = exponential_moving_average(values, 26)

        assert result[25] == pytest.approx(sum(values[:26]) / 26)

    def test_positions_before_seed_are_none(self) -> None:
        result = exponential_moving_average([float(index) for index in range(30)], 12)

        assert all(value is None for value in result[:11])

    def test_recursion_follows_the_documented_formula(self) -> None:
        values = [10.0, 12.0, 11.0, 15.0, 14.0]
        result = exponential_moving_average(values, 3)

        seed = sum(values[:3]) / 3
        smoothing = 2.0 / (3 + 1)
        expected_next = values[3] * smoothing + seed * (1.0 - smoothing)

        assert result[2] == pytest.approx(seed)
        assert result[3] == pytest.approx(expected_next)

    def test_period_one_tracks_values_exactly(self) -> None:
        values = [10.0, 12.0, 11.0]
        result = exponential_moving_average(values, 1)

        assert result == [pytest.approx(value) for value in values]

    def test_leading_none_is_skipped_not_treated_as_value(self) -> None:
        """DIF 数列的前 25 位是 None，EMA9(DIF) 必须从第一个有效值开始数。"""
        values: list[float | None] = [None, None, 1.0, 2.0, 3.0, 4.0]
        result = exponential_moving_average(values, 3)

        assert result[:2] == [None, None]
        assert result[4] == pytest.approx(sum([1.0, 2.0, 3.0]) / 3)

    def test_middle_none_does_not_reset_ema(self) -> None:
        values: list[float | None] = [1.0, 2.0, None, 4.0]
        result = exponential_moving_average(values, 2)

        seed = (1.0 + 2.0) / 2
        assert result[1] == pytest.approx(seed)
        assert result[2] is None  # 缺口位置没有值
        assert result[3] == pytest.approx(4.0 * (2 / 3) + seed * (1 / 3))

    def test_insufficient_values_are_all_none(self) -> None:
        assert exponential_moving_average([1.0, 2.0], 3) == [None, None]
        assert exponential_moving_average([], 12) == []

    def test_length_is_preserved(self) -> None:
        values = [float(index) for index in range(17)]
        assert len(exponential_moving_average(values, 12)) == len(values)

    def test_rejects_non_positive_period(self) -> None:
        for period in (0, -3):
            with pytest.raises(ValueError, match="EMA 周期"):
                exponential_moving_average([1.0, 2.0], period)


class TestDifferenceSeries:
    """逐位相减。"""

    def test_subtracts_pairwise(self) -> None:
        assert difference_series([3.0, 1.0], [1.0, 4.0]) == [2.0, -3.0]

    def test_none_propagates(self) -> None:
        assert difference_series([None, 1.0], [1.0, None]) == [None, None]

    def test_length_mismatch_raises(self) -> None:
        with pytest.raises(ValueError):
            difference_series([1.0, 2.0], [1.0])


class TestMacdHistogramSeries:
    """MACD 柱 = 2 × (DIF − DEA)。"""

    def test_is_twice_the_gap(self) -> None:
        assert macd_histogram_series([3.0], [1.0]) == [4.0]
        assert macd_histogram_series([1.0], [3.0]) == [-4.0]
        assert macd_histogram_series([2.0], [2.0]) == [0.0]

    def test_none_propagates(self) -> None:
        assert macd_histogram_series([None, 3.0], [1.0, None]) == [None, None]


class TestDetectMacdSignals:
    """金叉 / 死叉是**事件**，不是持续状态。"""

    def test_golden_cross_on_sign_flip_up(self) -> None:
        # DIF - DEA: -1 → +2
        signals = detect_macd_signals([1.0, 3.0], [2.0, 1.0])

        assert signals[0] is None  # 没有前一日可比
        assert signals[1] is MacdSignal.GOLDEN_CROSS

    def test_death_cross_on_sign_flip_down(self) -> None:
        # DIF - DEA: +1 → -1
        signals = detect_macd_signals([3.0, 1.0], [2.0, 2.0])

        assert signals[1] is MacdSignal.DEATH_CROSS

    def test_no_repeat_while_dif_stays_above_dea(self) -> None:
        """连续多日位于 DEA 上方时，只有穿越当天是金叉，之后每天都是 none。"""
        dif = [1.0, 3.0, 4.0, 5.0]
        dea = [2.0, 1.0, 1.0, 1.0]

        signals = detect_macd_signals(dif, dea)

        assert signals[1] is MacdSignal.GOLDEN_CROSS
        assert signals[2] is MacdSignal.NONE
        assert signals[3] is MacdSignal.NONE
        assert sum(1 for item in signals if item is MacdSignal.GOLDEN_CROSS) == 1

    def test_no_repeat_while_dif_stays_below_dea(self) -> None:
        dif = [3.0, 1.0, 0.0, -1.0]
        dea = [2.0, 2.0, 3.0, 3.5]

        signals = detect_macd_signals(dif, dea)

        assert signals[1] is MacdSignal.DEATH_CROSS
        assert signals[2] is MacdSignal.NONE
        assert signals[3] is MacdSignal.NONE
        assert sum(1 for item in signals if item is MacdSignal.DEATH_CROSS) == 1

    def test_touching_from_below_counts_as_golden(self) -> None:
        # 前一日 DIF == DEA（gap 为 0），当日转正
        signals = detect_macd_signals([2.0, 3.0], [2.0, 1.0])

        assert signals[1] is MacdSignal.GOLDEN_CROSS

    def test_touching_from_above_counts_as_death(self) -> None:
        signals = detect_macd_signals([2.0, 1.0], [2.0, 2.0])

        assert signals[1] is MacdSignal.DEATH_CROSS

    def test_equal_gaps_produce_none(self) -> None:
        signals = detect_macd_signals([2.0, 2.0, 2.0], [2.0, 2.0, 2.0])

        assert signals == [None, MacdSignal.NONE, MacdSignal.NONE]

    def test_leading_none_positions_stay_none(self) -> None:
        dif: list[float | None] = [None, None, 1.0, 3.0]
        dea: list[float | None] = [None, None, 2.0, 1.0]

        signals = detect_macd_signals(dif, dea)

        assert signals[:3] == [None, None, None]
        assert signals[3] is MacdSignal.GOLDEN_CROSS

    def test_data_gap_does_not_produce_a_signal(self) -> None:
        """缺口处宁可漏报也不误报：无法比较两个交易日的位置不产生信号。"""
        signals = detect_macd_signals([1.0, None, 3.0], [2.0, None, 1.0])

        assert signals == [None, None, None]

    def test_length_is_preserved(self) -> None:
        signals = detect_macd_signals([1.0] * 5, [2.0] * 5)
        assert len(signals) == 5


class TestTrendOf:
    """趋势只看最新两个有效值，不做任何阈值判断。"""

    def test_rising(self) -> None:
        assert trend_of([1.0, 2.0, 3.0]) is TrendState.RISING

    def test_falling(self) -> None:
        assert trend_of([3.0, 2.0, 1.0]) is TrendState.FALLING

    def test_stable(self) -> None:
        assert trend_of([5.0, 5.0]) is TrendState.STABLE

    def test_uses_last_two_defined_values(self) -> None:
        assert trend_of([None, None, 1.0, 2.0]) is TrendState.RISING
        assert trend_of([1.0, 2.0, None]) is TrendState.RISING

    def test_single_defined_value_returns_none(self) -> None:
        assert trend_of([None, None, 7.0]) is None
        assert trend_of([7.0]) is None

    def test_all_none_or_empty_returns_none(self) -> None:
        assert trend_of([None, None]) is None
        assert trend_of([]) is None


class TestLastDefined:
    def test_returns_last_non_none(self) -> None:
        assert last_defined([1.0, 2.0, None]) == 2.0

    def test_all_none_or_empty_returns_none(self) -> None:
        assert last_defined([None, None]) is None
        assert last_defined([]) is None


class TestWilderRsi:
    """RSI14 —— 边界值必须都有明确归属，且不允许出现 NaN / Infinity。"""

    def test_all_gains_is_100(self) -> None:
        values = [float(index) + 10.0 for index in range(20)]
        result = wilder_rsi(values, 14)

        assert result[-1] == pytest.approx(100.0)

    def test_all_losses_is_0(self) -> None:
        values = [float(100 - index) for index in range(20)]
        result = wilder_rsi(values, 14)

        assert result[-1] == pytest.approx(0.0)

    def test_flat_series_is_50(self) -> None:
        """平均涨幅与平均跌幅都为 0 时没有方向，约定为中性 50。"""
        result = wilder_rsi([50.0] * 20, 14)

        assert result[-1] == pytest.approx(50.0)

    def test_hand_computed_period_2(self) -> None:
        # 涨跌幅: +1, +1, -1
        # 初始: avg_gain = 1, avg_loss = 0 → RSI = 100
        # 平滑: avg_gain = (1*1 + 0)/2 = 0.5, avg_loss = (0*1 + 1)/2 = 0.5 → RS = 1 → RSI = 50
        result = wilder_rsi([10.0, 11.0, 12.0, 11.0], 2)

        assert result == [None, None, pytest.approx(100.0), pytest.approx(50.0)]

    def test_hand_computed_period_3(self) -> None:
        # 涨跌幅: +3, -1, +2 → avg_gain = 5/3, avg_loss = 1/3
        # RS = 5 → RSI = 100 - 100/6
        result = wilder_rsi([10.0, 13.0, 12.0, 14.0], 3)

        assert result[:3] == [None, None, None]
        assert result[3] == pytest.approx(100.0 - 100.0 / 6.0)

    def test_insufficient_changes_are_all_none(self) -> None:
        # 需要 period + 1 个价格才有 period 个涨跌幅
        assert wilder_rsi([float(index) for index in range(14)], 14) == [None] * 14
        assert wilder_rsi([], 14) == []

    def test_exact_period_plus_one_has_single_value(self) -> None:
        result = wilder_rsi([float(index) + 10.0 for index in range(15)], 14)

        assert result[:14] == [None] * 14
        assert result[14] is not None

    @pytest.mark.parametrize(
        "values",
        [
            [10.0, 11.0, 10.5, 11.2, 10.1, 11.5, 12.0, 11.0, 12.5],
            [10.0, 10.0, 10.0, 11.0, 11.0, 9.0, 9.0, 12.0, 12.0],
            [100.0, 99.0, 98.0, 99.5, 101.0, 100.0, 102.5, 103.0, 99.0],
            [5.0, 6.0, 7.0, 8.0, 7.0, 6.0, 5.0, 4.0, 5.0],
        ],
    )
    def test_stays_within_zero_and_hundred(self, values: list[float]) -> None:
        result = wilder_rsi(values, 3)

        for value in result:
            if value is None:
                continue
            assert not math.isnan(value)
            assert not math.isinf(value)
            assert 0.0 <= value <= 100.0

    def test_mixed_series_is_strictly_between_bounds(self) -> None:
        result = wilder_rsi([10.0, 11.0, 10.5, 11.2, 10.1, 11.5], 3)

        assert 0.0 < result[-1] < 100.0

    def test_rejects_non_positive_period(self) -> None:
        for period in (0, -1):
            with pytest.raises(ValueError, match="RSI 周期"):
                wilder_rsi([1.0, 2.0], period)
