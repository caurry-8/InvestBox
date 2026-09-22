"""财务同步（`fina_indicator` → `financial_metrics`）。

策略：

- 按 **ann_date** 增量：本地 `MAX(ann_date)` 之后的公告拉一次。
- 同一只股票的同一 `report_period` 可能被**多次公告**（更正公告、补充公告），
  upsert 的主键是 `(ts_code, report_period)`，自然覆盖；
- 同一行 `report_period` 的所有非空字段必须来自**同一个公告**，避免拼盘。

时点区分（满足规范第 9 条）：

- `report_period` 来自 Tushare `end_date`（财务期末）
- `ann_date` 来自 Tushare `ann_date`（公告日）
- 两者都各自存表，绝不混用

字段映射（Tushare → InvestBox）：

| 字段 | Tushare | InvestBox | 单位换算 |
| --- | --- | --- | --- |
| 营收 | `revenue` | `revenue` | 元 → 亿元（÷1e8） |
| 营收同比 | `or_yoy` | `revenue_growth` | 不变 |
| 归母净利 | `net_profit` | `net_profit` | 元 → 亿元（÷1e8） |
| 净利同比 | `dt_yoy` | `net_profit_growth` | 不变 |
| ROE | `roe` | `roe` | 不变 |
| 经营现金流 | `ocf` | `operating_cash_flow` | 元 → 亿元（÷1e8） |
| 资产负债率 | `debt_to_assets` | `debt_ratio` | 0-1 → 0-100（×100） |
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Any

from app.domain.financial import is_finite_number
from app.storage.connection import Database
from app.storage.repository import (
    FinancialRepository,
    SyncRecordRepository,
    SyncStateRepository,
)
from app.sync.base import SyncOutcome
from app.sync.datasource import TushareBulkClient, TushareBulkFetchError, fetch_with_retry

logger = logging.getLogger(__name__)

SYNC_TYPE = "financial"

#: 一次财务同步的时间窗口（自然日）
DEFAULT_LOOKBACK_DAYS = 120

#: 按 ann_date 增量时，窗口向上限（防呆）
MAX_INCREMENTAL_DAYS = 400


class FinancialSync:
    """`financial_metrics` 表同步。"""

    def __init__(
        self,
        database: Database,
        bulk: TushareBulkClient,
        *,
        lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    ) -> None:
        self._database = database
        self._bulk = bulk
        self._lookback_days = max(1, lookback_days)

    async def sync(self) -> SyncOutcome:
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        local_max_ann = await asyncio.to_thread(self._read_local_max_ann_date)

        today = date.today()
        if local_max_ann is None:
            start = today.toordinal() - self._lookback_days
            start = date.fromordinal(start)
        else:
            # 从最大公告日 +1 开始；窗口受 MAX_INCREMENTAL_DAYS 限制
            start = local_max_ann
            if (today - start).days > MAX_INCREMENTAL_DAYS:
                start = date.fromordinal(today.toordinal() - MAX_INCREMENTAL_DAYS)

        end = today

        if start > end:
            return await self._finish_idempotent(
                started_at=started_at,
                records_count=0,
                latest_trade_date=local_max_ann.isoformat() if local_max_ann else None,
                notes="本地公告日期已是最新，本次无需同步。",
            )

        try:
            rows = await fetch_with_retry(
                lambda: self._bulk.fetch_fina_indicator(
                    start_date=start.isoformat(), end_date=end.isoformat()
                )
            )
        except TushareBulkFetchError as error:
            return await self._record_failed(started_at, error)

        if not rows:
            return await self._finish_idempotent(
                started_at=started_at,
                records_count=0,
                latest_trade_date=local_max_ann.isoformat() if local_max_ann else None,
                notes="本区间无新增财务公告。",
            )

        prepared = []
        skipped = 0
        latest_ann_seen = local_max_ann
        for row in rows:
            try:
                prepared_row, ann = _prepare_row(row)
            except ValueError as error:
                logger.warning("财务行非法（跳过）：%s — %s", error, row)
                skipped += 1
                continue
            prepared.append(prepared_row)
            if latest_ann_seen is None or ann > latest_ann_seen:
                latest_ann_seen = ann

        inserted = await asyncio.to_thread(self._upsert, prepared)
        notes = (
            f"ann_date 窗口 {start.isoformat()}..{end.isoformat()}，"
            f"新增 {inserted} 行，跳过 {skipped} 行非法数据"
        )
        return await asyncio.to_thread(
            self._record_outcome,
            started_at,
            "success" if skipped == 0 else "partial",
            inserted,
            latest_ann_seen.isoformat() if latest_ann_seen else None,
            None,
            None,
            notes,
        )

    # ------------------------------------------------------------------ thread

    def _read_local_max_ann_date(self) -> date | None:
        self._database.initialize()
        with self._database.connect() as conn:
            row = conn.query_one("SELECT MAX(ann_date) AS d FROM financial_metrics")
            if row is None or row["d"] is None:
                return None
            text = str(row["d"])[:10]
            try:
                return date.fromisoformat(text)
            except ValueError:
                return None

    def _upsert(self, rows: list[dict[str, Any]]) -> int:
        with self._database.connect() as conn:
            return FinancialRepository(conn).upsert(rows)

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
                metadata={"latest_ann_date": latest_trade_date} if latest_trade_date else None,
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

    async def _record_failed(self, started_at: str, error: TushareBulkFetchError) -> SyncOutcome:
        def _run() -> SyncOutcome:
            finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
            self._database.initialize()
            with self._database.connect() as conn:
                rec_id = SyncRecordRepository(conn).start(
                    SYNC_TYPE, source=self._bulk.token[:6] + "***"
                )
                SyncRecordRepository(conn).finish(
                    rec_id,
                    status="failed",
                    records_count=0,
                    error_code="TUSHARE_BULK_FAILED",
                    error_message=str(error),
                )
                SyncStateRepository(conn).upsert(
                    [
                        {
                            "data_type": SYNC_TYPE,
                            "latest_trade_date": None,
                            "last_synced_at": finished_at,
                            "sync_status": "failed",
                            "records_synced": 0,
                            "notes": str(error),
                        }
                    ]
                )
                return SyncOutcome(
                    sync_type=SYNC_TYPE,
                    status="failed",
                    records_count=0,
                    latest_trade_date=None,
                    started_at=started_at,
                    finished_at=finished_at,
                    error_code="TUSHARE_BULK_FAILED",
                    error_message=str(error),
                )

        return await asyncio.to_thread(_run)


# ---------------------------------------------------------------- helpers


def _prepare_row(row: dict[str, Any]) -> tuple[dict[str, Any], date]:
    """整理一行 fina_indicator 数据；返回 `(row_for_db, ann_date)`。

    抛 `ValueError` 表示该行非法（应当跳过）。
    """
    ts_code = str(row.get("ts_code") or "").strip()
    ann_compact = str(row.get("ann_date") or "").strip()
    end_compact = str(row.get("end_date") or "").strip()
    if not ts_code or len(ann_compact) != 8 or len(end_compact) != 8:
        raise ValueError(f"fina_indicator 行缺少 ts_code/ann_date/end_date：{row!r}")

    ann_date = date(int(ann_compact[:4]), int(ann_compact[4:6]), int(ann_compact[6:]))
    end_date = date(int(end_compact[:4]), int(end_compact[4:6]), int(end_compact[6:]))

    if ann_date < end_date:
        raise ValueError(
            f"ann_date ({ann_date.isoformat()}) 早于 end_date ({end_date.isoformat()})"
        )

    revenue = _yuan_to_yi(row.get("revenue"))
    net_profit = _yuan_to_yi(row.get("net_profit"))
    operating_cash_flow = _yuan_to_yi(row.get("ocf"))
    debt_ratio = _ratio_to_pct(row.get("debt_to_assets"))

    return (
        {
            "ts_code": ts_code,
            "ann_date": ann_date.isoformat(),
            "report_period": end_date.isoformat(),
            "revenue": revenue,
            "revenue_growth": _passthrough(row.get("or_yoy")),
            "net_profit": net_profit,
            "net_profit_growth": _passthrough(row.get("dt_yoy")),
            "roe": _passthrough(row.get("roe")),
            "operating_cash_flow": operating_cash_flow,
            "debt_ratio": debt_ratio,
        },
        ann_date,
    )


def _yuan_to_yi(value: object) -> float | None:
    """Tushare 财务字段以「元」为单位，本地模型以「亿元」为单位。

    缺失 / 非有限数返回 None。
    """
    if value is None or not is_finite_number(value):
        return None
    return float(value) / 1e8  # type: ignore[arg-type]


def _ratio_to_pct(value: object) -> float | None:
    """Tushare `debt_to_assets` 是 0-1，模型口径是 0-100 的百分数。"""
    if value is None or not is_finite_number(value):
        return None
    return float(value) * 100.0  # type: ignore[arg-type]


def _passthrough(value: object) -> float | None:
    """数值字段原样透传；NaN / None / 非数字 → None。"""
    if value is None or not is_finite_number(value):
        return None
    return float(value)  # type: ignore[arg-type]
