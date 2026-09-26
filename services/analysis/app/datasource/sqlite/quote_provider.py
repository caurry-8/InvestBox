"""SQLite-backed `QuoteProvider` 实现。

读 `daily_quotes` 表。无数据时返回空列表（与现有 Provider 语义一致）。

## 性能：瓶颈是连接，不是查询

实测（真实库，沪深 5222 只标的、每只最近 120 个交易日）：

| 实现 | 耗时 |
| --- | --- |
| 每只标的各开一个连接（单只路径） | ≈ 16.6 s |
| **一个连接**跑同样的 5222 条 SQL（批量路径） | ≈ 1.0 s |

同一条 SQL、同样的行数，差别只在连接次数 —— 每次 `sqlite3.connect()`
都要重放 5 条 PRAGMA。因此 `fetch_daily_quotes_many` 用**一个连接**跑完全池，
不把连接开销乘以股票数。

刻意**不用**「一条窗口函数 SQL 取回全池」（实测 ≈ 2.1 s，比逐条 SQL 还慢）：
它是一次全表扫描，而且结果与「按标的各取自己最近 N 天」并不等价。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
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
        return apply_days_window(_to_quotes(rows), days)

    async def fetch_daily_quotes_many(
        self,
        symbols: Sequence[str],
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> dict[str, list[DailyQuote]]:
        """一个连接跑完全部标的的查询。

        与逐只调用 `fetch_daily_quotes` **逐位等价**：同样的 SQL、同样的升序、
        同样的 `days` 窗口；没有数据的标的得到空列表（键仍在）。
        """
        ts_codes = {symbol: _symbol_to_ts_code(symbol) for symbol in symbols}
        # 多个 symbol 可能归一化成同一个 ts_code（`600519` 与 `600519.SH`），
        # 去重后再查，避免对同一只标的重复跑 SQL。
        unique = tuple(dict.fromkeys(ts_codes.values()))

        rows_by_ts_code = await asyncio.to_thread(
            self._read_quotes_many, unique, start_date, end_date
        )

        if any(rows_by_ts_code.get(ts_code) for ts_code in ts_codes.values()):
            self._authenticated = True
            self._last_error = None

        return {
            symbol: apply_days_window(_to_quotes(rows_by_ts_code.get(ts_code, ())), days)
            for symbol, ts_code in ts_codes.items()
        }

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

    def _read_quotes_many(
        self,
        ts_codes: tuple[str, ...],
        start_date: date | None,
        end_date: date | None,
    ) -> dict[str, list[dict[str, object]]]:
        """**一个连接**里按标的逐个查询（SQL 与单只路径完全相同）。"""
        self._database.initialize()
        with self._database.connect() as conn:
            repository = DailyQuoteRepository(conn)
            return {
                ts_code: repository.list_for_symbol(
                    ts_code,
                    start_date=start_date.isoformat() if start_date else None,
                    end_date=end_date.isoformat() if end_date else None,
                )
                for ts_code in ts_codes
            }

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


def _to_quotes(rows: Sequence[dict[str, object]]) -> list[DailyQuote]:
    """把行批量转成 `DailyQuote`，丢掉无法解析的行（与逐行构造完全一致）。"""
    quotes: list[DailyQuote] = []
    for row in rows:
        quote = _row_to_quote(row)
        if quote is not None:
            quotes.append(quote)
    return quotes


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
