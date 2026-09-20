"""财务领域模型（Phase 2B-4A）。

职责边界（刻意收得很窄）：

- **只承载一期财务报告的原始字段**，不做估值（PE / PB / 股息率 / 市值），
  不做同比推算，不做排名，不做任何主观判断。
- **不做计算**：增长率、ROE、资产负债率都由数据源直接给出；
  本模块不会用「本期 / 上期」自己推一个增长率出来。
- **不做复权、不做行业对比、不落库**。

## 报告期与公告日期

这两个日期语义完全不同，**不得混淆**（把两者搞混会直接读错一个季度的报表）：

| 字段 | 含义 | 例子 |
| --- | --- | --- |
| `report_period` | 财务数据**所属的报告期**（期末日） | 2026-06-30（2026 年中报） |
| `ann_date` | 该财务数据的**公告日期** | 2026-08-25 |

因此 `ann_date` 必须不早于 `report_period` —— 报表不可能在期末之前公告。
数据源没有给出公告日期时为 `None`，不猜测。

## 缺失值

- 缺失一律是 `None`，**绝不用 `0` 代替**：`roe = 0` 与 `roe = 缺失` 是两件
  完全不同的事，前者会被 `roe >= 15` 正常判为不满足，后者同样不满足但原因不同，
  而 `roe <= 0` / `roe < 5` 这类条件下两者会得出相反的结论。
- **一份 `FinancialMetrics` 里所有非空字段都属于同一个 `report_period`**。
  不允许为了方便，把不同报告期的数据拼成一条「最新的数据」——
  那会让「本季度 ROE 下滑」这种判断建立在跨期的假数据上。

## 单位

与 Phase 2A 的字段注册表、以及 `mock_metrics.json` 保持一致，不做换算：

| 字段 | 单位 |
| --- | --- |
| `revenue` / `net_profit` / `operating_cash_flow` | 亿元 |
| `revenue_growth` / `net_profit_growth` / `roe` / `debt_ratio` | % |

数据源如果给出的是「元」，换算发生在 Provider 层（`tushare_financials.py`）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

__all__ = [
    "FINANCIAL_FIELDS",
    "FinancialMetrics",
    "is_finite_number",
]

#: 本阶段实现的全部财务字段（顺序与字段注册表一致）。
#: 新增字段时同步 `app/screening/financial_adapter.py` 的映射表与本文档。
FINANCIAL_FIELDS: tuple[str, ...] = (
    "revenue",
    "revenue_growth",
    "net_profit",
    "net_profit_growth",
    "roe",
    "operating_cash_flow",
    "debt_ratio",
)


def is_finite_number(value: object) -> bool:
    """判断是否为可用于计算的有限实数。

    注意：Python 里 `True` 是 `int` 的实例，必须单独排除，
    否则 JSON / 数据源里的 `true` 会被当成 1 参与筛选。
    `NaN` 与 `inf` 同样必须排除 —— 它们会让所有比较静默变成 False。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


@dataclass(frozen=True, slots=True)
class FinancialMetrics:
    """某只股票**某一个报告期**的财务数据。

    构造时即校验：`report_period` 与 `ann_date` 的关系、以及每个非空数值字段
    都必须是有限实数。数据源的异常值不会被静默接受。
    """

    symbol: str
    #: 财务数据所属的报告期（期末日）。例如 2026-06-30 表示 2026 年中报。
    report_period: date
    #: 公告日期。数据源未提供时为 None，不猜测。
    ann_date: date | None

    #: 营业收入（亿元）
    revenue: float | None = None
    #: 营业收入同比增长率（%）
    revenue_growth: float | None = None
    #: 归母净利润（亿元），可为负
    net_profit: float | None = None
    #: 归母净利润同比增长率（%），可为负
    net_profit_growth: float | None = None
    #: 净资产收益率（%），可为负
    roe: float | None = None
    #: 经营活动产生的现金流量净额（亿元），可为负
    operating_cash_flow: float | None = None
    #: 资产负债率（%）
    debt_ratio: float | None = None

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("财务记录的 symbol 不能为空")

        for name, value in (
            ("report_period", self.report_period),
            ("ann_date", self.ann_date),
        ):
            if value is None:
                continue
            if isinstance(value, datetime) or not isinstance(value, date):
                raise ValueError(f"{self.symbol} 的 {name} 必须是日期，当前为 {value!r}")

        if self.ann_date is not None and self.ann_date < self.report_period:
            # 报表不可能在报告期结束之前公告 —— 出现这种情况说明数据源串了行，
            # 或者有人把「所属期」与「公告日」两个字段填反了
            raise ValueError(
                f"{self.symbol} 的公告日期 {self.ann_date.isoformat()} "
                f"早于报告期 {self.report_period.isoformat()}"
            )

        for name in FINANCIAL_FIELDS:
            value = getattr(self, name)
            if value is None:
                continue
            if not is_finite_number(value):
                raise ValueError(
                    f"{self.symbol} 的财务字段 {name} 必须是有限数值或 None，当前为 {value!r}"
                )

    def available_fields(self) -> frozenset[str]:
        """本报告期里确实有值的字段。

        用于判断「某只股票的财务数据够不够回答当前这条筛选规则」，
        也用于在数据来源说明里如实报出覆盖率。
        """
        return frozenset(name for name in FINANCIAL_FIELDS if getattr(self, name) is not None)

    @property
    def is_empty(self) -> bool:
        """七个字段一个都没有 —— 等价于「没有财务数据」。"""
        return not self.available_fields()

    def to_dict(self) -> dict[str, object]:
        """转成对外结构（snake_case；日期用 ISO 8601）。"""
        payload: dict[str, object] = {
            "symbol": self.symbol,
            "report_period": self.report_period.isoformat(),
            "ann_date": self.ann_date.isoformat() if self.ann_date else None,
        }
        payload.update({name: getattr(self, name) for name in FINANCIAL_FIELDS})
        return payload
