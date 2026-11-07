"""固定公式及板块的合成数据验收，不访问真实行情接口或生产数据库。"""

from dataclasses import replace
from datetime import timedelta

import pytest

from app.domain.stock import Exchange
from app.indicators.family import EMA_HISTORY_BARS, family_series, jcx_series
from app.indicators.technical import compute_technical_metrics
from app.screening.boards import classify_board
from app.screening.domain.rules import event_coverage_key, iter_conditions, required_value_fields
from app.screening.engine import ScreeningEngine
from app.screening.technical_adapter import build_technical_target, required_quote_days
from app.screening.universes.base import TargetDataStatus, classify_target
from app.screening.validator import ScreeningValidator
from tests.fakes import MappingQuoteProvider
from tests.helpers import cond, field_ref, group, make_quotes, rule
from tests.test_screening_a_share_api import SAMPLE_STOCKS, a_share_client

PAIRS = [("nxx_decision", "nxx_bull", 99), ("close", "bbi", 24), ("expma12", "expma50", 50)]


def reference_ema(values, period):
    result = [None] * len(values)
    if len(values) < period:
        return result
    previous = sum(values[:period]) / period
    result[period - 1] = previous
    for index in range(period, len(values)):
        previous = values[index] * (2 / (period + 1)) + previous * (1 - 2 / (period + 1))
        result[index] = previous
    return result


def inspect(leaf):
    report, parsed = ScreeningValidator().inspect(rule(leaf))
    assert report.valid, report.errors
    return parsed, tuple(iter_conditions(parsed))


def event(left, right, days=None, direction="crosses_above"):
    leaf = cond(left, direction, field_ref(right))
    if days is not None:
        leaf["lookback_days"] = days
    return leaf


def test_jcx_ohlc_weights_and_recursive_formulas():
    quotes = make_quotes([10.0 + i * i / 100 for i in range(125)])
    quotes = [replace(q, high=q.close + 4, low=q.close - 2, open=q.close + 1) for q in quotes]
    expected_jcx = [(q.high + q.low + q.open + 2 * q.close) / 5 for q in quotes]
    assert jcx_series(quotes) == expected_jcx
    metrics = compute_technical_metrics(quotes)
    for name, values, period in (
        ("nxx_decision", expected_jcx, 39), ("nxx_bull", expected_jcx, 99),
        ("expma12", [q.close for q in quotes], 12),
        ("expma50", [q.close for q in quotes], 50),
    ):
        history = values if name.startswith("nxx_") else values[-120:]
        assert getattr(metrics, name) == pytest.approx(reference_ema(history, period)[-1])
    expected_bbi = sum(sum(q.close for q in quotes[-n:]) / n for n in (3, 6, 12, 24)) / 4
    assert metrics.bbi == pytest.approx(expected_bbi)
    assert metrics.expma12 != pytest.approx(sum(q.close for q in quotes[-12:]) / 12)


@pytest.mark.parametrize("left,right,period", PAIRS)
@pytest.mark.parametrize("days", [1, 5, 7, 20])
def test_cross_window_edges_gaps_and_no_repeat(left, right, period, days):
    parsed, conditions = inspect(event(left, right, days))
    closes = [10.0] * EMA_HISTORY_BARS + [20.0] * days
    quotes = make_quotes(closes)
    start = quotes[0].trade_date
    quotes = [replace(q, trade_date=start + timedelta(days=i * 3)) for i, q in enumerate(quotes)]
    target = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=conditions)
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    assert target.to_summary()["trade_date"] == quotes[-1].trade_date.isoformat()
    assert classify_target(target, required_value_fields(parsed)) is TargetDataStatus.EVALUATED
    continued = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes(closes + [20.0]), conditions=conditions,
    )
    assert ScreeningEngine([continued]).run(parsed).matched_total == 0
    short = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * period), conditions=conditions,
    )
    assert short.value_of(event_coverage_key(conditions[0])) is None
    assert ScreeningEngine([short]).run(parsed).matched_total == 0


def test_nxx_downward_equality_and_partial_window():
    parsed, conditions = inspect(event("nxx_decision", "nxx_bull", 5, "crosses_below"))
    target = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * 99 + [5.0]), conditions=conditions,
    )
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    assert classify_target(target, required_value_fields(parsed)) is TargetDataStatus.INSUFFICIENT
    equal = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * 120), conditions=conditions,
    )
    assert ScreeningEngine([equal]).run(parsed).matched_total == 0


@pytest.mark.parametrize("left,right,period", PAIRS)
def test_n1_is_old_shape_and_recursive_seed_is_independent_of_other_conditions(left, right, period):
    old, _ = inspect(event(left, right))
    one, _ = inspect(event(left, right, 1))
    quotes = make_quotes([10.0] * 119 + [20.0])
    target = build_technical_target(SAMPLE_STOCKS[0], quotes)
    assert ScreeningEngine([target]).run(old) == ScreeningEngine([target]).run(one)
    extended = make_quotes([100.0] * 30 + [q.close for q in quotes])
    for name in ("expma12", "expma50"):
        assert getattr(compute_technical_metrics(extended), name) == getattr(
            compute_technical_metrics(quotes), name,
        )
    _, conditions = inspect(event(left, right, 20))
    assert required_quote_days(conditions, 120) == (44 if right == "bbi" else 120)


