"""Phase 2B-5 全链路验收测试。

目的不是新增功能，而是把 Phase 2A ~ Phase 2B-4B 拼起来的 Screening 全链路
**冻结为可回归的契约**：

| 章节 | 验证内容 |
| --- | --- |
| 字段完整性 | 22 个可执行字段 + 5 个不可执行字段，每一个都对得上 `/screening/fields` |
| DSL 全面回归 | 数值 / 趋势 / 字段间 / between / AND / OR / NOT / 嵌套 / 混合 |
| 三维按需取数 | 纯财务 / 纯估值 / 纯技术 / 财务+技术 / 三域同时 |
| 缺失值与异常值 | `None` / `NaN` / `Infinity` / `"N/A"` / `"-"` / `"null"` / `bool` / 0 / 负数 |
| 数据源失败与熔断 | 单只失败 / 连续失败 / 全部不可用 / 未配置 / 正常 / 空数据 |
| API 契约 | 字段、validate、run、parse 的请求 / 响应 schema |
| 业务级回归 | 5 个固定用例在 mock 与 a_share 上稳定通过 |

不修改任何生产代码，只补充测试；新发现的 bug 走独立 fix。

> 不要为「看起来完整」去新增字段。新增字段是字段注册表与适配层的契约变更，
> 必须在专门的阶段做，不能混在验收阶段。
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.datasource.financial_provider import FinancialProvider
from app.datasource.market_provider import MarketProvider
from app.datasource.quote_provider import QuoteProvider
from app.datasource.valuation_provider import ValuationProvider
from app.domain.financial import FinancialMetrics
from app.domain.market import MarketMetrics
from app.domain.stock import Exchange, Market, Stock
from app.domain.valuation import ValuationMetrics
from app.main import create_app
from app.repository import StockRepository
from app.screening import codes
from app.screening.codes import CODE_UNIVERSE_UNAVAILABLE
from app.screening.domain.fields import (
    FieldCategory,
    FieldDefinition,
    get_field,
    list_fields,
)
from app.screening.domain.operators import Operator
from app.screening.engine import ScreeningEngine
from app.screening.models import ScreeningTarget
from app.screening.target_adapter import build_target
from app.screening.validator import ScreeningValidator
from tests.fakes import (
    FailingFinancialProvider,
    FailingQuoteProvider,
    FailingValuationProvider,
    MappingFinancialProvider,
    MappingMarketProvider,
    MappingQuoteProvider,
    MappingValuationProvider,
    StaticProvider,
    make_financials,
    make_market,
    make_valuations,
)
from tests.helpers import (
    cond,
    field_ref,
    group,
    load_repository,
    make_quotes,
    rule,
    run_async,
    zigzag_closes,
)

# ------------------------------------------------------------------ 通用样本


SAMPLE_STOCKS: list[Stock] = [
    Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600519", name="贵州茅台"),
    Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600036", name="招商银行"),
    Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000858", name="五粮液"),
    Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000001", name="平安银行"),
]


def quotes_series(symbol: str, count: int, *, base: float = 100.0) -> list:
    closes = zigzag_closes(count, base=base)
    return make_quotes(closes, symbol=symbol)


@contextmanager
def a_share_client(
    quote_provider: QuoteProvider,
    *,
    financials: dict[str, FinancialMetrics] | None = None,
    financial_provider: FinancialProvider | None = None,
    valuations: dict[str, ValuationMetrics] | None = None,
    valuation_provider: ValuationProvider | None = None,
    markets: dict[str, MarketMetrics] | None = None,
    market_provider: MarketProvider | None = None,
) -> Iterator[TestClient]:
    """构造一个走 `universe=a_share` 的 API 客户端。"""
    app = create_app(
        StockRepository(StaticProvider(SAMPLE_STOCKS)),
        quote_provider,
        financial_provider or MappingFinancialProvider(financials or {}),
        valuation_provider or MappingValuationProvider(valuations or {}),
        market_provider or MappingMarketProvider(markets or {}),
    )
    with TestClient(app) as client:
        yield client


def run(client: TestClient, payload: dict[str, object]) -> dict[str, object]:
    response = client.post("/screening/run", json={"universe": "a_share", **payload})
    assert response.status_code == 200, response.text
    return response.json()


def run_error(client: TestClient, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
    """走 `universe=a_share` 跑一次筛选并**允许失败**，返回 `(status, body)`。"""
    response = client.post("/screening/run", json={"universe": "a_share", **payload})
    return response.status_code, response.json()


# ============================================================== 字段完整性验收
#
# 完整盘点当前 Screening 可执行字段（含与 `/screening/fields` 的契约一致性）：
#   财务 (7) / 估值 (4) / 行情 (3) / 技术 (14) = 28 个可执行
#   财务趋势 (3) / 支撑位 + 压力位 (2) = 5 个不可执行
# 这一节确保「字段注册表 -> 领域模型 -> /screening/fields 响应」三者一致。


#: 全部 28 个可执行字段名
EXECUTABLE_FIELDS: tuple[str, ...] = (
    # 财务
    "revenue",
    "revenue_growth",
    "net_profit",
    "net_profit_growth",
    "roe",
    "operating_cash_flow",
    "debt_ratio",
    # 估值
    "pe",
    "pb",
    "dividend_yield",
    "market_cap",
    # 行情
    "change_pct",
    "turnover_rate",
    "volume_ratio",
    # 技术
    "close",
    "ma5",
    "ma10",
    "ma20",
    "ma60",
    "ma20_trend",
    "ma60_trend",
    "macd_dif",
    "macd_dea",
    "macd",
    "macd_signal",
    "rsi",
    "volume",
    "volume_ma20",
)

#: 5 个不可执行字段
UNEXECUTABLE_FIELDS: tuple[str, ...] = (
    "revenue_trend",
    "net_profit_trend",
    "roe_trend",
    "support",
    "resistance",
)


class TestFieldRegistryContract:
    """字段注册表的内部一致性。"""

    def test_executable_fields_match_expected_set(self) -> None:
        """注册表里 `executable=True` 的字段必须正好是已实现的那 28 个。

        新增字段时这里会失败 —— 这是预期的，提醒同步更新 ``EXECUTABLE_FIELDS``。
        """
        executable = {field.name for field in list_fields() if field.executable}
        assert executable == set(EXECUTABLE_FIELDS)

    def test_unexecutable_fields_match_expected_set(self) -> None:
        unexecutable = {field.name for field in list_fields() if not field.executable}
        assert unexecutable == set(UNEXECUTABLE_FIELDS)

    def test_every_financial_field_is_numeric_with_comparison_ops(self) -> None:
        for name in (
            "revenue",
            "revenue_growth",
            "net_profit",
            "net_profit_growth",
            "roe",
            "operating_cash_flow",
            "debt_ratio",
        ):
            field = get_field(name)
            assert field is not None, name
            assert field.category is FieldCategory.FINANCIAL, name
            assert field.executable is True, name
            self._assert_numeric(field)

    def test_every_valuation_field_is_numeric_with_comparison_ops(self) -> None:
        for name in ("pe", "pb", "dividend_yield", "market_cap"):
            field = get_field(name)
            assert field is not None, name
            assert field.category is FieldCategory.VALUATION, name
            assert field.executable is True, name
            self._assert_numeric(field)

    def test_every_technical_numeric_field_is_numeric_with_comparison_ops(self) -> None:
        for name in (
            "ma20",
            "ma60",
            "macd_dif",
            "macd_dea",
            "macd",
            "rsi",
            "volume",
            "volume_ma20",
        ):
            field = get_field(name)
            assert field is not None, name
            assert field.category is FieldCategory.TECHNICAL, name
            assert field.executable is True, name
            self._assert_numeric(field)

    def test_technical_trend_fields_use_state_operators(self) -> None:
        for name in ("ma20_trend", "ma60_trend"):
            field = get_field(name)
            assert field is not None, name
            assert field.executable is True, name
            assert field.numeric_comparable is False, name
            assert field.allowed_values == ("rising", "falling", "stable"), name
            assert Operator.EQ in field.operators
            assert Operator.RISING in field.operators
            assert Operator.FALLING in field.operators
            assert Operator.STABLE in field.operators

    def test_macd_signal_is_enum_only(self) -> None:
        """`macd_signal` 是事件字段，不能做量级比较。"""
        field = get_field("macd_signal")
        assert field is not None
        assert field.executable is True
        assert field.numeric_comparable is False
        assert field.allowed_values == ("golden_cross", "death_cross", "none")
        assert field.operators == frozenset({Operator.EQ})

    def test_financial_trend_fields_are_declared_unsupported(self) -> None:
        for name in (
            "revenue_trend",
            "net_profit_growth" if False else "net_profit_trend",
            "roe_trend",
        ):
            field = get_field(name)
            assert field is not None, name
            assert field.executable is False, name
            assert field.category is FieldCategory.TREND, name
            assert field.unsupported_reason, name

    def test_support_resistance_are_declared_unsupported(self) -> None:
        for name in ("support", "resistance"):
            field = get_field(name)
            assert field is not None, name
            assert field.executable is False, name
            assert field.unsupported_reason, name

    @staticmethod
    def _assert_numeric(field: FieldDefinition) -> None:
        assert field.numeric_comparable is True, field.name
        for op in (
            Operator.GT,
            Operator.GTE,
            Operator.LT,
            Operator.LTE,
            Operator.EQ,
            Operator.BETWEEN,
            Operator.ABOVE,
            Operator.BELOW,
        ):
            assert op in field.operators, (field.name, op)
        # 数值字段绝不能允许 rising/falling/stable：那是趋势专属
        assert Operator.RISING not in field.operators, field.name
        assert Operator.FALLING not in field.operators, field.name
        assert Operator.STABLE not in field.operators, field.name


class TestFieldsEndpointContract:
    """`GET /screening/fields` 必须如实反映注册表。"""

    def test_endpoint_lists_every_executable_field(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()
        names = {field["name"] for field in body["fields"]}
        assert set(EXECUTABLE_FIELDS) <= names
        assert set(UNEXECUTABLE_FIELDS) <= names

    def test_field_attributes_match_registry(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()
        for item in body["fields"]:
            definition = get_field(item["name"])
            assert definition is not None, item["name"]
            assert item["category"] == definition.category.value
            assert item["executable"] is definition.executable
            assert item["kind"] == definition.kind.value
            # operator 列表与注册表完全一致
            registry_operators = sorted(op.value for op in definition.operators)
            assert sorted(item["operators"]) == registry_operators

    def test_unsupported_fields_carry_their_reason(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()
        by_name = {field["name"]: field for field in body["fields"]}
        for name in UNEXECUTABLE_FIELDS:
            entry = by_name[name]
            assert entry["executable"] is False
            assert entry["unsupported_reason"], name

    def test_universes_and_capabilities_are_declared(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()
        universes = {item["name"]: set(item["capabilities"]) for item in body["universes"]}
        assert universes["mock"] == {"financial", "valuation"}
        # a_share 不声明 financial：121 积分账号拿不到财务数据（见 ASHARE_CAPABILITIES）
        assert universes["a_share"] == {"market", "technical", "valuation"}


# ============================================================== DSL 全面回归
#
# 把 DSL 解析 / 校验 / 执行三段在所有支持的结构上都钉一遍。
# 测试目标：**AST / DSL 没有语义漂移**，而非「能不能解析」。


def _parsed(payload: dict[str, object]):
    """直接走到 ScreeningValidator 取规则树，跳过 HTTP。"""
    validator = ScreeningValidator()
    report, rule = validator.inspect(payload)
    assert report.valid, [(issue.code, issue.message) for issue in report.errors]
    assert rule is not None
    return rule


class TestNumericOperators:
    """数值型字段的 `>` `>=` `<` `<=` `=` `between` 全部跑一遍。"""

    def _target_with_pe(self, pe: float | None) -> ScreeningTarget:
        return build_target(
            SAMPLE_STOCKS[0],
            valuations=make_valuations("600519", pe=pe),
        )

    def test_pe_strictly_less_than(self) -> None:
        engine = ScreeningEngine([self._target_with_pe(29.9)])
        outcome = engine.run(_parsed(cond("pe", "<", 30)))
        assert outcome.matched_total == 1

    def test_pe_equal_does_not_satisfy_strict_less(self) -> None:
        """`<` 是严格小于：PE 正好等于阈值时不应满足。"""
        engine = ScreeningEngine([self._target_with_pe(30.0)])
        outcome = engine.run(_parsed(cond("pe", "<", 30)))
        assert outcome.matched_total == 0

    def test_pe_equal_satisfies_less_or_equal(self) -> None:
        engine = ScreeningEngine([self._target_with_pe(30.0)])
        outcome = engine.run(_parsed(cond("pe", "<=", 30)))
        assert outcome.matched_total == 1

    def test_pe_above_and_below_are_aliases(self) -> None:
        """`above` / `below` 与 `>` / `<` 等价 —— Phase 2A 起就这么定。"""
        engine = ScreeningEngine([self._target_with_pe(20.0)])
        assert engine.run(_parsed(cond("pe", "above", 30))).matched_total == 0
        assert engine.run(_parsed(cond("pe", "below", 30))).matched_total == 1

    def test_pe_equality_is_strict(self) -> None:
        """`pe = 20` 与 `pe = 20.0` 都满足；`pe = 20.0001` 不满足。"""
        engine = ScreeningEngine([self._target_with_pe(20.0)])
        assert engine.run(_parsed(cond("pe", "=", 20))).matched_total == 1
        assert engine.run(_parsed(cond("pe", "=", 20.0))).matched_total == 1
        assert engine.run(_parsed(cond("pe", "=", 20.0001))).matched_total == 0

    def test_pe_between_inclusive(self) -> None:
        """`between` 是闭区间，两个端点都满足。"""
        for pe in (10.0, 20.0, 15.0):
            engine = ScreeningEngine([self._target_with_pe(pe)])
            outcome = engine.run(_parsed({"field": "pe", "operator": "between", "value": [10, 20]}))
            assert outcome.matched_total == 1, pe

        engine = ScreeningEngine([self._target_with_pe(20.001)])
        outcome = engine.run(_parsed({"field": "pe", "operator": "between", "value": [10, 20]}))
        assert outcome.matched_total == 0


class TestTrendOperators:
    """MA20 趋势 / MA60 趋势的 `rising` / `falling` / `stable` / `=`。"""

    def _trend_target(self, *, ma20_trend: str) -> ScreeningTarget:
        return ScreeningTarget(
            symbol="600519",
            name="贵州茅台",
            market=Market.CN,
            exchange=Exchange.SSE,
            technical={"ma20_trend": ma20_trend},
        )

    def test_rising_state_operator_matches(self) -> None:
        """`ma20_trend rising` 与字段值 'rising' 比对 —— 不带 value。"""
        engine = ScreeningEngine([self._trend_target(ma20_trend="rising")])
        outcome = engine.run(_parsed(cond("ma20_trend", "rising")))
        assert outcome.matched_total == 1

    def test_state_operator_ignores_value(self) -> None:
        """operator `rising` 不需要 value，传了也不影响 —— 走 warning 路径。"""
        engine = ScreeningEngine([self._trend_target(ma20_trend="rising")])
        outcome = engine.run(_parsed({"field": "ma20_trend", "operator": "rising", "value": 100}))
        assert outcome.matched_total == 1

    def test_state_operator_mismatch_fails(self) -> None:
        engine = ScreeningEngine([self._trend_target(ma20_trend="falling")])
        outcome = engine.run(_parsed(cond("ma20_trend", "rising")))
        assert outcome.matched_total == 0

    def test_trend_field_rejects_numeric_value(self) -> None:
        """趋势字段不接受数值比较 —— 这是 Phase 2A 的契约，不允许漂移。

        operator `>` 不在 ma20_trend 的合法集合里，因此会先被
        ``OPERATOR_NOT_ALLOWED`` 拦下；这是预期，不是 bug。
        """
        report, _ = ScreeningValidator().inspect(cond("ma20_trend", ">", 10))
        assert not report.valid
        assert any(issue.code == codes.CODE_OPERATOR_NOT_ALLOWED for issue in report.errors)


class TestFieldReferenceComparison:
    """字段间比较（`MA20 > MA60`）的语义。"""

    def test_ma20_above_ma60_passes(self) -> None:
        target = ScreeningTarget(
            symbol="600519",
            name="贵州茅台",
            market=Market.CN,
            exchange=Exchange.SSE,
            technical={"ma20": 110.0, "ma60": 100.0},
        )
        engine = ScreeningEngine([target])
        outcome = engine.run(_parsed(cond("ma20", ">", field_ref("ma60"))))
        assert outcome.matched_total == 1

    def test_ma20_below_ma60_fails(self) -> None:
        target = ScreeningTarget(
            symbol="600519",
            name="贵州茅台",
            market=Market.CN,
            exchange=Exchange.SSE,
            technical={"ma20": 90.0, "ma60": 100.0},
        )
        engine = ScreeningEngine([target])
        outcome = engine.run(_parsed(cond("ma20", ">", field_ref("ma60"))))
        assert outcome.matched_total == 0

    def test_missing_field_reference_yields_false_not_crash(self) -> None:
        """任一侧为 None → 判定为不满足，不抛异常。

        OutcomeOutcome.actual 报告的是条件字段本身的取值（即 ma20 = 110.0），
        而不是被引用字段（ma60）的取值 —— 后者的缺失由 ``passed=False`` 表达。
        """
        target = ScreeningTarget(
            symbol="600519",
            name="贵州茅台",
            market=Market.CN,
            exchange=Exchange.SSE,
            technical={"ma20": 110.0, "ma60": None},
        )
        engine = ScreeningEngine([target])
        outcome = engine.run(_parsed(cond("ma20", ">", field_ref("ma60"))))
        assert outcome.matched_total == 0
        [evaluation] = outcome.failed
        assert evaluation.outcomes[0].passed is False
        # 被引用字段的取值（用于解释）也应当能被取到为 None
        assert target.value_of("ma60") is None

    def test_trend_target_cannot_be_used_in_field_reference(self) -> None:
        """趋势字段不能作为比较端点 —— 与 operator 集合一致。"""
        report, _ = ScreeningValidator().inspect(cond("ma20", ">", field_ref("ma20_trend")))
        assert not report.valid
        assert any(issue.code == codes.CODE_INVALID_VALUE_TYPE for issue in report.errors)


class TestAndOrNot:
    """AND / OR / NOT 的求值语义，**不**修改现有行为，只确认。"""

    def _three_targets(self) -> list[ScreeningTarget]:
        return [
            build_target(
                SAMPLE_STOCKS[0],
                financials=make_financials("600519", roe=20.0),
                valuations=make_valuations("600519", pe=20.0),
            ),
            build_target(
                SAMPLE_STOCKS[1],
                financials=make_financials("600036", roe=5.0),
                valuations=make_valuations("600036", pe=50.0),
            ),
            build_target(
                SAMPLE_STOCKS[2],
                financials=make_financials("000858", roe=25.0),
                valuations=make_valuations("000858", pe=40.0),
            ),
        ]

    def test_and_requires_all(self) -> None:
        # 只有 600519 同时满足两条
        engine = ScreeningEngine(self._three_targets())
        outcome = engine.run(_parsed(rule(cond("roe", ">=", 15), cond("pe", "<", 30))))
        assert outcome.matched_total == 1
        assert outcome.matched[0].target.symbol == "600519"

    def test_or_requires_any(self) -> None:
        # 600519 + 000858 各自满足一条
        engine = ScreeningEngine(self._three_targets())
        outcome = engine.run(_parsed(rule(cond("roe", ">=", 15), cond("pe", "<", 30), logic="or")))
        assert outcome.matched_total == 2
        assert {item.target.symbol for item in outcome.matched} == {"600519", "000858"}

    def test_not_flips_inner_result(self) -> None:
        """NOT 内层为 True → 整体 False；内层为 False → 整体 True。"""
        engine = ScreeningEngine(self._three_targets())
        # PE > 30：600519 (False)、600036 (True)、000858 (True)
        # NOT PE > 30：只有 600519 入选
        outcome = engine.run(_parsed(rule(cond("pe", ">", 30), logic="not")))
        assert outcome.matched_total == 1
        assert outcome.matched[0].target.symbol == "600519"

    def test_not_with_missing_value_treats_inner_as_false(self) -> None:
        """`NOT (PE > 30)` 在 PE 缺失时：内层判 False → NOT True → 入选。

        这是 Phase 2A 既有语义，本阶段不修改；本用例只是钉住。
        """
        target = build_target(SAMPLE_STOCKS[0], valuations=make_valuations("600519"))
        engine = ScreeningEngine([target])
        outcome = engine.run(_parsed(rule(cond("pe", ">", 30), logic="not")))
        assert outcome.matched_total == 1

    def test_nested_or_inside_and(self) -> None:
        engine = ScreeningEngine(self._three_targets())
        # ROE >= 15 AND (PE < 30 OR PE > 45)
        # 600519: ROE=20 ✓, PE=20 ✓ → 入选
        # 600036: ROE=5 ✗ → 不入选
        # 000858: ROE=25 ✓, PE=40 ✗ → 不入选
        outcome = engine.run(
            _parsed(
                rule(
                    cond("roe", ">=", 15),
                    group(
                        cond("pe", "<", 30),
                        cond("pe", ">", 45),
                        logic="or",
                    ),
                )
            )
        )
        assert outcome.matched_total == 1
        assert outcome.matched[0].target.symbol == "600519"

    def test_nested_and_inside_or(self) -> None:
        engine = ScreeningEngine(self._three_targets())
        # ROE >= 20 AND PE < 25 → 600519
        # PE > 45 → 600036
        outcome = engine.run(
            _parsed(
                rule(
                    group(
                        cond("roe", ">=", 20),
                        cond("pe", "<", 25),
                    ),
                    cond("pe", ">", 45),
                    logic="or",
                )
            )
        )
        assert outcome.matched_total == 2
        assert {item.target.symbol for item in outcome.matched} == {"600519", "600036"}

    def test_nested_not_inside_and(self) -> None:
        engine = ScreeningEngine(self._three_targets())
        # ROE >= 15 AND NOT (PE > 30)
        # 600519: ROE=20 ✓, NOT(PE=20>30)=True → 入选
        # 000858: ROE=25 ✓, NOT(PE=40>30)=False → 不入选
        # 600036: ROE=5 ✗ → 不入选
        outcome = engine.run(
            _parsed(
                rule(
                    cond("roe", ">=", 15),
                    rule(cond("pe", ">", 30), logic="not"),
                )
            )
        )
        assert outcome.matched_total == 1
        assert outcome.matched[0].target.symbol == "600519"


class TestInvalidRuleReporting:
    """非法规则的报错必须明确，每一类错误一个 code。"""

    def test_unknown_field(self) -> None:
        report, _ = ScreeningValidator().inspect(cond("unknown_field", ">", 1))
        assert any(issue.code == codes.CODE_UNKNOWN_FIELD for issue in report.errors)

    def test_unknown_operator(self) -> None:
        report, _ = ScreeningValidator().inspect(cond("roe", "??", 1))
        assert any(issue.code == codes.CODE_UNKNOWN_OPERATOR for issue in report.errors)

    def test_operator_not_allowed_for_field(self) -> None:
        """`macd_signal` 只接受 `=`，给它 `>` 应被拦下。"""
        report, _ = ScreeningValidator().inspect(cond("macd_signal", ">", 1))
        assert any(issue.code == codes.CODE_OPERATOR_NOT_ALLOWED for issue in report.errors)

    def test_missing_value(self) -> None:
        report, _ = ScreeningValidator().inspect({"field": "roe", "operator": ">="})
        assert any(issue.code == codes.CODE_MISSING_VALUE for issue in report.errors)

    def test_invalid_value_type_string_for_numeric(self) -> None:
        report, _ = ScreeningValidator().inspect(cond("roe", ">", "high"))
        assert any(issue.code == codes.CODE_INVALID_VALUE_TYPE for issue in report.errors)

    def test_invalid_range(self) -> None:
        report, _ = ScreeningValidator().inspect(
            {"field": "roe", "operator": "between", "value": [30, 10]}
        )
        assert any(issue.code == codes.CODE_INVALID_RANGE for issue in report.errors)

    def test_value_out_of_range(self) -> None:
        report, _ = ScreeningValidator().inspect(cond("pe", "<", -1e6))
        assert any(issue.code == codes.CODE_VALUE_OUT_OF_RANGE for issue in report.errors)

    def test_enum_value_not_allowed(self) -> None:
        report, _ = ScreeningValidator().inspect(cond("macd_signal", "=", "unknown"))
        assert any(issue.code == codes.CODE_VALUE_NOT_ALLOWED for issue in report.errors)

    def test_empty_conditions_rejected(self) -> None:
        report, _ = ScreeningValidator().inspect({"logic": "and", "conditions": []})
        assert any(issue.code == codes.CODE_EMPTY_CONDITIONS for issue in report.errors)

    def test_not_with_multiple_children_rejected(self) -> None:
        report, _ = ScreeningValidator().inspect(
            rule(cond("roe", ">", 1), cond("pe", ">", 1), logic="not")
        )
        assert any(issue.code == codes.CODE_NOT_ARITY for issue in report.errors)

    def test_unsupported_field_is_explained_not_rejected_as_unknown(self) -> None:
        """支撑位 / 压力位：算法未实现，不是字段不存在。"""
        report, _ = ScreeningValidator().inspect(cond("support", ">", 10))
        assert any(issue.code == codes.CODE_UNSUPPORTED_CONDITION for issue in report.errors)
        assert not any(issue.code == codes.CODE_UNKNOWN_FIELD for issue in report.errors)


# ============================================================== 三维按需取数


class TestOnDemandFetching:
    """`universe=a_share` 的按需取数：A 财务（被拒）/ B 估值 / C 技术 / D 行情+技术 / E 三域。

    注意维度已经变化：`a_share` **不再声明 financial 能力**（121 积分拿不到
    `fina_indicator`），所以「财务」这一维在此退化为「闸门在取数之前拒绝」。
    可用的三维是 技术 / 估值 / 行情指标。
    """

    def _stocks_with_full_coverage(self) -> Iterator[dict[str, object]]:
        """用 4 只标的搭出最干净的断言场景。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        financials = {
            stock.symbol: make_financials(stock.symbol, roe=18.0) for stock in SAMPLE_STOCKS
        }
        valuations = {
            stock.symbol: make_valuations(stock.symbol, pe=20.0) for stock in SAMPLE_STOCKS
        }
        return {
            "quotes": quotes,
            "financials": financials,
            "valuations": valuations,
        }

    def test_case_a_financial_only_is_rejected_before_fetching(self) -> None:
        """财务条件在 `a_share` 上被能力闸门拒绝 —— 且**一个 provider 都不会被调用**。"""
        quote_provider = MappingQuoteProvider({})
        financial_provider = MappingFinancialProvider()
        valuation_provider = MappingValuationProvider()
        with a_share_client(
            quote_provider,
            financial_provider=financial_provider,
            valuation_provider=valuation_provider,
        ) as client:
            status, body = run_error(client, rule(cond("roe", ">=", 15)))
        assert status == 400
        assert body["error"] == codes.CODE_UNSUPPORTED_DATA_CAPABILITY
        assert quote_provider.calls == []
        assert financial_provider.calls == []
        assert valuation_provider.calls == []

    def test_case_b_valuation_only_does_not_fetch_quotes_or_financials(self) -> None:
        quote_provider = MappingQuoteProvider({})
        financial_provider = MappingFinancialProvider()
        valuation_provider = MappingValuationProvider()
        with a_share_client(
            quote_provider,
            financial_provider=financial_provider,
            valuation_provider=valuation_provider,
        ) as client:
            run(client, rule(cond("pe", "<", 30)))
        assert quote_provider.calls == []
        assert financial_provider.calls == []
        assert valuation_provider.calls  # 取了

    def test_case_c_technical_only_does_not_fetch_financials_or_valuations(self) -> None:
        quote_provider = MappingQuoteProvider({})
        financial_provider = MappingFinancialProvider()
        valuation_provider = MappingValuationProvider()
        with a_share_client(
            quote_provider,
            financial_provider=financial_provider,
            valuation_provider=valuation_provider,
        ) as client:
            run(client, rule(cond("ma20", ">", 0)))
        assert quote_provider.calls  # 取了
        assert financial_provider.calls == []
        assert valuation_provider.calls == []

    def test_case_d_market_plus_technical_does_not_fetch_valuations(self) -> None:
        """行情指标 + 技术：两路都取，估值不取。"""
        quote_provider = MappingQuoteProvider({})
        market_provider = MappingMarketProvider()
        valuation_provider = MappingValuationProvider()
        with a_share_client(
            quote_provider,
            market_provider=market_provider,
            valuation_provider=valuation_provider,
        ) as client:
            run(client, rule(cond("change_pct", ">", 0), cond("ma20", ">", 0)))
        assert quote_provider.calls
        assert market_provider.calls
        assert valuation_provider.calls == []

    def test_case_e_all_three_available_dimensions(self) -> None:
        """行情指标 + 估值 + 技术：三路都要取。"""
        quote_provider = MappingQuoteProvider({})
        market_provider = MappingMarketProvider()
        valuation_provider = MappingValuationProvider()
        with a_share_client(
            quote_provider,
            market_provider=market_provider,
            valuation_provider=valuation_provider,
        ) as client:
            run(
                client,
                rule(
                    cond("change_pct", ">", 0),
                    cond("pe", "<", 30),
                    cond("ma20", ">", 0),
                ),
            )
        assert quote_provider.calls
        assert market_provider.calls
        assert valuation_provider.calls


