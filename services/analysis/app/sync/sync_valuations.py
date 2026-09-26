"""估值同步（`daily_basic` + `dividend` → `valuation_metrics`）。

字段拆分：

| 字段 | 来源 |
| --- | --- |
| `pe` | `daily_basic.pe_ttm`（优先）或 `daily_basic.pe` |
| `pb` | `daily_basic.pb` |
| `ps` | `daily_basic.ps_ttm` 或 `daily_basic.ps` |
| `total_mv` / `circ_mv` | `daily_basic` |
| `dividend_yield` | `dividend` 表：取最近一年现金分红 / 当前总市值 |

时点一致性：

- `valuation_metrics.trade_date` 与 `daily_basic.trade_date` 必须一致
  （同一天 `daily_basic` 拉到的就是当天的）；
- `dividend_yield` 用 **最近一次现金分红**（`cash_div`）作为分子，
  当前总市值作为分母；最近一次公告日期记在 `metadata`，不影响筛选。

增量边界有两种策略（与 `daily_basic` 一致，由 `latest_only` 决定）：

| 模式 | 目标 | 用在 |
| --- | --- | --- |
| `latest_only=True`（默认） | **只派生最新交易日** | 121 积分低成本模式 |
| `latest_only=False` | 固定回看窗口 + 缺口补齐 | 配额充足 / 历史回补 |

latest-only 下的规则：

- 目标交易日 = 「最新可用交易日」（以本地 `daily_quotes` 为准，
  退一步用本地 `daily_basic` 的最新日期）；
- `daily_basic` 已经有了目标日期 → 派生该日期的估值；
- `daily_basic` 还没到目标日期 → `waiting_for_source`（**等上游**），
  不推进最新日期，也**不为了估值单独请求 Tushare**；
- 目标日期已在 `valuation_metrics` 里 → 0 次操作。

`dividend` 接口的请求已经**去掉**：它的返回值只喂给 `compute_div_yield`，
而后者当前**恒返回 None**（股息率等真实 `dv_ttm` 字段确认后再补），
所以那次请求是纯浪费 —— 121 积分下每一次请求都要留给真正的数据。
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

from app.storage.connection import Database
from app.storage.repository import (
    SyncRecordRepository,
    SyncStateRepository,
    ValuationRepository,
)
from app.sync.base import (
    SyncOutcome,
    SyncStatus,
    next_day_iso,
    record_status_for,
    state_status_for,
    window_start_iso,
)
from app.sync.datasource import TushareBulkClient
from app.sync.date_loop import (
    TRADE_CAL_UNAVAILABLE_CODE,
    DateSyncResolution,
    DateSyncRun,
    TradeCalendarUnavailable,
    build_plan,
    fetch_window_trade_dates,
)
from app.sync.latest_only import (
    SOURCE_UPSTREAM,
    LatestDateRun,
    build_latest_plan,
    resolve_latest_target,
)
from app.sync.sync_quotes import DEFAULT_BOOTSTRAP_LOOKBACK_DAYS

logger = logging.getLogger(__name__)

SYNC_TYPE = "valuation"

#: 缺口补齐模式下的单轮上限（估值只派生、不额外请求，所以可以大一些）。
#: latest-only 模式下不生效（永远只有 1 个目标日期）。
DEFAULT_MAX_DATES_PER_RUN = 45


class ValuationSync:
    """`valuation_metrics` 表同步。"""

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
        """只派生「最新可用交易日」的估值 —— 不发任何 Tushare 请求。"""
        started_at = _now()
        local_latest = await asyncio.to_thread(self._read_local_latest)
        quote_latest = await asyncio.to_thread(self._read_quote_latest)
        basic_latest = await asyncio.to_thread(self._read_basic_latest)

        # 目标：先看行情（最新可用交易日），行情没有就退到本地 daily_basic 的最新一天。
        # 两条路径都**不请求 Tushare** —— 估值只从本地 daily_basic 派生。
        target, source = resolve_latest_target(quote_latest=quote_latest)
        if target is None:
            target, source = basic_latest, SOURCE_UPSTREAM

        exists = bool(target) and await asyncio.to_thread(self._has_date, target)
        plan = build_latest_plan(
            target=target,
            source=source,
            local_latest=local_latest,
            target_exists=exists,
        )
        run = LatestDateRun(plan=plan)
        run.add_note("估值只从本地 daily_basic 派生，不单独请求 Tushare")

        if not plan.is_up_to_date:
            if basic_latest is None or basic_latest < str(plan.target):
                # 上游 daily_basic 还没到目标交易日 —— 等它，不伪造、不单独请求
                run.record_not_published()
            else:
                by_date = await asyncio.to_thread(
                    self._read_daily_basic_for_dates, [str(plan.target)]
                )
                rows = by_date.get(str(plan.target)) or []
                if not rows:
                    run.record_not_published()
                else:
                    market_caps = await asyncio.to_thread(
                        self._read_market_caps, [str(plan.target)]
                    )
                    prepared = _prepare_rows(rows, {}, market_caps)
                    inserted = await asyncio.to_thread(self._upsert, prepared)
                    run.record_success(inserted)

        resolution = run.resolve()
        if resolution.status == SyncStatus.WAITING_FOR_SOURCE:
            resolution = DateSyncResolution(
                status=resolution.status,
                error_code=resolution.error_code,
                error_message=(
                    "等待上游 daily_basic 同步（估值由本地 daily_basic 派生，不单独请求 Tushare）"
                ),
                notes=resolution.notes,
            )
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
        # 与 daily_basic 同一口径：本地落后太多时把窗口起点前移，保证缺口可达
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
                f"交易日历不可用，本轮不猜交易日、不派生估值：{error}",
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
                f"窗口 {plan.start}..{plan.end} 内全部已派生，无需重算。",
            )

        # 从本地 daily_basic 派生 pe/pb/ps/total_mv/circ_mv（不调 Tushare）
        basic_by_date = await asyncio.to_thread(self._read_daily_basic_for_dates, plan.pending)
        market_caps = await asyncio.to_thread(self._read_market_caps, plan.pending)

        for trade_date in plan.pending:
            rows = basic_by_date.get(trade_date) or []
            if not rows:
                # 上游 daily_basic 还没这天 —— 等它，不要跳过去
                run.record_not_published(trade_date)
                continue
            prepared = _prepare_rows(rows, {}, market_caps)
            inserted = await asyncio.to_thread(self._upsert, prepared)
            run.record_success(trade_date, inserted)

        resolution = run.resolve()
        if resolution.status == SyncStatus.WAITING_FOR_SOURCE:
            resolution = DateSyncResolution(
                status=resolution.status,
                error_code=resolution.error_code,
                error_message=(
                    "等待上游 daily_basic 同步（估值由本地 daily_basic 派生，不单独请求 Tushare）"
                ),
                notes=resolution.notes,
            )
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
            row = conn.query_one("SELECT MAX(trade_date) AS d FROM valuation_metrics")
            return str(row["d"])[:10] if row and row["d"] else None

    def _read_basic_latest(self) -> str | None:
        """本地 `daily_basic` 的最新交易日 —— 上游水位。"""
        self._database.initialize()
        with self._database.connect() as conn:
            row = conn.query_one("SELECT MAX(trade_date) AS d FROM daily_basic")
        value = row["d"] if row else None
        return str(value)[:10] if value else None

    def _read_quote_latest(self) -> str | None:
        """本地 `daily_quotes` 的最新交易日 —— 「最新可用交易日」的首选来源。"""
        self._database.initialize()
        with self._database.connect() as conn:
            row = conn.query_one("SELECT MAX(trade_date) AS d FROM daily_quotes")
        value = row["d"] if row else None
        return str(value)[:10] if value else None

    def _has_date(self, trade_date: str) -> bool:
        """本地 `valuation_metrics` 是否已经有这一天的数据。"""
        self._database.initialize()
        with self._database.connect() as conn:
            row = conn.query_one(
                "SELECT 1 AS hit FROM valuation_metrics WHERE trade_date = ? LIMIT 1",
                (trade_date,),
            )
        return row is not None

    def _read_present_dates(self, start_iso: str) -> set[str]:
        self._database.initialize()
        with self._database.connect() as conn:
            rows = conn.query_all(
                "SELECT DISTINCT trade_date FROM valuation_metrics WHERE trade_date >= ?",
                (start_iso,),
            )
        return {str(row["trade_date"])[:10] for row in rows}

    def _read_daily_basic_for_dates(
        self, trade_dates: list[str]
    ) -> dict[str, list[dict[str, Any]]]:
        """按交易日取本地 `daily_basic` 行，按日期分桶。"""
        if not trade_dates:
            return {}
        placeholders = ",".join("?" for _ in trade_dates)
        sql = (
            "SELECT ts_code, trade_date, pe, pe_ttm, pb, ps, ps_ttm, total_mv, circ_mv "
            f"FROM daily_basic WHERE trade_date IN ({placeholders})"
        )
        self._database.initialize()
        with self._database.connect() as conn:
            rows = conn.query_all(sql, tuple(trade_dates))
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            buckets[str(row["trade_date"])[:10]].append(dict(row))
        return buckets

    def _read_market_caps(self, trade_dates: list[str]) -> dict[str, float]:
        """返回 ts_code → total_mv，用于股息率分母。"""
        if not trade_dates:
            return {}
        placeholders = ",".join("?" for _ in trade_dates)
        sql = (
            f"SELECT ts_code, total_mv FROM daily_basic "
            f"WHERE trade_date IN ({placeholders}) AND total_mv IS NOT NULL"
        )
        self._database.initialize()
        with self._database.connect() as conn:
            rows = conn.query_all(sql, tuple(trade_dates))
        out: dict[str, float] = {}
        for r in rows:
            mv = r["total_mv"]
            if mv is None:
                continue
            out[str(r["ts_code"])] = float(mv)
        return out

    def _upsert(self, rows: list[dict[str, Any]]) -> int:
        with self._database.connect() as conn:
            return ValuationRepository(conn).upsert(rows)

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

    # ---------------------------------------------------------------- dividend
    #
    # 这里曾经有一个 `_load_dividend_yields()`，每次估值同步都向 Tushare 打一次
    # `dividend`。它的返回值只喂给 `compute_div_yield`，而后者**恒返回 None**
    # （股息率要等真实 `dv_ttm` 字段确认后再补），所以那次请求注定被丢弃。
    # 121 积分下 `dividend` 是 1 次/分钟级别的稀缺额度 —— 已移除，不再请求。
    # 需要恢复时：把 `daily_basic` 的 `dv_ttm` 接进 `_prepare_rows` 即可，
    # 不必再走 `dividend` 接口。


def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")


def _prepare_rows(
    rows: list[dict[str, Any]],
    dividends: dict[str, list[tuple[date, float]]],
    market_caps: dict[str, float],
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for row in rows:
        ts_code = str(row["ts_code"])
        trade_date = str(row["trade_date"])
        market_cap = row.get("total_mv")
        prepared.append(
            {
                "ts_code": ts_code,
                "trade_date": trade_date,
                "pe": row.get("pe_ttm") if row.get("pe_ttm") is not None else row.get("pe"),
                "pb": row.get("pb"),
                "ps": row.get("ps_ttm") if row.get("ps_ttm") is not None else row.get("ps"),
                "total_mv": market_cap,
                "circ_mv": row.get("circ_mv"),
                "dividend_yield": compute_div_yield(ts_code, dividends, market_cap, market_caps),
            }
        )
    return prepared


def compute_div_yield(
    ts_code: str,
    dividends: dict[str, list[tuple[date, float]]],
    current_market_cap: Any,
    latest_market_caps: dict[str, float],
) -> float | None:
    """股息率占位：当前实现留空，等前端字段确认后再补真实计算。

    之所以先不在这里"硬算"：Tushare `cash_div` 是「每股 元」，
    需要 `总股本` 或 `总市值` 把它折算到与 `daily_basic.dv_ratio` 一致的
    「百分比」 —— 真实数据源给的值在 `daily_basic.dv_ttm` 里。**优先用数据源**，
    而不是自造公式。
    """
    return None


#: 兼容旧名（原模块里的私有函数）
_compute_div_yield = compute_div_yield


__all__ = [
    "DEFAULT_MAX_DATES_PER_RUN",
    "SYNC_TYPE",
    "ValuationSync",
    "compute_div_yield",
]
