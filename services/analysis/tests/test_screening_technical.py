"""技术指标接入筛选引擎的测试（Phase 2B-2B）。

完整链路：

```text
DailyQuote[]
    ↓  compute_technical_metrics
TechnicalMetrics
    ↓  technical_adapter（字段映射）
ScreeningTarget.technical
    ↓  ScreeningEngine（取值 → operator 判断）
matched / unmatched
```

测试的重点是**执行链路**而不是"能跑"：

- 8 个数值技术字段 × 6 个 operator 的矩阵；
- 两个趋势字段的三态，以及数据不足时一律不匹配；
- MACD 交叉事件只在**穿越当天**匹配，连续位于 DEA 上方不重复匹配；
- 全套可用性边界（19/20/21、59/60/61、33/34/35、14/15、0/1/19/20）；
- AND / OR / NOT 组合，且不引入三值逻辑；
- 一条真正走完 DailyQuote → 指标引擎 → 筛选引擎 的集成用例。
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path
from types import MappingProxyType

import pytest

from app.domain.quote import DailyQuote
from app.domain.stock import Exchange, Market, Stock
from app.indicators.models import TechnicalMetrics
from app.indicators.technical import (
    MACD_READY_BARS,
    MACD_SIGNAL_BARS,
    compute_technical_metrics,
)
from app.screening import engine as screening_engine_module
from app.screening import technical_adapter
from app.screening.domain.fields import FieldCategory, get_field, list_fields
from app.screening.engine import ScreeningEngine
from app.screening.models import ConditionOutcome, ScreeningOutcome
from app.screening.technical_adapter import (
    TECHNICAL_FIELD_SOURCES,
    QuoteInput,
    build_technical_target,
    build_technical_targets,
    technical_values,
)
from app.screening.validator import ScreeningValidator
from tests.helpers import cond, field_ref, group, make_quotes, rule

SAMPLE_STOCK = Stock(
    market=Market.CN,
    exchange=Exchange.SSE,
    symbol="600519",
    name="贵州茅台",
    full_name="贵州茅台酒股份有限公司",
)

#: 数值型技术字段（本阶段全部可执行）
NUMERIC_FIELDS = (
    "ma20",
    "ma60",
    "macd_dif",
    "macd_dea",
    "macd",
    "rsi",
    "volume",
    "volume_ma20",
)

#: 趋势字段
TREND_FIELDS = ("ma20_trend", "ma60_trend")

#: 字段 -> 该字段出现取值所需的最少 K 线数（与 Phase 2B-2A 的实现一致）
AVAILABILITY = (
    ("ma20", 20),
    ("ma20_trend", 21),
    ("ma60", 60),
    ("ma60_trend", 61),
    ("macd_dif", MACD_READY_BARS),
    ("macd_dea", MACD_READY_BARS),
    ("macd", MACD_READY_BARS),
    ("macd_signal", MACD_SIGNAL_BARS),
    ("rsi", 15),
    ("volume", 1),
    ("volume_ma20", 20),
)

#: `TechnicalMetrics` 上与指标无关的元信息字段（不参与筛选字段映射）
METRIC_METADATA_FIELDS = frozenset({
    "symbol", "trade_date", "bar_count", "price_basis", "ma_crosses",
})

#: 只有数值字段能用「有值就成立」的数值条件来探测可用性
NUMERIC_AVAILABILITY = tuple(
    (field, min_bars) for field, min_bars in AVAILABILITY if field in NUMERIC_FIELDS
)

#: 指标算法相关的方法名片段：执行器与适配层都不允许出现
FORBIDDEN_FUNCTION_MARKERS = ("ema", "sma", "rsi", "macd", "moving_average")

#: fixture 上已知的 MACD 交叉位置（见 test_technical_metrics.py）
FIXTURE_CROSS_INDEXES = {35: "death_cross", 44: "golden_cross", 55: "death_cross"}


# ---------------------------------------------------------------- 测试工具


def flat_closes(count: int) -> list[float]:
    """完全平盘的收盘价序列：各指标的取值最容易被预测。"""
    return [50.0] * count


def engine_for_bars(count: int, *, closes: list[float] | None = None) -> ScreeningEngine:
    """构造一个只含单只标的的引擎。

    `count` 决定**用多少根 K 线**：`closes` 给定时取它的前 `count` 个，
    否则使用平盘序列。`count = 0` 表示该标的完全没有行情。
    """
    series = flat_closes(count) if closes is None else closes[:count]
    return ScreeningEngine(
        build_technical_targets([QuoteInput(stock=SAMPLE_STOCK, quotes=make_quotes(series))])
    )


def run_rule(engine: ScreeningEngine, payload: dict[str, object]) -> ScreeningOutcome:
    report, parsed = ScreeningValidator().inspect(payload)
    assert parsed is not None, [(issue.code, issue.message) for issue in report.errors]
    return engine.run(parsed)


def is_matched(engine: ScreeningEngine, payload: dict[str, object]) -> bool:
    """单只标的场景下，规则是否命中。"""
    return run_rule(engine, payload).matched_total == 1


def single_outcome(engine: ScreeningEngine, payload: dict[str, object]) -> ConditionOutcome:
    outcome = run_rule(engine, payload)
    evaluations = [*outcome.matched, *outcome.failed]
    assert len(evaluations) == 1
    [condition] = evaluations[0].outcomes
    return condition


def always_true_condition(field: str) -> dict[str, object]:
    """构造一个「只要有取值就必定成立」的条件。

    上界取字段声明的 `max_value`（没有则取一个足够大的数），
    因此不会因为取值超范围而变成无效规则。
    """
    definition = get_field(field)
    assert definition is not None
    upper = definition.max_value if definition.max_value is not None else 1e18
    return cond(field, "<=", upper)


def as_number(value: object) -> float:
    assert isinstance(value, float), f"期望数值字段，实际是 {value!r}"
    return value


def imported_modules(source_path: str) -> set[str]:
    """取出一个模块 import 的所有模块名（只看代码结构，不扫注释与文档字符串）。"""
    tree = ast.parse(Path(source_path).read_text(encoding="utf-8"))
    modules: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)

    return modules


def defined_function_names(source_path: str) -> set[str]:
    """取出一个模块里定义的所有函数名。"""
    tree = ast.parse(Path(source_path).read_text(encoding="utf-8"))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


@pytest.fixture(scope="module")
def fixture_values(technical_quotes: list[DailyQuote]) -> dict[str, object]:
    """fixture 行情算出的技术取值。"""
    return technical_values(compute_technical_metrics(technical_quotes))


@pytest.fixture(scope="module")
def fixture_engine(technical_quotes: list[DailyQuote]) -> ScreeningEngine:
    """基于 fixture 行情的筛选引擎（单只标的）。"""
    return ScreeningEngine(
        build_technical_targets([QuoteInput(stock=SAMPLE_STOCK, quotes=technical_quotes)])
    )


# ---------------------------------------------------------------- 适配层接线


class TestAdapterWiring:
    """适配层的字段映射必须与字段注册表、指标模型双向对齐。"""

    def test_covers_exactly_the_executable_technical_fields(self) -> None:
        """登记为「可执行的技术字段」与已接线的字段必须完全一致。

        两个方向都会被抓到：接线了却没登记（校验器会拒绝）、
        登记了却没接线（条件永远取不到值）。
        """
        declared = {
            field.name
            for field in list_fields()
            if field.category is FieldCategory.TECHNICAL and field.executable
        }

        assert set(TECHNICAL_FIELD_SOURCES) == declared

    def test_covers_every_metric_field(self) -> None:
        """`TechnicalMetrics` 里新加一个指标却忘了接线，这里会失败。"""
        metric_fields = {
            field.name for field in dataclasses.fields(TechnicalMetrics)
        } - METRIC_METADATA_FIELDS

        assert set(TECHNICAL_FIELD_SOURCES.values()) == metric_fields

    def test_source_attributes_exist(self) -> None:
        metrics = compute_technical_metrics(make_quotes(flat_closes(80)))

        for field_name, attribute in TECHNICAL_FIELD_SOURCES.items():
            assert hasattr(metrics, attribute), field_name

    def test_values_are_primitives(self, fixture_values: dict[str, object]) -> None:
        """取值必须是 float / str / None，不能把枚举对象漏给执行器。"""
        for name, value in fixture_values.items():
            assert value is None or isinstance(value, (float, str)), name

    def test_publishes_all_declared_fields(self, fixture_values: dict[str, object]) -> None:
        assert set(fixture_values) == set(TECHNICAL_FIELD_SOURCES)

    def test_status_fields_are_strings(self, fixture_values: dict[str, object]) -> None:
        assert fixture_values["ma20_trend"] in {"rising", "falling", "stable"}
        assert fixture_values["macd_signal"] in {"golden_cross", "death_cross", "none"}

    def test_empty_quotes_do_not_raise(self) -> None:
        """没有行情时构造标的不能报错，也不该把它从股票池里丢掉。"""
        target = build_technical_target(SAMPLE_STOCK, [])

        assert target.technical == {}
        assert target.symbol == "600519"

    def test_target_without_quotes_never_matches_technical_condition(self) -> None:
        engine = ScreeningEngine([build_technical_target(SAMPLE_STOCK, [])])

        outcome = run_rule(engine, rule(cond("rsi", ">", 0)))

        assert outcome.matched == ()
        assert outcome.failed[0].outcomes[0].actual is None

    def test_target_keeps_stock_metadata(self) -> None:
        target = build_technical_target(SAMPLE_STOCK, make_quotes(flat_closes(25)))

        assert target.name == "贵州茅台"
        assert target.market is Market.CN
        assert target.exchange is Exchange.SSE
        assert target.ts_code == "600519.SH"

    def test_target_does_not_invent_financial_metrics(self) -> None:
        """没有财务数据源就不填财务字段 —— 留空，由执行器判定为不满足。"""
        target = build_technical_target(SAMPLE_STOCK, make_quotes(flat_closes(25)))

        assert target.financial == {}
        assert target.valuation == {}
        assert target.value_of("roe") is None

    def test_batch_builder_keeps_order(self) -> None:
        other = Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000001", name="平安银行")
        targets = build_technical_targets(
            [
                QuoteInput(stock=SAMPLE_STOCK, quotes=make_quotes(flat_closes(25))),
                QuoteInput(stock=other, quotes=make_quotes(flat_closes(25))),
            ]
        )

        assert [target.symbol for target in targets] == ["600519", "000001"]

    def test_engine_does_not_import_or_define_indicator_math(self) -> None:
        """架构守卫：执行器里不允许出现任何指标计算。

        MA / EMA / MACD / RSI 的算法唯一来源是 `app.indicators`。
        一旦有人把公式抄进执行器（或让执行器直接依赖指标层），这里立刻失败。
        只检查 import 与函数名，不扫注释 —— 注释里提到 RSI 是正常的。
        """
        path = screening_engine_module.__file__

        assert not [
            module for module in imported_modules(path) if module.startswith("app.indicators")
        ]

        functions = defined_function_names(path)
        offenders = {
            name
            for name in functions
            if any(marker in name.lower() for marker in FORBIDDEN_FUNCTION_MARKERS)
        }
        assert offenders == set()

    def test_adapter_uses_the_single_indicator_entrypoint(self) -> None:
        """架构守卫：适配层只调用指标引擎的入口，不自己实现数列计算。"""
        path = technical_adapter.__file__
        modules = imported_modules(path)

        assert "app.indicators.technical" in modules
        # 数列层（SMA / EMA / RSI）只属于指标引擎，适配层不得直接使用
        assert "app.indicators.series" not in modules

        functions = defined_function_names(path)
        offenders = {
            name
            for name in functions
            if any(marker in name.lower() for marker in FORBIDDEN_FUNCTION_MARKERS)
        }
        assert offenders == set()


# ---------------------------------------------------------------- 数值字段


@pytest.mark.parametrize("field", NUMERIC_FIELDS)
class TestNumericTechnicalFieldOperators:
    """8 个数值技术字段 × 6 个 operator。

    阈值用「取值 ± 1」构造，不依赖浮点相等；
    只有 `=` 用取值本身，验证相等分支确实接通。
    """

    def test_greater_than(
        self, field: str, fixture_engine: ScreeningEngine, fixture_values: dict[str, object]
    ) -> None:
        value = as_number(fixture_values[field])

        assert is_matched(fixture_engine, rule(cond(field, ">", value - 1))) is True
        assert is_matched(fixture_engine, rule(cond(field, ">", value + 1))) is False

    def test_greater_or_equal(
        self, field: str, fixture_engine: ScreeningEngine, fixture_values: dict[str, object]
    ) -> None:
        value = as_number(fixture_values[field])

        assert is_matched(fixture_engine, rule(cond(field, ">=", value))) is True
        assert is_matched(fixture_engine, rule(cond(field, ">=", value + 1))) is False

    def test_less_than(
        self, field: str, fixture_engine: ScreeningEngine, fixture_values: dict[str, object]
    ) -> None:
        value = as_number(fixture_values[field])

        assert is_matched(fixture_engine, rule(cond(field, "<", value + 1))) is True
        assert is_matched(fixture_engine, rule(cond(field, "<", value - 1))) is False

    def test_less_or_equal(
        self, field: str, fixture_engine: ScreeningEngine, fixture_values: dict[str, object]
    ) -> None:
        value = as_number(fixture_values[field])

        assert is_matched(fixture_engine, rule(cond(field, "<=", value))) is True
        assert is_matched(fixture_engine, rule(cond(field, "<=", value - 1))) is False

    def test_equals(
        self, field: str, fixture_engine: ScreeningEngine, fixture_values: dict[str, object]
    ) -> None:
        value = as_number(fixture_values[field])

        assert is_matched(fixture_engine, rule(cond(field, "=", value))) is True
        assert is_matched(fixture_engine, rule(cond(field, "=", value + 1))) is False

    def test_between(
        self, field: str, fixture_engine: ScreeningEngine, fixture_values: dict[str, object]
    ) -> None:
        value = as_number(fixture_values[field])

        assert (
            is_matched(fixture_engine, rule(cond(field, "between", [value - 1, value + 1]))) is True
        )
        assert (
            is_matched(fixture_engine, rule(cond(field, "between", [value + 1, value + 2])))
            is False
        )

    def test_actual_is_reported(
        self, field: str, fixture_engine: ScreeningEngine, fixture_values: dict
    ) -> None:
        """无论通过与不通过，都必须如实回传实际取值供排查。"""
        condition = single_outcome(fixture_engine, rule(always_true_condition(field)))

        assert condition.field == field
        assert condition.actual == pytest.approx(as_number(fixture_values[field]))
        assert condition.passed is True


# ---------------------------------------------------------------- 趋势字段


@pytest.mark.parametrize("field", TREND_FIELDS)
class TestTrendFields:
    """趋势字段用状态 operator 判断，不做数值比较。"""

    @staticmethod
    def _engine(direction: str) -> ScreeningEngine:
        if direction == "rising":
            return engine_for_bars(80, closes=[float(100 + index) for index in range(80)])
        if direction == "falling":
            return engine_for_bars(80, closes=[float(200 - index) for index in range(80)])
        return engine_for_bars(80)

    @pytest.mark.parametrize("direction", ["rising", "falling", "stable"])
    def test_matches_its_own_state(self, field: str, direction: str) -> None:
        engine = self._engine(direction)

        assert is_matched(engine, rule(cond(field, direction))) is True

    @pytest.mark.parametrize(
        ("direction", "other"),
        [("rising", "falling"), ("rising", "stable"), ("falling", "rising"), ("stable", "rising")],
    )
    def test_does_not_match_the_other_states(self, field: str, direction: str, other: str) -> None:
        engine = self._engine(direction)

        assert is_matched(engine, rule(cond(field, other))) is False

    def test_equals_operator_accepts_the_same_state(self, field: str) -> None:
        """`=` 与状态 operator 都指向同一套枚举取值。"""
        engine = self._engine("rising")

        assert is_matched(engine, rule(cond(field, "=", "rising"))) is True
        assert is_matched(engine, rule(cond(field, "=", "falling"))) is False

    def test_actual_is_the_state_string(self, field: str) -> None:
        condition = single_outcome(self._engine("rising"), rule(cond(field, "rising")))

        assert condition.actual == "rising"

    @pytest.mark.parametrize("state", ["rising", "falling", "stable"])
    def test_insufficient_data_matches_nothing(self, field: str, state: str) -> None:
        """数据不足时三种状态都不成立，且 actual 为 null。"""
        min_bars = dict(AVAILABILITY)[field]
        engine = engine_for_bars(min_bars - 1)

        outcome = run_rule(engine, rule(cond(field, state)))

        assert outcome.matched_total == 0
        assert outcome.failed[0].outcomes[0].actual is None


# ---------------------------------------------------------------- MACD 事件


class TestMacdSignalField:
    """MACD 交叉事件是「事件」而不是「状态」。"""

    GOLDEN = cond("macd_signal", "=", "golden_cross")
    DEATH = cond("macd_signal", "=", "death_cross")
    NONE = cond("macd_signal", "=", "none")

    def _engine_at_bars(
        self, bar_count: int, technical_quotes: list[DailyQuote]
    ) -> ScreeningEngine:
        return engine_for_bars(bar_count, closes=[quote.close for quote in technical_quotes])

    def test_golden_cross_matches_only_on_the_crossing_day(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        # fixture 索引 44 是金叉：取到该日为止的行情应当匹配
        assert is_matched(self._engine_at_bars(45, technical_quotes), rule(self.GOLDEN)) is True

    def test_no_repeat_while_dif_stays_above_dea(self, technical_quotes: list[DailyQuote]) -> None:
        """索引 45..54 期间 DIF 一直在 DEA 上方，但不允许再出现 golden_cross。"""
        for bar_count in range(46, 56):
            engine = self._engine_at_bars(bar_count, technical_quotes)
            assert is_matched(engine, rule(self.GOLDEN)) is False, bar_count

    def test_death_cross_matches_only_on_the_crossing_day(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        # fixture 索引 35 是死叉
        assert is_matched(self._engine_at_bars(36, technical_quotes), rule(self.DEATH)) is True

    def test_no_repeat_while_dif_stays_below_dea(self, technical_quotes: list[DailyQuote]) -> None:
        for bar_count in range(37, 44):
            engine = self._engine_at_bars(bar_count, technical_quotes)
            assert is_matched(engine, rule(self.DEATH)) is False, bar_count

    def test_none_matches_on_a_quiet_day(self, technical_quotes: list[DailyQuote]) -> None:
        engine = self._engine_at_bars(46, technical_quotes)

        assert is_matched(engine, rule(self.NONE)) is True
        assert is_matched(engine, rule(self.GOLDEN)) is False
        assert is_matched(engine, rule(self.DEATH)) is False

    @pytest.mark.parametrize("bar_count", [36, 45, 46, 56, 66, 76, 86])
    def test_golden_death_none_are_mutually_exclusive(
        self, bar_count: int, technical_quotes: list[DailyQuote]
    ) -> None:
        engine = self._engine_at_bars(bar_count, technical_quotes)

        hits = [
            is_matched(engine, rule(condition))
            for condition in (self.GOLDEN, self.DEATH, self.NONE)
        ]

        assert sum(hits) == 1, bar_count

    @pytest.mark.parametrize("bar_count", [30, 33, 34])
    def test_no_event_available_before_signal_threshold(
        self, bar_count: int, technical_quotes: list[DailyQuote]
    ) -> None:
        """DIF / DEA 尚未同时成形时，三种取值都不匹配。"""
        engine = self._engine_at_bars(bar_count, technical_quotes)

        for condition in (self.GOLDEN, self.DEATH, self.NONE):
            assert is_matched(engine, rule(condition)) is False, (bar_count, condition)

    def test_actual_is_the_event_string(self, technical_quotes: list[DailyQuote]) -> None:
        condition = single_outcome(self._engine_at_bars(45, technical_quotes), rule(self.GOLDEN))

        assert condition.actual == "golden_cross"


# ---------------------------------------------------------------- 数据不足


class TestAvailabilityBoundaries:
    """可用性边界必须与 Phase 2B-2A 的实现保持一致。"""

    @pytest.mark.parametrize(("field", "min_bars"), AVAILABILITY)
    def test_boundary_matches_phase_2b_2a(self, field: str, min_bars: int) -> None:
        at = technical_values(compute_technical_metrics(make_quotes(flat_closes(min_bars))))
        assert at[field] is not None, f"{field} 在 {min_bars} 根时应当有值"

        if min_bars == 1:
            # 0 根 K 线时指标引擎会明确报错（而不是返回空指标），见下面单独用例
            return

        before = technical_values(compute_technical_metrics(make_quotes(flat_closes(min_bars - 1))))
        assert before[field] is None, f"{field} 在 {min_bars - 1} 根时不该有值"

    @pytest.mark.parametrize(("field", "min_bars"), NUMERIC_AVAILABILITY)
    def test_technical_condition_not_matched_below_boundary(
        self, field: str, min_bars: int
    ) -> None:
        """不足边界时条件不匹配：不报错、不当 0、不缩短窗口。"""
        engine = engine_for_bars(min_bars - 1)
        condition = single_outcome(engine, rule(always_true_condition(field)))

        assert condition.passed is False
        assert condition.actual is None

    @pytest.mark.parametrize(("field", "min_bars"), NUMERIC_AVAILABILITY)
    def test_technical_condition_matched_at_boundary(self, field: str, min_bars: int) -> None:
        engine = engine_for_bars(min_bars)
        condition = single_outcome(engine, rule(always_true_condition(field)))

        assert condition.passed is True
        assert condition.actual is not None

    def test_zero_bars_is_not_an_error(self) -> None:
        """完全没有行情时，标的仍然参与筛选，只是技术条件不成立。"""
        engine = engine_for_bars(0)

        outcome = run_rule(engine, rule(cond("ma20", ">", 0)))

        assert outcome.universe_size == 1
        assert outcome.matched_total == 0
        assert outcome.failed[0].outcomes[0].actual is None


# ---------------------------------------------------------------- 字段间比较


class TestFieldReference:
    """`MA20 > MA60` 这类字段间比较。"""

    def test_greater_than_between_fields(self, fixture_engine: ScreeningEngine) -> None:
        # fixture 上 MA20 (116.05) > MA60 (114.05)
        assert is_matched(fixture_engine, rule(cond("ma20", ">", field_ref("ma60")))) is True

    def test_reversed_comparison_fails(self, fixture_engine: ScreeningEngine) -> None:
        assert is_matched(fixture_engine, rule(cond("ma60", ">", field_ref("ma20")))) is False

    def test_equal_values_are_not_greater(self) -> None:
        engine = engine_for_bars(80)

        assert is_matched(engine, rule(cond("ma20", ">", field_ref("ma60")))) is False
        assert is_matched(engine, rule(cond("ma20", ">=", field_ref("ma60")))) is True

    def test_missing_referenced_field_is_not_matched(self) -> None:
        # 只有 20 根 K 线时 MA60 没有值
        engine = engine_for_bars(20)
        condition = single_outcome(engine, rule(cond("ma20", ">", field_ref("ma60"))))

        assert condition.passed is False
        assert condition.actual is not None  # 左侧取到了值，如实返回

    def test_actual_and_expected_are_reported(self, fixture_engine: ScreeningEngine) -> None:
        condition = single_outcome(fixture_engine, rule(cond("ma20", ">", field_ref("ma60"))))

        assert condition.expected == {"field_ref": "ma60"}
        assert condition.actual == pytest.approx(116.05)


# ---------------------------------------------------------------- 逻辑组合


class TestLogicCombinations:
    """技术条件参与 AND / OR / NOT，沿用既有布尔语义。"""

    def test_and_with_field_reference(self, fixture_engine: ScreeningEngine) -> None:
        payload = rule(cond("ma20", ">", field_ref("ma60")), cond("rsi", "<", 70))

        assert is_matched(fixture_engine, payload) is True

    def test_and_fails_when_one_side_misses(self, fixture_engine: ScreeningEngine) -> None:
        payload = rule(cond("ma20", ">", field_ref("ma60")), cond("rsi", "<", 30))

        assert is_matched(fixture_engine, payload) is False

    def test_or(self, fixture_engine: ScreeningEngine) -> None:
        # MACD 柱是 -2.19：`> 0` 不成立，但 `> -3` 成立
        failing = rule(group(cond("macd", ">", 0), cond("rsi", "<", 30), logic="or"))
        passing = rule(group(cond("macd", ">", -3), cond("rsi", "<", 30), logic="or"))

        assert is_matched(fixture_engine, failing) is False
        assert is_matched(fixture_engine, passing) is True

    def test_not(self, fixture_engine: ScreeningEngine) -> None:
        assert is_matched(fixture_engine, rule(group(cond("rsi", ">", 70), logic="not"))) is True
        assert is_matched(fixture_engine, rule(group(cond("rsi", ">", 30), logic="not"))) is False

    def test_not_applies_to_state_condition(self, fixture_engine: ScreeningEngine) -> None:
        """NOT 对状态条件同样成立：MA20 是 rising，因此「不是 falling」为真。"""
        payload = rule(group(cond("ma20_trend", "falling"), logic="not"))

        assert is_matched(fixture_engine, payload) is True

    def test_or_with_missing_value_still_respects_boolean_semantics(self) -> None:
        """缺值判定为不满足，OR 的语义不变，不引入三值逻辑。"""
        engine = engine_for_bars(20)  # MA60 无值
        payload = rule(group(cond("ma60", ">", 0), cond("rsi", ">", 0), logic="or"))

        # 左边缺值 → false；右边 RSI 有值且 > 0 → true → OR 成立
        assert is_matched(engine, payload) is True

    def test_technical_and_financial_condition_together(self) -> None:
        """技术条件可以与财务条件组合：这里手工补上财务取值。"""
        target = build_technical_target(SAMPLE_STOCK, make_quotes(flat_closes(30)))
        enriched = dataclasses.replace(target, financial=MappingProxyType({"roe": 20.0}))
        engine = ScreeningEngine([enriched])

        payload = rule(cond("roe", ">=", 15), cond("ma20", ">", 0))

        assert is_matched(engine, payload) is True


# ---------------------------------------------------------------- 完整链路


class TestFullChain:
    """DailyQuote → Indicator Engine → Screening Engine 的端到端用例。"""

    def test_every_step_of_the_chain(self, technical_quotes: list[DailyQuote]) -> None:
        # 1) 行情
        assert len(technical_quotes) == 100

        # 2) 指标引擎（唯一算法来源）
        metrics = compute_technical_metrics(technical_quotes)
        assert metrics.bar_count == 100

        # 3) 适配层：指标 → 筛选取值
        values = technical_values(metrics)
        assert set(values) == set(TECHNICAL_FIELD_SOURCES)

        # 4) 适配层：行情 → 筛选标的
        target = build_technical_target(SAMPLE_STOCK, technical_quotes)
        assert target.technical == {
            **values,
            **metrics.ma_crosses,
            "_trade_date": metrics.trade_date.isoformat(),
        }

        # 5) 筛选引擎：取值 → 判定
        engine = ScreeningEngine([target])
        outcome = run_rule(engine, rule(cond("rsi", "<", 70), cond("ma20", ">", field_ref("ma60"))))

        assert outcome.matched_total == 1
        [evaluation] = outcome.matched
        assert evaluation.target.symbol == "600519"
        assert all(condition.passed for condition in evaluation.outcomes)

    def test_decision_follows_the_computed_metrics(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        """阈值直接取自指标计算结果，避免测试与实现各写一套期望值。"""
        metrics = compute_technical_metrics(technical_quotes)
        assert metrics.rsi is not None
        assert metrics.ma20 is not None

        engine = ScreeningEngine(
            build_technical_targets([QuoteInput(stock=SAMPLE_STOCK, quotes=technical_quotes)])
        )

        assert is_matched(engine, rule(cond("rsi", "<", metrics.rsi + 0.5))) is True
        assert is_matched(engine, rule(cond("rsi", "<", metrics.rsi - 0.5))) is False
        assert is_matched(engine, rule(cond("ma20", ">", metrics.ma20 - 0.01))) is True

    def test_multiple_symbols_are_screened_independently(self) -> None:
        """两个标的各自算指标、各自判定，互不影响。"""
        other = Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000001", name="平安银行")
        rising = [float(100 + index) for index in range(40)]
        falling = [float(200 - index) for index in range(40)]

        engine = ScreeningEngine(
            build_technical_targets(
                [
                    QuoteInput(stock=SAMPLE_STOCK, quotes=make_quotes(rising)),
                    QuoteInput(stock=other, quotes=make_quotes(falling)),
                ]
            )
        )

        outcome = run_rule(engine, rule(cond("ma20_trend", "rising")))

        assert outcome.universe_size == 2
        assert outcome.matched_total == 1
        assert outcome.matched[0].target.symbol == "600519"

    def test_rule_statistics_cover_the_whole_universe(self) -> None:
        engine = engine_for_bars(30)
        outcome = run_rule(engine, rule(cond("ma60", ">", 0)))

        [statistic] = outcome.rule_statistics
        assert statistic.passed_count == 0
        assert statistic.failed_count == 1


# ---------------------------------------------------------------- 确定性


class TestDeterminism:
    """同一份行情 + 同一套规则，结果必须完全一致。"""

    def test_repeated_runs_are_identical(self, technical_quotes: list[DailyQuote]) -> None:
        engine = ScreeningEngine(
            build_technical_targets([QuoteInput(stock=SAMPLE_STOCK, quotes=technical_quotes)])
        )
        payload = rule(cond("ma20", ">", field_ref("ma60")), cond("rsi", "between", [0, 100]))

        first = run_rule(engine, payload)
        second = run_rule(engine, payload)

        assert first == second

    def test_rebuilt_engine_gives_the_same_result(self, technical_quotes: list[DailyQuote]) -> None:
        payload = rule(cond("macd_signal", "=", "none"))

        def build() -> ScreeningEngine:
            return ScreeningEngine(
                build_technical_targets([QuoteInput(stock=SAMPLE_STOCK, quotes=technical_quotes)])
            )

        assert run_rule(build(), payload) == run_rule(build(), payload)

    def test_quote_order_does_not_change_the_decision(
        self, technical_quotes: list[DailyQuote]
    ) -> None:
        """乱序传入行情不影响判定：适配层内部会按交易日排序。"""
        payload = rule(cond("ma20", ">", field_ref("ma60")))

        def build(quotes: list[DailyQuote]) -> ScreeningEngine:
            return ScreeningEngine(
                build_technical_targets([QuoteInput(stock=SAMPLE_STOCK, quotes=quotes)])
            )

        forward = build(list(technical_quotes))
        backward = build(list(reversed(technical_quotes)))

        assert is_matched(forward, payload) is True
        assert is_matched(backward, payload) is True
