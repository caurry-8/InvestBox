"""估值数据源抽象。

与股票基础信息（`StockProvider`）、日线行情（`QuoteProvider`）、
财务数据（`FinancialProvider`）**四者并列**：
真实 Tushare 与本地样本必须实现同一套接口，上层的股票池与测试只依赖本抽象。

为什么单独一层而不是塞进行情接口：估值是**按交易日、高频、字段稀疏（亏损公司 PE 不可用）**
的查询，与日线行情的「按交易日、连续、全字段」在字段稀疏性、使用方式上完全不同；
与财务数据的「按报告期、低频、字段语义统一」更是两个口径。
合并会让三个实现都变得别扭，也会诱导出「用行情接口顺带取估值」或
「用财务接口顺带取 PE」的写法，把数据口径弄混。

错误类型沿用 `StockDataError` 继承树 —— 它与「外部数据拿不到」是同一类问题，
注册在应用上的统一处理器会把它转成 503 + 明确错误码，而不是退化成 500。

**三种「没有数据」必须分清**（沿用 Phase 2B-1 / 2B-3 / 2B-4A 的口径）：

| 情况 | 表现 |
| --- | --- |
| 数据源没有这只标的的估值数据 | 返回 `None`（正常结果，不是故障） |
| 单个字段不可用（如亏损公司 PE） | `ValuationMetrics` 里该字段为 `None` |
| 请求本身失败 | 抛出 `ValuationDataError` 子类 |

任何情况下都**不得返回编造的估值数据**，也不得用 `0` 顶替缺失值：
把 `pe = None` 写成 `pe = 0`，等于把所有 PE 缺失的亏损公司都错误地塞进了
「低 PE 候选名单」。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.datasource.base import DataSourceInfo, StockDataError
from app.domain.valuation import ValuationMetrics

__all__ = [
    "ValuationDataError",
    "ValuationProvider",
    "ValuationProviderNotConfiguredError",
    "ValuationRequestError",
]


class ValuationDataError(StockDataError):
    """估值数据源异常基类。"""

    code = "VALUATION_DATA_UNAVAILABLE"


class ValuationProviderNotConfiguredError(ValuationDataError):
    """估值数据源缺少必要配置，例如未提供 Tushare Token。"""

    code = "VALUATION_PROVIDER_NOT_CONFIGURED"


class ValuationRequestError(ValuationDataError):
    """估值请求失败：网络、超时、限流、返回结构异常或数据无法解析。"""

    code = "VALUATION_PROVIDER_REQUEST_FAILED"


class ValuationProvider(ABC):
    """估值数据源接口。"""

    #: 数据源标识，例如 local-seed-valuations / tushare-valuations
    name: str = "unknown"

    #: 是否为真实在线估值数据源。本地样本数据必须为 False。
    is_live: bool = False

    @abstractmethod
    async def fetch_valuations(self, symbol: str) -> ValuationMetrics | None:
        """取某只股票**最新可用时点**的估值数据。

        实现约定：

        - 返回 `None` 表示数据源确实没有这只标的的估值数据；
        - 返回的 `ValuationMetrics` 中，**字段缺失保持 `None`**：
          PE 在亏损公司上不可用是**正常情况**，不是数据源出错，
          不允许用 `0` 顶替，也不允许从上一交易日借一个值；
        - 数据源不可用时抛出 `ValuationDataError` 的子类。
        """

    @abstractmethod
    def describe(self) -> DataSourceInfo:
        """描述当前数据源状态。"""
