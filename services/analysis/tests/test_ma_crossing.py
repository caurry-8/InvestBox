"""均线字段关系的合成行情回归测试，不访问真实 SQLite。"""

from __future__ import annotations

import pytest

from app.indicators.series import detect_moving_average_cross, simple_moving_average
from app.indicators.technical import compute_technical_metrics
from app.screening.domain.fields import MA_FIELDS, get_field
from app.screening.domain.rules import moving_average_cross_key, required_value_fields
from app.screening.engine import ScreeningEngine
from app.screening.technical_adapter import build_technical_target
from app.screening.universes.base import TargetDataStatus, classify_target
from app.screening.validator import ScreeningValidator
from tests.fakes import MappingQuoteProvider
from tests.helpers import cond, field_ref, group, make_quotes, rule
from tests.test_screening_a_share_api import SAMPLE_STOCKS, a_share_client


@pytest.mark.parametrize(("left", "right", "expected"), [
    ([9, 11], [10, 10], "crosses_above"),
    ([11, 9], [10, 10], "crosses_below"),
    ([10, 11], [10, 10], "crosses_above"),
    ([10, 9], [10, 10], "crosses_below"),
    ([9, 10], [10, 10], "none"),
    ([11, 10], [10, 10], "none"),
    ([11, 12], [10, 10], "none"),
    ([9, 8], [10, 10], "none"),
    ([10, 10], [10, 10], "none"),
    ([None, 11], [10, 10], None),
    ([9, 11], [None, 10], None),
    ([9, None], [10, 10], None),
    ([9, 11], [10, None], None),
    ([11], [10], None),
])
def test_cross_boundaries(left, right, expected):
    assert detect_moving_average_cross(left, right) == expected


PAIRS = [(left, right) for left in MA_FIELDS for right in MA_FIELDS if left != right]


@pytest.mark.parametrize(("left", "right"), PAIRS)
@pytest.mark.parametrize(("operator", "price"), [
    ("crosses_above", 20.0), ("crosses_below", 5.0),
])
def test_every_ordered_pair_and_direction(left, right, operator, price):
    # 等值均线后改变最后一天价格，短均线变动幅度较大。
    left_period, right_period = int(left[2:]), int(right[2:])
    price = price if left_period < right_period else 25.0 - price
    closes = [10.0] * max(left_period, right_period) + [price]
    quotes = make_quotes(closes)
    metrics = compute_technical_metrics(quotes)
    for field, period in ((left, left_period), (right, right_period)):
        assert getattr(metrics, field) == simple_moving_average(closes, period)[-1]
    # 与完整均线序列比较，保证尾部算法和历史算法语义一致。
    expected = detect_moving_average_cross(
        simple_moving_average(closes, left_period),
        simple_moving_average(closes, right_period),
    )
    assert expected == operator
    assert metrics.ma_crosses[moving_average_cross_key(left, right)] == operator
    payload = rule(cond(left, operator, field_ref(right)))
    report, parsed = ScreeningValidator().inspect(payload)
    assert report.valid and parsed is not None
    assert report.referenced_fields == tuple(sorted((left, right)))
    target = build_technical_target(SAMPLE_STOCKS[0], quotes)
    result = ScreeningEngine([target]).run(parsed)
    assert result.matched_total == 1
    assert result.matched[0].outcomes[0].actual == operator
    assert result.matched[0].outcomes[0].label == (
        f"{left.upper()} {'上穿' if operator == 'crosses_above' else '下穿'} {right.upper()}"
    )
    # 第二天继续同一侧，仅状态成立，不再发生交叉。
    continued = build_technical_target(SAMPLE_STOCKS[0], make_quotes(closes + [price]))
    assert ScreeningEngine([continued]).run(parsed).matched_total == 0


