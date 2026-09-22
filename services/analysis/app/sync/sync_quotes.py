"""日线行情同步（`daily` → `daily_quotes`）。

策略：

- **bootstrap**：拉 `local_latest` 缺失的全部历史；
  当本地为空时按 `bootstrap_lookback_days`（默认 200 个自然日）取窗口，
  这样有概率覆盖约 120 个交易日（MA60 + MACD 所需最小根数）；
- **incremental**：用 `trade_cal` 拿到 `start_date..today` 内**真实存在**的
  交易日列表，逐日调用 `fetch_daily_quotes(trade_date=...)`；
- **幂等**：写入用 `INSERT ... ON CONFLICT DO UPDATE`，重复同步同一日
  会覆盖，绝不会产生重复行；
- **未来日期**：把 `trade_cal` 给出的日期中 `> today` 的丢掉；
  Tushare 返回里出现 `> today` 的行也会被 `assert_not_future` 拒收。

不做什么：

- 不计算技术指标（由 `sync_technical` 单独负责）；
- 不拉财务 / 估值；
- 不强行补「交易日历内但 Tushare 没数据」的日期 —— 那是数据源该给的数据，
  缺了就让它缺（前端展示 `data_unavailable`）。
"""

from __future__ import annotations

import asyncio
import logging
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
    parse_iso_date,
    resolve_incremental_start,
)
from app.sync.datasource import TushareBulkClient, TushareBulkFetchError, fetch_with_retry

logger = logging.getLogger(__name__)

SYNC_TYPE = "daily_quote"

#: bootstrap 时一次拉多少自然日的历史；200 自然日 ≈ 120 交易日
DEFAULT_BOOTSTRAP_LOOKBACK_DAYS = 200

#: 增量模式下，单次同步窗口上限（防止「两年没跑过脚本」一次性拉到天荒地老）
MAX_INCREMENTAL_DAYS = 30


class DailyQuoteSync:
    """`daily_quotes` 表同步。"""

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
        """执行一次日线行情同步。"""
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")

        # 1) 先取出本地最新交易日 —— 在主线程做一次只读判断
        local_latest = await asyncio.to_thread(self._read_local_latest)
        start_iso, is_bootstrap = resolve_incremental_start(
            local_latest=local_latest,
            bootstrap_lookback_days=self._bootstrap_lookback_days,
        )
        end_iso = date.today().isoformat()

        # 2) 用 trade_cal 取真正的交易日列表（增量模式只取这些天）
        try:
            trade_dates = await self._bulk.fetch_trade_calendar(
                start_date=start_iso, end_date=end_iso
            )
        except TushareBulkFetchError as error:
            logger.warning("trade_cal 拉取失败，回退到按日期循环试探：%s", error)
            trade_dates = _fallback_trade_dates(start_iso, end_iso)

        # 截断窗口 + 过滤未来
        trade_dates = [d for d in trade_dates if d <= end_iso]
        if not is_bootstrap:
            trade_dates = trade_dates[-MAX_INCREMENTAL_DAYS:]

        if not trade_dates:
            return await self._finish_idempotent(
                started_at=started_at,
                records_count=0,
                latest_trade_date=local_latest,
                notes="本次无可同步的交易日（窗口已对齐到本地最新）。",
            )

        # 3) 逐日拉取 + 写入
        total_records = 0
        latest_seen = local_latest
        failed_dates: list[str] = []
        notes_extra: list[str] = []

        for trade_date in trade_dates:
            try:
                rows = await fetch_with_retry(
                    lambda td=trade_date: self._bulk.fetch_daily_quotes(trade_date=td),
                )
            except TushareBulkFetchError as error:
                failed_dates.append(trade_date)
                notes_extra.append(f"{trade_date}: {error}")
                continue

            if not rows:
                # 当日 Tushare 没数据是合法的（新股 / 停牌 / 交易日历偏差）
                continue

            # 把 _ts_code / trade_date 整理成库期望的字段
            prepared = _prepare_rows(rows)
            inserted = await asyncio.to_thread(self._upsert, prepared)
            total_records += inserted
            latest_seen = (
                trade_date if latest_seen is None or trade_date > latest_seen else latest_seen
            )

        status = "success"
        error_code: str | None = None
        error_message: str | None = None
        notes: str | None = None
        if failed_dates:
            if total_records == 0:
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
            total_records,
            latest_seen,
            error_code,
            error_message,
            notes,
        )

    # ------------------------------------------------------------------ thread

    def _read_local_latest(self) -> str | None:
        self._database.initialize()
        with self._database.connect() as conn:
            return DailyQuoteRepository(conn).latest_trade_date()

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
                        "sync_status": "success"
                        if status == "success"
                        else ("failed" if status == "failed" else "success"),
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


# ---------------------------------------------------------------- helpers


def _prepare_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 Tushare 原始行整理成 daily_quotes Repository 期望的格式。

    - `trade_date`：`YYYYMMDD` → `YYYY-MM-DD`
    - `vol` → `volume`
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
                "volume": row.get("vol"),
                "amount": row.get("amount"),
            }
        )
    return prepared


def _fallback_trade_dates(start_iso: str, end_iso: str) -> list[str]:
    """`trade_cal` 失败时的兜底：自然日 - 周末。

    不精确（不剔除节假日），但**最坏情况是多请求几次空日期**，不会少同步。
    """
    start = parse_iso_date(start_iso) or date.today()
    end = parse_iso_date(end_iso) or date.today()
    out: list[str] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:  # Mon-Fri
            out.append(cursor.isoformat())
        cursor = cursor.fromordinal(cursor.toordinal() + 1)
    return out
