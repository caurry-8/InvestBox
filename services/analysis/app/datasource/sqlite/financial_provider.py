"""SQLite-backed `FinancialProvider` 实现。

读 `financial_metrics` 表。无记录时返回 None（与现有 Provider 一致）。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date

from app.datasource.base import DataSourceInfo
from app.datasource.financial_provider import FinancialProvider
from app.domain.financial import FinancialMetrics
from app.storage.connection import Database
from app.storage.repository import FinancialRepository

logger = logging.getLogger(__name__)

DATA_SOURCE_NAME = "sqlite-financials"


class SqliteFinancialProvider(FinancialProvider):
    """从本地 SQLite 读取最新报告期财务数据。"""

    name = DATA_SOURCE_NAME
    is_live = True

    def __init__(self, database: Database) -> None:
        self._database = database
        self._authenticated = False
        self._last_error: str | None = None

    @property
    def database(self) -> Database:
        return self._database

    async def fetch_financials(self, symbol: str) -> FinancialMetrics | None:
        ts_code = _symbol_to_ts_code(symbol)
        row = await asyncio.to_thread(self._read_latest, ts_code)
        if row is None:
            return None
        self._authenticated = True
        return _row_to_financial(symbol, row)

    def _read_latest(self, ts_code: str) -> dict[str, object] | None:
        self._database.initialize()
        with self._database.connect() as conn:
            return FinancialRepository(conn).latest_for_symbol(ts_code)

    def describe(self) -> DataSourceInfo:
        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message=f"已连接本地 SQLite 财务数据（{self._database.path}）。",
            )
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=f"本地 SQLite 尚未同步财务数据（{self._database.path}）。",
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


def _row_to_financial(symbol: str, row: dict[str, object]) -> FinancialMetrics:
    report_period = date.fromisoformat(str(row["report_period"])[:10])
    ann_date_raw = row.get("ann_date")
    ann_date = date.fromisoformat(str(ann_date_raw)[:10]) if ann_date_raw else None
    return FinancialMetrics(
        symbol=symbol,
        report_period=report_period,
        ann_date=ann_date,
        revenue=_as_float(row.get("revenue")),
        revenue_growth=_as_float(row.get("revenue_growth")),
        net_profit=_as_float(row.get("net_profit")),
        net_profit_growth=_as_float(row.get("net_profit_growth")),
        roe=_as_float(row.get("roe")),
        operating_cash_flow=_as_float(row.get("operating_cash_flow")),
        debt_ratio=_as_float(row.get("debt_ratio")),
    )


def _as_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


__all__ = ["DATA_SOURCE_NAME", "SqliteFinancialProvider"]
