"""SQLite-backed `QuoteProvider` 实现。

读 `daily_quotes` 表。无数据时返回空列表（与现有 Provider 语义一致）。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date

from app.datasource.base import DataSourceInfo
from app.datasource.quote_provider import QuoteProvider, apply_days_window
from app.domain.quote import DailyQuote
from app.storage.connection import Database
from app.storage.repository import DailyQuoteRepository

logger = logging.getLogger(__name__)

DATA_SOURCE_NAME = "sqlite-quotes"


class SqliteQuoteProvider(QuoteProvider):
    """从本地 SQLite 读取日线行情。"""

    name = DATA_SOURCE_NAME
    is_live = True

    def __init__(self, database: Database) -> None:
        self._database = database
        self._authenticated = False
        self._last_error: str | None = None

    @property
    def database(self) -> Database:
        return self._database

    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        rows = await asyncio.to_thread(self._read_quotes, symbol, start_date, end_date)
        if not rows:
            return []
        self._authenticated = True
        self._last_error = None
        quotes = [_row_to_quote(row) for row in rows if _row_to_quote(row) is not None]
        return apply_days_window(quotes, days)

    def _read_quotes(
        self,
        symbol: str,
        start_date: date | None,
        end_date: date | None,
    ) -> list[dict[str, object]]:
        ts_code = _symbol_to_ts_code(symbol)
        self._database.initialize()
        with self._database.connect() as conn:
            return DailyQuoteRepository(conn).list_for_symbol(
                ts_code,
                start_date=start_date.isoformat() if start_date else None,
                end_date=end_date.isoformat() if end_date else None,
            )

    def describe(self) -> DataSourceInfo:
        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message=f"已连接本地 SQLite 日线行情（{self._database.path}）。",
            )
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=f"本地 SQLite 尚未同步日线行情（{self._database.path}）。",
        )


def _symbol_to_ts_code(symbol: str) -> str:
    """把 `600519` 或 `600519.SH` 规范化成 ts_code。

    复用了筛选引擎的标准化实现，避免在两处各写一份代码解析规则。
    """
    from app.domain.stock import EXCHANGE_SUFFIX, infer_exchange
    from app.search.engine import normalize_symbol

    resolved = normalize_symbol(symbol)
    if resolved is None:
        return symbol  # 让查询返回空
    code, exchange = resolved
    if exchange is None:
        exchange = infer_exchange(code)
    if exchange is None:
        return code
    return f"{code}.{EXCHANGE_SUFFIX.get(exchange, '')}"


def _row_to_quote(row: dict[str, object]) -> DailyQuote | None:
    try:
        symbol = str(row.get("ts_code") or "").split(".")[0]
        trade_date = date.fromisoformat(str(row["trade_date"])[:10])
        return DailyQuote(
            symbol=symbol,
            trade_date=trade_date,
            open=float(row["open"]),  # type: ignore[arg-type]
            high=float(row["high"]),  # type: ignore[arg-type]
            low=float(row["low"]),  # type: ignore[arg-type]
            close=float(row["close"]),  # type: ignore[arg-type]
            volume=float(row["volume"]),  # type: ignore[arg-type]
            amount=_as_float(row.get("amount")),
            pre_close=_as_float(row.get("pre_close")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _as_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


__all__ = ["DATA_SOURCE_NAME", "SqliteQuoteProvider"]
