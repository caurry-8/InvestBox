"""最近 N 根有效 K 线交叉：纯合成行情，不连接真实数据库。"""

from dataclasses import replace
from datetime import timedelta

import pytest

from app.indicators.models import IndicatorInputError
from app.indicators.technical import _compute_macd, _macd_series, crossing_in_window
from app.screening.domain.fields import MA_FIELDS
from app.screening.domain.rules import iter_conditions, required_value_fields
from app.screening.engine import ScreeningEngine
from app.screening.technical_adapter import build_technical_target, required_quote_days
from app.screening.universes.base import TargetDataStatus, classify_target
from app.screening.validator import ScreeningValidator
from tests.fakes import MappingQuoteProvider
from tests.helpers import cond, field_ref, group, make_quotes, rule
from tests.test_screening_a_share_api import SAMPLE_STOCKS, a_share_client


def event(left="ma5", right="ma20", direction="crosses_above", days=None):
    leaf = cond(left, direction, field_ref(right))
    if days is not None:
        leaf["lookback_days"] = days
    return leaf


def macd(direction="golden_cross", days=None):
    leaf = cond("macd_signal", "=", direction)
    if days is not None:
        leaf["lookback_days"] = days
    return leaf


def evaluate(closes, payload):
    report, parsed = ScreeningValidator().inspect(payload)
    assert report.valid, report.errors
    conditions = tuple(iter_conditions(parsed))
    target = build_technical_target(SAMPLE_STOCKS[0], make_quotes(closes), conditions=conditions)
    return (
        ScreeningEngine([target]).run(parsed),
        classify_target(target, required_value_fields(parsed)),
    )


@pytest.mark.parametrize("left,right", [(a, b) for a in MA_FIELDS for b in MA_FIELDS if a != b])
@pytest.mark.parametrize("direction", ["crosses_above", "crosses_below"])
def test_all_pairs_window_and_old_single_day(left, right, direction):
    short_left = int(left[2:]) < int(right[2:])
    rise = (direction == "crosses_above") == short_left
    closes = [10.0] * max(int(left[2:]), int(right[2:])) + [20.0 if rise else 5.0]
    old, status = evaluate(closes, rule(event(left, right, direction)))
    one, one_status = evaluate(closes, rule(event(left, right, direction, 1)))
    assert old == one and status == one_status == TargetDataStatus.EVALUATED
    assert one.matched_total == 1
    continued, _ = evaluate(closes + [closes[-1]], rule(event(left, right, direction, 1)))
    recent, _ = evaluate(closes + [closes[-1]], rule(event(left, right, direction, 2)))
    assert continued.matched_total == 0 and recent.matched_total == 1


@pytest.mark.parametrize("position", [1, 2, 5, 20])
@pytest.mark.parametrize("price,direction", [(20.0, "crosses_above"), (5.0, "crosses_below")])
def test_event_at_each_window_position_and_outside(position, price, direction):
    closes = [10.0] * 60 + [price] * position
    included, _ = evaluate(closes, rule(event(direction=direction, days=position)))
    assert included.matched_total == 1
    if position > 1:
        outside, _ = evaluate(closes, rule(event(direction=direction, days=position - 1)))
        assert outside.matched_total == 0


@pytest.mark.parametrize("right", MA_FIELDS)
@pytest.mark.parametrize("direction,price", [("crosses_above", 20.0), ("crosses_below", 5.0)])
def test_close_cross_and_numeric_are_distinct(right, direction, price):
    closes = [10.0] * int(right[2:]) + [price, price]
    recent, _ = evaluate(closes, rule(event("close", right, direction, 2), cond("close", ">", 0)))
    latest, _ = evaluate(closes, rule(event("close", right, direction, 1)))
    assert recent.matched_total == 1 and latest.matched_total == 0
    old, _ = evaluate(closes, rule(event("close", right, direction)))
    assert old == latest


@pytest.mark.parametrize("direction", ["golden_cross", "death_cross"])
def test_macd_window_uses_original_initialization_and_boundaries(direction):
    closes = [10.0] * 60 + [20.0] * 25 + [5.0] * 25
    _, _, signals = _macd_series(closes)
    index = next(i for i, signal in enumerate(signals) if signal == direction)
    for offset in (0, 1, 4, 19):
        values = closes[:index + offset + 1]
        old, status = evaluate(values, rule(macd(direction)))
        one, one_status = evaluate(values, rule(macd(direction, 1)))
        assert old == one and status == one_status
        assert one.matched_total == int(_compute_macd(values)[3] == direction)
        window, _ = evaluate(values, rule(macd(direction, offset + 1)))
        assert window.matched_total == 1
        if offset:
            outside, _ = evaluate(values, rule(macd(direction, offset)))
            assert outside.matched_total == 0


@pytest.mark.parametrize("events,expected", [
    ([None, "crosses_above"], ("crosses_above", False)),
    ([None, "none"], (None, False)),
    (["none", "none"], ("none", True)),
    (["crosses_above"], ("crosses_above", False)),
    ([], (None, False)),
])
def test_partial_window_does_not_claim_confirmed_absence(events, expected):
    assert crossing_in_window(events, "crosses_above", 2) == expected


@pytest.mark.parametrize("leaf,closes", [
    (event(days=5), [10.0] * 20 + [20.0]),
    (macd(days=5), [10.0] * 34 + [20.0]),
])
def test_confirmed_hit_with_partial_window_is_still_insufficient(leaf, closes):
    outcome, status = evaluate(closes, rule(leaf))
    assert outcome.matched_total == 1 and status is TargetDataStatus.INSUFFICIENT


