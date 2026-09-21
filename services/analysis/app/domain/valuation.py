"""估值领域模型（Phase 2B-4B）。

职责边界（刻意收得很窄）：

- **只承载一组估值字段在某个时点上的取值**（PE / PB / 股息率 / 总市值），
  不做评分、不做同业对比、不做历史趋势、不做绝对高估 / 低估的判断。
- **不做计算**：PE / PB / 股息率都来自数据源直接给出的口径；
  本模块不会用「市值 / 净利润」自己推一个 PE 出来，也不会用
  「年度股息 / 当前股价」算股息率。
- **不做报告期合并、不落库、不访问网络**。

## 估值与财务的关键区别

财务（Phase 2B-4A）是**按报告期、低频**的数据：一只股票一个报告期一条记录。
估值（Phase 2B-4B）是**按交易日、高频**的数据：一只股票几乎每个交易日都有一条新记录。

| 维度 | 财务（FinancialMetrics） | 估值（ValuationMetrics） |
| --- | --- | --- |
| 时间颗粒 | 季度 / 中报 / 年报 | 每个交易日 |
| 时点字段 | `report_period`（期末日）+ `ann_date`（公告日） | `as_of_date`（对应行情交易日） |
| 数据来源 | 财务接口（`income` / `fina_indicator` / `cashflow`） | 每日指标接口（`daily_basic`） |
| 缺失语义 | 报表未披露 / 接口未覆盖 | 亏损 / 新股未盈利 / 接口字段无值 |

## 缺失与异常值

PE / 股息率在亏损公司或新股上**本身就不可用**，必须保持 `None`：

- 缺失一律是 `None`，**绝不用 `0` 顶替**：
  `pe = 0` 与 `pe = 缺失` 是两件完全不同的事。
  `pe < 30` 下两者结论一致（都不满足），但 `pe < 0` / `pe > 50` 这种
  「过滤掉明显异常 PE」的规则下两者会得出**相反**结论。
- **不**把负 PE 当成「低估」 —— 那是一个不成立的隐含假设；
  数据源若返回负 PE，保持原值进字段、由筛选规则自行处理。
- NaN / Infinity / 字符串 / 哨兵值一律构造失败 —— 它们会让所有
  数值比较静默变成 False，把整池的估值规则悄悄废掉。

## 单位

与字段注册表（`screening/domain/fields.py`）一致：

| 字段 | 字段注册表口径 | ValuationMetrics 内部单位 |
| --- | --- | --- |
| `pe` | 倍（TTM，亏损公司可能为负） | 倍 |
| `pb` | 倍（MRQ） | 倍 |
| `dividend_yield` | 百分数 | 百分数 |
| `market_cap` | 亿元 | **人民币元** |

`market_cap` 内部单位刻意统一为**人民币元**：Tushare 给出的是万元（`×1e4`），
本地样本直接写亿元是开发者习惯，统一成元之后 Provider 只需关心「
我的原始单位是什么」，调用方与字段注册表都看到同一个口径。
字段注册表展示给前端的是亿元 —— 由展示层换算，不必在数据层做两次。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

__all__ = [
    "VALUATION_FIELDS",
    "ValuationMetrics",
    "is_finite_number",
]


#: 本阶段实现的全部估值字段（顺序与字段注册表一致）。
#: 新增字段时同步 `app/screening/valuation_adapter.py` 的映射表与本文档。
VALUATION_FIELDS: tuple[str, ...] = (
    "pe",
    "pb",
    "dividend_yield",
    "market_cap",
)


def is_finite_number(value: object) -> bool:
    """判断是否为可用于计算的有限实数。

    与 `FinancialMetrics` 共用同一份口径：

    - `bool` 必须单独排除，否则 JSON / 数据源里的 `true` 会被当成 1 参与筛选；
    - `NaN` / `Infinity` 必须排除 —— 它们会让所有比较静默变成 False；
    - 字符串、列表、字典等一律不接受。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


@dataclass(frozen=True, slots=True)
class ValuationMetrics:
    """某只股票**某个交易日**的估值数据。

    构造时即校验：四个非空数值字段都必须是有限实数；`as_of_date` 必须是日期；
    数据源的异常值不会被静默接受。

    与 `FinancialMetrics` 不同的是，估值没有「**所有非空字段都属于同一报告期**」
    这种约束 —— 取数时本来就是一个交易日一条记录，但严格说「PE 是基于
    TTM 净利润、PB 是基于最近季报、市值是当日」三个口径**本来就不在同一时点**。
    这里的 `as_of_date` 是行情数据的当日（`daily_basic.trade_date`），
    它约定的是「**估值这一行对应的行情交易日**」，不是各指标各自的核算时点。
    """

    symbol: str
    #: 估值数据对应的行情交易日（即 `daily_basic.trade_date`）。
    #: 数据源没有给出时为 None（例如本地样本尚未填写），不猜测。
    as_of_date: date | None

    #: 市盈率（TTM，倍）。亏损公司可能为负；不可用时为 None。
    pe: float | None = None
    #: 市净率（MRQ，倍）。不可用时为 None。
    pb: float | None = None
    #: 股息率（%）。最近一年；不可用时为 None。
    dividend_yield: float | None = None
    #: 总市值，**人民币元**。不可用时为 None。
    market_cap: float | None = None

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("估值记录的 symbol 不能为空")

        if self.as_of_date is not None and (
            isinstance(self.as_of_date, datetime) or not isinstance(self.as_of_date, date)
        ):
            raise ValueError(f"{self.symbol} 的 as_of_date 必须是日期，当前为 {self.as_of_date!r}")

        for name in VALUATION_FIELDS:
            value = getattr(self, name)
            if value is None:
                continue
            if not is_finite_number(value):
                raise ValueError(
                    f"{self.symbol} 的估值字段 {name} 必须是有限数值或 None，当前为 {value!r}"
                )

    def available_fields(self) -> frozenset[str]:
        """本条记录里确实有值的字段。"""
        return frozenset(name for name in VALUATION_FIELDS if getattr(self, name) is not None)

    @property
    def is_empty(self) -> bool:
        """四个字段一个都没有 —— 等价于「没有估值数据」。"""
        return not self.available_fields()

    def to_dict(self) -> dict[str, object]:
        """转成对外结构（snake_case；日期用 ISO 8601）。"""
        payload: dict[str, object] = {
            "symbol": self.symbol,
            "as_of_date": self.as_of_date.isoformat() if self.as_of_date else None,
        }
        payload.update({name: getattr(self, name) for name in VALUATION_FIELDS})
        return payload
