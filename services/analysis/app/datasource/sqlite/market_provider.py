"""SQLite-backed `MarketProvider` 实现。

读 `daily_basic` 表。无记录时返回 None。三个字段必须来自**同一个交易日**。

注意：因为 `daily_basic` 表里的 `ts_code, trade_date` 与 `daily_quotes`
不在同一 schema 内（两个表分别 upsert），可能落后一天。
本 provider 取**本地最新交易日**（即两个表共同的最新交易日），
落后一侧的字段保持 None —— 与现有 `TushareMarketProvider` 行为一致。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date

from app.datasource.base import DataSourceInfo
from app.datasource.market_provider import MarketProvider
from app.domain.market import MarketMetrics
from app.storage.connection import Database

logger = logging.getLogger(__name__)

DATA_SOURCE_NAME = "sqlite-market"


class SqliteMarketProvider(MarketProvider):
    """从本地 SQLite 读取当日行情指标。"""

    name = DATA_SOURCE_NAME
    is_live = True

    def __init__(self, database: Database) -> None:
        self._database = database
        self._authenticated = False
        self._last_error: str | None = None

    @property
    def database(self) -> Database:
        return self._database

    async def fetch_market_metrics(self, symbol: str) -> MarketMetrics | None:
        ts_code = _symbol_to_ts_code(symbol)
        row = await asyncio.to_thread(self._read_latest, ts_code)
        if row is None:
            return None
        self._authenticated = True
        return _row_to_market(symbol, row)

    def _read_latest(self, ts_code: str) -> dict[str, object] | None:
        """取 ts_code 的**最新交易日**那一行。

        涨跌幅（change_pct）由 `daily_basic.pct_chg` 直接提供（Tushare 接口自带）。
        """
        self._database.initialize()
        with self._database.connect() as conn:
            rows = conn.query_all(
                "SELECT ts_code, trade_date, pct_chg, turnover_rate, turnover_rate_f, "
                "volume_ratio, close FROM daily_basic "
                "WHERE ts_code = ? ORDER BY trade_date DESC LIMIT 1",
                (ts_code,),
            )
            if not rows:
                return None
            return dict(rows[0])

    def describe(self) -> DataSourceInfo:
        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message=f"已连接本地 SQLite 行情指标（{self._database.path}）。",
            )
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=f"本地 SQLite 尚未同步每日指标（{self._database.path}）。",
        )


def _symbol_to_ts_code(symbol: str) -> str:
    from app.domain.stock import EXCHANGE_SUFFIX, infer_exchange
    from app.search.engine import normalize_symbol

    resolved = normalize_symbol(symbol)
    if resolved is None:
        return symbol
    code, exchange = resolved
    if exchange is None:
        exchange = infer_exchange(code)
    if exchange is None:
        return code
    return f"{code}.{EXCHANGE_SUFFIX.get(exchange, '')}"


def _compute_change_pct(row: dict[str, object]) -> float | None:
    """涨跌幅优先取 `daily_basic.pct_chg`；不存在则返回 None（不编造）。"""
    pct = row.get("pct_chg")
    if pct is None:
        return None
    try:
        return float(pct)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _row_to_market(symbol: str, row: dict[str, object]) -> MarketMetrics:
    trade_date_raw = row.get("trade_date")
    trade_date = date.fromisoformat(str(trade_date_raw)[:10]) if trade_date_raw else None
    return MarketMetrics(
        symbol=symbol,
        trade_date=trade_date,
        change_pct=_as_float(row.get("pct_chg")),
        turnover_rate=_as_float(row.get("turnover_rate")),
        volume_ratio=_as_float(row.get("volume_ratio")),
    )


def _as_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


__all__ = ["DATA_SOURCE_NAME", "SqliteMarketProvider"]
