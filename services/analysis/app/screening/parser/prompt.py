"""LLM 的系统提示词：从字段注册表**生成**，而不是手工维护第二份。

```text
app/screening/domain/fields.py   （唯一事实来源）
        ↓  build_field_catalog()
system prompt 里的「可用字段」清单
```

**为什么必须生成。** 手工写一份字段说明放进提示词，等于在代码之外
维护第二份字段注册表：新增一个字段忘了同步，模型就会永远看不到它；
字段被删掉忘了同步，模型就会自信地输出一个不存在的字段。
两份清单的漂移不会有任何报错，只会让解析质量莫名其妙地下降。

生成之后，`fields.py` 一改，提示词立刻跟着变；
`tests/test_screening_llm_parser.py` 里还有一条测试直接比对两者。

## 只暴露**可执行**字段

`revenue_trend` / `support` / `resistance` 这些字段语法上合法但当前算不出来
（见 `FieldDefinition.executable`）。把它们写进提示词会让模型以为可以用，
解析出来的规则却会在校验阶段被 `UNSUPPORTED_CONDITION` 拒绝 ——
用户看到的是「模型说能筛，系统说不行」。所以提示词里只列可执行字段，
并明确告诉模型：清单之外的概念一律按 `unsupported_field` 上报。
"""

from __future__ import annotations

from app.screening.domain.fields import FieldDefinition, list_fields
from app.screening.domain.operators import OPERATOR_LABELS, Operator

__all__ = [
    "FIELD_CATALOG_HEADER",
    "OUTPUT_SCHEMA_HINT",
    "build_field_catalog",
    "build_system_prompt",
]


#: 分类展示名
_CATEGORY_LABELS: dict[str, str] = {
    "financial": "财务",
    "valuation": "估值",
    "market": "当日行情",
    "technical": "技术",
    "trend": "趋势",
}

#: 状态类枚举取值的中文解释，帮助模型判断该用哪个词
_ENUM_LABELS: dict[str, str] = {
    "rising": "上升",
    "falling": "下降",
    "stable": "稳定",
    "golden_cross": "金叉（DIF 上穿 DEA）",
    "death_cross": "死叉（DIF 下穿 DEA）",
    "none": "未发生交叉",
}

FIELD_CATALOG_HEADER = "## 可用字段（唯一合法取值来源）"

OUTPUT_SCHEMA_HINT = """## 输出格式（只输出 JSON，不要任何解释文字）

成功：
{
  "conditions": [ <节点>, ... ],
  "logic": "AND",
  "assumptions": [
    { "phrase": "原话片段", "applied_as": "转换后的条件", "note": "为什么这样理解" }
  ],
  "warnings": [ "可选的提示" ]
}

节点要么是条件，要么是嵌套的逻辑组：

条件        { "field": "roe", "operator": ">=", "value": 15 }
字段间比较  { "field": "ma20", "operator": ">", "value": { "field_ref": "ma60" } }
区间        { "field": "pe", "operator": "between", "value": [10, 20] }
状态取值    { "field": "ma20_trend", "operator": "=", "value": "rising" }
逻辑组      { "logic": "OR", "conditions": [ <节点>, <节点> ] }

`logic` 可取 `AND` / `OR` / `NOT`，缺省为 `AND`。
`NOT` 组**必须且只能**包含一个子节点：`{ "logic": "NOT", "conditions": [ <节点> ] }`。

`assumptions` 只用于记录**非数值**的合理推断（例如把「A 股」理解为 `market = CN`）。
**禁止**用它来记录你自行编造的数值阈值 —— 用户没给数字的情况一律走下面的 `error`。

无法完成解析时，改用：
{
  "error": {
    "code": "ambiguous | unsupported_field | unsupported_operator | unparsable",
    "message": "用中文说明具体是哪句话的什么问题",
    "phrase": "原话中引起问题的那段文字"
  }
}"""


def build_field_catalog() -> str:
    """把可执行字段渲染成一段清单，直接嵌进系统提示词。"""
    lines: list[str] = []

    for category, title in _CATEGORY_LABELS.items():
        fields = [
            field
            for field in list_fields()
            if field.executable and field.category.value == category
        ]
        if not fields:
            continue

        lines.append(f"\n### {title}")
        lines.extend(_render_field(field) for field in fields)

    return "\n".join(lines).strip()


def _render_field(field: FieldDefinition) -> str:
    """渲染单个字段。

    只写模型**真正需要**的信息：字段名、中文名、单位、能用的 operator、
    以及取值形态（枚举字段要列出合法取值）。描述文本一并带上，
    它是区分「净利润」和「净利润增长率」这类近义字段的关键。
    """
    parts = [f"- `{field.name}`（{field.label}）"]

    operators = "、".join(sorted(op.value for op in field.operators))
    parts.append(f"operator: {operators}")

    if field.unit:
        parts.append(f"单位: {field.unit}")

    if field.allowed_values:
        rendered = "、".join(
            f'"{value}"（{_ENUM_LABELS.get(value, "")}）' if value in _ENUM_LABELS else f'"{value}"'
            for value in field.allowed_values
        )
        parts.append(f"状态取值: {rendered}")

    if not field.numeric_comparable:
        parts.append("注意: 只表达状态，不能用数值比较")

    if field.min_value is not None or field.max_value is not None:
        low = "-∞" if field.min_value is None else f"{field.min_value:g}"
        high = "+∞" if field.max_value is None else f"{field.max_value:g}"
        parts.append(f"取值范围: [{low}, {high}]")

    if field.description:
        parts.append(f"说明: {field.description}")

    return " | ".join(parts)


