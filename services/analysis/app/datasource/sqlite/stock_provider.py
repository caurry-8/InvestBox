"""SQLite-backed `StockProvider` 实现。

读 `stocks` 表。表为空（未同步）时抛 `StockDataError` —— 不回落样本数据。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date

from app.datasource.base import (
    DataSourceInfo,
    ProviderRequestError,
    StockProvider,
)
from app.domain.stock import (
    EXCHANGE_MARKET,
    Exchange,
    ListStatus,
    Stock,
)
from app.search.pinyin import normalize_key
from app.storage.connection import Database
from app.storage.repository import StockTableRepository

logger = logging.getLogger(__name__)

DATA_SOURCE_NAME = "sqlite-stocks"
_FALLBACK_MESSAGE = (
    "本地 SQLite 尚未同步股票列表（stocks 表为空），"
    "请先运行 `python -m app.sync.cli bootstrap` 拉取真实数据。"
)


class SqliteStockProvider(StockProvider):
    """从本地 SQLite 读取股票列表。"""

    name = DATA_SOURCE_NAME
    is_live = True

    def __init__(self, database: Database) -> None:
        self._database = database
        self._authenticated = False
        self._last_error: str | None = None

    @property
    def database(self) -> Database:
        return self._database

    async def fetch_stocks(self) -> list[Stock]:
        rows = await asyncio.to_thread(self._read_all)
        if not rows:
            self._authenticated = False
            self._last_error = _FALLBACK_MESSAGE
            raise ProviderRequestError(_FALLBACK_MESSAGE)
        self._authenticated = True
        self._last_error = None
        return [_row_to_stock(row) for row in rows]

    def _read_all(self) -> list[dict[str, object]]:
        self._database.initialize()
        with self._database.connect() as conn:
            return StockTableRepository(conn).list_all()

    def describe(self) -> DataSourceInfo:
        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message=(
                    f"已连接本地 SQLite（{self._database.path}）；股票池由同步服务从 Tushare 拉取。"
                ),
            )
        if self._last_error:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message=self._last_error,
            )
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=f"本地 SQLite 尚未初始化（{self._database.path}），请先运行 sync bootstrap。",
        )


def _row_to_stock(row: dict[str, object]) -> Stock:
    exchange = Exchange(str(row["exchange"]))
    symbol = str(row["symbol"]).strip()
    name = str(row["name"]).strip()
    full_name = row.get("fullname")
    list_date = _parse_date(row.get("list_date"))
    list_status = _parse_status(row.get("list_status"))
    currency = str(row.get("curr_type") or "")
    pinyin_initials = row.get("pinyin_initials")
    return Stock(
        market=EXCHANGE_MARKET[exchange],
        exchange=exchange,
        symbol=symbol,
        name=name,
        full_name=str(full_name).strip() if full_name else None,
        listed_date=list_date,
        pinyin_initials=normalize_key(str(pinyin_initials or "")) or None,
        currency=currency,
        status=list_status,
    )


def _parse_date(value: object) -> date | None:
    if not value:
        return None
    text = str(value)
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_status(value: object) -> ListStatus:
    if not value:
        return ListStatus.UNKNOWN
    try:
        return ListStatus(str(value))
    except ValueError:
        return ListStatus.UNKNOWN


__all__ = ["DATA_SOURCE_NAME", "SqliteStockProvider"]
