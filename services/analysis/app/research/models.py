"""单股研究页的数据模型（Phase 4.1）。

```text
Stock + DailyQuote[] + FinancialMetrics + ValuationMetrics
                        ↓  compute_technical_metrics
                    TechnicalMetrics
                        ↓  app/research/service.py
                   StockResearch（含逐域 data_status）
```

本模块只定义结构，不取数、不算指标、不判断好坏。

## 为什么要有「逐域数据状态」

单股研究页要同时呈现四类数据：行情、技术指标、财务、估值。它们的来源、
更新频率、缺失原因完全不同（详见各领域模型的文档）。如果只有一个整体状态，
用户看到「财务那一栏是空的」时无法区分：

- 这只股票真的没有披露报表？
- 财务数据源没配置？
- 接口挂了？

因此 `DataStatusReport` 逐个数据域说明 `available` / `partial` / `unavailable`
以及原因，前端据此显示「暂无数据 / 数据不足 / 数据不可用」。

**缺失一律是 `None`，绝不用 `0` 顶替。** 把「没有 PE」写成「PE = 0」，
等于告诉用户这是一只市盈率为 0 的股票 —— 那不是缺数据，那是编数据。
"""

from __future__ import annotations

from dataclasses import dataclass

from app._compat import StrEnum
from app.datasource.base import DataSourceInfo
from app.domain.financial import FinancialMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.domain.valuation import ValuationMetrics
from app.indicators.models import TechnicalMetrics

__all__ = [
    "DataStatusReport",
    "DomainKey",
    "DomainReport",
    "DomainStatus",
    "OverallStatus",
    "QuoteSeries",
    "StockResearch",
    "summarize_overall",
]


class DomainKey(StrEnum):
    """研究页上的数据域。取值会出现在 API 响应里，属于对外契约。"""

    STOCK = "stock"
    QUOTE = "quote"
    TECHNICAL = "technical"
    FINANCIAL = "financial"
    VALUATION = "valuation"


class DomainStatus(StrEnum):
    """单个数据域的可用程度。

    - `available`：该域所需的全部字段都有值
    - `partial`：拿到了数据，但有一部分字段没有值（例如 K 线不足 60 根时没有 MA60、
      财务记录里某个字段缺失）
    - `unavailable`：整个域都没有数据（数据源没这只标的、请求失败、未配置）

    `partial` 是刻意保留的中间态：它跟 `unavailable` 对用户的含义完全不同 ——
    「有数据但缺一项」不该被说成「没有数据」。
    """

    AVAILABLE = "available"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


class OverallStatus(StrEnum):
    """整体状态，由各域汇总而来。"""

    OK = "ok"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class DomainReport:
    """单个数据域的可用性说明。"""

    key: DomainKey
    #: 展示名，例如「财务数据」
    label: str
    status: DomainStatus
    #: 为什么是这个状态（可直接展示给用户）
    message: str
    #: 这一域的数据源标识；股票基础信息之外的四域都来自 Provider
    provider: str | None = None
    #: 是否为真实在线数据；`None` 表示不适用
    is_live: bool | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key.value,
            "label": self.label,
            "status": self.status.value,
            "message": self.message,
            "provider": self.provider,
            "is_live": self.is_live,
        }


def summarize_overall(reports: tuple[DomainReport, ...]) -> OverallStatus:
    """把各域状态汇总成整体状态。

    「一个都没有」才是 `unavailable`，只要有任何一域拿到了数据就算 `partial`
    以上 —— 单股研究页的价值在于「有多少看多少」，而不是「缺一项就全盘作废」。

    `DomainKey.STOCK` **不参与**汇总：能走到这里就说明股票本身已经找到了
    （找不到会直接 404），它在这张表里只是用来标示列表来源，
    把它算进去会让 `unavailable` 永远不可能出现。
    """
    statuses = [report.status for report in reports if report.key is not DomainKey.STOCK]
    if not statuses:
        return OverallStatus.UNAVAILABLE
    if all(status is DomainStatus.AVAILABLE for status in statuses):
        return OverallStatus.OK
    if all(status is DomainStatus.UNAVAILABLE for status in statuses):
        return OverallStatus.UNAVAILABLE
    return OverallStatus.PARTIAL


@dataclass(frozen=True, slots=True)
class DataStatusReport:
    """研究结果的整体数据状态。"""

    overall: OverallStatus
    domains: tuple[DomainReport, ...]

    @classmethod
    def from_reports(cls, reports: tuple[DomainReport, ...]) -> DataStatusReport:
        return cls(overall=summarize_overall(reports), domains=reports)

    def to_dict(self) -> dict[str, object]:
        return {
            "overall": self.overall.value,
            "domains": [report.to_dict() for report in self.domains],
        }


@dataclass(frozen=True, slots=True)
class QuoteSeries:
    """一段日线行情，以及由它算出的「最新」快照。

    `items` 按交易日升序，供前端画折线图；`latest` 就是最后一根 K 线。
    行情为空时不编造任何数值，`latest` 保持 `None`。
    """

    items: tuple[DailyQuote, ...] = ()

    @property
    def latest(self) -> DailyQuote | None:
        return self.items[-1] if self.items else None

    @property
    def count(self) -> int:
        return len(self.items)

    def to_dict(self) -> dict[str, object]:
        latest = self.latest
        return {
            "count": self.count,
            "latest": latest.to_dict() if latest is not None else None,
            "items": [quote.to_dict() for quote in self.items],
        }


@dataclass(frozen=True, slots=True)
class StockResearch:
    """单股研究页的完整数据。

    `technical` / `financial` / `valuation` 为 `None` 表示**这个域没有数据**，
    与「有记录但字段是 None」是两件事：前者整块不展示数值，
    后者只把缺的那一项显示成「暂无数据」。
    """

    stock: Stock
    quote: QuoteSeries
    technical: TechnicalMetrics | None
    financial: FinancialMetrics | None
    valuation: ValuationMetrics | None
    data_status: DataStatusReport
    data_source: DataSourceInfo

    def to_dict(self) -> dict[str, object]:
        return {
            "stock": self.stock.to_detail(),
            "quote": self.quote.to_dict(),
            "technical": self.technical.to_dict() if self.technical is not None else None,
            "financial": self.financial.to_dict() if self.financial is not None else None,
            "valuation": self.valuation.to_dict() if self.valuation is not None else None,
            "data_status": self.data_status.to_dict(),
            "data_source": self.data_source.to_dict(),
        }
