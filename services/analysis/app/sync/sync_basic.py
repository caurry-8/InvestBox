"""`daily_basic` 同步（涨跌幅 / 换手率 / 量比 / PE / PB / 市值）。

有两种策略，由 `latest_only` 决定：

| 模式 | 行为 | 用在 |
| --- | --- | --- |
| `latest_only=True`（默认） | **只同步最新可用交易日**，一次 sync ≤ 1 个日期 | 121 积分低成本模式 |
| `latest_only=False` | 固定回看窗口 + 缺口补齐（同 `sync_quotes`） | 配额充足 / 历史回补 |

为什么要切到 latest-only：121 积分账号下 `daily_basic` 的真实配额是
**1 次/小时**（实测 40203 原文：`访问接口(daily_basic)频率超限(1次/小时)`）。
补齐 138 个交易日的缺口需要 138 小时 ≈ 5.8 天，而产品核心是
「最新交易日全 A 股筛选」——所以放弃历史回补，把配额全花在最新交易日上。
数据库因此会形成 `2026-03-09 → 最新交易日 → 再往后的最新交易日` 这种
**带空洞**的分布，这是**允许**的（不删除既有历史数据）。

latest-only 的三条硬约束（实现见 `app.sync.latest_only`）：

1. 只请求最新交易日，**不回头补旧缺口**；
2. 最新交易日已在本地 → **0 次请求**；
3. 最新数据尚未发布 → `waiting_for_source`，不推进最新日期、不造当天数据；
   限频 → `throttled`（映射 `waiting_for_source`），**不是**数据源故障。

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
    SyncStatus,
    assert_not_future,
    next_day_iso,
    record_status_for,
    state_status_for,
    window_start_iso,
)
from app.sync.datasource import (
    SINGLE_ATTEMPT,
    TushareBulkClient,
    TushareBulkFetchError,
    fetch_with_retry,
)
from app.sync.date_loop import (
    TRADE_CAL_UNAVAILABLE_CODE,
    DateSyncRun,
    TradeCalendarUnavailable,
    build_plan,
    fetch_window_trade_dates,
)
from app.sync.latest_only import LatestDateRun, build_latest_plan, resolve_latest_target
from app.sync.sync_quotes import DEFAULT_BOOTSTRAP_LOOKBACK_DAYS

logger = logging.getLogger(__name__)

SYNC_TYPE = "daily_basic"

#: 单轮最多请求多少个交易日。
#: **121 积分低成本模式下必须是 1** —— 一次 sync 只请求一个日期。
#: 只有 `latest_only=False`（缺口补齐模式）时这个上限才真正起作用。
DEFAULT_MAX_DATES_PER_RUN = 1

#: 冷启动时（本地完全没有行情日期）问交易日历的回看窗口（自然日）。
#: 只在 `daily_quotes` 为空这一种情况下才会用到，日常路径是 0 次额外请求。
COLD_START_LOOKBACK_DAYS = 30


class DailyBasicSync:
    """`daily_basic` 表同步。"""

    def __init__(
        self,
        database: Database,
        bulk: TushareBulkClient,
        *,
        bootstrap_lookback_days: int = DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
        max_dates_per_run: int = DEFAULT_MAX_DATES_PER_RUN,
        latest_only: bool = True,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limit_wait_seconds: float | None = None,
    ) -> None:
        self._database = database
        self._bulk = bulk
        self._bootstrap_lookback_days = max(1, bootstrap_lookback_days)
        self._max_dates_per_run = max(0, max_dates_per_run)
        self._latest_only = latest_only
        self._sleep = sleep
        self._rate_limit_wait_seconds = rate_limit_wait_seconds

    @property
    def latest_only(self) -> bool:
        return self._latest_only

    async def sync(self) -> SyncOutcome:
        if self._latest_only:
            return await self._sync_latest()
        return await self._sync_window()

    # ---------------------------------------------------------- latest-only

    async def _sync_latest(self) -> SyncOutcome:
        """只同步最新可用交易日 —— 最多一次请求，且不重试。"""
        started_at = _now()
        local_latest = await asyncio.to_thread(self._read_local_latest)
        quote_latest = await asyncio.to_thread(self._read_quote_latest)

        calendar_dates: list[str] = []
        if quote_latest is None:
            # 冷启动：本地一条行情都没有，「最新交易日」无从谈起，
            # 只能问一次交易日历（日常路径不会走到这里，所以是 0 额外请求）。
            anchor = date.today()
            try:
                calendar_dates = await fetch_window_trade_dates(
                    self._bulk,
                    start=window_start_iso(COLD_START_LOOKBACK_DAYS, today=anchor),
                    end=anchor.isoformat(),
                )
            except TradeCalendarUnavailable as error:
                # 拿不到日历时**不猜**交易日（更不拿系统「今天」顶替），
                # 记成明确失败并保留原有水位，等下一轮再试。
                return await asyncio.to_thread(
                    self._record_outcome,
                    started_at,
                    SyncStatus.FAILED,
                    0,
                    local_latest,
                    TRADE_CAL_UNAVAILABLE_CODE,
                    str(error),
                    f"冷启动需要交易日历才能确定最新交易日，但交易日历不可用：{error}",
                )

        target, source = resolve_latest_target(
            quote_latest=quote_latest,
            calendar_dates=calendar_dates,
        )
        exists = bool(target) and await asyncio.to_thread(self._has_date, target)
        plan = build_latest_plan(
            target=target,
            source=source,
            local_latest=local_latest,
            target_exists=exists,
        )
        run = LatestDateRun(plan=plan)
        run.add_note("本轮最多请求 1 个交易日（latest-only）")

        if not plan.is_up_to_date:
            # 唯一的一次请求。`max_attempts=1`：1 次/小时的配额下
            # 「等 60s 再重试」必然还是超限，只会白等 + 白打一次请求。
            try:
                rows = await fetch_with_retry(
                    lambda: self._bulk.fetch_daily_basic(trade_date=plan.target),
                    max_attempts=SINGLE_ATTEMPT,
                    sleep=self._sleep,
                    rate_limit_wait_seconds=self._rate_limit_wait_seconds,
                )
            except TushareBulkFetchError as error:
                run.record_error(error)
            else:
                if not rows:
                    # 交易日已到但 0 行 → 数据源尚未发布，绝不造当天数据
                    run.record_not_published()
                else:
                    prepared = _prepare_rows(rows)
                    inserted = await asyncio.to_thread(self._upsert, prepared)
                    run.record_success(inserted)

        resolution = run.resolve()
        return await asyncio.to_thread(
            self._record_outcome,
            started_at,
            resolution.status,
            run.records,
            run.latest_trade_date(),
            resolution.error_code,
            resolution.error_message,
            resolution.notes,
        )

    # ---------------------------------------------------------- 缺口补齐（旧路径）

    async def _sync_window(self) -> SyncOutcome:
        """固定回看窗口 + 缺口补齐 —— `latest_only=False` 时使用。"""
        started_at = _now()
        local_latest = await asyncio.to_thread(self._read_local_latest)
        # 窗口起点：固定回看；本地落后太多时前移到「本地最新 + 1」，
        # 这样「daily_basic 停在很久以前」的老缺口也能被逐轮补齐。
        start_iso = window_start_iso(
            self._bootstrap_lookback_days, resume_from=next_day_iso(local_latest)
        )
        end_iso = date.today().isoformat()

        try:
            window_dates = await fetch_window_trade_dates(self._bulk, start=start_iso, end=end_iso)
        except TradeCalendarUnavailable as error:
            return await asyncio.to_thread(
                self._record_outcome,
                started_at,
                SyncStatus.FAILED,
                0,
                local_latest,
                TRADE_CAL_UNAVAILABLE_CODE,
                str(error),
                f"交易日历不可用，本轮不猜交易日、不请求 daily_basic：{error}",
            )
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

    def _read_quote_latest(self) -> str | None:
        """本地 `daily_quotes` 的最新交易日 —— latest-only 的目标来源。"""
        self._database.initialize()
        with self._database.connect() as conn:
            row = conn.query_one("SELECT MAX(trade_date) AS d FROM daily_quotes")
        value = row["d"] if row else None
        return str(value)[:10] if value else None

    def _has_date(self, trade_date: str) -> bool:
        """本地 `daily_basic` 是否已经有这一天的数据。"""
        self._database.initialize()
        with self._database.connect() as conn:
            row = conn.query_one(
                "SELECT 1 AS hit FROM daily_basic WHERE trade_date = ? LIMIT 1",
                (trade_date,),
            )
        return row is not None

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
        finished_at = _now()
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


def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")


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
    "COLD_START_LOOKBACK_DAYS",
    "DEFAULT_MAX_DATES_PER_RUN",
    "SYNC_TYPE",
    "DailyBasicSync",
]
