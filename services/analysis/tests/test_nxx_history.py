"""NXX 稳定历史起点回归；仅使用合成行情和模拟数据源。"""

import math
from dataclasses import replace
from datetime import timedelta

import pytest

from app.indicators.family import NXX_FIELDS, family_series, jcx_series
from app.indicators.models import IndicatorInputError
from app.indicators.series import detect_moving_average_cross
from app.indicators.technical import compute_technical_metrics
from app.screening import technical_adapter
from app.screening.engine import ScreeningEngine
from app.screening.technical_adapter import build_technical_target
from tests.fakes import MappingQuoteProvider
from tests.helpers import cond, field_ref, make_quotes, rule
from tests.test_family_screening import event, inspect, reference_ema
from tests.test_screening_a_share_api import SAMPLE_STOCKS, a_share_client


def history(count):
    quotes = make_quotes([10 + math.sin(i / 8) + i / 300 for i in range(count)])
    return [replace(q, open=q.close + 0.1, high=q.close + 0.3, low=q.close - 0.2)
            for q in quotes]


def events(series):
    left, right = series["nxx_decision"], series["nxx_bull"]
    return [None] + [detect_moving_average_cross(left[i - 1:i + 1], right[i - 1:i + 1])
                     for i in range(1, len(left))]


@pytest.mark.parametrize("count", [99, 100, 120, 149, 240])
def test_append_keeps_every_existing_ema_and_event(count):
    quotes = history(count + 1)
    before = family_series(quotes[:-1], NXX_FIELDS, count)
    after = family_series(quotes, NXX_FIELDS, count + 1)
    for name, period in (("nxx_decision", 39), ("nxx_bull", 99)):
        assert len(before[name]) == count
        assert before[name] == pytest.approx(after[name][:-1])
        assert after[name] == pytest.approx(reference_ema(jcx_series(quotes), period))
    assert events(before) == events(after)[:-1]


def test_each_historical_prefix_equals_same_dates_without_future_bars():
    quotes = history(260)
    complete = family_series(quotes, NXX_FIELDS, len(quotes))
    complete_events = events(complete)
    assert "crosses_above" in complete_events and "crosses_below" in complete_events
    for end in range(99, len(quotes)):
        prefix = family_series(quotes[:end], NXX_FIELDS, end)
        for name in NXX_FIELDS:
            assert prefix[name] == pytest.approx(complete[name][:end])
        assert events(prefix) == complete_events[:end]


@pytest.mark.parametrize("days", [1, 10, 20])
@pytest.mark.parametrize("direction,price", [("crosses_above", 20.0), ("crosses_below", 5.0)])
def test_window_counts_valid_bars_includes_latest_and_excludes_older_event(days, direction, price):
    quotes = make_quotes([10.0] * 140 + [price] * (days + 1))
    start = quotes[0].trade_date
    quotes = [replace(q, trade_date=start + timedelta(days=i * 3)) for i, q in enumerate(quotes)]
    parsed, conditions = inspect(event("nxx_decision", "nxx_bull", days, direction))
    at_boundary = build_technical_target(SAMPLE_STOCKS[0], quotes[:-1], conditions=conditions)
    after_boundary = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=conditions)
    assert ScreeningEngine([at_boundary]).run(parsed).matched_total == 1
    assert ScreeningEngine([after_boundary]).run(parsed).matched_total == 0
    assert at_boundary.to_summary()["trade_date"] == quotes[-2].trade_date.isoformat()
    if days == 1:
        default, _ = inspect(event("nxx_decision", "nxx_bull", direction=direction))
        assert ScreeningEngine([at_boundary]).run(default) == (
            ScreeningEngine([at_boundary]).run(parsed)
        )


@pytest.mark.parametrize("days", [1, 10])
@pytest.mark.parametrize("long_ma_window", [False, True])
def test_nxx_requests_all_history_without_changing_other_indicator_inputs(
    monkeypatch, days, long_ma_window,
):
    quotes = history(260)
    captured = []
    original = technical_adapter.compute_technical_metrics

    def capture(bars, **kwargs):
        assert len(bars) == (140 if long_ma_window else 120)
        assert kwargs["nxx_history"] == quotes
        actual = original(bars, **kwargs)
        baseline = original(bars, **{k: v for k, v in kwargs.items() if k != "nxx_history"})
        for name in ("ma20", "ma60", "ma120", "macd_dif", "macd_dea", "macd", "rsi",
                     "bbi", "expma12", "expma50", "volume_ma20"):
            assert getattr(actual, name) == getattr(baseline, name)
        for key, value in baseline.ma_crosses.items():
            if "nxx" not in key:
                assert actual.ma_crosses[key] == value
        full = family_series(quotes, NXX_FIELDS, 2)
        assert actual.nxx_bull == full["nxx_bull"][-1]
        assert actual.nxx_decision == full["nxx_decision"][-1]
        captured.append(actual)
        return actual

    class Bulk(MappingQuoteProvider):
        async def fetch_daily_quotes_many(self, symbols, *, days=None):
            assert days is None
            assert symbols == [SAMPLE_STOCKS[0].symbol]
            return {symbols[0]: quotes}

        async def fetch_daily_quotes(self, *args, **kwargs):
            pytest.fail("NXX must retain the existing bulk path")

    monkeypatch.setattr(technical_adapter, "compute_technical_metrics", capture)
    payload = rule(
        event("nxx_decision", "nxx_bull", days),
        cond("ma20", ">", field_ref("ma60")), cond("ma120", ">", 0),
        cond("macd_dif", ">", -100), cond("rsi", ">=", 0),
        event("expma12", "expma50", 5), event("close", "bbi", 5),
        cond("volume_ma20", ">=", 0),
    )
    if long_ma_window:
        payload["conditions"].append(event("ma5", "ma120", 20))
    with a_share_client(Bulk({}), stocks=[SAMPLE_STOCKS[0]]) as client:
        response = client.post("/screening/run", json={"universe": "a_share", **payload})
    assert response.status_code == 200, response.text
    assert len(captured) == 1


def test_single_provider_uses_all_history_only_for_nxx():
    provider = MappingQuoteProvider({SAMPLE_STOCKS[0].symbol: history(260)})
    with a_share_client(provider, stocks=[SAMPLE_STOCKS[0]]) as client:
        nxx = client.post("/screening/run", json={
            "universe": "a_share", **rule(event("nxx_decision", "nxx_bull", 10)),
        })
        ordinary = client.post("/screening/run", json={
            "universe": "a_share", **rule(cond("ma20", ">", 0)),
        })
    assert nxx.status_code == ordinary.status_code == 200
    assert provider.calls == [(SAMPLE_STOCKS[0].symbol, None), (SAMPLE_STOCKS[0].symbol, 120)]


def test_nxx_history_cannot_contain_a_future_latest_bar():
    quotes = history(150)
    with pytest.raises(IndicatorInputError, match="截至同一有效交易日"):
        compute_technical_metrics(
            quotes[:-1], required_fields=NXX_FIELDS, nxx_history=quotes,
        )


def test_nxx_uses_chronological_order_even_if_input_is_reversed():
    quotes = history(260)
    forward = compute_technical_metrics(quotes, required_fields=NXX_FIELDS)
    backward = compute_technical_metrics(list(reversed(quotes)), required_fields=NXX_FIELDS)
    assert forward == backward
