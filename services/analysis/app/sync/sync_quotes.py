"""日线行情同步（`daily` → `daily_quotes`）。

策略：

- **窗口**：固定回看 `bootstrap_lookback_days`（默认 200 自然日 ≈ 120 交易日，
  够 MA60 / MACD / RSI14 用）。之所以不回看「本地最新 + 1」，是为了让
  bootstrap 被限频打断留下的缺口能在后续运行里补上（详见
  `app.sync.date_loop` 的模块说明）。
- **增量**：窗口内的交易日 **减去本地已有的日期** = 本轮要请求的日期。
  已经同步过的日期一个请求都不会发。
- **限频**：`daily` 走 45 次/分钟的独立节流（官方 50，留余量）；
  撞到限频由 `fetch_with_retry` 等待后重试，重试仍失败则**立刻停手**，
  记 `throttled` 而不是 `failed`。
- **当天数据未发布**：交易日已到但返回 0 行 → 记 `waiting_for_source`，
  连续水位停在昨天，**不伪造当天数据、不推进 latest_trade_date**。
- **交易日历不可用时不放弃 daily**（本模块 2026-09-29 新增）：
  `trade_cal` 只是一种辅助数据源，它挂掉不该让当日行情永远进不来。
  拿不到日历时改走**自然日探测**（`fallback_candidate_dates`）：
  只看「本地最新行情之后 → 今天」（最多 10 个自然日），逐日请求 `daily`，
  由**返回值**决定真相 —— 有行就写（幂等），0 行就不写并**继续往后看**。
  周末与节假日因为只会返回 0 行而天然被排除；全程没有任何
  「今天是交易日」的假设，也没有任何手写日期。
- **幂等**：写入用 `INSERT ... ON CONFLICT DO UPDATE`，重复同步同一日会覆盖。
- **未来日期**：`> today` 的日期直接丢掉；Tushare 返回里的未来行被
  `assert_not_future` 拒收。

不做什么：

- 不计算技术指标（由 `sync_technical` 单独负责）；
- 不拉财务 / 估值；
- 不强行补「交易日历内但 Tushare 没数据」的日期。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

from app.storage.connection import Database
from app.storage.repository import (
    DailyQuoteRepository,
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
    DEFAULT_FALLBACK_WINDOW_DAYS,
    TRADE_CAL_UNAVAILABLE_CODE,
    DateSyncRun,
    TradeCalendarUnavailable,
    build_fallback_plan,
    build_plan,
    fallback_candidate_dates,
    fetch_window_trade_dates,
)

logger = logging.getLogger(__name__)

SYNC_TYPE = "daily_quote"

#: bootstrap / 固定回看窗口（自然日）；200 ≈ 120 个交易日
DEFAULT_BOOTSTRAP_LOOKBACK_DAYS = 200

#: 单轮最多请求多少个交易日（防止一次调用跑几个小时；0 = 不限制）。
#: 45 对应「daily 一分钟的配额」，一轮跑完正好到限频边界。
DEFAULT_MAX_DATES_PER_RUN = 45


class DailyQuoteSync:
    """`daily_quotes` 表同步。"""

    def __init__(
        self,
        database: Database,
        bulk: TushareBulkClient,
        *,
        bootstrap_lookback_days: int = DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
        max_dates_per_run: int = DEFAULT_MAX_DATES_PER_RUN,
        fallback_window_days: int = DEFAULT_FALLBACK_WINDOW_DAYS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limit_wait_seconds: float | None = None,
    ) -> None:
        self._database = database
        self._bulk = bulk
        self._bootstrap_lookback_days = max(1, bootstrap_lookback_days)
        self._max_dates_per_run = max(0, max_dates_per_run)
        self._fallback_window_days = max(1, fallback_window_days)
        self._sleep = sleep
        self._rate_limit_wait_seconds = rate_limit_wait_seconds

    async def sync(self) -> SyncOutcome:
        """执行一次日线行情同步。"""
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        local_latest = await asyncio.to_thread(self._read_local_latest)
        # 窗口起点：固定回看；本地落后太多时把起点前移到「本地最新 + 1」，
        # 否则老缺口会被滑出窗口、永远补不上。
        start_iso = window_start_iso(
            self._bootstrap_lookback_days, resume_from=next_day_iso(local_latest)
        )
        end_iso = date.today().isoformat()

        try:
            window_dates = await fetch_window_trade_dates(self._bulk, start=start_iso, end=end_iso)
        except TradeCalendarUnavailable as error:
            # 交易日历拿不到 → 走**不依赖任何日历**的回退路径（见模块说明）。
            return await self._sync_without_calendar(started_at, local_latest, error)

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

        await self._fetch_pending(run)
        return await self._finish(run, started_at)

    # ------------------------------------------------------- 无日历回退

    async def _sync_without_calendar(
        self,
        started_at: str,
        local_latest: str | None,
        calendar_error: BaseException,
    ) -> SyncOutcome:
        """`trade_cal` 不可用时的兜底：按自然日逐日探测 `daily`。

        判据完全来自 `daily` 的**实际返回**：

        - 返回有行 → 这一天确实开市且有数据 → 正常写入（幂等）；
        - 返回 0 行 → 非交易日或尚未发布 → **不写**，且**继续检查后面的日期**
          （周日没数据、周一有数据是常态，中间空一天绝不能中止）。

        因此周末 / 法定节假日永远不会被写进 `daily_quotes`；
        也**从不**用系统「今天」当交易日，更没有任何手写日期。
        """
        anchor = date.today()
        candidates = fallback_candidate_dates(
            local_latest=local_latest,
            today=anchor,
            window_days=self._fallback_window_days,
        )
        start_iso = candidates[0] if candidates else anchor.isoformat()
        present = await asyncio.to_thread(self._read_present_dates, start_iso)

        plan = build_fallback_plan(
            candidates=candidates,
            present=frozenset(present),
            local_latest=local_latest,
            today=anchor,
            limit=self._max_dates_per_run,
        )
        run = DateSyncRun(plan=plan, fallback=True)
        run.add_note(
            f"交易日历不可用（{TRADE_CAL_UNAVAILABLE_CODE}：{calendar_error}），"
            f"已回退为「按自然日逐日探测 daily」（候选 {plan.start}..{plan.end}，"
            f"共 {len(plan.window_dates)} 天，仅当 daily 返回数据时才写入）"
        )

        if plan.is_up_to_date:
            # 候选窗口内本地都已有数据 → 无需请求，直接收工
            return await asyncio.to_thread(
                self._record_outcome,
                started_at,
                "success",
                0,
                run.frontier(),
                None,
                None,
                run.resolve().notes,
            )

        await self._fetch_pending(run)
        return await self._finish(run, started_at)

    # ---------------------------------------------------------- 逐日请求

    async def _fetch_pending(self, run: DateSyncRun) -> None:
        """按计划逐日请求 `daily` 并写入 —— 主路径与回退路径共用同一份循环。"""
        for trade_date in run.plan.pending:
            try:
                rows = await fetch_with_retry(
                    lambda td=trade_date: self._bulk.fetch_daily_quotes(trade_date=td),
                    sleep=self._sleep,
                    rate_limit_wait_seconds=self._rate_limit_wait_seconds,
                )
            except TushareBulkFetchError as error:
                run.record_error(trade_date, error)
                if run.should_stop:
                    break
                continue

            if not rows:
                # 没有数据 —— 主路径下是「交易日但尚未发布」，
                # 回退路径下还可能是「非交易日」。两种情况都不写、也不中止。
                run.record_not_published(trade_date)
                continue

            prepared = _prepare_rows(rows)
            inserted = await asyncio.to_thread(self._upsert, prepared)
            run.record_success(trade_date, inserted)

    async def _finish(self, run: DateSyncRun, started_at: str) -> SyncOutcome:
        """把累积器的结论落库并返回结果。"""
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
            return DailyQuoteRepository(conn).latest_trade_date()

    def _read_present_dates(self, start_iso: str) -> set[str]:
        """窗口内本地已有的交易日 —— 这些日期本轮不会再请求。"""
        self._database.initialize()
        with self._database.connect() as conn:
            rows = conn.query_all(
                "SELECT DISTINCT trade_date FROM daily_quotes WHERE trade_date >= ?",
                (start_iso,),
            )
        return {str(row["trade_date"])[:10] for row in rows}

    def _upsert(self, rows: list[dict[str, Any]]) -> int:
        with self._database.connect() as conn:
            return DailyQuoteRepository(conn).upsert(rows)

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


# ---------------------------------------------------------------- helpers


def _prepare_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 Tushare 原始行整理成 daily_quotes Repository 期望的格式。

    - `trade_date`：`YYYYMMDD` → `YYYY-MM-DD`
    - `vol` → `volume`
    - `pct_chg` 原样透传（涨跌幅的**唯一来源**就是 `daily`，不自行重算）
    - 校验 `trade_date` 不在未来
    """
    prepared: list[dict[str, Any]] = []
    for row in rows:
        ts_code = str(row.get("ts_code") or "").strip()
        compact = str(row.get("trade_date") or "").strip()
        if not ts_code or len(compact) != 8 or not compact.isdigit():
            continue
        trade_date = assert_not_future(
            f"{compact[:4]}-{compact[4:6]}-{compact[6:]}", source="daily"
        )
        if trade_date is None:
            continue
        prepared.append(
            {
                "ts_code": ts_code,
                "trade_date": trade_date.isoformat(),
                "open": row.get("open"),
                "high": row.get("high"),
                "low": row.get("low"),
                "close": row.get("close"),
                "pre_close": row.get("pre_close"),
                "pct_chg": row.get("pct_chg"),
                "volume": row.get("vol"),
                "amount": row.get("amount"),
            }
        )
    return prepared


__all__ = [
    "DEFAULT_BOOTSTRAP_LOOKBACK_DAYS",
    "DEFAULT_MAX_DATES_PER_RUN",
    "SYNC_TYPE",
    "DailyQuoteSync",
]
