"""基于固定词表的 Mock Parser。

这不是「随便猜」：每一条映射都显式写在 `PHRASE_MAPPINGS` 里，
并且会把自己做的每一个默认假设原样告诉用户，由用户确认或修改。

它的价值在于：在真实 LLM 接入之前，整条链路
（自然语言 → 规则 → 校验 → 解释 → 确认 → 确定性筛选）
就已经可以被完整验证，而不会把「模型输出不稳定」的问题混进筛选核心。

两类识别：

| 类型 | 例子 | kind | 需要确认 |
| --- | --- | --- | --- |
| 明确表述 | `ROE 大于 15` | `literal` | 否 |
| 模糊表述 | `ROE 较高` | `assumption` | **是** |

模糊表述**不会**被静默转换：`applied_as` 会写清楚「暂按 ROE ≥ 15% 理解」，
`requires_confirmation` 为 true，前端必须展示出来让用户改。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.screening.domain.operators import Operator, parse_operator
from app.screening.domain.rules import (
    Condition,
    ConditionGroup,
    LogicOperator,
    format_condition_label,
)
from app.screening.parser.base import (
    ParseResult,
    PhraseInterpretation,
    ScreeningParser,
)

__all__ = ["MockScreeningParser"]

_NAME = "mock"

#: 市场关键词：命中即认为用户想要 A 股
_MARKET_KEYWORDS = ("a股", "Ａ股", "沪深", "中国股市", "内地股市")

#: 字段别名 → 注册表里的字段名。长别名在前，避免被短别名抢先匹配。
_FIELD_ALIASES: tuple[tuple[str, str], ...] = (
    ("净资产收益率", "roe"),
    ("净利润增长率", "net_profit_growth"),
    ("营业收入增长率", "revenue_growth"),
    ("营收增长率", "revenue_growth"),
    ("资产负债率", "debt_ratio"),
    ("经营活动现金流", "operating_cash_flow"),
    ("经营现金流", "operating_cash_flow"),
    ("股息率", "dividend_yield"),
    ("净利润", "net_profit"),
    ("营业收入", "revenue"),
    ("营收", "revenue"),
    ("总市值", "market_cap"),
    ("市值", "market_cap"),
    ("市盈率", "pe"),
    ("市净率", "pb"),
    # 当日行情指标。「涨跌幅」与「涨幅」不是前缀关系，两者都收；
    # 「放量 / 缩量」这类说法**不**映射 —— 它对应的阈值没有客观依据，
    # 猜一个数字出来就是替用户做决定（模糊表述要走 PHRASE_MAPPINGS 并让用户确认）。
    ("涨跌幅", "change_pct"),
    ("换手率", "turnover_rate"),
    ("涨幅", "change_pct"),
    ("量比", "volume_ratio"),
    ("roe", "roe"),
    ("pe", "pe"),
    ("pb", "pb"),
)

#: 明确表述的 operator 说法。长说法在前。
_OPERATOR_ALIASES: tuple[tuple[str, str], ...] = (
    ("大于等于", ">="),
    ("不小于", ">="),
    ("不低于", ">="),
    ("小于等于", "<="),
    ("不大于", "<="),
    ("不高于", "<="),
    ("大于", ">"),
    ("高于", ">"),
    ("超过", ">"),
    ("小于", "<"),
    ("低于", "<"),
    ("等于", "="),
)

#: 明确表述的正则。`value` 允许前导负号：净利润 / 涨跌幅这类字段本来就可能是负的，
#: 不允许负号会让「涨跌幅小于 -2」这种完全合理的说法解析不出来。
_EXPLICIT_PATTERN = re.compile(
    r"(?P<field>"
    + "|".join(re.escape(alias) for alias, _ in _FIELD_ALIASES)
    + r")\s*(?P<operator>"
    + "|".join(re.escape(alias) for alias, _ in _OPERATOR_ALIASES)
    + r")\s*(?P<value>-?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)

#: 词表匹配前用来压缩空白，让「ROE 较高」与「ROE较高」等价
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class PhraseCondition:
    """词表映射产生的一个条件。"""

    field: str
    operator: str
    value: object = None


@dataclass(frozen=True, slots=True)
class PhraseMapping:
    """一条「模糊表述 → 默认条件」的映射。

    `conditions` 多于一条时，按 `logic` 组合成一个子组
    （例如「估值合理」= PE ≤ 30 **或** PB ≤ 4）。
    """

    triggers: tuple[str, ...]
    conditions: tuple[PhraseCondition, ...]
    note: str
    logic: str = "and"


#: 模糊表述词表。
#: ⚠️ 这里的每个阈值都是**默认假设**，不是用户说的，也不是行业标准；
#: 解析结果会把它们标成 needs_confirmation=true。
PHRASE_MAPPINGS: tuple[PhraseMapping, ...] = (
    PhraseMapping(
        triggers=("roe较高", "roe高", "roe不错", "净资产收益率较高", "净资产收益率高"),
        conditions=(PhraseCondition("roe", ">=", 15),),
        note=(
            "「较高」没有客观标准，暂按「ROE ≥ 15%」理解。这是默认假设，请确认或改成你认可的阈值。"
        ),
    ),
    PhraseMapping(
        triggers=("利润增长稳定", "净利润增长稳定", "利润增长不错", "利润稳定增长"),
        conditions=(PhraseCondition("net_profit_growth", ">=", 10),),
        note=(
            "「稳定」通常指波动小，但筛选引擎当前还没有历史序列，"
            "暂按「净利润增长率 ≥ 10%」近似理解。这是默认假设，请确认。"
        ),
    ),
    PhraseMapping(
        triggers=("估值合理", "估值不高", "pe不要太高", "pe不太高", "估值不太高"),
        conditions=(
            PhraseCondition("pe", "<=", 30),
            PhraseCondition("pb", "<=", 4),
        ),
        logic="or",
        note=(
            "「合理 / 不要太高」没有统一标准，暂按「PE ≤ 30 或 PB ≤ 4」理解。"
            "这是默认假设，请确认或改成你认可的阈值。"
        ),
    ),
    PhraseMapping(
        triggers=("高股息", "股息率高", "分红高"),
        conditions=(PhraseCondition("dividend_yield", ">=", 3),),
        note="「高股息」暂按「股息率 ≥ 3%」理解。这是默认假设，请确认。",
    ),
    PhraseMapping(
        triggers=("负债率低", "低负债", "负债不高", "财务稳健"),
        conditions=(PhraseCondition("debt_ratio", "<=", 50),),
        note="「负债率低」暂按「资产负债率 ≤ 50%」理解。这是默认假设，请确认。",
    ),
    PhraseMapping(
        triggers=("大市值", "市值大", "大盘股"),
        conditions=(PhraseCondition("market_cap", ">=", 5000),),
        note="「大市值」暂按「总市值 ≥ 5000 亿元」理解。这是默认假设，请确认。",
    ),
    PhraseMapping(
        triggers=("现金流好", "现金流健康", "现金流不错"),
        conditions=(PhraseCondition("operating_cash_flow", ">=", 100),),
        note="「现金流好」暂按「经营活动现金流 ≥ 100 亿元」理解。这是默认假设，请确认。",
    ),
    PhraseMapping(
        triggers=("营收增长", "收入增长", "营收高增长"),
        conditions=(PhraseCondition("revenue_growth", ">=", 10),),
        note="「营收增长」暂按「营业收入增长率 ≥ 10%」理解。这是默认假设，请确认。",
    ),
)


class MockScreeningParser(ScreeningParser):
    """确定性、可解释、无外部依赖的解析器。"""

    @property
    def name(self) -> str:
        return _NAME

    async def parse(self, text: str) -> ParseResult:
        original = text or ""
        normalized = original.strip().lower()

        if not normalized:
            return ParseResult(
                text=original,
                rule=None,
                interpretations=(),
                warnings=("输入为空，没有可解析的内容。",),
                parser=_NAME,
            )

        warnings: list[str] = []
        interpretations: list[PhraseInterpretation] = []
        conditions: list[Condition] = []
        covered_fields: set[str] = set()

        # 1) 先处理「明确表述」，例如 ROE 大于 15
        masked, explicit = self._extract_explicit(normalized)
        for condition, interpretation in explicit:
            conditions.append(condition)
            covered_fields.add(condition.field)
            interpretations.append(interpretation)

        # 词表匹配前先去掉空白：中文输入里「ROE 较高」和「ROE较高」应当等价
        compact = _WHITESPACE.sub("", masked)

        # 2) 再处理模糊表述，例如 ROE 较高
        for mapping in PHRASE_MAPPINGS:
            trigger = next((item for item in mapping.triggers if item in compact), None)
            if trigger is None:
                continue

            targets = [item.field for item in mapping.conditions]
            duplicated = [field for field in targets if field in covered_fields]
            if duplicated:
                warnings.append(
                    f"已存在关于 {', '.join(duplicated)} 的明确条件，"
                    f"忽略了对「{trigger}」的默认假设。"
                )
                continue

            group = self._build_group(mapping)
            conditions.append(group)
            covered_fields.update(targets)
            interpretations.append(
                PhraseInterpretation(
                    phrase=trigger,
                    applied_as=self._describe_group(mapping),
                    note=mapping.note,
                    kind="assumption",
                    requires_confirmation=True,
                )
            )

        if not conditions:
            warnings.append(
                # 举例必须用**当前股票池真正能执行**的条件。`a_share` 的能力是
                # market / technical / valuation，**不含 financial**：这里举
                # 「ROE 大于 15」这类财务例子，用户照着打会被能力闸门拒掉 ——
                # 一条把用户引向失败的建议比没有建议更糟。
                # 这里只举 market 条件（涨跌幅 / 换手率 / 量比）：
                # 它们既有解析别名，又能在全池上秒级跑完。
                "没有从这句话里识别出可用的筛选条件。"
                "可以试试更明确的说法，例如「涨幅大于 3% 且换手率大于 5%」"
                "或「量比大于 2」。"
            )
            return ParseResult(
                text=original,
                rule=None,
                interpretations=(),
                warnings=tuple(warnings),
                parser=_NAME,
            )

        if self._wants_cn_market(compact):
            interpretations.append(
                PhraseInterpretation(
                    phrase="A 股 / 沪深",
                    applied_as="market = CN",
                    note="当前仅支持 A 股，已按 A 股理解。",
                    kind="literal",
                    requires_confirmation=False,
                )
            )

        rule = ConditionGroup(
            logic=LogicOperator.AND,
            conditions=tuple(conditions),
            path="",
        )

        return ParseResult(
            text=original,
            rule=rule,
            interpretations=tuple(interpretations),
            warnings=tuple(warnings),
            parser=_NAME,
        )

    # ------------------------------------------------------------ 内部

    def _extract_explicit(
        self, text: str
    ) -> tuple[str, list[tuple[Condition, PhraseInterpretation]]]:
        """抽取「字段 + 比较词 + 数字」这类明确表述，并把原文对应片段遮蔽掉。"""
        found: list[tuple[Condition, PhraseInterpretation]] = []
        masked = text
        seen_fields: set[str] = set()

        for match in _EXPLICIT_PATTERN.finditer(text):
            field = self._resolve_field(match.group("field"))
            operator = self._resolve_operator(match.group("operator"))
            if field is None or operator is None:
                continue
            if field in seen_fields:
                continue

            raw_value = match.group("value")
            value: object = float(raw_value) if "." in raw_value else int(raw_value)

            condition = Condition(field=field, operator=operator, value=value)
            found.append(
                (
                    condition,
                    PhraseInterpretation(
                        phrase=match.group(0),
                        applied_as=format_condition_label(field, operator, value),
                        note="原话中已明确给出字段、比较关系与数值，按字面理解。",
                        kind="literal",
                        requires_confirmation=False,
                    ),
                )
            )
            seen_fields.add(field)
            masked = masked.replace(match.group(0), " ", 1)

        return masked, found

    def _build_group(self, mapping: PhraseMapping) -> ConditionGroup:
        children: list[Condition] = []
        for item in mapping.conditions:
            operator = parse_operator(item.operator)
            if operator is None:
                continue
            children.append(Condition(field=item.field, operator=operator, value=item.value))

        logic = LogicOperator(mapping.logic) if len(children) > 1 else LogicOperator.AND
        return ConditionGroup(logic=logic, conditions=tuple(children), path="")

    def _describe_group(self, mapping: PhraseMapping) -> str:
        parts = [self._describe_condition(item) for item in mapping.conditions]
        if len(parts) == 1:
            return parts[0]
        joiner = " 或 " if mapping.logic == "or" else " 且 "
        return f"({joiner.join(parts)})"

    @staticmethod
    def _describe_condition(item: PhraseCondition) -> str:
        operator = parse_operator(item.operator)
        if operator is None:
            return item.field
        return format_condition_label(item.field, operator, item.value)

    @staticmethod
    def _resolve_field(raw: str) -> str | None:
        lowered = raw.strip().lower()
        for alias, field in _FIELD_ALIASES:
            if alias == lowered:
                return field
        return None

    @staticmethod
    def _resolve_operator(raw: str) -> Operator | None:
        lowered = raw.strip().lower()
        for alias, symbol in _OPERATOR_ALIASES:
            if alias == lowered:
                return parse_operator(symbol)
        return None

    @staticmethod
    def _wants_cn_market(text: str) -> bool:
        return any(keyword in text for keyword in _MARKET_KEYWORDS)
