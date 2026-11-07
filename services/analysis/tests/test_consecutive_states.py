"""连续状态使用合成行情；不访问真实数据源和用户数据库。"""

from dataclasses import replace
from datetime import timedelta

import pytest

from app.indicators.family import FAMILY_FIELDS, family_series
from app.indicators.models import ConsecutiveWindow
from app.indicators.technical import compute_technical_metrics, consecutive_in_window
from app.screening.domain.rules import (
    consecutive_coverage_key,
    consecutive_value_key,
    iter_conditions,
    required_value_fields,
)
from app.screening.engine import ScreeningEngine
from app.screening.technical_adapter import build_technical_target, required_quote_days
from app.screening.universes.base import TargetDataStatus, classify_target
from app.screening.validator import ScreeningValidator
from tests.fakes import MappingQuoteProvider
from tests.helpers import cond, field_ref, group, make_quotes, rule
from tests.test_family_screening import PAIRS, event
from tests.test_screening_a_share_api import SAMPLE_STOCKS, a_share_client


def state(left, right, days=3, direction="consecutive_above"):
    return {**cond(left, direction, field_ref(right)), "consecutive_days": days}


def inspect(*leaves, logic="and"):
    report, parsed = ScreeningValidator().inspect(rule(*leaves, logic=logic))
    assert report.valid, report.errors
    return parsed, tuple(iter_conditions(parsed))


@pytest.mark.parametrize("left,right,period", PAIRS)
@pytest.mark.parametrize("days", [1, 3, 20])
@pytest.mark.parametrize("direction,price", [
    ("consecutive_above", 20.0), ("consecutive_below", 5.0),
])
def test_all_days_match_using_latest_valid_bars(left, right, period, days, direction, price):
    parsed, conditions = inspect(state(left, right, days, direction))
    quotes = make_quotes([10.0] * 140 + [price] * days)
    # Calendar gaps do not add bars or shorten the ending window.
    start = quotes[0].trade_date
    quotes = [replace(q, trade_date=start + timedelta(days=i * 4)) for i, q in enumerate(quotes)]
    target = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=conditions)
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    assert target.value_of(consecutive_value_key(conditions[0])) == direction
    assert classify_target(target, required_value_fields(parsed)) is TargetDataStatus.EVALUATED
    assert target.to_summary()["trade_date"] == quotes[-1].trade_date.isoformat()


@pytest.mark.parametrize("direction", ["consecutive_above", "consecutive_below"])
@pytest.mark.parametrize("bad_day", [0, 1, 2])
@pytest.mark.parametrize("equality", [False, True])
def test_any_one_day_fails_including_strict_equality(direction, bad_day, equality):
    left = [2.0] * 3 if direction == "consecutive_above" else [0.5] * 3
    left[bad_day] = 1.0 if equality else (0.5 if direction == "consecutive_above" else 2.0)
    assert consecutive_in_window(left, [1.0] * 3, direction, 3) == ("not_satisfied", True)
    # An older violation outside the ending window must not change the result.
    assert consecutive_in_window([0.0] + [2.0] * 3, [1.0] * 4, "consecutive_above", 3) == (
        "consecutive_above", True,
    )


@pytest.mark.parametrize("left,right,period", PAIRS)
@pytest.mark.parametrize("days", [1, 3, 20])
def test_insufficient_history_is_not_silently_shortened(left, right, period, days):
    parsed, conditions = inspect(state(left, right, days))
    target = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * (period + days - 2)), conditions=conditions,
    )
    assert target.value_of(consecutive_value_key(conditions[0])) is None
    assert target.value_of(consecutive_coverage_key(conditions[0])) is None
    assert classify_target(target, required_value_fields(parsed)) is TargetDataStatus.INSUFFICIENT
    assert ScreeningEngine([target]).run(parsed).matched_total == 0


@pytest.mark.parametrize("left,right", [([2.0, None, 2.0], [1.0] * 3), ([2.0] * 3, [1.0])])
def test_missing_indicator_value_or_bar_is_insufficient(left, right):
    assert consecutive_in_window(left, right, "consecutive_above", 3) == (None, False)


@pytest.mark.parametrize("value", [0, -1, 1.5, "abc", "", 21, True, None, "3"])
def test_backend_rejects_bad_consecutive_days(value):
    assert not ScreeningValidator().validate(rule(state("close", "bbi", value))).valid


@pytest.mark.parametrize("leaf", [
    {**event("nxx_decision", "nxx_bull", 10), "consecutive_days": 3},
    {**state("nxx_decision", "nxx_bull"), "lookback_days": 10},
    state("ma5", "ma20"), state("close", "ma20"), state("nxx_decision", "expma50"),
    cond("nxx_decision", "consecutive_above", 3),
    {**state("close", "bbi"), "value": {"field_ref": "bbi", "extra": 1}},
    {**group(state("close", "bbi")), "consecutive_days": 3},
])
def test_parameters_and_relations_are_not_reinterpreted(leaf):
    assert not ScreeningValidator().validate(rule(leaf)).valid


