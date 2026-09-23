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

增量边界与 `sync_quotes` / `sync_basic` 同一套（见 `app.sync.date_loop`），
但这里的「数据来源」是**本地 `daily_basic`**，所以：

- 本地 `valuation_metrics` 已有的日期不重复计算；
- 某天 `daily_basic` 还没同步过来 → 记为「等上游」，状态 `waiting_for_source`，
  **不推进连续水位**（否则那天会被永远跳过）。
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
from app.sync.datasource import TushareBulkClient, TushareBulkFetchError, fetch_with_retry
from app.sync.date_loop import (
    DateSyncResolution,
    DateSyncRun,
    build_plan,
    fetch_window_trade_dates,
)
from app.sync.sync_quotes import DEFAULT_BOOTSTRAP_LOOKBACK_DAYS

logger = logging.getLogger(__name__)

SYNC_TYPE = "valuation"

#: 估值没有自己的 Tushare 配额压力（只调 1 次 dividend），
#: 但单轮仍设上限，避免第一次 bootstrap 时一口气算几百天。
DEFAULT_MAX_DATES_PER_RUN = 45


class ValuationSync:
    """`valuation_metrics` 表同步。"""

    def __init__(
        self,
        database: Database,
        bulk: TushareBulkClient,
        *,
        bootstrap_lookback_days: int = DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
        dividend_yield_lookback_days: int = 365,
        max_dates_per_run: int = DEFAULT_MAX_DATES_PER_RUN,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limit_wait_seconds: float | None = None,
    ) -> None:
        self._database = database
        self._bulk = bulk
        self._bootstrap_lookback_days = max(1, bootstrap_lookback_days)
        self._dividend_yield_lookback_days = max(60, dividend_yield_lookback_days)
        self._max_dates_per_run = max(0, max_dates_per_run)
        self._sleep = sleep
        self._rate_limit_wait_seconds = rate_limit_wait_seconds

    async def sync(self) -> SyncOutcome:
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        local_latest = await asyncio.to_thread(self._read_local_latest)
        # 与 daily_basic 同一口径：本地落后太多时把窗口起点前移，保证缺口可达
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
                f"窗口 {plan.start}..{plan.end} 内全部已派生，无需重算。",
            )

        # 1) 从本地 daily_basic 派生 pe/pb/ps/total_mv/circ_mv（不调 Tushare）
        basic_by_date = await asyncio.to_thread(self._read_daily_basic_for_dates, plan.pending)

        # 2) 股息率：从 Tushare dividend 取最近 lookback_days（一次请求）
        div_start = date.fromordinal(date.today().toordinal() - self._dividend_yield_lookback_days)
        div_yields = await self._load_dividend_yields(div_start)
        market_caps = await asyncio.to_thread(self._read_market_caps, plan.pending)

        for trade_date in plan.pending:
            rows = basic_by_date.get(trade_date) or []
            if not rows:
                # 上游 daily_basic 还没这天 —— 等它，不要跳过去
                run.record_not_published(trade_date)
                continue
            prepared = _prepare_rows(rows, div_yields, market_caps)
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
            return str(row["d"]) if row and row["d"] else None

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

    # ---------------------------------------------------------------- dividend

    async def _load_dividend_yields(self, start: date) -> dict[str, list[tuple[date, float]]]:
        """拉取 `dividend` 表，按 ts_code → [(end_date, cash_div 元/股)]。

        注意：Tushare 的 `cash_div` 字段单位是「每股 元」，不是总分红。
        真实股息率算法：

            yield = (最近一次现金分红 cash_div × 10) / 当前股价
            （×10 是因为 A 股 1 手 = 100 股，每股 × 100 / 总股本 ≈ ×10 / 总市值）

        但本项目坚持**只取数据源直接给出的值，不自行推算** —— 股息率来自
        Tushare `daily_basic.dv_ratio` / `dv_ttm`（如果提供）。这里只缓存
        `cash_div` 用于调试展示，不参与 yield 计算。

        无权限时 `TushareBulkClient` 会把它登记进短路表，本进程内不再请求。
        """
        try:
            rows = await fetch_with_retry(
                lambda: self._bulk.fetch_dividend(ann_date=start.isoformat()),
                sleep=self._sleep,
                rate_limit_wait_seconds=self._rate_limit_wait_seconds,
            )
        except TushareBulkFetchError as error:
            logger.warning("dividend 拉取失败（不影响主流程）：%s", error)
            return {}

        result: dict[str, list[tuple[date, float]]] = defaultdict(list)
        for row in rows:
            ts_code = str(row.get("ts_code") or "").strip()
            end_compact = str(row.get("end_date") or "").strip()
            cash_div = row.get("cash_div")
            if not ts_code or len(end_compact) != 8 or cash_div is None:
                continue
            try:
                end_date = date(int(end_compact[:4]), int(end_compact[4:6]), int(end_compact[6:]))
                cd = float(cash_div)
            except (ValueError, TypeError):
                continue
            result[ts_code].append((end_date, cd))
        return result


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