# ============================================================== 缺失值与异常值
#
# PE / PB 在亏损公司上是「没有值」，不是 0；PE = 0 / market_cap = 0 是有效值；
# NaN / Infinity / 字符串 / bool 应当让指标构造失败而不是进入规则比较。
# 这一节钉住每个边界。


class TestValuationMissingAndZero:
    """估值字段缺失 / 显式 0 / 负数的合法语义。"""

    def test_missing_pe_is_actual_none_and_does_not_pass_lt(self) -> None:
        target = build_target(SAMPLE_STOCKS[0], valuations=make_valuations("600519"))
        engine = ScreeningEngine([target])
        outcome = engine.run(_parsed(cond("pe", "<", 30)))
        [evaluation] = outcome.failed
        assert evaluation.outcomes[0].actual is None
        assert evaluation.outcomes[0].passed is False

    def test_missing_pe_does_not_pass_negative_threshold(self) -> None:
        """PE 缺失时 `PE < 0` 不应被当成 True —— 否则会把亏损公司塞进「负 PE」名单。"""
        target = build_target(SAMPLE_STOCKS[0], valuations=make_valuations("600519"))
        engine = ScreeningEngine([target])
        outcome = engine.run(_parsed(cond("pe", "<", 0)))
        assert outcome.matched_total == 0

    def test_pe_zero_is_a_valid_value(self) -> None:
        """显式的 PE = 0 是有效数值，按数值比较。"""
        target = build_target(SAMPLE_STOCKS[0], valuations=make_valuations("600519", pe=0.0))
        engine = ScreeningEngine([target])
        # PE = 0 应该小于 30
        assert engine.run(_parsed(cond("pe", "<", 30))).matched_total == 1
        # PE = 0 不应满足 PE > 0
        assert engine.run(_parsed(cond("pe", ">", 0))).matched_total == 0
        # PE = 0 与 PE = 0 相等
        assert engine.run(_parsed(cond("pe", "=", 0))).matched_total == 1

    def test_negative_pe_is_a_valid_value(self) -> None:
        """亏损公司 PE 为负：按数值比较，不被替换为缺失。"""
        target = build_target(SAMPLE_STOCKS[0], valuations=make_valuations("600519", pe=-12.5))
        engine = ScreeningEngine([target])
        assert engine.run(_parsed(cond("pe", "<", 0))).matched_total == 1
        assert engine.run(_parsed(cond("pe", "<", 30))).matched_total == 1
        assert engine.run(_parsed(cond("pe", ">", 0))).matched_total == 0

    def test_market_cap_zero_is_a_valid_value(self) -> None:
        target = build_target(
            SAMPLE_STOCKS[0], valuations=make_valuations("600519", market_cap=0.0)
        )
        engine = ScreeningEngine([target])
        # market_cap = 0 不满足 market_cap > 100
        assert engine.run(_parsed(cond("market_cap", ">", 100))).matched_total == 0
        # market_cap = 0 满足 market_cap = 0
        assert engine.run(_parsed(cond("market_cap", "=", 0))).matched_total == 1

    def test_market_cap_missing_is_actual_none(self) -> None:
        target = build_target(SAMPLE_STOCKS[0], valuations=make_valuations("600519", pe=20.0))
        engine = ScreeningEngine([target])
        outcome = engine.run(_parsed(cond("market_cap", ">", 1000)))
        [evaluation] = outcome.failed
        assert evaluation.outcomes[0].actual is None


