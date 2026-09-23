"""股票数据源抽象。

Phase 1 只需要「股票基础信息 / 股票列表」，因此接口刻意保持最小，
避免过早把具体数据源的能力（财务、行情等）绑进核心链路。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.domain.stock import Stock


class StockDataError(RuntimeError):
    """股票数据源异常基类。

    API 层捕获该异常后返回 503 与统一错误结构，而不是让请求崩溃。
    """

    #: 对外返回的错误码
    code: str = "STOCK_DATA_UNAVAILABLE"


class ProviderNotConfiguredError(StockDataError):
    """数据源缺少必要配置，例如未提供 Tushare Token。"""

    code = "STOCK_PROVIDER_NOT_CONFIGURED"


class ProviderRequestError(StockDataError):
    """数据源请求失败：网络、超时、限流或返回结构异常。

    `tushare_code` / `http_status` 是**可选**的结构化补充信息：
    Tushare 把「频率超限」和「没有权限」都塞在 `code=40203` 里，
    只靠 message 文本分类很脆，带上原始 code / HTTP 状态更可靠。
    不是所有抛出点都会填（例如本地结构校验失败就没有 code）。
    """

    code = "STOCK_PROVIDER_REQUEST_FAILED"

    def __init__(
        self,
        message: str,
        *,
        tushare_code: int | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.tushare_code = tushare_code
        self.http_status = http_status


@dataclass(frozen=True, slots=True)
class DataSourceInfo:
    """数据源状态，随搜索结果一起返回，明确告知数据是否为真实在线数据。"""

    provider: str
    is_live: bool
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "is_live": self.is_live,
            "message": self.message,
        }


class StockProvider(ABC):
    """股票基础信息数据源接口。

    实现方只需把上游数据规范化成 `Stock` 列表，
    搜索引擎与 API 层不感知具体数据源。
    """

    #: 数据源标识，例如 local / tushare
    name: str = "unknown"

    #: 是否为真实在线数据源。本地样本数据必须为 False。
    is_live: bool = False

    @abstractmethod
    async def fetch_stocks(self) -> list[Stock]:
        """拉取股票列表。

        失败时抛出 `StockDataError` 的子类，由上层决定降级策略。
        """

    @abstractmethod
    def describe(self) -> DataSourceInfo:
        """描述当前数据源状态。"""