@pytest.mark.parametrize(("left", "right"), PAIRS)
def test_pair_requires_longer_period_plus_one_bar(left, right):
    minimum = max(int(left[2:]), int(right[2:])) + 1
    payload = rule(cond(left, "crosses_above", field_ref(right)))
    _, parsed = ScreeningValidator().inspect(payload)
    for count, expected in (
        (minimum - 2, TargetDataStatus.INSUFFICIENT),
        (minimum - 1, TargetDataStatus.INSUFFICIENT),
        (minimum, TargetDataStatus.EVALUATED),
    ):
        target = build_technical_target(SAMPLE_STOCKS[0], make_quotes([10.0] * count))
        assert classify_target(target, required_value_fields(parsed)) is expected
        assert ScreeningEngine([target]).run(parsed).matched_total == 0


@pytest.mark.parametrize("operator", ["crosses_above", "crosses_below"])
@pytest.mark.parametrize(("left", "value"), [
    ("ma5", field_ref("ma5")), ("ma10", field_ref("ma10")),
    ("ma20", field_ref("ma20")), ("ma60", field_ref("ma60")),
    ("ma5", 20), ("ma5", "ma20"), ("ma5", None),
    ("ma5", field_ref("macd_dif")), ("ma5", field_ref("ma240")),
    ("ma120", field_ref("ma120")),
    ("ma5", {"field_ref": "ma20", "extra": 1}),
    ("macd_dif", field_ref("ma20")),
])
def test_invalid_cross_relations_are_rejected(left, value, operator):
    report = ScreeningValidator().validate(rule(cond(left, operator, value)))
    assert not report.valid


def test_metadata_numeric_and_macd_compatibility():
    for field in MA_FIELDS:
        assert {"crosses_above", "crosses_below", ">", "between"} <= {
            operator.value for operator in get_field(field).operators
        }
    validator = ScreeningValidator()
    assert validator.validate(rule(cond("ma5", ">", 5))).valid
    assert validator.validate(rule(cond("ma20", ">", field_ref("ma60")))).valid
    assert validator.validate(rule(cond("macd_signal", "=", "golden_cross"))).valid
    assert validator.validate(rule(cond("macd_signal", "=", "death_cross"))).valid
    assert not validator.validate(rule(cond("macd", "=", "golden_cross"))).valid


def test_multi_condition_groups_remain_compatible():
    cross = cond("ma5", "crosses_above", field_ref("ma20"))
    target = build_technical_target(SAMPLE_STOCKS[0], make_quotes([10.0] * 60 + [20.0]))
    for payload, expected in (
        (rule(cross, cond("ma10", ">", 5)), 1),
        (rule(cross, cond("ma10", ">", 50)), 0),
        (group(cross, cond("ma10", ">", 50), logic="or"), 1),
        (group(cross, logic="not"), 0),
    ):
        report, parsed = ScreeningValidator().inspect(payload)
        assert report.valid
        assert ScreeningEngine([target]).run(parsed).matched_total == expected


def test_api_roundtrip_insufficient_history_dates_and_batch_loading():
    stocks = SAMPLE_STOCKS[:3]
    quotes = {
        stocks[0].symbol: make_quotes([10.0] * 60 + [20.0], symbol=stocks[0].symbol),
        stocks[1].symbol: make_quotes([10.0] * 60, symbol=stocks[1].symbol),
        stocks[2].symbol: make_quotes([10.0] * 60 + [20.0, 20.0], symbol=stocks[2].symbol),
    }
    provider = MappingQuoteProvider(quotes)
    with a_share_client(provider, stocks=stocks) as client:
        response = client.post("/screening/run", json={
            "universe": "a_share",
            **rule(cond("ma20", "crosses_above", field_ref("ma60")), cond("ma5", ">", 5)),
        })
    assert response.status_code == 200, response.text
    assert len(provider.calls) == len(stocks)
    body = response.json()
    assert body["matched_count"] == 1
    assert body["evaluated_count"] == 2
    assert body["skipped_count"] == 1
    matched = body["matched_stocks"][0]
    assert matched["symbol"] == stocks[0].symbol
    assert matched["trade_date"] == quotes[stocks[0].symbol][-1].trade_date.isoformat()
    assert matched["conditions"][0]["actual"] == "crosses_above"
    failed = {stock["symbol"]: stock for stock in body["failed_stocks"]}
    assert failed[stocks[1].symbol]["conditions"][0]["actual"] is None
    assert failed[stocks[2].symbol]["conditions"][0]["actual"] == "none"


