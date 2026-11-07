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
from collections import Counter
from collections.abc import Sequence
from datetime import date

from app.datasource.base import DataSourceInfo
from app.datasource.quote_provider import QuoteProvider, apply_days_window
from app.domain.quote import DailyQuote
from app.storage.connection import Database
from app.storage.repository import DailyQuoteRepository

logger = logging.getLogger(__name__)

DATA_SOURCE_NAME = "sqlite-quotes"

# 仅用于批量行情连接。SQLite 按需映射已有文件页，不预分配同等大小的堆内存；
# 上限控制虚拟地址范围，平台禁用 mmap 时 SQLite 自动沿用普通分页读取。
_BULK_MMAP_BYTES = 512 * 1024 * 1024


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

        取的是**原始元组**而不是 `dict` / `Row`，并且「窗口截取」
        与「对象构造」合并成一次从尾部往前的遍历（见
        `_to_quotes_for_symbol`）—— 全市场一次几十万行，这两步省下的是
        实打实的读放大。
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

        quotes_by_symbol: dict[str, list[DailyQuote]] = {}
        remaining = Counter(ts_codes.values())
        for symbol, ts_code in ts_codes.items():
            quotes_by_symbol[symbol] = _to_quotes_for_symbol(
                ts_code, rows_by_ts_code.get(ts_code, ()), days
            )
            remaining[ts_code] -= 1
            if not remaining[ts_code]:
                # 转换完成即释放原始行，避免 NXX 全历史的元组和行情对象同时
                # 常驻；同一代码的多个别名仍分别构造，保持返回列表互不影响。
                rows_by_ts_code.pop(ts_code, None)
        return quotes_by_symbol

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
    ) -> dict[str, list[object]]:
        """**一个连接**里按标的逐个查询（SQL 与单只路径完全相同）。

        取的是**原始行**而不是 `dict`：全市场一次几十万行，省下的字典构造
        是实打实的（实测 ≈ 0.68 s）。列顺序见 `repository._QUOTE_COLUMNS`。
        """
        self._database.initialize()
        with self._database.connect() as conn:
            # 大历史库按股票索引读取时会反复淘汰默认的小页缓存。连接级 mmap
            # 避免这部分重复页搬运，不改变 SQL、快照、WAL 或有效行情窗口语义。
            # 必须在创建查询游标之前设置；不写数据库，也不影响其他连接。
            conn.query_one(f"PRAGMA mmap_size={_BULK_MMAP_BYTES}")
            repository = DailyQuoteRepository(conn)
            return {
                ts_code: repository.list_rows_for_symbol(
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


#: 原始行里各列的位置。**必须与 `repository._QUOTE_COLUMNS` 的顺序一致** ——
#: 那是 `SELECT` 的列清单，这里是按位置取值的下标。
_COL_TRADE_DATE = 1
_COL_OPEN = 2
_COL_HIGH = 3
_COL_LOW = 4
_COL_CLOSE = 5
_COL_PRE_CLOSE = 6
_COL_VOLUME = 7
_COL_AMOUNT = 8


def _to_quotes_for_symbol(
    ts_code: str,
    rows: Sequence[object],
    days: int | None = None,
) -> list[DailyQuote]:
    """把**同一只标的**的一批原始行转成 `DailyQuote`（批量路径专用）。

    与「先 `_to_quotes(rows)` 全量构造、再 `apply_days_window(…, days)` 截取尾部」
    **逐位相同**：同一批行、同一顺序、同一字段、同一校验、同样丢弃无法解析的行。
    区别只有两处纯粹的开销：

    1. 走**位置取值**而不是字典查找；
    2. 「把 ts_code 解析成 symbol」提到循环外 —— 一批行本来就同属一只标的；
    3. 从**尾部**往前构造，凑够 `days` 个有效行情就停 —— 落在窗口之外的那些行
       （沪深全池约 13%）根本不会被构造成对象。

    窗口语义与 `apply_days_window` 一致：`days is None` 表示不限制、
    `days <= 0` 返回空列表（而不是"取全部"）。字段顺序见
    `repository._QUOTE_COLUMNS`；`amount` / `pre_close` 缺失时保持 `None`。
    """
    if days is not None and days <= 0:
        return []

    symbol = ts_code.split(".", 1)[0]
    limited = days is not None

    quotes: list[DailyQuote] = []
    append = quotes.append
    for row in reversed(rows) if limited else rows:
        quote = _build_quote(symbol, row)
        if quote is None:
            continue
        append(quote)
        if limited and len(quotes) >= days:  # type: ignore[operator]
            break

    if limited:
        quotes.reverse()
    return quotes


def _build_quote(symbol: str, row: Sequence[object]) -> DailyQuote | None:
    """由一行原始数据构造 `DailyQuote`；无法解析时返回 None（该行被丢弃）。

    与 `_row_to_quote` 的字段映射与取值方式**逐位等价**，
    只是换成位置取值（列顺序见 `repository._QUOTE_COLUMNS`）。
    """
    try:
        return DailyQuote(
            symbol=symbol,
            trade_date=date.fromisoformat(str(row[_COL_TRADE_DATE])[:10]),
            open=float(row[_COL_OPEN]),  # type: ignore[arg-type]
            high=float(row[_COL_HIGH]),  # type: ignore[arg-type]
            low=float(row[_COL_LOW]),  # type: ignore[arg-type]
            close=float(row[_COL_CLOSE]),  # type: ignore[arg-type]
            volume=float(row[_COL_VOLUME]),  # type: ignore[arg-type]
            amount=_as_float(row[_COL_AMOUNT]),
            pre_close=_as_float(row[_COL_PRE_CLOSE]),
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None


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
