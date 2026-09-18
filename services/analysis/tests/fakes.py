"""测试用的假数据源。

目的是在不依赖网络、不依赖真实 Token 的前提下，覆盖数据源故障与降级路径。
"""

from __future__ import annotations

from app.datasource.base import (
    DataSourceInfo,
    ProviderRequestError,
    StockDataError,
    StockProvider,
)
from app.domain.stock import Stock


class FailingProvider(StockProvider):
    """始终抛错的数据源，用于验证降级与 503 行为。"""

    name = "failing"
    is_live = True

    def __init__(self, error: StockDataError | None = None) -> None:
        self._error = error or ProviderRequestError("模拟数据源故障")

    async def fetch_stocks(self) -> list[Stock]:
        raise self._error

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="模拟故障数据源",
        )


class StaticProvider(StockProvider):
    """返回固定列表的数据源，用于隔离测试。"""

    name = "static"
    is_live = False

    def __init__(self, stocks: list[Stock]) -> None:
        self._stocks = stocks

    async def fetch_stocks(self) -> list[Stock]:
        return list(self._stocks)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="测试用静态数据源",
        )


#: Tushare `stock_basic` 的字段顺序。用于把下面的记录转成 `items` 里的行数组。
_TUSHARE_FIELDS: tuple[str, ...] = (
    "ts_code",
    "symbol",
    "name",
    "fullname",
    "cnspell",
    "exchange",
    "market",
    "curr_type",
    "list_status",
)

#: 用于 Tushare 解析测试的**人造**记录。
#: 这些只是照抄 Tushare `stock_basic` 文档描述的结构，用于验证字段映射与容错，
#: 不代表任何真实接口返回内容，也不是从网络获取的数据。
_TUSHARE_RECORDS: list[dict[str, object]] = [
    {
        "ts_code": "600519.SH",
        "symbol": "600519",
        "name": "贵州茅台",
        "fullname": "贵州茅台酒股份有限公司",
        "cnspell": "gzmt",
        "exchange": "SSE",
        "market": "主板",
        "curr_type": "CNY",
        "list_status": "L",
    },
    {
        "ts_code": "000001.SZ",
        "symbol": "000001",
        "name": "平安银行",
        "fullname": "平安银行股份有限公司",
        "cnspell": "payh",
        "exchange": "SZSE",
        "market": "主板",
        "curr_type": "CNY",
        "list_status": "L",
    },
    {
        # 交易所未收录，应当被跳过而不是让整批装载失败
        "ts_code": "999999.XX",
        "symbol": "999999",
        "name": "未知标的",
        "exchange": "UNKNOWN",
        "market": "其他",
        "curr_type": "CNY",
        "list_status": "L",
    },
    {
        # 退市样例，用于验证 list_status 映射
        "ts_code": "000003.SZ",
        "symbol": "000003",
        "name": "退市样例",
        "fullname": "退市样例股份有限公司",
        "cnspell": "YTSYL",
        "exchange": "SZSE",
        "market": "主板",
        "curr_type": "CNY",
        "list_status": "D",
    },
]


def _to_row(record: dict[str, object]) -> list[object]:
    return [record.get(field) for field in _TUSHARE_FIELDS]


TUSHARE_STOCK_BASIC_BODY: dict[str, object] = {
    "code": 0,
    "msg": None,
    "data": {
        "fields": list(_TUSHARE_FIELDS),
        "items": [_to_row(record) for record in _TUSHARE_RECORDS],
    },
}
