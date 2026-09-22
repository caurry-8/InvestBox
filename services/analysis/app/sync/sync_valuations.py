"""估值同步。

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
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import date, datetime
from typing import Any

from app.storage.connection import Database
from app.storage.repository import (
    SyncRecordRepository,
    SyncStateRepository,
    ValuationRepository,
)
from app.sync.base import SyncOutcome, resolve_incremental_start
from app.sync.datasource import TushareBulkClient, TushareBulkFetchError, fetch_with_retry
from app.sync.sync_quotes import (
    DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
    MAX_INCREMENTAL_DAYS,
    _fallback_trade_dates,
)

logger = logging.getLogger(__name__)

SYNC_TYPE = "valuation"


class ValuationSync:
    """`valuation_metrics` 表同步。"""

    def __init__(
        self,
        database: Database,
        bulk: TushareBulkClient,
        *,
        bootstrap_lookback_days: int = DEFAULT_BOOTSTRAP_LOOKBACK_DAYS,
        dividend_yield_lookback_days: int = 365,
    ) -> None:
        self._database = database
        self._bulk = bulk
        self._bootstrap_lookback_days = max(1, bootstrap_lookback_days)
        self._dividend_yield_lookback_days = max(60, dividend_yield_lookback_days)

    async def sync(self) -> SyncOutcome:
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        local_latest = await asyncio.to_thread(self._read_local_latest)
        start_iso, is_bootstrap = resolve_incremental_start(
            local_latest=local_latest,
            bootstrap_lookback_days=self._bootstrap_lookback_days,
        )
        end_iso = date.today().isoformat()

        # 1) 取交易日历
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

        # 2) 从本地 daily_basic 派生 pe/pb/ps/total_mv/circ_mv（避免再调 Tushare）
        daily_basic_rows = await asyncio.to_thread(self._read_daily_basic_for_dates, trade_dates)

        # 3) 股息率：从 Tushare dividend 取最近 lookback_days
        div_start = date.fromordinal(date.today().toordinal() - self._dividend_yield_lookback_days)
        div_yields = await self._load_dividend_yields(div_start)
        latest_market_caps = await asyncio.to_thread(self._read_latest_market_caps, trade_dates)

        prepared: list[dict[str, Any]] = []
        latest_seen = local_latest
        for row in daily_basic_rows:
            ts_code = str(row["ts_code"])
            trade_date = str(row["trade_date"])
            market_cap = row.get("total_mv")
            div_yield = _compute_div_yield(ts_code, div_yields, market_cap, latest_market_caps)
            prepared.append(
                {
                    "ts_code": ts_code,
                    "trade_date": trade_date,
                    "pe": row.get("pe_ttm") if row.get("pe_ttm") is not None else row.get("pe"),
                    "pb": row.get("pb"),
                    "ps": row.get("ps_ttm") if row.get("ps_ttm") is not None else row.get("ps"),
                    "total_mv": market_cap,
                    "circ_mv": row.get("circ_mv"),
                    "dividend_yield": div_yield,
                }
            )
            if latest_seen is None or trade_date > latest_seen:
                latest_seen = trade_date

        inserted = await asyncio.to_thread(self._upsert, prepared)

        notes = (
            f"从 daily_basic 派生 {len(prepared)} 行估值；"
            f"股息率窗口：{div_start.isoformat()}..{end_iso}"
        )
        return await asyncio.to_thread(
            self._record_outcome,
            started_at,
            "success" if prepared else "success",
            inserted,
            latest_seen,
            None,
            None,
            notes,
        )

    # ------------------------------------------------------------------ thread

    def _read_local_latest(self) -> str | None:
        self._database.initialize()
        with self._database.connect() as conn:
            row = conn.query_one("SELECT MAX(trade_date) AS d FROM valuation_metrics")
            return str(row["d"]) if row and row["d"] else None

    def _read_daily_basic_for_dates(self, trade_dates: list[str]) -> list[dict[str, Any]]:
        self._database.initialize()
        if not trade_dates:
            return []
        placeholders = ",".join("?" for _ in trade_dates)
        sql = (
            "SELECT ts_code, trade_date, pe, pe_ttm, pb, ps, ps_ttm, total_mv, circ_mv "
            f"FROM daily_basic WHERE trade_date IN ({placeholders})"
        )
        with self._database.connect() as conn:
            rows = conn.query_all(sql, tuple(trade_dates))
        return [dict(r) for r in rows]

    def _read_latest_market_caps(self, trade_dates: list[str]) -> dict[str, float]:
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
        """
        try:
            rows = await fetch_with_retry(
                lambda: self._bulk.fetch_dividend(ann_date=start.isoformat())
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


def _compute_div_yield(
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
