"""技术指标计算引擎测试。

这个文件的重点是**数学边界**，不是"跑起来不报错"：

- MA20 / MA60 在 19 / 20 / 59 / 60 / 61 根 K 线上的可用性；
- MACD 在 33 / 34 / 35 根 K 线上的可用性（DIF、DEA、Histogram、signal 的门槛不同）；
- RSI 在 14 / 15 根 K 线上的可用性；
- 金叉 / 死叉是事件而不是状态（连续位于 DEA 上方不能每天报金叉）；
- 输入非法时明确报错，而不是算出一个"看起来正常"的结果。

三处**独立实现**的交叉验证（测试侧重新写一遍，不复用被测代码）：

- 均线用朴素的 `sum(...) / n`；
- EMA / MACD 用只处理稠密序列的独立实现（被测代码要额外处理 DIF 的前导 None）；
- RSI 用独立的 Wilder 递推。
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from itertools import pairwise

import pytest

from app.domain.quote import DailyQuote
from app.indicators import (
    MACD_READY_BARS,
    MACD_SIGNAL_BARS,
    RSI_PERIOD,
    IndicatorInputError,
    MacdSignal,
    PriceBasis,
    TrendState,
    compute_technical_metrics,
    detect_macd_signals,
    difference_series,
    exponential_moving_average,
    prepare_quotes,
)
from tests.helpers import broken_quote, make_quotes, zigzag_closes

FIXTURE_BARS = 100
FIXTURE_LAST_DATE = date(2026, 9, 18)


# ---------------------------------------------------------------- 独立实现


def independent_ema(values: list[float], period: int) -> list[float | None]:
    """测试侧独立实现的 EMA（只处理稠密序列）。"""
    result: list[float | None] = [None] * len(values)
    if len(values) < period:
        return result

    previous = sum(values[:period]) / period
    result[period - 1] = previous
    smoothing = 2.0 / (period + 1)

    for index in range(period, len(values)):
        previous = values[index] * smoothing + previous * (1.0 - smoothing)
        result[index] = previous

    return result


def independent_macd(closes: list[float]) -> tuple[float, float, float]:
    """测试侧独立实现的 MACD，返回 `(DIF, DEA, Histogram)` 的最新值。"""
    fast = independent_ema(closes, 12)
    slow = independent_ema(closes, 26)
    dif_series = [
        None if (a is None or b is None) else a - b for a, b in zip(fast, slow, strict=True)
    ]

    dense = [value for value in dif_series if value is not None]
    dea_series = independent_ema(dense, 9)

    dif_last = dense[-1]
    dea_last = dea_series[-1]
    assert dif_last is not None
    assert dea_last is not None
    return dif_last, dea_last, 2.0 * (dif_last - dea_last)


def independent_rsi(closes: list[float], period: int = RSI_PERIOD) -> float:
    """测试侧独立实现的 Wilder RSI（最新值）。"""
    deltas = [current - previous for previous, current in pairwise(closes)]
    gains = [max(delta, 0.0) for delta in deltas]
    losses = [max(-delta, 0.0) for delta in deltas]

    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period

    for gain, loss in zip(gains[period:], losses[period:], strict=True):
        average_gain = (average_gain * (period - 1) + gain) / period
        average_loss = (average_loss * (period - 1) + loss) / period

    if average_loss == 0.0:
        return 50.0 if average_gain == 0.0 else 100.0
    return 100.0 - 100.0 / (1.0 + average_gain / average_loss)


def naive_mean(values: list[float]) -> float:
    return sum(values) / len(values)


def closes_of(quotes: list[DailyQuote]) -> list[float]:
    return [quote.close for quote in quotes]


# ---------------------------------------------------------------- fixture


class TestFixtureMetrics:
    """在 100 根 K 线的 fixture 上跑一遍完整计算。"""

    def test_identity_fields(self, technical_quotes: list[DailyQuote]) -> None:
        metrics = compute_technical_metrics(technical_quotes)

        assert metrics.symbol == "600519"
        assert metrics.trade_date == FIXTURE_LAST_DATE
        assert metrics.bar_count == FIXTURE_BARS
        assert metrics.price_basis is PriceBasis.RAW

    def test_fixture_matches_its_documented_generation_rule(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        """fixture 必须与它自己声明的生成规则一致（否则文档会慢慢失真）。"""
        assert closes_of(technical_quotes) == zigzag_closes(FIXTURE_BARS)

    def test_ma20_matches_naive_mean(self, technical_quotes: list[DailyQuote]) -> None:
        closes = closes_of(technical_quotes)
        metrics = compute_technical_metrics(technical_quotes)

        assert metrics.ma20 == pytest.approx(naive_mean(closes[-20:]))

    def test_ma60_matches_naive_mean(self, technical_quotes: list[DailyQuote]) -> None:
        closes = closes_of(technical_quotes)
        metrics = compute_technical_metrics(technical_quotes)

        assert metrics.ma60 == pytest.approx(naive_mean(closes[-60:]))

    def test_ma_trend_follows_recomputed_averages(self, technical_quotes: list[DailyQuote]) -> None:
        closes = closes_of(technical_quotes)
        metrics = compute_technical_metrics(technical_quotes)

        ma20_now = naive_mean(closes[-20:])
        ma20_previous = naive_mean(closes[-21:-1])
        assert metrics.ma20_trend is (
            TrendState.RISING if ma20_now > ma20_previous else TrendState.FALLING
        )

        ma60_now = naive_mean(closes[-60:])
        ma60_previous = naive_mean(closes[-61:-1])
        assert metrics.ma60_trend is (
            TrendState.RISING if ma60_now > ma60_previous else TrendState.FALLING
        )

    def test_macd_matches_independent_implementation(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        closes = closes_of(technical_quotes)
        metrics = compute_technical_metrics(technical_quotes)
        expected_dif, expected_dea, expected_histogram = independent_macd(closes)

        assert metrics.macd_dif == pytest.approx(expected_dif)
        assert metrics.macd_dea == pytest.approx(expected_dea)
        assert metrics.macd == pytest.approx(expected_histogram)

    def test_macd_histogram_is_twice_the_gap(self, technical_quotes: list[DailyQuote]) -> None:
        metrics = compute_technical_metrics(technical_quotes)

        assert metrics.macd_dif is not None
        assert metrics.macd_dea is not None
        assert metrics.macd is not None
        assert metrics.macd == pytest.approx(2.0 * (metrics.macd_dif - metrics.macd_dea))

    def test_rsi_matches_independent_implementation(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        closes = closes_of(technical_quotes)
        metrics = compute_technical_metrics(technical_quotes)
        expected = independent_rsi(closes)

        assert metrics.rsi is not None
        assert metrics.rsi == pytest.approx(expected)
        assert 0.0 < metrics.rsi < 100.0

    def test_volume_fields(self, technical_quotes: list[DailyQuote]) -> None:
        volumes = [quote.volume for quote in technical_quotes]
        metrics = compute_technical_metrics(technical_quotes)

        assert metrics.volume == volumes[-1]
        assert metrics.volume_ma20 == pytest.approx(naive_mean(volumes[-20:]))

    def test_to_dict_shape(self, technical_quotes: list[DailyQuote]) -> None:
        payload = compute_technical_metrics(technical_quotes).to_dict()

        assert set(payload) == {
            "symbol",
            "trade_date",
            "bar_count",
            "price_basis",
            "ma5",
            "ma10",
            "close",
            "ma20",
            "ma60",
            "ma120",
            "ma120_trend",
            "nxx_decision",
            "nxx_bull",
            "bbi",
            "expma12",
            "expma50",
            "ma20_trend",
            "ma60_trend",
            "macd",
            "macd_dif",
            "macd_dea",
            "macd_signal",
            "rsi",
            "volume",
            "volume_ma20",
        }
        assert payload["trade_date"] == "2026-09-18"
        assert payload["price_basis"] == "raw"
        assert payload["ma20_trend"] in {"rising", "falling", "stable"}


# ---------------------------------------------------------------- MA 边界


class TestMovingAverageBoundaries:
    """MA20 / MA60 的可用性门槛：不足就是 None，绝不用不足的数据冒充。"""

    @pytest.mark.parametrize("count", [1, 5, 19])
    def test_ma20_is_none_below_twenty_bars(self, count: int) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(count)))

        assert metrics.ma20 is None
        assert metrics.ma20_trend is None

    def test_ma20_appears_exactly_at_twenty_bars(self) -> None:
        closes = zigzag_closes(20)
        metrics = compute_technical_metrics(make_quotes(closes))

        assert metrics.ma20 == pytest.approx(naive_mean(closes))
        # 只有 20 根时只有一个 MA 值，无法比较出趋势
        assert metrics.ma20_trend is None

    def test_ma20_trend_appears_at_twenty_one_bars(self) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(21)))

        assert metrics.ma20_trend is not None

    @pytest.mark.parametrize("count", [20, 40, 59])
    def test_ma60_is_none_below_sixty_bars(self, count: int) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(count)))

        assert metrics.ma60 is None
        assert metrics.ma60_trend is None

    def test_ma60_appears_exactly_at_sixty_bars(self) -> None:
        closes = zigzag_closes(60)
        metrics = compute_technical_metrics(make_quotes(closes))

        assert metrics.ma60 == pytest.approx(naive_mean(closes))
        assert metrics.ma60_trend is None

    def test_ma60_trend_appears_at_sixty_one_bars(self) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(61)))

        assert metrics.ma60_trend is not None

    def test_uses_only_the_last_window(self) -> None:
        """MA20 只由最后 20 个收盘价决定：改掉更早的数据不应当影响它。"""
        closes = zigzag_closes(40)
        baseline = compute_technical_metrics(make_quotes(closes)).ma20

        disturbed = closes.copy()
        disturbed[0] = disturbed[0] + 100.0
        assert compute_technical_metrics(make_quotes(disturbed)).ma20 == pytest.approx(baseline)

    @pytest.mark.parametrize("count", [20, 21, 25, 60, 61, 100, 137])
    def test_tail_only_computation_is_bit_identical_to_the_full_series(self, count: int) -> None:
        """「只算 SMA 末尾」的优化必须与「先算完整数列再取尾」**逐位相同**。

        输出是快照（最后一个值 + 趋势要的最后两个值），前面那些位置从来不会被读到；
        但读到的必须是同一批数、同一套运算 —— 这里用 `repr` 比较浮点位模式，
        **不**用 `approx`，否则优化引入的精度漂移会被悄悄放过。
        """
        from app.indicators.series import last_defined, simple_moving_average, trend_of

        closes = zigzag_closes(count)
        quotes = make_quotes(closes)
        metrics = compute_technical_metrics(quotes)
        volumes = [bar.volume for bar in prepare_quotes(quotes)]

        expected_ma20 = simple_moving_average(closes, 20)
        expected_ma60 = simple_moving_average(closes, 60)
        expected_volume_ma = simple_moving_average(volumes, 20)

        assert repr(metrics.ma20) == repr(last_defined(expected_ma20))
        assert repr(metrics.ma60) == repr(last_defined(expected_ma60))
        assert repr(metrics.volume_ma20) == repr(last_defined(expected_volume_ma))
        assert metrics.ma20_trend == trend_of(expected_ma20)
        assert metrics.ma60_trend == trend_of(expected_ma60)


class TestMovingAverageTrend:
    """趋势三态：只看最新两个有效 MA，不做任何阈值判断。"""

    def test_rising(self) -> None:
        metrics = compute_technical_metrics(
            make_quotes([float(100 + index) for index in range(30)])
        )
        assert metrics.ma20_trend is TrendState.RISING

    def test_falling(self) -> None:
        metrics = compute_technical_metrics(
            make_quotes([float(200 - index) for index in range(30)])
        )
        assert metrics.ma20_trend is TrendState.FALLING

    def test_stable_on_flat_prices(self) -> None:
        metrics = compute_technical_metrics(make_quotes([50.0] * 30))

        assert metrics.ma20_trend is TrendState.STABLE
        assert metrics.ma20 == pytest.approx(50.0)

    def test_insufficient_data_returns_none(self) -> None:
        metrics = compute_technical_metrics(make_quotes([10.0] * 20))

        assert metrics.ma20_trend is None
        assert metrics.ma60_trend is None


# ---------------------------------------------------------------- MACD 边界


class TestMacdBoundaries:
    """DIF / DEA / Histogram / signal 的门槛并不相同，逐个钉住。"""

    def test_all_macd_fields_none_without_enough_bars(self) -> None:
        for count in (1, 12, 26, 33):
            metrics = compute_technical_metrics(make_quotes(zigzag_closes(count)))

            assert metrics.macd_dif is None, count
            assert metrics.macd_dea is None, count
            assert metrics.macd is None, count
            assert metrics.macd_signal is None, count

    def test_ready_threshold_constant(self) -> None:
        assert MACD_READY_BARS == 34
        assert MACD_SIGNAL_BARS == 35
        assert MACD_READY_BARS == 26 + 9 - 1

    def test_full_macd_at_thirty_four_bars(self) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(34)))

        assert metrics.macd_dif is not None
        assert metrics.macd_dea is not None
        assert metrics.macd is not None
        # 还没有"前一个交易日"的 DEA，无法判断交叉
        assert metrics.macd_signal is None

    def test_signal_appears_at_thirty_five_bars(self) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(35)))

        assert metrics.macd_signal is not None

    def test_histogram_identity_holds_at_every_threshold(self) -> None:
        for count in (34, 35, 60, 100):
            metrics = compute_technical_metrics(make_quotes(zigzag_closes(count)))

            assert metrics.macd_dif is not None
            assert metrics.macd_dea is not None
            assert metrics.macd == pytest.approx(2.0 * (metrics.macd_dif - metrics.macd_dea)), count


class TestMacdCrossBehaviour:
    """金叉 / 死叉是**事件**：交叉必然交替出现，两次交叉之间只能是 none。"""

    @staticmethod
    def _crosses(signals: list[MacdSignal | None]) -> list[tuple[int, MacdSignal]]:
        return [
            (index, signal)
            for index, signal in enumerate(signals)
            if signal in (MacdSignal.GOLDEN_CROSS, MacdSignal.DEATH_CROSS)
        ]

    def _signals(self, closes: list[float]) -> list[MacdSignal | None]:
        fast = exponential_moving_average(closes, 12)
        slow = exponential_moving_average(closes, 26)
        dif = difference_series(fast, slow)
        dea = exponential_moving_average(dif, 9)
        return detect_macd_signals(dif, dea)

    def test_fixture_has_known_crosses(self, technical_quotes: list[DailyQuote]) -> None:
        signals = self._signals(closes_of(technical_quotes))
        crosses = self._crosses(signals)

        assert [index for index, _ in crosses] == [35, 44, 55, 65, 75, 85, 95]
        assert [signal for _, signal in crosses] == [
            MacdSignal.DEATH_CROSS,
            MacdSignal.GOLDEN_CROSS,
            MacdSignal.DEATH_CROSS,
            MacdSignal.GOLDEN_CROSS,
            MacdSignal.DEATH_CROSS,
            MacdSignal.GOLDEN_CROSS,
            MacdSignal.DEATH_CROSS,
        ]

    def test_crosses_alternate_and_everything_between_is_none(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        """这条断言直接对应「连续位于 DEA 上方不能每天都报金叉」。"""
        signals = self._signals(closes_of(technical_quotes))
        crosses = self._crosses(signals)

        assert len(crosses) >= 6
        # DEA 成形之前根本无法比较两个交易日，这些位置必须是 None（而不是 "none"）
        assert all(signal is None for signal in signals[:MACD_READY_BARS])
        # 从第一个可比的位置起，才有"没有交叉"这个结论
        assert signals[MACD_READY_BARS] is MacdSignal.NONE
        assert crosses[0][0] == MACD_SIGNAL_BARS

        for (first_index, first), (second_index, second) in pairwise(crosses):
            assert first is not second, "相邻两次交叉必须方向相反"
            # 两次交叉之间不允许再出现任何交叉
            assert all(
                signals[index] is MacdSignal.NONE for index in range(first_index + 1, second_index)
            )

    def test_strong_oscillation_produces_regular_crosses(self) -> None:
        closes = zigzag_closes(100, step=2.0, down_step=2.0, cycle=10)
        signals = self._signals(closes)
        crosses = self._crosses(signals)

        assert len(crosses) >= 10
        assert all(signal is not None for signal in signals[34:])
        for (first_index, first), (second_index, second) in pairwise(crosses):
            assert first is not second
            assert all(
                signals[index] is MacdSignal.NONE for index in range(first_index + 1, second_index)
            )

    def test_steady_rise_does_not_repeat_golden_cross(self) -> None:
        """单边上涨时 DIF 稳定位于 DEA 上方：最多一次金叉，之后全是 none。"""
        closes = [50.0] * 40 + [50.0 + 0.5 * (index + 1) for index in range(60)]
        signals = self._signals(closes)

        golden = [
            index for index, signal in enumerate(signals) if signal is MacdSignal.GOLDEN_CROSS
        ]
        assert golden == [40]
        assert all(signal is MacdSignal.NONE for signal in signals[41:])


# ---------------------------------------------------------------- RSI


class TestRsiMetrics:
    """RSI 三个边界值与可用性门槛。"""

    def test_all_gains_is_100(self) -> None:
        metrics = compute_technical_metrics(make_quotes([float(10 + index) for index in range(30)]))

        assert metrics.rsi == pytest.approx(100.0)

    def test_all_losses_is_0(self) -> None:
        closes = [float(100 - index) for index in range(30)]
        metrics = compute_technical_metrics(make_quotes(closes))

        assert metrics.rsi == pytest.approx(0.0)

    def test_flat_is_50(self) -> None:
        metrics = compute_technical_metrics(make_quotes([50.0] * 30))

        assert metrics.rsi == pytest.approx(50.0)

    def test_insufficient_changes_returns_none(self) -> None:
        for count in (1, RSI_PERIOD):
            metrics = compute_technical_metrics(make_quotes(zigzag_closes(count)))
            assert metrics.rsi is None, count

    def test_available_at_fifteen_bars(self) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(RSI_PERIOD + 1)))

        assert metrics.rsi is not None

    @pytest.mark.parametrize("count", [15, 21, 34, 60, 100])
    def test_always_within_bounds_and_finite(self, count: int) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(count)))

        assert metrics.rsi is not None
        assert not math.isnan(metrics.rsi)
        assert not math.isinf(metrics.rsi)
        assert 0.0 <= metrics.rsi <= 100.0

    def test_mixed_series_is_strictly_inside_bounds(self) -> None:
        closes = zigzag_closes(60)
        metrics = compute_technical_metrics(make_quotes(closes))

        assert metrics.rsi is not None
        assert 0.0 < metrics.rsi < 100.0


# ---------------------------------------------------------------- 成交量


class TestVolumeMetrics:
    def test_volume_is_the_latest_bar(self) -> None:
        volumes = [100.0 * (index + 1) for index in range(25)]
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(25), volumes=volumes))

        assert metrics.volume == volumes[-1]

    def test_volume_ma20_matches_naive_mean(self) -> None:
        volumes = [100.0 * (index + 1) for index in range(25)]
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(25), volumes=volumes))

        assert metrics.volume_ma20 == pytest.approx(naive_mean(volumes[-20:]))

    def test_volume_ma20_is_none_below_twenty_bars(self) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(19)))

        assert metrics.volume is not None
        assert metrics.volume_ma20 is None

    def test_zero_volume_is_allowed(self) -> None:
        """停牌可以出现 0 成交量，这不是非法数据。"""
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(21), volumes=[0.0] * 21))

        assert metrics.volume == 0.0
        assert metrics.volume_ma20 == pytest.approx(0.0)


# ---------------------------------------------------------------- 数据质量


class TestInputValidation:
    """非法输入必须明确报错，而不是静默算出一个结果。"""

    def test_empty_input_raises(self) -> None:
        with pytest.raises(IndicatorInputError, match="为空"):
            compute_technical_metrics([])

    def test_duplicate_trade_date_raises(self) -> None:
        quotes = make_quotes([10.0, 11.0, 12.0])
        duplicated = [*quotes, quotes[-1]]

        with pytest.raises(IndicatorInputError, match="重复交易日"):
            compute_technical_metrics(duplicated)

    def test_duplicate_error_message_contains_the_date(self) -> None:
        quotes = make_quotes([10.0, 11.0])
        duplicated = [*quotes, quotes[0]]

        with pytest.raises(IndicatorInputError, match="2026-01-05"):
            compute_technical_metrics(duplicated)

    def test_non_positive_close_raises(self) -> None:
        for close in (0.0, -1.0):
            with pytest.raises(IndicatorInputError, match="收盘价"):
                compute_technical_metrics([broken_quote(high=11.0, low=0.0, close=close)])

    def test_high_below_max_of_open_close_raises(self) -> None:
        with pytest.raises(IndicatorInputError, match="最高价"):
            compute_technical_metrics([broken_quote(open_=9.0, high=9.5, low=9.0, close=10.0)])

    def test_low_above_min_of_open_close_raises(self) -> None:
        with pytest.raises(IndicatorInputError, match="最低价"):
            compute_technical_metrics([broken_quote(open_=10.0, high=11.0, low=10.5, close=10.2)])

    def test_negative_volume_raises(self) -> None:
        with pytest.raises(IndicatorInputError, match="成交量"):
            compute_technical_metrics([broken_quote(volume=-1.0)])

    def test_mixed_symbols_raise(self) -> None:
        quotes = [
            *make_quotes([10.0, 11.0], symbol="600519"),
            *make_quotes([20.0, 21.0], symbol="000001"),
        ]

        with pytest.raises(IndicatorInputError, match="多只标的"):
            compute_technical_metrics(quotes)

    def test_prepare_quotes_sorts_ascending(self) -> None:
        quotes = make_quotes([10.0, 11.0, 12.0])
        prepared = prepare_quotes(list(reversed(quotes)))

        assert [quote.trade_date for quote in prepared] == [quote.trade_date for quote in quotes]

    def test_unsorted_input_is_normalized_not_rejected(self) -> None:
        """乱序是允许的（会被排序），重复日期才是错误。"""
        closes = zigzag_closes(70)
        ordered = make_quotes(closes)

        shuffled = list(reversed(ordered))
        assert compute_technical_metrics(shuffled) == compute_technical_metrics(ordered)

    def test_validation_runs_on_all_bars_not_just_the_last(self) -> None:
        """早期的一根坏 K 线也要被拦住，不能只看最新一天。"""
        quotes = make_quotes([float(10 + index) for index in range(25)])
        broken = [broken_quote(trade_date=date(2026, 1, 5), close=-5.0), *quotes[1:]]

        with pytest.raises(IndicatorInputError, match="收盘价"):
            compute_technical_metrics(broken)


class TestDailyQuoteConstructionGuards:
    """顺带确认 `DailyQuote` 自己也会拦住明显非法的 K 线（防线不只一层）。"""

    def test_quote_rejects_inconsistent_bar(self) -> None:
        with pytest.raises(ValueError):
            DailyQuote(
                symbol="600519",
                trade_date=date(2026, 9, 18),
                open=10.0,
                high=10.5,
                low=9.0,
                close=12.0,
                volume=100.0,
            )

    def test_broken_quote_helper_bypasses_construction_guard(self) -> None:
        """说明测试里那个 helper 确实是"绕过构造校验"的，否则上面的防御性校验测不到。"""
        quote = broken_quote(close=-1.0)

        assert quote.close == -1.0
        assert isinstance(quote.trade_date, date)


# ---------------------------------------------------------------- 确定性


class TestDeterminism:
    """同一份输入，结果必须完全一致。"""

    def test_repeated_calls_are_identical(self, technical_quotes: list[DailyQuote]) -> None:
        first = compute_technical_metrics(technical_quotes)
        second = compute_technical_metrics(technical_quotes)

        assert first == second

    def test_input_order_does_not_change_the_result(self) -> None:
        quotes = make_quotes(zigzag_closes(80))

        assert compute_technical_metrics(quotes) == compute_technical_metrics(
            list(reversed(quotes))
        )

    def test_input_sequence_is_not_mutated(self) -> None:
        quotes = make_quotes(zigzag_closes(40))
        snapshot = list(quotes)

        compute_technical_metrics(quotes)

        assert quotes == snapshot

    def test_to_dict_is_stable(self, technical_quotes: list[DailyQuote]) -> None:
        first = compute_technical_metrics(technical_quotes).to_dict()
        second = compute_technical_metrics(technical_quotes).to_dict()

        assert first == second

    def test_adding_history_does_not_change_past_windows(self) -> None:
        """MA20 只看最后 20 根：追加更近的数据后，旧窗口的值仍应由同样的算法得出。"""
        closes = zigzag_closes(50)
        short = compute_technical_metrics(make_quotes(closes[:30]))

        assert short.ma20 == pytest.approx(naive_mean(closes[10:30]))


# ---------------------------------------------------------------- 模型契约


class TestModelContract:
    """字段类型不允许出现"数字 / 字符串混用"。"""

    def test_metric_field_types(self, technical_quotes: list[DailyQuote]) -> None:
        metrics = compute_technical_metrics(technical_quotes)

        for name in ("ma20", "ma60", "macd", "macd_dif", "macd_dea", "rsi", "volume"):
            value = getattr(metrics, name)
            assert value is None or isinstance(value, float), name

        assert isinstance(metrics.ma20_trend, TrendState)
        assert isinstance(metrics.macd_signal, MacdSignal)
        assert isinstance(metrics.price_basis, PriceBasis)

    def test_enum_values_are_the_contracted_strings(self) -> None:
        assert TrendState.RISING.value == "rising"
        assert TrendState.FALLING.value == "falling"
        assert TrendState.STABLE.value == "stable"
        assert MacdSignal.GOLDEN_CROSS.value == "golden_cross"
        assert MacdSignal.DEATH_CROSS.value == "death_cross"
        assert MacdSignal.NONE.value == "none"
        assert PriceBasis.RAW.value == "raw"

    def test_missing_values_serialize_as_null_not_zero(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        payload = compute_technical_metrics(make_quotes(zigzag_closes(19))).to_dict()

        for name in ("ma20", "ma60", "ma20_trend", "ma60_trend", "macd_signal"):
            assert payload[name] is None, name
        # 不足 20 根时 RSI / volume 仍然有值
        assert payload["rsi"] is not None
        assert payload["volume"] is not None

    def test_metrics_are_immutable(self, technical_quotes: list[DailyQuote]) -> None:
        metrics = compute_technical_metrics(technical_quotes)

        with pytest.raises((AttributeError, TypeError)):
            metrics.ma20 = 1.0  # type: ignore[misc]

    def test_trade_date_comes_from_the_newest_bar(self) -> None:
        quotes = make_quotes([10.0, 11.0, 12.0])
        newest = quotes[-1].trade_date

        assert compute_technical_metrics(quotes).trade_date == newest
        assert compute_technical_metrics(list(reversed(quotes))).trade_date == newest


class TestNoCalendarFilling:
    """不补交易日、不把缺口当 0。"""

    def test_missing_days_are_not_filled(self) -> None:
        """日期不连续（缺口）时，MA 仍然按"已有的 K 线根数"计算，不插值。"""
        start = date(2026, 1, 5)
        quotes = [
            DailyQuote(
                symbol="600519",
                trade_date=start + timedelta(days=index * 7),  # 每周一根，中间空 6 天
                open=float(10 + index),
                high=float(10 + index),
                low=float(10 + index),
                close=float(10 + index),
                volume=100.0,
            )
            for index in range(20)
        ]

        metrics = compute_technical_metrics(quotes)

        assert metrics.bar_count == 20
        assert metrics.ma20 == pytest.approx(naive_mean([float(10 + index) for index in range(20)]))

    def test_bar_count_reflects_the_real_number_of_bars(self) -> None:
        metrics = compute_technical_metrics(make_quotes(zigzag_closes(45)))

        assert metrics.bar_count == 45