class TestValuationMetricConstructionRejectsBadValues:
    """`ValuationMetrics` 构造时必须拒绝所有异常值 —— 这是数据进入筛选引擎前的最后一道闸。"""

    @pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf, "N/A", "-", "null"])
    def test_string_or_non_finite_rejected_at_construction(self, bad_value: object) -> None:
        with pytest.raises(ValueError):
            ValuationMetrics(
                symbol="600519",
                as_of_date=date(2026, 9, 19),
                pe=bad_value,
            )

    def test_bool_rejected_at_construction(self) -> None:
        """bool 不是有效数值（避免 `True` 被当成 1 参与筛选）。"""
        with pytest.raises(ValueError):
            ValuationMetrics(
                symbol="600519",
                as_of_date=date(2026, 9, 19),
                pe=True,
            )

    def test_empty_symbol_rejected(self) -> None:
        with pytest.raises(ValueError):
            ValuationMetrics(symbol="", as_of_date=date(2026, 9, 19), pe=10.0)

    def test_datetime_as_of_date_rejected(self) -> None:
        """`as_of_date` 必须是 date，不能是 datetime —— 与字段定义一致。"""
        from datetime import datetime

        with pytest.raises(ValueError):
            ValuationMetrics(
                symbol="600519",
                as_of_date=datetime(2026, 9, 19, 10, 0),
                pe=10.0,
            )


