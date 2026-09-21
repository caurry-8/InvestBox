"""把估值数据接到筛选引擎上的适配层（Phase 2B-4B）。

```text
ValuationMetrics（某个交易日）
    ↓  本模块（字段映射，唯一的职责）
ScreeningTarget.valuation
    ↓
ScreeningEngine   ← 只做「取值 → operator 判断」
```

**职责刻意只有一个：映射。**

- 不做计算：PE / PB / 股息率都是数据源直接给出的口径，
  本模块不会用「市值 / 净利润」自己推一个 PE 出来，也不会用
  「年度股息 / 当前股价」算股息率。
- 不做条件判断，不读配置，不访问网络，不落库。
- **不做报告期选择 / 不做交易日选择**：那是 Provider 的职责，
  一份 `ValuationMetrics` 里的所有非空字段必然同属一个 `as_of_date`。

取值语义（与 `ValuationMetrics` 一致）：

| 情况 | 映射结果 | 筛选行为 |
| --- | --- | --- |
| 有值 | 数值 | 按 operator 做数值比较 |
| 该字段缺失（如亏损公司 PE） | 不写入（等价于 `None`） | 该条件**不满足**，`actual` 为 `null` |
| 完全没有估值数据（`None`） | 命名空间为空 | 同上 |

刻意**不写入 `None`**：命名空间里「有键」就代表有值，取值是否齐备由
`ScreeningTarget.value_of()` 统一回答（缺失返回 `None`）。这样不必区分
「键存在但值是 None」与「没有这个键」两种等价状态。

**单位**：`market_cap` 在 `ValuationMetrics` 内部已经统一为**人民币元**；
字段注册表与前端展示口径是「亿元」，由展示层负责换算 —— 本模块不做这件事，
保持「数据层与展示层单位分离」的边界。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.domain.valuation import ValuationMetrics

__all__ = [
    "VALUATION_FIELD_SOURCES",
    "valuation_field_names",
    "valuation_values",
]


def valuation_field_names() -> tuple[str, ...]:
    """注册表里属于估值分类的字段名。

    由字段注册表推导而不是硬编码：测试断言「估值字段没有被误接进
    财务 / 技术命名空间」会用到它。
    """
    from app.screening.domain.fields import FieldCategory, list_fields

    return tuple(
        definition.name
        for definition in list_fields()
        if definition.category is FieldCategory.VALUATION
    )


#: 筛选字段名 -> `ValuationMetrics` 上的属性名。
#: 两边同名仍然显式写出来：这张表就是两个模块之间的**契约**，
#: 让「登记了字段却忘了接线」变成一眼可见的事，而不是靠命名巧合。
VALUATION_FIELD_SOURCES: Mapping[str, str] = MappingProxyType(
    {
        "pe": "pe",
        "pb": "pb",
        "dividend_yield": "dividend_yield",
        "market_cap": "market_cap",
    }
)


def valuation_values(metrics: ValuationMetrics | None) -> dict[str, float]:
    """把 `ValuationMetrics` 摊平成「筛选字段名 → 取值」。

    没有值的字段直接不出现在结果里；`metrics` 为 `None`（数据源没有这只标的的
    估值数据）时返回空字典。调用方据此构造只读映射放入 `ScreeningTarget.valuation`。

    注意：本函数**只**复制数据，不会做任何单位换算 —— `market_cap` 在
    `ValuationMetrics` 内部已经是人民币元。字段注册表上的「亿元」展示口径
    由前端 / API 层处理。
    """
    if metrics is None:
        return {}

    values: dict[str, float] = {}
    for field_name, attribute in VALUATION_FIELD_SOURCES.items():
        value = getattr(metrics, attribute)
        if value is not None:
            values[field_name] = float(value)

    return values