@pytest.mark.parametrize("left,right,period", PAIRS)
@pytest.mark.parametrize("days", [0, -1, 1.5, "abc", "", 21, True, "7"])
def test_bad_window_values_are_rejected(left, right, period, days):
    assert not ScreeningValidator().validate(rule(event(left, right, days))).valid


@pytest.mark.parametrize("leaf", [
    event("close", "bbi", 5, "crosses_below"),
    event("expma12", "expma50", 5, "crosses_below"),
    event("nxx_bull", "nxx_decision", 5),
    event("ma5", "bbi", 5), cond("nxx_decision", ">", 1),
    cond("expma12", "rising"), cond("bbi", "rising"),
])
def test_scope_is_limited_to_requested_relations(leaf):
    assert not ScreeningValidator().validate(rule(leaf)).valid


@pytest.mark.parametrize("symbol,exchange,expected", [
    ("600001", Exchange.SSE, "main"), ("601001", Exchange.SSE, "main"),
    ("603001", Exchange.SSE, "main"), ("605001", Exchange.SSE, "main"),
    ("000001", Exchange.SZSE, "main"), ("001001", Exchange.SZSE, "main"),
    ("002001", Exchange.SZSE, "main"), ("003001", Exchange.SZSE, "main"),
    ("688001", Exchange.SSE, "star"), ("689009", Exchange.SSE, "star"),
    ("300001", Exchange.SZSE, "chinext"), ("301001", Exchange.SZSE, "chinext"),
    ("302132", Exchange.SZSE, "chinext"), ("920001", Exchange.BSE, "beijing"),
    ("830001", Exchange.BSE, "beijing"), ("430001", Exchange.BSE, "beijing"),
    ("920001", Exchange.SSE, None), ("688001", Exchange.SZSE, None),
    ("not-a-stock", Exchange.BSE, None),
])
def test_exchange_precedes_code_classification(symbol, exchange, expected):
    assert classify_board(symbol, exchange) == expected


@pytest.mark.parametrize("left,right,period", PAIRS + [("ma5", "ma120", 120)])
@pytest.mark.parametrize("logic", ["and", "or"])
@pytest.mark.parametrize("board,symbol,exchange", [
    ("star", "688001", Exchange.SSE), ("main", "000001", Exchange.SZSE),
    ("chinext", "301001", Exchange.SZSE),
])
def test_board_combinations_keep_boolean_semantics(
    left, right, period, logic, board, symbol, exchange,
):
    stock = replace(SAMPLE_STOCKS[0], symbol=symbol, exchange=exchange)
    payload = group(cond("board", "=", board), event(left, right, 5), logic=logic)
    report, parsed = ScreeningValidator().inspect(payload)
    assert report.valid
    target = build_technical_target(stock, make_quotes([10.0] * 120 + [20.0]),
                                    conditions=tuple(iter_conditions(parsed)))
    assert ScreeningEngine([target]).run(parsed).matched_total == 1


def test_static_only_board_fetches_no_quotes_and_includes_bse():
    stocks = [
        replace(SAMPLE_STOCKS[0], symbol="688001", exchange=Exchange.SSE),
        replace(SAMPLE_STOCKS[0], symbol="920001", exchange=Exchange.BSE),
    ]
    provider = MappingQuoteProvider({})
    with a_share_client(provider, stocks=stocks) as client:
        response = client.post("/screening/run", json={
            "universe": "a_share_all", **rule(cond("board", "=", "beijing")),
        })
    assert response.status_code == 200, response.text
    assert response.json()["matched_count"] == 1
    assert response.json()["universe_size"] == 2
    assert response.json()["skipped_count"] == response.json()["data_unavailable_count"] == 0
    assert not provider.calls


def test_bse_quotes_use_explicit_exchange_and_bulk_path():
    stock = replace(SAMPLE_STOCKS[0], symbol="920001", exchange=Exchange.BSE)

    class Bulk(MappingQuoteProvider):
        async def fetch_daily_quotes_many(self, symbols, *, days=None):
            assert symbols == ["920001.BJ"]
            assert days == 29
            return {symbols[0]: make_quotes([10.0] * 24 + [20.0] * 5, symbol=stock.symbol)}

        async def fetch_daily_quotes(self, *args, **kwargs):
            pytest.fail("must not open one database connection per stock")

    with a_share_client(Bulk({}), stocks=[stock]) as client:
        response = client.post("/screening/run", json={
            "universe": "a_share_all",
            **rule(cond("board", "=", "beijing"), event("close", "bbi", 5)),
        })
    assert response.status_code == 200, response.text
    assert response.json()["matched_count"] == response.json()["evaluated_count"] == 1


def test_only_requested_indicator_families_are_calculated():
    quotes = make_quotes([10.0] * 120)
    assert family_series(quotes, frozenset(), 2) == {}
    _, conditions = inspect(event("close", "bbi", 5))
    target = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=conditions)
    assert target.value_of("nxx_decision") is target.value_of("macd") is None


def test_nxx_and_existing_ma_numeric_comparison():
    payload = rule(event("nxx_decision", "nxx_bull", 5), cond("ma20", ">", field_ref("ma60")))
    report, parsed = ScreeningValidator().inspect(payload)
    assert report.valid
    target = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * 120 + [20.0]),
        conditions=tuple(iter_conditions(parsed)),
    )
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