def test_api_rejects_self_reference_before_loading_quotes():
    provider = MappingQuoteProvider({})
    with a_share_client(provider) as client:
        metadata = client.get("/screening/fields").json()
        fields = {field["name"]: field for field in metadata["fields"]}
        assert set(MA_FIELDS) <= fields.keys()
        assert "crosses_above" in fields["ma5"]["operators"]
        response = client.post("/screening/run", json={
            "universe": "a_share", **rule(cond("ma5", "crosses_above", field_ref("ma5"))),
        })
    assert response.status_code == 400
    assert not provider.calls


def test_cross_uses_each_stocks_available_dates_without_calendar_fill():
    from dataclasses import replace
    from datetime import date

    quotes = make_quotes([10.0] * 60 + [20.0])
    quotes[-1] = replace(quotes[-1], trade_date=date(2026, 10, 8))
    target = build_technical_target(SAMPLE_STOCKS[0], quotes)
    _, parsed = ScreeningValidator().inspect(rule(cond("ma5", "crosses_above", field_ref("ma20"))))
    assert ScreeningEngine([target]).run(parsed).matched_total == 1
    assert target.to_summary()["trade_date"] == "2026-10-08"


def test_value_dependencies_include_both_numeric_fields_and_cross_snapshot():
    _, parsed = ScreeningValidator().inspect(rule(
        cond("ma20", ">", field_ref("ma60")),
        cond("ma5", "crosses_above", field_ref("ma10")),
        cond("ma20", ">", 5),
    ))
    assert set(required_value_fields(parsed)) == {"ma20", "ma60", "_cross_ma5_ma10"}


def test_missing_right_hand_ma_is_insufficient_without_changing_comparison():
    stock = SAMPLE_STOCKS[0]
    provider = MappingQuoteProvider({stock.symbol: make_quotes([10.0] * 45)})
    with a_share_client(provider, stocks=[stock]) as client:
        response = client.post("/screening/run", json={
            "universe": "a_share", **rule(cond("ma20", ">", field_ref("ma60"))),
        })
    assert response.status_code == 200
    body = response.json()
    assert body["evaluated_count"] == 0
    assert body["skipped_count"] == 1
    assert body["matched_count"] == 0
    failed = body["failed_stocks"][0]
    assert failed["data_status"] == "insufficient"
    assert failed["conditions"][0]["actual"] == 10.0
    assert failed["conditions"][0]["passed"] is False


@pytest.mark.parametrize("logic", ["and", "or", "not"])
def test_multiple_missing_values_count_once_and_boolean_logic_is_unchanged(logic):
    stock = SAMPLE_STOCKS[0]
    provider = MappingQuoteProvider({stock.symbol: make_quotes([10.0] * 20)})
    missing = cond("ma20", ">", field_ref("ma60"))
    payload = group(
        missing,
        cond("ma20", "crosses_above", field_ref("ma60")),
        cond("ma5", ">", 0),
        logic="or" if logic == "not" else logic,
    )
    if logic == "not":
        payload = group(group(missing, cond("ma60", ">", 5)), logic="not")
    with a_share_client(provider, stocks=[stock]) as client:
        response = client.post("/screening/run", json={"universe": "a_share", **payload})
    assert response.status_code == 200
    body = response.json()
    assert body["skipped_count"] == 1
    assert body["evaluated_count"] == 0
    assert body["matched_count"] == (0 if logic == "and" else 1)
    evaluations = body["matched_stocks"] + body["failed_stocks"]
    assert len(evaluations) == 1
    assert evaluations[0]["data_status"] == "insufficient"
    # 逐条件失败统计继续包含缺失值，不引入新统计口径。
    assert body["rule_statistics"][0]["failed_count"] == 1
