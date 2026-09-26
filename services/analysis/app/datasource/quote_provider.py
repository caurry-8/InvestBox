"""日线行情数据源抽象。

与股票基础信息（`app.datasource.base.StockProvider`）**并列且互不影响**：
真实 Tushare 与本地 Mock 必须实现同一套接口，上层的路由与测试只依赖本抽象。

刻意与 `StockProvider` 分开而不是塞进同一个接口：行情是「按代码、按时间窗」
的低频大字段查询，与「一次性装载全量列表」的股票基础信息在使用方式上完全不同，
强行合并会让两个实现都变得别扭。

错误类型沿用 `StockDataError` 继承树 —— 它与「外部数据拿不到」是同一类问题，
注册在应用上的统一处理器会把它转成 503 + 明确错误码，而不是退化成 500。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import date

from app.datasource.base import DataSourceInfo, StockDataError
from app.domain.quote import DailyQuote
from app.domain.stock import EXCHANGE_SUFFIX, infer_exchange

__all__ = [
    "QuoteDataError",
    "QuoteProvider",
    "QuoteProviderNotConfiguredError",
    "QuoteRequestError",
    "apply_days_window",
    "to_ts_code",
]


class QuoteDataError(StockDataError):
    """行情数据源异常基类。"""

    code = "QUOTE_DATA_UNAVAILABLE"


class QuoteProviderNotConfiguredError(QuoteDataError):
    """行情数据源缺少必要配置，例如未提供 Tushare Token。"""

    code = "QUOTE_PROVIDER_NOT_CONFIGURED"


class QuoteRequestError(QuoteDataError):
    """行情请求失败：网络、超时、限流、返回结构异常或数据无法解析。"""

    code = "QUOTE_PROVIDER_REQUEST_FAILED"


def to_ts_code(symbol: str) -> str:
    """把用户输入的代码统一成数据源使用的带后缀写法（如 `600519.SH`）。

    支持 `600519` / `600519.SH` / `sh600519` 等写法；无法确定交易所时抛错，
    而不是猜一个后缀 —— 猜错会静默查到另一只股票的数据。

    这里复用搜索引擎的 `normalize_symbol`，避免两处各写一套代码解析规则。
    """
    # 延迟导入：`app.search.engine` 体量较大，且与数据源层没有依赖关系
    from app.search.engine import normalize_symbol

    resolved = normalize_symbol(symbol)
    if resolved is None:
        raise QuoteRequestError(f"无法识别的股票代码：{symbol!r}")

    code, exchange = resolved
    if exchange is None:
        exchange = infer_exchange(code)
    if exchange is None:
        raise QuoteRequestError(f"无法推断代码 {code!r} 所属的交易所，无法请求行情。")

    suffix = EXCHANGE_SUFFIX.get(exchange, "")
    if not suffix:
        raise QuoteRequestError(f"交易所 {exchange.value} 暂不支持查询日线行情。")
    return f"{code}.{suffix}"


def apply_days_window(
    quotes: list[DailyQuote],
    days: int | None,
) -> list[DailyQuote]:
    """只保留时间窗内**最近的 N 个交易日**（输入需按日期升序）。

    `days` 为 None 表示不限制；`days <= 0` 返回空列表而不是整段数据 ——
    直接写 `quotes[-days:]` 在 `days == 0` 时会退化成「取全部」，
    这正是需要显式拦住的地方。
    """
    if days is None:
        return quotes
    if days <= 0:
        return []
    return quotes[-days:]


class QuoteProvider(ABC):
    """日线行情数据源接口。"""

    #: 数据源标识，例如 local-seed-quotes / tushare-daily
    name: str = "unknown"

    #: 是否为真实在线行情源。本地样本数据必须为 False。
    is_live: bool = False

    @abstractmethod
    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        """拉取某只股票的日线行情，按交易日**升序**返回。

        Args:
            symbol: 股票代码，支持 `600519` / `600519.SH` 等写法。
            days: 只保留最近 N 个交易日；None 表示不限制。
            start_date: 起始交易日（含）。
            end_date: 结束交易日（含）。

        数据源无法提供数据时抛出 `QuoteDataError` 的子类。
        **任何情况下都不得返回编造的行情。**
        """

    async def fetch_daily_quotes_many(
        self,
        symbols: Sequence[str],
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> dict[str, list[DailyQuote]]:
        """批量拉取多只股票的日线行情。

        默认实现就是**逐只顺序调用** `fetch_daily_quotes` —— 对「一次只查一只」
        的数据源（HTTP 接口）语义完全相同，只是多了个循环。

        本地 SQLite 这类「瓶颈在连接而不是查询」的数据源可以覆写本方法，
        用**一个连接**跑完全部查询。覆写必须与逐只调用逐位等价：

        - 键：请求的每一只标的都在返回字典里（没有数据的值为空列表）；
        - 值：与单独调用 `fetch_daily_quotes` 得到的结果一致（同样的升序、
          同样的 `days` 窗口、同样的过滤规则）。

        股票池用这个方法把「逐只开连接」的开销摊平（实测沪深 5222 只标的的
        连接开销是查询本身的 15 倍），但**不改变任何缺失 / 不可用的语义**。
        """
        return {
            symbol: await self.fetch_daily_quotes(
                symbol, days=days, start_date=start_date, end_date=end_date
            )
            for symbol in symbols
        }

    @abstractmethod
    def describe(self) -> DataSourceInfo:
        """描述当前数据源状态。"""
