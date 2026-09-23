"""`daily_basic` 同步（涨跌幅 / 换手率 / 量比 / PE / PB / 市值）。

策略与 `sync_quotes` 完全一致（同一套「窗口回看 + 本地已有日期不重复请求 +
缺口补齐 + 连续水位」状态机，见 `app.sync.date_loop`），差异只有两个：

1. **限频极严**：121 积分账号下 `daily_basic` 是 **1 次/分钟**。
   所以 `max_dates_per_run` 默认很小（5 天 ≈ 5 分钟），一轮跑不完的部分
   显式记成 `deferred` 留到下一轮 —— 而不是让一次 CLI 卡住几小时。
2. 字段不同（多 `pct_chg` / 估值列）。

时点一致性：`daily_basic.trade_date` 就是请求的那个交易日，
不会与 `daily_quotes` 的日期做「拼装」；两者若日期不一致，
由 `AShareUniverseProvider` 按更晚的那天取。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

from app.storage.connection import Database
from app.storage.repository import (
    DailyBasicRepository,
    SyncRecordRepository,
    SyncStateRepository,
)
from app.sync.base import (
    SyncOutcome,
    assert_not_future,
    next_day_iso,
    record_status_for,
    state_status_for,
    window_start_iso,
)
from app.sync.datasource import TushareBulkClient, TushareBulkFetchError, fetch_with_retry
from app.sync.date_loop import (
    DateSyncRun,
    build_plan,
    fetch_window_trade_dates,
)
from app.sync.sync_quotes import DEFAULT_BOOTSTRAP_LOOKBACK_DAYS

logger = logging.getLogger(__name__)

SYNC_TYPE = "daily_basic"

#: 单轮最多请求多少个交易日。`daily_basic` 是 1 次/分钟，
#: 取 5 意味着一次 `sync` 最多约 5 分钟就返回，剩下的下一轮继续。
DEFAULT_MAX_DATES_PER_RUN = 5


class DailyBasicSync:
    """`daily_basic` 表同步。"""

    def __init__(
        self,
        database: Database,
        bulk: TushareBulkClient,
        *,
        bootstrap_lookback_days: int = DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
        max_dates_per_run: int = DEFAULT_MAX_DATES_PER_RUN,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limit_wait_seconds: float | None = None,
    ) -> None:
        self._database = database
        self._bulk = bulk
        self._bootstrap_lookback_days = max(1, bootstrap_lookback_days)
        self._max_dates_per_run = max(0, max_dates_per_run)
        self._sleep = sleep
        self._rate_limit_wait_seconds = rate_limit_wait_seconds

    async def sync(self) -> SyncOutcome:
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        local_latest = await asyncio.to_thread(self._read_local_latest)
        # 窗口起点：固定回看；本地落后太多时前移到「本地最新 + 1」，
        # 这样「daily_basic 停在很久以前」的老缺口也能被逐轮补齐。
        start_iso = window_start_iso(
            self._bootstrap_lookback_days, resume_from=next_day_iso(local_latest)
        )
        end_iso = date.today().isoformat()

        window_dates = await fetch_window_trade_dates(self._bulk, start=start_iso, end=end_iso)
        present = await asyncio.to_thread(self._read_present_dates, start_iso)

        plan = build_plan(
            lookback_days=self._bootstrap_lookback_days,
            present=frozenset(present),
            window_dates=window_dates,
            limit=self._max_dates_per_run,
            local_latest=local_latest,
            window_start=start_iso,
        )
        run = DateSyncRun(plan=plan)

        if plan.is_up_to_date:
            return await asyncio.to_thread(
                self._record_outcome,
                started_at,
                "success",
                0,
                run.frontier(),
                None,
                None,
                f"窗口 {plan.start}..{plan.end} 内全部已同步，无需请求 Tushare。",
            )

        for trade_date in plan.pending:
            try:
                rows = await fetch_with_retry(
                    lambda td=trade_date: self._bulk.fetch_daily_basic(trade_date=td),
                    sleep=self._sleep,
                    rate_limit_wait_seconds=self._rate_limit_wait_seconds,
                )
            except TushareBulkFetchError as error:
                run.record_error(trade_date, error)
                if run.should_stop:
                    break
                continue

            if not rows:
                run.record_not_published(trade_date)
                continue

            prepared = _prepare_rows(rows)
            inserted = await asyncio.to_thread(self._upsert, prepared)
            run.record_success(trade_date, inserted)

        resolution = run.resolve()
        return await asyncio.to_thread(
            self._record_outcome,
            started_at,
            resolution.status,
            run.records,
            run.frontier(),
            resolution.error_code,
            resolution.error_message,
            resolution.notes,
        )

    # ------------------------------------------------------------------ thread

    def _read_local_latest(self) -> str | None:
        self._database.initialize()
        with self._database.connect() as conn:
            return DailyBasicRepository(conn).latest_trade_date()

    def _read_present_dates(self, start_iso: str) -> set[str]:
        self._database.initialize()
        with self._database.connect() as conn:
            rows = conn.query_all(
                "SELECT DISTINCT trade_date FROM daily_basic WHERE trade_date >= ?",
                (start_iso,),
            )
        return {str(row["trade_date"])[:10] for row in rows}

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
                status=record_status_for(status),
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
                        "sync_status": state_status_for(status),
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


def _prepare_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [prepared for row in rows if (prepared := _prepare_row(row)) is not None]


__all__ = [
    "DEFAULT_MAX_DATES_PER_RUN",
    "SYNC_TYPE",
    "DailyBasicSync",
]