def test_ma_required_history_and_equality():
    payload = rule(event("ma20", "ma60", days=5))
    for size in (60, 64, 65):
        outcome, status = evaluate([10.0] * size, payload)
        assert outcome.matched_total == 0
        expected = TargetDataStatus.EVALUATED if size == 65 else TargetDataStatus.INSUFFICIENT
        assert status is expected
        assert outcome.failed[0].outcomes[0].actual == ("none" if size == 65 else None)


@pytest.mark.parametrize("days", [0, -1, 21, True, 1.5, "2", None])
def test_invalid_windows_rejected(days):
    for leaf in (event(), macd(), event("close", "ma60")):
        assert not ScreeningValidator().validate(rule({**leaf, "lookback_days": days})).valid


def test_window_only_allowed_for_events_and_roundtrips():
    validator = ScreeningValidator()
    assert not validator.validate({**rule(event()), "lookback_days": 5}).valid
    for leaf in (cond("close", ">", 5), cond("macd_signal", "=", "none")):
        assert not validator.validate(rule({**leaf, "lookback_days": 1})).valid
    old = rule(event())
    assert validator.validate(old).normalized_rule == old
    recent = rule(event(days=20), macd(days=5))
    assert validator.validate(recent).normalized_rule == recent


def test_sparse_dates_keep_effective_bars_and_actual_date():
    _, parsed = ScreeningValidator().inspect(rule(event("close", "ma20", days=2)))
    quotes = make_quotes([10.0] * 60 + [20.0, 20.0])
    quotes[-2:] = [replace(q, trade_date=q.trade_date + timedelta(days=60)) for q in quotes[-2:]]
    target = build_technical_target(
        SAMPLE_STOCKS[0], quotes, conditions=tuple(iter_conditions(parsed)),
    )
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    assert target.to_summary()["trade_date"] == quotes[-1].trade_date.isoformat()
    # 缺一整天不虚构 K 线；只有 20 根时前值缺失。
    insufficient, status = evaluate([10.0] * 19 + [20.0], rule(event("close", "ma20")))
    assert insufficient.matched_total == 0 and status is TargetDataStatus.INSUFFICIENT
    with pytest.raises(IndicatorInputError):
        build_technical_target(SAMPLE_STOCKS[0], quotes + [quotes[-1]])


def test_both_directions_in_same_window_and_boolean_groups():
    closes = [10.0] * 60 + [20.0, 5.0]
    for logic, expected in (("and", 1), ("or", 1)):
        outcome, _ = evaluate(closes, group(
            event("close", "ma20", "crosses_above", 2),
            event("close", "ma20", "crosses_below", 2), logic=logic,
        ))
        assert outcome.matched_total == expected


def test_read_plan_preserves_recursive_indicator_seed_and_skips_unrelated_math(monkeypatch):
    from app.indicators import technical

    _, parsed = ScreeningValidator().inspect(rule(event("close", "ma60", days=20)))
    conditions = tuple(iter_conditions(parsed))
    assert required_quote_days(conditions, 120) == 80
    _, parsed_macd = ScreeningValidator().inspect(rule(macd(days=20)))
    assert required_quote_days(tuple(iter_conditions(parsed_macd)), 120) == 120
    monkeypatch.setattr(
        technical, "_macd_series", lambda _: pytest.fail("unrelated MACD calculation"),
    )
    monkeypatch.setattr(
        technical, "wilder_rsi", lambda *_: pytest.fail("unrelated RSI calculation"),
    )
    target = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * 80), conditions=conditions,
    )
    assert target.value_of("rsi") is None and target.value_of("macd") is None


def test_http_partial_match_counts_and_minimum_read_plan():
    stock = SAMPLE_STOCKS[0]
    provider = MappingQuoteProvider({stock.symbol: make_quotes([10.0] * 20 + [20.0])})
    with a_share_client(provider, stocks=[stock]) as client:
        assert client.get("/screening/fields").json()["crossing_window_max_days"] == 20
        response = client.post(
            "/screening/run", json={"universe": "a_share", **rule(event(days=5))},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["matched_count"] == body["skipped_count"] == 1
    assert body["evaluated_count"] == 0
    assert body["matched_stocks"][0]["data_status"] == "insufficient"
    assert "最近 5 个有效交易日" in body["matched_stocks"][0]["conditions"][0]["label"]
    assert provider.calls == [(stock.symbol, 25)]


def test_bulk_read_once_and_mixed_dependencies():
    class BulkQuotes(MappingQuoteProvider):
        bulk_calls = 0

        async def fetch_daily_quotes_many(self, symbols, *, days=None):
            self.bulk_calls += 1
            assert days == 65
            return {symbol: self._quotes[symbol][-days:] for symbol in symbols}

        async def fetch_daily_quotes(self, *args, **kwargs):
            pytest.fail("should keep the bulk path, no per-stock calls")

    stocks = SAMPLE_STOCKS[:2]
    provider = BulkQuotes({s.symbol: make_quotes([10.0] * 65, symbol=s.symbol) for s in stocks})
    payload = rule(event("close", "ma60", days=5), cond("ma20", ">", field_ref("ma60")))
    with a_share_client(provider, stocks=stocks) as client:
        response = client.post("/screening/run", json={"universe": "a_share", **payload})
    assert response.status_code == 200, response.text
    assert response.json()["evaluated_count"] == 2
    assert provider.bulk_calls == 1
    # 市值等非技术字段不能被误认为 MA；混合条件仍只按真正的技术依赖取行情。
    _, parsed = ScreeningValidator().inspect(rule(
        event("close", "ma60", days=20), cond("market_cap", ">", 1),
    ))
    assert required_quote_days(tuple(iter_conditions(parsed)), 120) == 80
