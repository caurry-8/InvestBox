"""Mock ScreeningParser 测试。

重点验证「AI 负责理解、程序负责计算」这条分工在解析器上的落地：

- 明确表述 → `literal`，不需要用户确认
- 模糊表述 → `assumption`，必须显式说明「按什么阈值理解」并要求确认
"""

from __future__ import annotations

from app.screening.domain.rules import ConditionGroup, LogicOperator
from app.screening.parser.mock import MockScreeningParser
from tests.helpers import run_async


def parse(parser: MockScreeningParser, text: str):
    return run_async(parser.parse(text))


class TestLiteralPhrases:
    """明确表述。"""

    def test_explicit_comparison(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "ROE 大于 15 且 PE 小于 30")

        assert result.recognized is True
        assert result.needs_confirmation is False

        [roe, pe] = result.interpretations
        assert roe.kind == "literal"
        assert roe.requires_confirmation is False
        assert roe.applied_as == "净资产收益率 > 15%"
        assert pe.applied_as == "市盈率 < 30倍"

    def test_chinese_field_aliases(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "资产负债率不高于 60")
        assert result.recognized is True
        [item] = result.interpretations
        assert item.applied_as == "资产负债率 <= 60%"
        assert item.kind == "literal"

    def test_produces_condition_group(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "ROE 大于 15")
        assert isinstance(result.rule, ConditionGroup)
        assert result.rule.logic is LogicOperator.AND
        assert result.rule.conditions[0].field == "roe"  # type: ignore[union-attr]


class TestMarketFields:
    """当日行情指标（涨跌幅 / 换手率 / 量比）的自然语言识别。

    这三个字段是普通数值字段，走的也是同一条「明确表述 → literal」的路径：
    用户说的是「涨跌幅超过 3%」，解析出来的就只能是 `涨跌幅 > 3`，不需要确认。
    """

    def test_the_three_conditions_sentence(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "找涨跌幅超过3%、换手率超过5%、量比大于1.5的股票")

        assert result.recognized is True
        assert result.needs_confirmation is False

        assert isinstance(result.rule, ConditionGroup)
        assert result.rule.logic is LogicOperator.AND
        assert [
            (item.field, item.operator.value, item.value)  # type: ignore[union-attr]
            for item in result.rule.conditions
        ] == [
            ("change_pct", ">", 3),
            ("turnover_rate", ">", 5),
            ("volume_ratio", ">", 1.5),
        ]

    def test_applied_as_is_human_readable(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "涨跌幅超过3%")

        [item] = result.interpretations
        assert item.kind == "literal"
        assert item.applied_as == "涨跌幅 > 3%"

    def test_volume_ratio_has_no_unit_in_the_label(self, mock_parser: MockScreeningParser) -> None:
        """量比是比值，没有单位 —— 标签里不该出现 `%` 或 `倍`。"""
        result = parse(mock_parser, "量比大于1.5")

        [item] = result.interpretations
        assert item.applied_as == "量比 > 1.5"

    def test_turnover_rate_label(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "换手率不低于 2")

        [item] = result.interpretations
        assert item.applied_as == "换手率 >= 2%"

    def test_negative_threshold_is_recognised(self, mock_parser: MockScreeningParser) -> None:
        """「跌超 2%」= 涨跌幅 < -2 —— 解析器原来只认正数，这里确认负数也能用。"""
        result = parse(mock_parser, "涨跌幅 小于 -2")

        assert result.recognized is True
        [item] = result.interpretations
        assert item.applied_as == "涨跌幅 < -2%"

    def test_vague_wording_is_not_guessed(self, mock_parser: MockScreeningParser) -> None:
        """「放量」这类说法**不**映射成某个阈值 —— 那等于替用户做一个没有依据的决定。

        识别不出来就如实说出来（`recognized = False`、没有规则），
        而不是编一个 `量比 > 2` 出来让用户以为是自己说的。
        """
        result = parse(mock_parser, "找放量的股票")

        assert result.recognized is False
        assert result.rule is None


class TestVaguePhrases:
    """模糊表述必须显式给出默认假设。"""

    def test_vague_phrases_require_confirmation(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "找一些ROE较高、利润增长稳定、有高股息的A股公司")

        assert result.recognized is True
        assert result.needs_confirmation is True

        by_phrase = {item.phrase: item for item in result.interpretations}
        assert by_phrase["roe较高"].applied_as == "净资产收益率 >= 15%"
        assert by_phrase["roe较高"].kind == "assumption"
        assert by_phrase["roe较高"].requires_confirmation is True
        # 必须把「为什么这样理解」讲清楚
        assert "默认假设" in by_phrase["roe较高"].note

        assert by_phrase["利润增长稳定"].applied_as == "净利润增长率 >= 10%"
        assert by_phrase["高股息"].applied_as == "股息率 >= 3%"

    def test_whitespace_insensitive(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "ROE 较高 的公司")
        assert result.recognized is True
        assert result.interpretations[0].phrase == "roe较高"

    def test_nested_or_group_for_valuation(self, mock_parser: MockScreeningParser) -> None:
        """「估值合理」会被展开成 (PE <= 30 OR PB <= 4)。"""
        result = parse(mock_parser, "估值合理的公司")

        assert result.recognized is True
        [item] = result.interpretations
        assert item.applied_as == "(市盈率 <= 30倍 或 市净率 <= 4倍)"

        assert result.rule is not None
        [node] = result.rule.conditions
        assert isinstance(node, ConditionGroup)
        assert node.logic is LogicOperator.OR
        assert len(node.conditions) == 2

    def test_assumption_is_not_silent(self, mock_parser: MockScreeningParser) -> None:
        """每一个 assumption 都必须带解释文本，不能悄悄转换。"""
        result = parse(mock_parser, "ROE较高、估值合理、负债率低、大市值、现金流好、营收增长")
        assert result.needs_confirmation is True
        for item in result.interpretations:
            if item.kind == "assumption":
                assert item.note.strip(), item.phrase
                assert item.requires_confirmation is True


class TestMarketDetection:
    """市场识别。"""

    def test_a_share_keyword(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "ROE较高的A股公司")
        applied = [item.applied_as for item in result.interpretations]
        assert "market = CN" in applied

    def test_market_not_invented_when_absent(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "ROE大于15")
        assert all("market" not in item.applied_as for item in result.interpretations)


class TestEdgeCases:
    """边界与冲突处理。"""

    def test_empty_text(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "   ")
        assert result.recognized is False
        assert result.rule is None
        assert result.warnings

    def test_unrecognized_text(self, mock_parser: MockScreeningParser) -> None:
        result = parse(mock_parser, "帮我找点好公司")
        assert result.recognized is False
        assert result.rule is None
        assert "没有从这句话里识别出" in result.warnings[0]

    def test_explicit_wins_over_assumption(self, mock_parser: MockScreeningParser) -> None:
        """已有明确条件时，不再叠加同字段的默认假设。"""
        result = parse(mock_parser, "ROE 大于 15 且 ROE 较高")

        assert len(result.interpretations) == 1
        assert result.interpretations[0].kind == "literal"
        assert any("忽略了对" in warning for warning in result.warnings)
        assert result.rule is not None
        assert len(result.rule.conditions) == 1

    def test_parser_name(self, mock_parser: MockScreeningParser) -> None:
        assert mock_parser.name == "mock"
        assert parse(mock_parser, "ROE大于15").parser == "mock"