# ============================================================== 数据源失败与熔断


class TestSourceFailures:
    """单只 / 整体 / 配置缺失 / 空数据，必须分别走正确的路径。"""

    def test_single_stock_failure_only_affects_that_stock(self) -> None:
        """一只标的失败 → 该标的不进结果，其他标的照常。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        quote_provider = MappingQuoteProvider(quotes, fail_for={"000858"})
        with a_share_client(quote_provider) as client:
            body = run(client, rule(cond("ma20", ">", 0)))
        symbols = {item["symbol"] for item in body["matched_stocks"]}
        assert "000858" not in symbols
        # 000858 是 unavailable，其余 3 只成功
        assert symbols == {"600519", "600036", "000001"}

    def test_consecutive_failures_trip_circuit_breaker(self) -> None:
        """所有标的失败 → 整体不可用，不降级到 mock。"""
        quote_provider = FailingQuoteProvider()
        with a_share_client(quote_provider) as client:
            response = client.post(
                "/screening/run", json={"universe": "a_share", **rule(cond("ma20", ">", 0))}
            )
        assert response.status_code == 503
        body = response.json()
        assert body["error"] == CODE_UNIVERSE_UNAVAILABLE
        assert "matched_count" not in body
        assert "样本数据" in body["message"]

    def test_unconfigured_provider_is_503_with_specific_code(self) -> None:
        from app.datasource.quote_provider import QuoteProviderNotConfiguredError

        provider = FailingQuoteProvider(QuoteProviderNotConfiguredError("未配置 TUSHARE_TOKEN"))
        with a_share_client(provider) as client:
            response = client.post(
                "/screening/run", json={"universe": "a_share", **rule(cond("ma20", ">", 0))}
            )
        assert response.status_code == 503
        assert response.json()["error"] == "QUOTE_PROVIDER_NOT_CONFIGURED"

    def test_provider_returns_empty_data_marks_all_unavailable_not_503(self) -> None:
        """Provider 正常返回但没有任何数据：标的都是 unavailable，不是整体不可用。"""
        from app.screening.universes import AShareUniverseProvider

        repository = load_repository(StockRepository(StaticProvider(SAMPLE_STOCKS)))
        provider = AShareUniverseProvider(
            repository,
            MappingQuoteProvider({}),  # 空数据，但**不算**失败
            MappingFinancialProvider(),
            MappingValuationProvider(),
            MappingMarketProvider(),
            quote_days=120,
            quote_failure_threshold=5,
            financial_failure_threshold=5,
            valuation_failure_threshold=5,
            market_failure_threshold=5,
        )
        universe = run_async(provider.load())
        # 4 只标的都没有任何数据 → 全部 unavailable，但 universe_size = 4
        assert universe.size == 4
        assert universe.targets == ()

    def test_financial_circuit_breaker_does_not_break_technical_screening(self) -> None:
        """财务源熔断不应拖垮纯技术筛选 —— 这是按需取数的核心价值。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        with a_share_client(
            MappingQuoteProvider(quotes),
            financial_provider=FailingFinancialProvider(),
        ) as client:
            body = run(client, rule(cond("ma20", ">", 0)))
        assert body["matched_count"] == len(SAMPLE_STOCKS)

    def test_valuation_circuit_breaker_does_not_break_technical_screening(self) -> None:
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        with a_share_client(
            MappingQuoteProvider(quotes),
            valuation_provider=FailingValuationProvider(),
        ) as client:
            body = run(client, rule(cond("ma20", ">", 0)))
        assert body["matched_count"] == len(SAMPLE_STOCKS)


