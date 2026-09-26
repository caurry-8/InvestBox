"""当日行情指标数据源抽象（涨跌幅 / 换手率 / 量比）。

与股票基础信息（`StockProvider`）、日线行情（`QuoteProvider`）、
财务数据（`FinancialProvider`）、估值数据（`ValuationProvider`）
**五者并列**：真实 Tushare 与本地样本必须实现同一套接口，
上层的股票池与测试只依赖本抽象。

## 为什么要单独一层

这三个指标落在两个不同的接口上：涨跌幅来自 `daily`（日线行情），
换手率与量比来自 `daily_basic`（每日指标）。它们既不是「一根 K 线」
（`DailyQuote` 的粒度），也不是算出来的技术指标（`TechnicalMetrics`），
更不是估值字段。混进任何一个已有模型都会让那个模型多出一种
「只对最新一天有意义、且缺失原因完全不同」的状态。

单独一层还有一个直接好处：**按需取数**。只想筛 PE 的规则不会去多打两个
行情接口，只想筛涨跌幅的规则也不会顺带把估值链路拉起来。

## 数据来源与口径（真实源）

| 字段 | Tushare 接口 | 字段名 | 口径 |
| --- | --- | --- | --- |
| 涨跌幅 | `daily` | `pct_chg` | 相对前一交易日的涨跌幅（%） |
| 换手率 | `daily_basic` | `turnover_rate` | 当日换手率（%） |
| 量比 | `daily_basic` | `volume_ratio` | 当日量比（无单位） |

**只取数据源直接给出的值，不自行重算**：换手率需要流通股本口径、
量比需要数据源自己的历史成交量窗口，自己用「成交量 ÷ 某个猜测的股本」
凑一个数字出来就是伪造。

## 三种「没有数据」必须分清

| 情况 | 表现 |
| --- | --- |
| 数据源没有这只标的的行情指标 | 返回 `None`（正常结果，不是故障） |
| 单个字段不可用 | `MarketMetrics` 里该字段为 `None` |
| 请求本身失败 | 抛出 `MarketDataError` 子类 |

任何情况下都**不得返回编造的行情指标**，也不得用 `0` 顶替缺失值：
`change_pct = 0` 表示平盘，`change_pct = 缺失` 表示没有数据 ——
在 `change_pct < -1` 这类条件下两者结论相同，但在 `change_pct >= 0`
这类条件下会得出**相反**的结果。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from app.datasource.base import DataSourceInfo, StockDataError
from app.domain.market import MarketMetrics

__all__ = [
    "MarketDataError",
    "MarketProvider",
    "MarketProviderNotConfiguredError",
    "MarketRequestError",
]


class MarketDataError(StockDataError):
    """当日行情指标数据源异常基类。"""

    code = "MARKET_DATA_UNAVAILABLE"


class MarketProviderNotConfiguredError(MarketDataError):
    """行情指标数据源缺少必要配置，例如未提供 Tushare Token。"""

    code = "MARKET_PROVIDER_NOT_CONFIGURED"


class MarketRequestError(MarketDataError):
    """行情指标请求失败：网络、超时、限流、返回结构异常或数据无法解析。"""

    code = "MARKET_PROVIDER_REQUEST_FAILED"


class MarketProvider(ABC):
    """当日行情指标数据源接口。"""

    #: 数据源标识，例如 local-seed-market / tushare-market
    name: str = "unknown"

    #: 是否为真实在线行情指标源。本地样本数据必须为 False。
    is_live: bool = False

    @abstractmethod
    async def fetch_market_metrics(self, symbol: str) -> MarketMetrics | None:
        """取某只股票**最近一个可用交易日**的当日行情指标。

        实现约定：

        - 返回 `None` 表示数据源确实没有这只标的的行情指标；
        - 返回的 `MarketMetrics` 中，**字段缺失保持 `None`**，
          不允许用 `0` 顶替，也不允许从上一交易日借一个值；
        - 三个字段必须来自**同一个交易日**；数据源的日期不一致时，
          取较新的日期，并对不在该日期的字段保持 `None`；
        - 数据源不可用时抛出 `MarketDataError` 的子类。
        """

    async def fetch_market_metrics_many(
        self,
        symbols: Sequence[str],
    ) -> dict[str, MarketMetrics | None]:
        """批量取多只标的的当日行情指标。

        默认实现就是**逐只顺序调用** `fetch_market_metrics` —— 对「一次只查一只」
        的数据源（HTTP 接口、逐只查询的本地库）语义完全相同，只是多了个循环。

        本地 SQLite 这类「一次查询就能覆盖全市场」的数据源可以覆写本方法，
        用一条批量 SQL 换掉 N 次查询。**覆写必须与逐只调用逐位等价**：

        - 键：请求的每一只标的都在返回字典里（没有数据的值为 `None`）；
        - 值：与单独调用 `fetch_market_metrics` 得到的结果一致，
          含「字段缺失保持 `None`」「三个字段同属一个交易日」这两条约束。

        股票池用这个方法把「逐只开连接」的开销摊平（实测 5222 只标的的
        连接开销远大于查询本身），但**不改变任何缺失 / 不可用的语义**。
        """
        return {symbol: await self.fetch_market_metrics(symbol) for symbol in symbols}

    @abstractmethod
    def describe(self) -> DataSourceInfo:
        """描述当前数据源状态。"""
