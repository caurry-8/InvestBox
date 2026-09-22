"""把当日行情指标接到筛选引擎上的适配层。

```text
MarketMetrics（某个交易日）
    ↓  本模块（字段映射，唯一的职责）
ScreeningTarget.market_data
    ↓
ScreeningEngine   ← 只做「取值 → operator 判断」
```

**职责刻意只有一个：映射。**

- 不做计算：涨跌幅 / 换手率 / 量比都是数据源直接给出的口径，
  本模块不会用「成交量 ÷ 股本」自己推一个换手率，也不会用收盘价算涨跌幅。
- 不做条件判断，不读配置，不访问网络，不落库。
- **不做交易日选择**：那是 Provider 的职责 —— 一份 `MarketMetrics` 里的
  所有非空字段必然同属一个 `trade_date`。

取值语义（与 `MarketMetrics` 一致）：

| 情况 | 映射结果 | 筛选行为 |
| --- | --- | --- |
| 有值 | 数值 | 按 operator 做数值比较 |
| 该字段缺失（如数据源没给量比） | 不写入（等价于 `None`） | 该条件**不满足**，`actual` 为 `null` |
| 完全没有行情指标（`None`） | 命名空间为空 | 同上 |

刻意**不写入 `None`**：命名空间里「有键」就代表有值，取值是否齐备由
`ScreeningTarget.value_of()` 统一回答（缺失返回 `None`）。这样不必区分
「键存在但值是 None」与「没有这个键」两种等价状态。

**单位**：涨跌幅与换手率都是百分数、量比无单位，与字段注册表一致，
本模块不做任何换算。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.domain.market import MarketMetrics

__all__ = [
    "MARKET_FIELD_SOURCES",
    "market_field_names",
    "market_values",
]


def market_field_names() -> tuple[str, ...]:
    """注册表里属于「行情」分类的字段名。

    由字段注册表推导而不是硬编码：测试断言「行情字段没有被误接进
    财务 / 估值 / 技术命名空间」会用到它。
    """
    from app.screening.domain.fields import FieldCategory, list_fields

    return tuple(
        definition.name
        for definition in list_fields()
        if definition.category is FieldCategory.MARKET
    )


#: 筛选字段名 -> `MarketMetrics` 上的属性名。
#: 两边同名仍然显式写出来：这张表就是两个模块之间的**契约**，
#: 让「登记了字段却忘了接线」变成一眼可见的事，而不是靠命名巧合。
MARKET_FIELD_SOURCES: Mapping[str, str] = MappingProxyType(
    {
        "change_pct": "change_pct",
        "turnover_rate": "turnover_rate",
        "volume_ratio": "volume_ratio",
    }
)


def market_values(metrics: MarketMetrics | None) -> dict[str, float]:
    """把 `MarketMetrics` 摊平成「筛选字段名 → 取值」。

    没有值的字段直接不出现在结果里；`metrics` 为 `None`（数据源没有这只标的的
    行情指标）时返回空字典。调用方据此构造只读映射放入
    `ScreeningTarget.market_data`。
    """
    if metrics is None:
        return {}

    values: dict[str, float] = {}
    for field_name, attribute in MARKET_FIELD_SOURCES.items():
        value = getattr(metrics, attribute)
        if value is not None:
            values[field_name] = float(value)

    return values
