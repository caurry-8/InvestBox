"""SQLite-backed `ValuationProvider` 实现。

读 `valuation_metrics` 表。无记录时返回 None。
"""

from __future__ import annotations

import asyncio
import logging

from app.datasource.base import DataSourceInfo
from app.datasource.valuation_provider import ValuationProvider
from app.domain.valuation import ValuationMetrics
from app.storage.connection import Database
from app.storage.repository import ValuationRepository

logger = logging.getLogger(__name__)

DATA_SOURCE_NAME = "sqlite-valuations"


class SqliteValuationProvider(ValuationProvider):
    """从本地 SQLite 读取最新估值时点数据。"""

    name = DATA_SOURCE_NAME
    is_live = True

    def __init__(self, database: Database) -> None:
        self._database = database
        self._authenticated = False
        self._last_error: str | None = None

    @property
    def database(self) -> Database:
        return self._database

    async def fetch_valuations(self, symbol: str) -> ValuationMetrics | None:
        ts_code = _symbol_to_ts_code(symbol)
        row = await asyncio.to_thread(self._read_latest, ts_code)
        if row is None:
            return None
        self._authenticated = True
        return _row_to_valuation(symbol, row)

    def _read_latest(self, ts_code: str) -> dict[str, object] | None:
        self._database.initialize()
        with self._database.connect() as conn:
            return ValuationRepository(conn).latest_for_symbol(ts_code)

    def describe(self) -> DataSourceInfo:
        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message=f"已连接本地 SQLite 估值数据（{self._database.path}）。",
            )
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=f"本地 SQLite 尚未同步估值数据（{self._database.path}）。",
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


def _row_to_valuation(symbol: str, row: dict[str, object]) -> ValuationMetrics:
    from datetime import date

    as_of_raw = row.get("trade_date")
    as_of = date.fromisoformat(str(as_of_raw)[:10]) if as_of_raw else None
    return ValuationMetrics(
        symbol=symbol,
        as_of_date=as_of,
        pe=_as_float(row.get("pe")),
        pb=_as_float(row.get("pb")),
        dividend_yield=_as_float(row.get("dividend_yield")),
        # market_cap 字段内部单位：人民币元（valuation_metrics 存的就是元，未做换算）
        market_cap=_as_float(row.get("total_mv")),
    )


def _as_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


__all__ = ["DATA_SOURCE_NAME", "SqliteValuationProvider"]
