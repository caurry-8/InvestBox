"""把财务数据接到筛选引擎上的适配层（Phase 2B-4A）。

```text
FinancialMetrics（某个报告期）
    ↓  本模块（字段映射，唯一的职责）
ScreeningTarget.financial
    ↓
ScreeningEngine   ← 只做「取值 → operator 判断」
```

**职责刻意只有一个：映射。**

- 不做计算：增长率、ROE、资产负债率都是 `FinancialMetrics` 上已有的值，
  本模块不会用「本期 / 上期」推一个出来，也不会做年化；
- 不做条件判断，不读配置，不访问网络，不落库；
- **不做报告期选择**：那是 Provider 的职责，一份 `FinancialMetrics` 里的
  所有非空字段必然同属一个报告期。

取值语义（与 `FinancialMetrics` 一致）：

| 情况 | 映射结果 | 筛选行为 |
| --- | --- | --- |
| 有值 | 数值 | 按 operator 做数值比较 |
| 该字段缺失 | 不写入（等价于 `None`） | 该条件**不满足**，`actual` 为 `null` |
| 完全没有财务数据（`None`） | 命名空间为空 | 同上 |

刻意**不写入 `None`**：命名空间里「有键」就代表有值，取值是否齐备由
`ScreeningTarget.value_of()` 统一回答（缺失返回 `None`）。这样不必区分
「键存在但值是 None」与「没有这个键」两种等价状态。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.domain.financial import FinancialMetrics
from app.screening.domain.fields import FieldCategory, list_fields

__all__ = [
    "FINANCIAL_FIELD_SOURCES",
    "financial_values",
    "valuation_field_names",
]

#: 筛选字段名 -> `FinancialMetrics` 上的属性名。
#: 目前两边同名，仍然显式写出来：这张表就是两个模块之间的**契约**，
#: 让「登记了字段却忘了接线」变成一眼可见的事，而不是靠命名巧合。
FINANCIAL_FIELD_SOURCES: Mapping[str, str] = MappingProxyType(
    {
        "revenue": "revenue",
        "revenue_growth": "revenue_growth",
        "net_profit": "net_profit",
        "net_profit_growth": "net_profit_growth",
        "roe": "roe",
        "operating_cash_flow": "operating_cash_flow",
        "debt_ratio": "debt_ratio",
    }
)


def valuation_field_names() -> tuple[str, ...]:
    """注册表里属于估值分类的字段名。

    由字段注册表推导而不是硬编码：`ScreeningTarget.valuation` 当前恒为空，
    这个函数让「哪些字段本应来自估值数据源」保持可查，
    也是测试断言「估值字段没有被误接进财务命名空间」的依据。
    """
    return tuple(
        definition.name
        for definition in list_fields()
        if definition.category is FieldCategory.VALUATION
    )


def financial_values(metrics: FinancialMetrics | None) -> dict[str, float]:
    """把 `FinancialMetrics` 摊平成「筛选字段名 → 取值」。

    没有值的字段直接不出现在结果里；`metrics` 为 `None`（数据源没有这只标的的
    财务数据）时返回空字典。调用方据此构造只读映射放入 `ScreeningTarget.financial`。
    """
    if metrics is None:
        return {}

    values: dict[str, float] = {}
    for field_name, attribute in FINANCIAL_FIELD_SOURCES.items():
        value = getattr(metrics, attribute)
        if value is not None:
            values[field_name] = float(value)

    return values
