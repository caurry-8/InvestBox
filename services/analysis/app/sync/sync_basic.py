"""`daily_basic` 同步（涨跌幅 / 换手率 / 量比 / PE / PB / 市值）。

策略：

- 与 `sync_quotes` 共用交易日历；
- 同一天内 `daily` 与 `daily_basic` 的 `trade_date` 都来自 Tushare 的 `trade_date` 字段，
  且本模块不会与 `daily_quotes` 的 `trade_date` 做拼装，
  写入后**两者日期不一致**会被 `AShareUniverseProvider` 用更晚的那个为准。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Any

from app.storage.connection import Database
from app.storage.repository import (
    DailyBasicRepository,
    SyncRecordRepository,
    SyncStateRepository,
)
from app.sync.base import SyncOutcome, assert_not_future, resolve_incremental_start
from app.sync.datasource import TushareBulkClient, TushareBulkFetchError, fetch_with_retry
from app.sync.sync_quotes import (
    DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
    MAX_INCREMENTAL_DAYS,
    _fallback_trade_dates,
)

logger = logging.getLogger(__name__)

SYNC_TYPE = "daily_basic"


class DailyBasicSync:
    """`daily_basic` 表同步。"""

    def __init__(
        self,
        database: Database,
        bulk: TushareBulkClient,
        *,
        bootstrap_lookback_days: int = DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
    ) -> None:
        self._database = database
        self._bulk = bulk
        self._bootstrap_lookback_days = max(1, bootstrap_lookback_days)

    async def sync(self) -> SyncOutcome:
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        local_latest = await asyncio.to_thread(self._read_local_latest)
        start_iso, is_bootstrap = resolve_incremental_start(
            local_latest=local_latest,
            bootstrap_lookback_days=self._bootstrap_lookback_days,
        )
        end_iso = date.today().isoformat()

        try:
            trade_dates = await self._bulk.fetch_trade_calendar(
                start_date=start_iso, end_date=end_iso
            )
        except TushareBulkFetchError as error:
            logger.warning("trade_cal 拉取失败：%s", error)
            trade_dates = _fallback_trade_dates(start_iso, end_iso)

        trade_dates = [d for d in trade_dates if d <= end_iso]
        if not is_bootstrap:
            trade_dates = trade_dates[-MAX_INCREMENTAL_DAYS:]
        if not trade_dates:
            return await self._finish_idempotent(
                started_at=started_at,
                records_count=0,
                latest_trade_date=local_latest,
                notes="本次无可同步的交易日。",
            )

        total = 0
        latest_seen = local_latest
        failed_dates: list[str] = []
        notes_extra: list[str] = []

        for trade_date in trade_dates:
            try:
                rows = await fetch_with_retry(
                    lambda td=trade_date: self._bulk.fetch_daily_basic(trade_date=td),
                )
            except TushareBulkFetchError as error:
                failed_dates.append(trade_date)
                notes_extra.append(f"{trade_date}: {error}")
                continue

            if not rows:
                continue

            prepared = [_prepare_row(r) for r in rows if _prepare_row(r) is not None]
            inserted = await asyncio.to_thread(self._upsert, prepared)
            total += inserted
            latest_seen = (
                trade_date if latest_seen is None or trade_date > latest_seen else latest_seen
            )

        status = "success"
        error_code: str | None = None
        error_message: str | None = None
        notes: str | None = None
        if failed_dates:
            if total == 0:
                status = "failed"
                error_code = "TUSHARE_BULK_FAILED"
                error_message = "全部交易日拉取失败"
            else:
                status = "partial"
                error_code = "TUSHARE_BULK_PARTIAL"
                error_message = f"{len(failed_dates)} 个交易日拉取失败"
            notes = "；".join(notes_extra[:5])

        return await asyncio.to_thread(
            self._record_outcome,
            started_at,
            status,
            total,
            latest_seen,
            error_code,
            error_message,
            notes,
        )

    # ------------------------------------------------------------------ thread

    def _read_local_latest(self) -> str | None:
        self._database.initialize()
        with self._database.connect() as conn:
            return DailyBasicRepository(conn).latest_trade_date()

    def _upsert(self, rows: list[dict[str, Any]]) -> int:
        with self._database.connect() as conn:
            return DailyBasicRepository(conn).upsert(rows)

    def _record_outcome(
        self,
        started_at: str,
        status: str,
        records_count: int,
        latest_trade_date: str | None,
        error_code: str | None,
        error_message: str | None,
        notes: str | None,
    ) -> SyncOutcome:
        finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        self._database.initialize()
        with self._database.connect() as conn:
            rec_id = SyncRecordRepository(conn).start(
                SYNC_TYPE, source=self._bulk.token[:6] + "***"
            )
            SyncRecordRepository(conn).finish(
                rec_id,
                status=status,
                records_count=records_count,
                error_code=error_code,
                error_message=error_message,
                metadata={"latest_trade_date": latest_trade_date} if latest_trade_date else None,
            )
            SyncStateRepository(conn).upsert(
                [
                    {
                        "data_type": SYNC_TYPE,
                        "latest_trade_date": latest_trade_date,
                        "last_synced_at": finished_at,
                        "sync_status": "success" if status in ("success", "partial") else "failed",
                        "records_synced": records_count,
                        "notes": notes,
                    }
                ]
            )
        return SyncOutcome(
            sync_type=SYNC_TYPE,
            status=status,
            records_count=records_count,
            latest_trade_date=latest_trade_date,
            started_at=started_at,
            finished_at=finished_at,
            error_code=error_code,
            error_message=error_message,
            notes=notes,
        )

    async def _finish_idempotent(
        self,
        *,
        started_at: str,
        records_count: int,
        latest_trade_date: str | None,
        notes: str,
    ) -> SyncOutcome:
        return await asyncio.to_thread(
            self._record_outcome,
            started_at,
            "success",
            records_count,
            latest_trade_date,
            None,
            None,
            notes,
        )


def _prepare_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """整理一行 daily_basic 数据。"""
    ts_code = str(row.get("ts_code") or "").strip()
    compact = str(row.get("trade_date") or "").strip()
    if not ts_code or len(compact) != 8 or not compact.isdigit():
        return None
    trade_date = assert_not_future(
        f"{compact[:4]}-{compact[4:6]}-{compact[6:]}", source="daily_basic"
    )
    if trade_date is None:
        return None
    return {
        "ts_code": ts_code,
        "trade_date": trade_date.isoformat(),
        "close": row.get("close"),
        "pct_chg": row.get("pct_chg"),
        "turnover_rate": row.get("turnover_rate"),
        "turnover_rate_f": row.get("turnover_rate_f"),
        "volume_ratio": row.get("volume_ratio"),
        "pe": row.get("pe"),
        "pe_ttm": row.get("pe_ttm"),
        "pb": row.get("pb"),
        "ps": row.get("ps"),
        "ps_ttm": row.get("ps_ttm"),
        "total_share": row.get("total_share"),
        "float_share": row.get("float_share"),
        "free_share": row.get("free_share"),
        "total_mv": row.get("total_mv"),
        "circ_mv": row.get("circ_mv"),
    }