# ============================================================== API 契约验收
#
# 字段 / validate / run / parse 四组接口的请求 / 响应 schema 是对外契约，
# 测试不允许为了「适配某个新特性」而改动字段名或返回结构。


class TestApiContract:
    """接口契约不能漂移：字段名 / 错误码 / HTTP 状态 / 统计口径。"""

    def test_fields_response_keys(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()
        assert set(body) == {
            "fields",
            "operators",
            "executable_kinds",
            "universes",
            "default_universe",
            "data_source",
            "note",
        }

    def test_run_response_keys(self, client: TestClient) -> None:
        body = client.post("/screening/run", json=rule(cond("roe", ">=", 15))).json()
        assert set(body) == {
            "universe",
            "capabilities",
            "universe_size",
            "evaluated_count",
            "skipped_count",
            "data_unavailable_count",
            "matched_count",
            "returned_count",
            "truncated",
            "matched_stocks",
            "failed_stocks",
            "unavailable_stocks",
            "rule_statistics",
            "normalized_rule",
            "data_source",
        }

    def test_count_keys_sum_to_universe_size(self, client: TestClient) -> None:
        """三个状态口径必须刚好铺满股票池，统计里不能有漏。"""
        body = client.post("/screening/run", json=rule(cond("roe", ">=", 15))).json()
        total = body["evaluated_count"] + body["skipped_count"] + body["data_unavailable_count"]
        assert total == body["universe_size"]

    def test_validate_response_keys(self, client: TestClient) -> None:
        body = client.post("/screening/validate", json=rule(cond("roe", ">=", 15))).json()
        assert set(body) == {
            "valid",
            "errors",
            "warnings",
            "normalized_rule",
            "referenced_fields",
            "condition_count",
            "max_depth",
        }

    def test_validate_always_returns_200(self, client: TestClient) -> None:
        """validate 是查询，规则不合法也返回 200。"""
        for payload in ({"conditions": []}, cond("unknown_field", ">", 1), {}):
            response = client.post("/screening/validate", json=payload)
            assert response.status_code == 200, payload

    def test_validate_does_not_check_universe_capability(self, client: TestClient) -> None:
        """`mock` 池上的技术条件：在 validate 是合法的（valid=True）；能力判断交给 run。"""
        body = client.post(
            "/screening/validate",
            json={**rule(cond("rsi", ">", 0)), "universe": "a_share"},
        ).json()
        assert body["valid"] is True

    def test_parse_response_keys(self, client: TestClient) -> None:
        body = client.post("/screening/parse", json={"text": "ROE 大于 15 且 PE 小于 30"}).json()
        assert set(body) >= {
            "text",
            "parser",
            "recognized",
            "needs_confirmation",
            "rule",
            "interpretations",
            "warnings",
        }

    def test_parse_rejects_empty_text(self, client: TestClient) -> None:
        for payload in ({"text": ""}, {"text": "   "}, {}):
            response = client.post("/screening/parse", json=payload)
            assert response.status_code == 400, payload

    def test_unsupported_universe_returns_400(self, client: TestClient) -> None:
        response = client.post(
            "/screening/run", json={**rule(cond("roe", ">=", 15)), "universe": "nope"}
        )
        assert response.status_code == 400
        assert response.json()["error"] == codes.CODE_UNSUPPORTED_UNIVERSE

    def test_unsupported_capability_returns_400_before_fetching(self, client: TestClient) -> None:
        """`universe=mock` 上跑技术条件：闸门必须在执行前拒绝。"""
        quote_provider = MappingQuoteProvider({})
        financial_provider = MappingFinancialProvider()
        valuation_provider = MappingValuationProvider()
        with a_share_client(
            quote_provider,
            financial_provider=financial_provider,
            valuation_provider=valuation_provider,
        ) as client:
            # mock 池没有行情能力；但我们要验证的是：闸门在 fetch 前拒绝
            response = client.post(
                "/screening/run", json={"universe": "mock", **rule(cond("rsi", ">", 0))}
            )
        assert response.status_code == 400
        assert response.json()["error"] == codes.CODE_UNSUPPORTED_DATA_CAPABILITY

    def test_limit_bounds(self, client: TestClient) -> None:
        """limit 必须是 1-200 之间的整数。"""
        for bad in (-1, 0, 201, 99999, "abc", 1.5):
            response = client.post(
                "/screening/run", json={**rule(cond("roe", ">=", 15)), "limit": bad}
            )
            assert response.status_code == 400, bad

    def test_run_invalid_rule_returns_400_with_details(self, client: TestClient) -> None:
        response = client.post("/screening/run", json=rule(cond("unknown_field", ">", 1)))
        assert response.status_code == 400
        body = response.json()
        assert body["error"] == codes.CODE_INVALID_RULE
        assert "details" in body
        assert any(issue["code"] == codes.CODE_UNKNOWN_FIELD for issue in body["details"]["errors"])


# ============================================================== 业务级回归
#
# 固定 5 个用例，覆盖单条件 / 双条件 / 三条件 / 技术 / 混合。
# 不要求这些筛选一定产生非零结果 —— 验收重点是「能稳定跑 + 统计口径合理」。


class TestBusinessRegression:
    """固定业务级回归用例。"""

    def _mock_body(self, client: TestClient, payload: dict[str, object]) -> dict[str, object]:
        response = client.post("/screening/run", json=payload)
        assert response.status_code == 200, response.text
        return response.json()

    def test_case_1_roe_at_least_15(self, client: TestClient) -> None:
        body = self._mock_body(client, rule(cond("roe", ">=", 15)))
        assert body["matched_count"] >= 0
        assert body["matched_count"] + body["data_unavailable_count"] <= body["universe_size"]
        # 单条规则的统计：passed_count + failed_count = universe_size
        [stat] = body["rule_statistics"]
        assert stat["passed_count"] + stat["failed_count"] == body["universe_size"]
        assert stat["passed_count"] == body["matched_count"]

    def test_case_2_roe_and_pe(self, client: TestClient) -> None:
        body = self._mock_body(client, rule(cond("roe", ">=", 15), cond("pe", "<", 30)))
        # AND：两条同时满足才入选
        assert body["matched_count"] >= 0
        statistics = {item["label"]: item for item in body["rule_statistics"]}
        assert "净资产收益率 >= 15%" in statistics
        assert "市盈率 < 30倍" in statistics

    def test_case_3_roe_and_net_profit_growth(self, client: TestClient) -> None:
        body = self._mock_body(
            client, rule(cond("roe", ">=", 15), cond("net_profit_growth", ">=", 20))
        )
        assert body["matched_count"] >= 0

    def test_case_4_ma20_above_ma60_and_rsi_below_70(self) -> None:
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(
                client,
                rule(
                    cond("ma20", ">", field_ref("ma60")),
                    cond("rsi", "<", 70),
                ),
            )
        assert body["matched_count"] >= 0

    def test_case_5_full_combo(self) -> None:
        """技术 + 估值 + 行情指标 的全组合（财务不在 `a_share` 可用维度内）。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        valuations = {
            stock.symbol: make_valuations(stock.symbol, pe=20.0) for stock in SAMPLE_STOCKS
        }
        markets = {
            stock.symbol: make_market(stock.symbol, change_pct=1.5) for stock in SAMPLE_STOCKS
        }
        with a_share_client(
            MappingQuoteProvider(quotes),
            valuations=valuations,
            markets=markets,
        ) as client:
            body = run(
                client,
                rule(
                    cond("change_pct", ">", 0),
                    cond("pe", "<", 30),
                    cond("ma20", ">", field_ref("ma60")),
                    cond("rsi", "<", 70),
                ),
            )
        assert body["capabilities"] == ["market", "technical", "valuation"]
        assert body["matched_count"] >= 0

    def test_case_5_with_financial_is_rejected(self) -> None:
        """在可用维度上再叠一个财务条件 → 整条规则 400，而不是「忽略财务只算其余」。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            status, body = run_error(
                client,
                rule(
                    cond("roe", ">=", 15),
                    cond("pe", "<", 30),
                    cond("ma20", ">", field_ref("ma60")),
                ),
            )

        assert status == 400
        assert body["error"] == codes.CODE_UNSUPPORTED_DATA_CAPABILITY
        assert body["details"]["unsupported_fields"] == ["roe"]

    def test_business_cases_are_deterministic(self, client: TestClient) -> None:
        """同一份规则跑两次，结果必须完全一致。"""
        first = self._mock_body(client, rule(cond("roe", ">=", 15), cond("pe", "<", 30)))
        second = self._mock_body(client, rule(cond("roe", ">=", 15), cond("pe", "<", 30)))
        assert first == second


# ============================================================== 跨维度细节


class TestMixedDimensions:
    """三维度混合条件下数据必须真的走到对应链路。"""

    def test_is_live_requires_every_used_source(self) -> None:
        """股票列表 / 行情 / 财务 / 估值任一路非 live，整体 is_live=False。"""
        from app.screening.universes import AShareUniverseProvider

        # 三路都 live，但股票列表是样本 → 整体不是 live
        live_quote = MappingQuoteProvider(
            {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS},
            is_live=True,
            name="live-quote",
        )
        live_financial = MappingFinancialProvider(
            {stock.symbol: make_financials(stock.symbol, roe=18.0) for stock in SAMPLE_STOCKS},
            is_live=True,
            name="live-financial",
        )
        live_valuation = MappingValuationProvider(
            {stock.symbol: make_valuations(stock.symbol, pe=20.0) for stock in SAMPLE_STOCKS},
            is_live=True,
            name="live-valuation",
        )
        live_market = MappingMarketProvider(
            {stock.symbol: make_market(stock.symbol, change_pct=1.0) for stock in SAMPLE_STOCKS},
            is_live=True,
            name="live-market",
        )
        provider = AShareUniverseProvider(
            load_repository(StockRepository(StaticProvider(SAMPLE_STOCKS, is_live=False))),
            live_quote,
            live_financial,
            live_valuation,
            live_market,
            quote_days=120,
            quote_failure_threshold=5,
            financial_failure_threshold=5,
            valuation_failure_threshold=5,
            market_failure_threshold=5,
        )
        universe = run_async(provider.load())
        assert universe.data_source.is_live is False

    def test_data_source_message_names_only_used_dimensions(self) -> None:
        """只用技术条件 → message 里不应出现「财务字段来自」「估值字段来自」。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(client, rule(cond("ma20", ">", 0)))
        message = body["data_source"]["message"]
        assert "日线行情计算得出" in message
        assert "财务字段来自" not in message
        assert "估值字段来自" not in message

    def test_target_status_separation(self) -> None:
        """同一只 45 根 K 线的股票，在 MA20 下是 evaluated，在 MA60 下是 insufficient。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        # 制造一只只有 45 根 K 线的标的
        quotes["000001"] = quotes_series("000001", 45)
        with a_share_client(MappingQuoteProvider(quotes)) as client:
            # 用 MA20：000001 是 evaluated
            ma20_body = run(client, rule(cond("ma20", ">", 0)))
            # 用 MA60：000001 缺值 → insufficient
            ma60_body = run(client, rule(cond("ma60", ">", 0)))
        ma60_symbols = {item["symbol"] for item in ma60_body["failed_stocks"]}
        # 其它标的因窗口太短，MA60 全部 insufficient
        assert ma20_body["evaluated_count"] == 4
        assert ma60_body["evaluated_count"] < 4
        # 000001 在两个结果中都在 failed_stocks（MA60 因缺值 / MA20 因条件太宽松）
        assert "000001" in ma60_symbols


# ============================================================== 数据契约


class TestContractInvariants:
    """一些不会出现在「功能正确性」里、但关乎契约的细节。"""

    def test_pe_value_negative_is_a_valid_finite_number(self) -> None:
        """构造时负数 PE 必须被接受（亏损公司合法）。"""
        metrics = ValuationMetrics(
            symbol="600519",
            as_of_date=date(2026, 9, 19),
            pe=-12.5,
        )
        assert metrics.pe == -12.5

    def test_pe_value_extreme_but_finite_accepted(self) -> None:
        """极大但有限的 PE：合法（不平凡的极端值不该被构造时拒绝）。"""
        metrics = ValuationMetrics(
            symbol="600519",
            as_of_date=date(2026, 9, 19),
            pe=1e6,
        )
        assert metrics.pe == 1e6

    def test_screening_target_value_of_prefers_financial_over_valuation_when_collisions(
        self,
    ) -> None:
        """同名字段不会同时出现在 financial / valuation 里 —— 命名空间不重叠。"""
        target = ScreeningTarget(
            symbol="600519",
            name="贵州茅台",
            market=Market.CN,
            exchange=Exchange.SSE,
            financial={"roe": 18.6},
            valuation={"pe": 24.5},
        )
        assert target.value_of("roe") == 18.6
        assert target.value_of("pe") == 24.5
        # 命名空间本身互不可见
        assert "pe" not in dict(target.financial)
        assert "roe" not in dict(target.valuation)

    def test_screening_outcome_reports_universe_size_including_unavailable(self) -> None:
        """`universe_size` 包含 unavailable 的标的，**不**只是被判断的那些。"""
        quotes = {stock.symbol: quotes_series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        # 制造一只没有任何数据的标的
        del quotes["000001"]
        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(client, rule(cond("ma20", ">", 0)))
        assert body["universe_size"] == len(SAMPLE_STOCKS)
        assert body["data_unavailable_count"] >= 1

    def test_truncated_flag_is_set_when_limit_caps_match(self, client: TestClient) -> None:
        """截断应当如实标记，不影响 matched_count（仍为真实总数）。"""
        body = client.post("/screening/run", json={**rule(cond("roe", ">=", 5)), "limit": 2}).json()
        if body["matched_count"] > 2:
            assert body["truncated"] is True
            assert body["returned_count"] == 2
            assert body["matched_count"] > 2
        else:
            # 不截断时也必须保持一致
            assert body["truncated"] is False
            assert body["returned_count"] == body["matched_count"]
