"""MA120 复用现有 SMA、有效行情日窗口和批量筛选路径；全为合成数据。"""

from dataclasses import replace
from datetime import timedelta

import pytest

from app.indicators.models import TrendState
from app.indicators.technical import compute_technical_metrics
from app.screening.domain.rules import event_coverage_key, iter_conditions
from app.screening.engine import ScreeningEngine
from app.screening.technical_adapter import build_technical_target, required_quote_days
from app.screening.validator import ScreeningValidator
from tests.fakes import MappingQuoteProvider
from tests.helpers import cond, field_ref, make_quotes, rule
from tests.test_screening_a_share_api import SAMPLE_STOCKS, a_share_client


def inspect(payload):
    report, parsed = ScreeningValidator().inspect(payload)
    assert report.valid, report.errors
    return parsed, tuple(iter_conditions(parsed))


def test_ma120_sma_uses_exactly_latest_120_closes():
    closes = [float(value) for value in range(1, 151)]
    metrics = compute_technical_metrics(make_quotes(closes))
    assert metrics.ma120 == pytest.approx(sum(closes[-120:]) / 120)
    assert metrics.ma120_trend is TrendState.RISING
    assert metrics.to_dict()["ma120"] == metrics.ma120
    assert metrics.to_dict()["ma120_trend"] == "rising"
    assert compute_technical_metrics(make_quotes(closes[:119])).ma120 is None
    exactly = compute_technical_metrics(make_quotes(closes[:120]))
    assert exactly.ma120 == pytest.approx(60.5)
    assert exactly.ma120_trend is None


@pytest.mark.parametrize("price,state", [(20.0, "rising"), (5.0, "falling"), (10.0, "stable")])
def test_ma120_trend_reuses_previous_effective_bar(price, state):
    parsed, conditions = inspect(rule(cond("ma120_trend", state)))
    target = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * 120 + [price]), conditions=conditions,
    )
    assert target.value_of("ma120_trend") == state
    assert ScreeningEngine([target]).run(parsed).matched_total == 1


@pytest.mark.parametrize("other", ["ma5", "ma10", "ma20", "ma60"])
@pytest.mark.parametrize("reverse", [False, True])
def test_ma120_numeric_references_both_directions(other, reverse):
    left, right = (other, "ma120") if reverse else ("ma120", other)
    parsed, conditions = inspect(rule(cond(left, ">" if reverse else "<", field_ref(right))))
    target = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([float(i) for i in range(1, 141)]), conditions=conditions,
    )
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    assert required_quote_days(conditions, 120) == 120


@pytest.mark.parametrize("days", [1, 5, 20])
@pytest.mark.parametrize("direction,price", [("crosses_above", 20.0), ("crosses_below", 5.0)])
def test_ma120_window_boundary_gaps_history_and_date(days, direction, price):
    leaf = {**cond("ma5", direction, field_ref("ma120")), "lookback_days": days}
    parsed, conditions = inspect(rule(leaf))
    assert required_quote_days(conditions, 120) == 120 + days
    quotes = make_quotes([10.0] * 120 + [price] * days)
    # 停牌 / 周末不补 K 线；最早事件仍在最近 N 根有效行情中。
    start = quotes[0].trade_date
    quotes = [replace(bar, trade_date=start + timedelta(days=i * 3))
              for i, bar in enumerate(quotes)]
    target = build_technical_target(SAMPLE_STOCKS[0], quotes, conditions=conditions)
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    assert target.to_summary()["trade_date"] == quotes[-1].trade_date.isoformat()
    continued = make_quotes([10.0] * 120 + [price] * (days + 1))
    target = build_technical_target(SAMPLE_STOCKS[0], continued, conditions=conditions)
    assert ScreeningEngine([target]).run(parsed).matched_total == 0
    short = build_technical_target(
        SAMPLE_STOCKS[0], make_quotes([10.0] * 119), conditions=conditions,
    )
    assert ScreeningEngine([short]).run(parsed).matched_total == 0
    assert short.value_of(event_coverage_key(conditions[0])) is None


@pytest.mark.parametrize("field,operator,value,expected", [
    ("ma120", ">", 5, 120),
    ("ma120_trend", "rising", None, 121),
    ("ma20", ">", 5, 20),
    ("ma60", ">", 5, 60),
    ("macd_signal", "=", "golden_cross", 120),
])
def test_minimum_read_plan_does_not_expand_unrelated_indicators(field, operator, value, expected):
    leaf = cond(field, operator) if value is None else cond(field, operator, value)
    _, conditions = inspect(rule(leaf))
    assert required_quote_days(conditions, 120) == expected


def test_http_metadata_engine_and_single_batch_read():
    class BulkQuotes(MappingQuoteProvider):
        bulk_calls = 0

        async def fetch_daily_quotes_many(self, symbols, *, days=None):
            self.bulk_calls += 1
            assert days == 125
            return {symbol: self._quotes[symbol][-days:] for symbol in symbols}

        async def fetch_daily_quotes(self, *args, **kwargs):
            pytest.fail("MA120 must keep the bulk path")

    stocks = SAMPLE_STOCKS[:2]
    provider = BulkQuotes({
        stock.symbol: make_quotes([10.0] * 120 + [20.0] * 5, symbol=stock.symbol)
        for stock in stocks
    })
    leaf = {**cond("ma5", "crosses_above", field_ref("ma120")), "lookback_days": 5}
    with a_share_client(provider, stocks=stocks) as client:
        metadata = client.get("/screening/fields").json()
        fields = {field["name"]: field for field in metadata["fields"]}
        assert fields["ma120"]["executable"]
        assert "crosses_below" in fields["ma120"]["operators"]
        assert "rising" in fields["ma120_trend"]["operators"]
        assert metadata["crossing_window_max_days"] == 20
        response = client.post("/screening/run", json={
            "universe": "a_share", **rule(leaf, cond("ma120", ">", 5)),
        })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["matched_count"] == body["evaluated_count"] == len(stocks)
    assert body["skipped_count"] == 0
    assert body["matched_stocks"][0]["conditions"][0]["actual"] == "crosses_above"
    assert provider.bulk_calls == 1


@pytest.mark.parametrize("leaf,days", [
    (cond("ma120_trend", "rising"), 121),
    (cond("ma120", "<", field_ref("ma60")), 120),
    (cond("ma5", "crosses_above", field_ref("ma120")), 121),
    (cond("ma120", "crosses_below", field_ref("ma60")), 121),
])
def test_http_ma120_without_explicit_window_gets_enough_history(leaf, days):
    stock = SAMPLE_STOCKS[0]
    provider = MappingQuoteProvider({stock.symbol: make_quotes([10.0] * 120 + [20.0])})
    with a_share_client(provider, stocks=[stock]) as client:
        response = client.post("/screening/run", json={"universe": "a_share", **rule(leaf)})
    assert response.status_code == 200, response.text
    assert response.json()["matched_count"] == response.json()["evaluated_count"] == 1
    assert response.json()["skipped_count"] == 0
    assert provider.calls == [(stock.symbol, days)]