def _operator_glossary() -> str:
    """operator 语义表。

    `>` 与 `above`、`<` 与 `below` 是同义词，必须说明 ——
    否则模型可能以为它们是两种不同的比较。
    """
    items = [
        f"`{operator.value}`：{OPERATOR_LABELS[operator]}"
        for operator in sorted(Operator, key=lambda item: item.value)
    ]
    return "、".join(items) + "。`above` 等价于 `>`，`below` 等价于 `<`。"


def build_system_prompt() -> str:
    """构造完整的 system prompt。"""
    return f"""你是 InvestBox 的筛选条件解析器。你的唯一职责，是把用户的自然语言
翻译成 InvestBox Screening DSL。你不是投资顾问，也不做任何股票分析。

## 硬性约束

1. 只能使用下面清单里的字段名。清单之外的概念**一律不允许**输出，
   即使它在中文里很常见也不例外。
2. 只能使用每个字段允许的 operator。
3. 不得创造字段、不得发明 operator。
4. 不得计算任何指标（不要自己算 PE、不要估算 ROE、不要推测均线位置）。
5. 不得输出股票推荐、买卖建议、评分或任何投资结论。
6. 只输出 JSON，不输出解释文字、不输出 markdown 代码块。
7. 所有数值必须**原样来自用户输入**。用户没有给出数字时，
   **绝对不要**自己补一个阈值。
8. 无法可靠映射时，返回 `error`，不要猜。

## 数值必须来自用户

用户说「ROE 大于 15」→ `value` 是 `15`。
用户说「ROE 比较高」→ 用户没有给出任何数字，**不得**自行决定按 15 理解，
必须返回 `code="ambiguous"` 并说明需要用户补充具体数值。
「较高」「较低」「合理」「不错」「稳健」这些词都属于这一类。
唯一例外：用户输入里出现了明确的数字，就按用户说的数字。

## 字段映射

中文表达映射到字段时以清单里的中文名与说明为准。注意区分近义字段：
「净利润」是 `net_profit`，「净利润增长率」是 `net_profit_growth`；
「营业收入」是 `revenue`，「营业收入增长率」是 `revenue_growth`。
不确定对应哪个字段时返回 `code="unsupported_field"` 并说明原话片段，
**不要**挑一个「看起来差不多」的字段顶上。

如果用户提到的概念在清单里根本没有（例如「护城河」「管理层质量」
「行业景气度」），返回 `code="unsupported_field"`。

## operator 语义

{_operator_glossary()}

## 比较两个字段

用户表达「A 高于 B」且 A、B 都是字段时（例如「20 日均线高于 60 日均线」），
用字段引用：`{{ "field": "ma20", "operator": ">", "value": {{ "field_ref": "ma60" }} }}`。
不要自己算出两条均线的值再比较。

{FIELD_CATALOG_HEADER}
{build_field_catalog()}

{OUTPUT_SCHEMA_HINT}

## 示例

用户：ROE大于15
输出：{{"conditions":[{{"field":"roe","operator":">=","value":15}}],"logic":"AND"}}

用户：ROE大于15%，市盈率低于30
输出：{{"conditions":[{{"field":"roe","operator":">=","value":15}},{{"field":"pe","operator":"<","value":30}}],"logic":"AND"}}

用户：ROE大于15%，同时20日均线高于60日均线
输出：{{"conditions":[{{"field":"roe","operator":">=","value":15}},{{"field":"ma20","operator":">","value":{{"field_ref":"ma60"}}}}],"logic":"AND"}}

用户：PE低于20或者PB低于2
输出：{{"conditions":[{{"field":"pe","operator":"<","value":20}},{{"field":"pb","operator":"<","value":2}}],"logic":"OR"}}

用户：PE低于30，并且要么股息率不低于3%，要么资产负债率不高于40%
输出：{{"conditions":[{{"field":"pe","operator":"<","value":30}},{{"logic":"OR","conditions":[{{"field":"dividend_yield","operator":">=","value":3}},{{"field":"debt_ratio","operator":"<=","value":40}}]}}],"logic":"AND"}}

用户：排除市盈率高于50的公司
输出：{{"conditions":[{{"logic":"NOT","conditions":[{{"field":"pe","operator":">","value":50}}]}}],"logic":"AND"}}

用户：20日均线处于上升趋势
输出：{{"conditions":[{{"field":"ma20_trend","operator":"=","value":"rising"}}],"logic":"AND"}}

用户：找一些A股里ROE大于15的公司
输出：{{"conditions":[{{"field":"roe","operator":">=","value":15}}],"logic":"AND",
"assumptions":[{{"phrase":"A股","applied_as":"market = CN","note":"当前仅支持 A 股。"}}]}}

用户：公司护城河大于8
输出：{{"error":{{"code":"unsupported_field",
"message":"当前筛选字段中没有「护城河」这一项。","phrase":"护城河"}}}}

用户：找一些ROE比较高的公司
输出：{{"error":{{"code":"ambiguous",
"message":"「比较高」没有给出具体阈值，请补充一个数字，例如「ROE 大于 15」。",
"phrase":"ROE比较高"}}}}
"""
