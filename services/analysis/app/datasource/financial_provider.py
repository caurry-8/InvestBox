"""财务数据源抽象。

与股票基础信息（`StockProvider`）、日线行情（`QuoteProvider`）**三者并列**：
真实 Tushare 与本地样本必须实现同一套接口，上层的股票池与测试只依赖本抽象。

为什么单独一层而不是塞进行情接口：财务数据是「按报告期、低频、字段稀疏」的
查询，与日线行情的「按交易日、连续、全字段」在使用方式上完全不同。
强行合并会让两个实现都变得别扭，也会诱导出「用行情接口顺带取财务」的写法。

错误类型沿用 `StockDataError` 继承树 —— 它与「外部数据拿不到」是同一类问题，
注册在应用上的统一处理器会把它转成 503 + 明确错误码，而不是退化成 500。

**三种「没有数据」必须分清**（沿用 Phase 2B-1 / 2B-3 的口径）：

| 情况 | 表现 |
| --- | --- |
| 数据源没有这只标的的财务数据 | 返回 `None`（正常结果，不是故障） |
| 单个字段缺失 | `FinancialMetrics` 里该字段为 `None` |
| 请求本身失败 | 抛出 `FinancialDataError` 子类 |

任何情况下都**不得返回编造的财务数据**，也不得用 `0` 顶替缺失值。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.datasource.base import DataSourceInfo, StockDataError
from app.domain.financial import FinancialMetrics

__all__ = [
    "FinancialDataError",
    "FinancialProvider",
    "FinancialProviderNotConfiguredError",
    "FinancialRequestError",
]


class FinancialDataError(StockDataError):
    """财务数据源异常基类。"""

    code = "FINANCIAL_DATA_UNAVAILABLE"


class FinancialProviderNotConfiguredError(FinancialDataError):
    """财务数据源缺少必要配置，例如未提供 Tushare Token。"""

    code = "FINANCIAL_PROVIDER_NOT_CONFIGURED"


class FinancialRequestError(FinancialDataError):
    """财务请求失败：网络、超时、限流、返回结构异常或数据无法解析。"""

    code = "FINANCIAL_PROVIDER_REQUEST_FAILED"


class FinancialProvider(ABC):
    """财务数据源接口。"""

    #: 数据源标识，例如 local-seed-financials / tushare-financials
    name: str = "unknown"

    #: 是否为真实在线财务数据源。本地样本数据必须为 False。
    is_live: bool = False

    @abstractmethod
    async def fetch_financials(self, symbol: str) -> FinancialMetrics | None:
        """取某只股票**最新可用报告期**的财务数据。

        实现约定：

        - 返回 `None` 表示数据源确实没有这只标的的财务数据；
        - 返回的 `FinancialMetrics` 中，**所有非空字段都属于同一个
          `report_period`**。不允许把不同报告期的数据拼成一条「最新数据」；
        - 某个字段在数据源里取不到时保持 `None`，不用 `0` 顶替、
          也不用上一个报告期借一个值；
        - 数据源不可用时抛出 `FinancialDataError` 的子类。
        """

    @abstractmethod
    def describe(self) -> DataSourceInfo:
        """描述当前数据源状态。"""