def test_default_days_serialization_and_independent_and_windows():
    default = cond("nxx_decision", "consecutive_above", field_ref("nxx_bull"))
    parsed, conditions = inspect(default, event("nxx_decision", "nxx_bull", 10))
    assert "consecutive_days" not in parsed.to_dict()["conditions"][0]
    assert "连续 3 个有效交易日" in conditions[0].label
    assert "均高于" in conditions[0].label
    quotes = make_quotes([10.0] * 140 + [20.0] * 3)
    target = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=conditions)
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    # No crossing remains in the last day, although the continuous state still holds.
    other, other_conditions = inspect(default, event("nxx_decision", "nxx_bull", 1))
    target = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=other_conditions)
    assert ScreeningEngine([target]).run(other).matched_total == 0


def test_all_family_states_share_series_and_preserve_other_metrics():
    quotes = make_quotes([10.0] * 140 + [20.0] * 20)
    leaves = [state(left, right, days)
              for (left, right, _), days in zip(PAIRS, (3, 1, 20), strict=True)]
    _, conditions = inspect(*leaves)
    target = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=conditions)
    series = family_series(quotes, FAMILY_FIELDS, 20)
    for condition in conditions:
        right = condition.value["field_ref"]
        left_values = [q.close for q in quotes[-20:]] if condition.field == "close" else (
            series[condition.field]
        )
        expected = consecutive_in_window(
            left_values, series[right], condition.operator.value, condition.consecutive_days,
        )[0]
        assert target.value_of(consecutive_value_key(condition)) == expected
    assert required_quote_days(tuple(conditions[1:2]), 120) == 24
    _, bbi = inspect(state("close", "bbi", 20))
    assert required_quote_days(bbi, 120) == 43
    baseline = compute_technical_metrics(quotes)
    # Adding a state plan must not change any already supported scalar/indicator.
    extra = compute_technical_metrics(quotes, consecutive_windows=(
        ConsecutiveWindow("nxx_decision", "nxx_bull", "consecutive_above", 20, "state", "cover"),
    ))
    for name, value in baseline.to_dict().items():
        assert extra.to_dict()[name] == value


def test_api_execution_insufficient_counts_boards_and_and_or():
    stocks = SAMPLE_STOCKS[:2]
    quotes = make_quotes([10.0] * 140 + [20.0] * 3)
    provider = MappingQuoteProvider({stocks[0].symbol: quotes, stocks[1].symbol: []})
    with a_share_client(provider, stocks=stocks) as client:
        fields = client.get("/screening/fields").json()["fields"]
        for name in ("nxx_decision", "expma12", "close"):
            assert "consecutive_below" in next(f for f in fields if f["name"] == name)["operators"]
        for logic in ("and", "or"):
            payload = rule(
                group(cond("board", "=", "main"), cond("board", "=", "star"), logic="or"),
                           group(event("nxx_decision", "nxx_bull", 10),
                                 state("nxx_decision", "nxx_bull", 3), logic=logic))
            response = client.post("/screening/run", json={"universe": "a_share", **payload})
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["matched_count"] == 1
            normalized = data["normalized_rule"]["conditions"][1]["conditions"][1]
            assert normalized["consecutive_days"] == 3
            assert data["data_unavailable_count"] == 0
            assert data["skipped_count"] == 1
        # A partially initialized indicator counts as insufficient, not as complete coverage.
    short = MappingQuoteProvider({stocks[0].symbol: make_quotes([10.0] * 99)})
    with a_share_client(short, stocks=stocks) as client:
        response = client.post("/screening/run", json={"universe": "a_share", **rule(
            state("nxx_decision", "nxx_bull", 3), state("nxx_decision", "nxx_bull", 20),
        )})
        assert response.status_code == 200
        assert response.json()["skipped_count"] == 1


def test_nxx_state_requests_full_history_once_and_old_cross_remains_unchanged():
    quotes = make_quotes([30.0] * 140 + [10.0] * 100 + [20.0] * 3)

    class Bulk(MappingQuoteProvider):
        async def fetch_daily_quotes_many(self, symbols, *, days=None):
            assert days is None
            self.calls.append((symbols[0], days))
            return {symbols[0]: quotes}

        async def fetch_daily_quotes(self, *args, **kwargs):
            pytest.fail("Must retain the existing bulk query path")

    provider = Bulk({})
    with a_share_client(provider, stocks=[SAMPLE_STOCKS[0]]) as client:
        response = client.post("/screening/run", json={"universe": "a_share", **rule(
            state("nxx_decision", "nxx_bull", 3), event("nxx_decision", "nxx_bull", 10),
            cond("ma120", ">", 0),
        )})
    assert response.status_code == 200, response.text
    assert provider.calls == [(SAMPLE_STOCKS[0].symbol, None)]
    _, cross_only = inspect(event("nxx_decision", "nxx_bull", 10))
    _, combined = inspect(event("nxx_decision", "nxx_bull", 10),
                          state("nxx_decision", "nxx_bull", 20))
    before = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=cross_only)
    after = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=combined)
    for name, value in before.technical.items():
        assert after.value_of(name) == value
