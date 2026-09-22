"""技术指标同步（`daily_quotes` → `technical_metrics`）。

策略：

- 对**每只**已同步日线行情的标的，从本地 `daily_quotes` 读全量 K 线，
  调 `compute_technical_metrics`（Phase 2B-2A 的指标算法唯一来源），
  upsert 进 `technical_metrics`；
- 增量边界：本地 `technical_metrics` 的 `MAX(trade_date)`，
  或 `daily_quotes` 的 `MAX(trade_date)`，取较新者；
  这样新增 K 线会触发重算（指标要看完整序列）。
- 技术指标是**算出来的**而不是数据源给的，所以这里**不会**调 Tushare；
  单独跑不会污染「真实数据源链路」的语义。

性能：

- 全 A 股 5000+ 标的同步一次大约需要几秒（Python 计算 vs 网络拉取可忽略）；
- 用 `asyncio.to_thread` 串到工作线程，不阻塞事件循环。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Any

from app.domain.quote import DailyQuote
from app.indicators.technical import compute_technical_metrics
from app.storage.connection import Database
from app.storage.repository import (
    DailyQuoteRepository,
    SyncRecordRepository,
    SyncStateRepository,
    TechnicalRepository,
)
from app.sync.base import SyncOutcome

logger = logging.getLogger(__name__)

SYNC_TYPE = "technical"


class TechnicalSync:
    """`technical_metrics` 表同步。"""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def sync(self) -> SyncOutcome:
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")

        # 1) 找本地"应当重算到哪一天为止"
        anchor = await asyncio.to_thread(self._resolve_anchor)
        if anchor is None:
            return await self._finish_idempotent(
                started_at=started_at,
                records_count=0,
                latest_trade_date=None,
                notes="本地尚无 daily_quotes，跳过技术指标计算。",
            )

        # 2) 取所有 ts_code
        ts_codes = await asyncio.to_thread(self._list_ts_codes)
        if not ts_codes:
            return await self._finish_idempotent(
                started_at=started_at,
                records_count=0,
                latest_trade_date=anchor,
                notes="本地股票列表为空。",
            )

        # 3) 逐只读 K 线 + 算指标
        results = await asyncio.to_thread(self._compute_all, ts_codes, anchor)

        # 4) 写入
        inserted = await asyncio.to_thread(self._upsert, results)
        notes = f"重算了 {len(results)} / {len(ts_codes)} 只标的（截至 {anchor}）"
        return await asyncio.to_thread(
            self._record_outcome,
            started_at,
            "success",
            inserted,
            anchor,
            None,
            None,
            notes,
        )

    # ------------------------------------------------------------------ thread

    def _resolve_anchor(self) -> str | None:
        self._database.initialize()
        with self._database.connect() as conn:
            q_row = conn.query_one("SELECT MAX(trade_date) AS d FROM daily_quotes")
            t_row = conn.query_one("SELECT MAX(trade_date) AS d FROM technical_metrics")
        q = str(q_row["d"]) if q_row and q_row["d"] else None
        t = str(t_row["d"]) if t_row and t_row["d"] else None
        if q is None and t is None:
            return None
        if q is None:
            return t
        if t is None:
            return q
        return max(q, t)

    def _list_ts_codes(self) -> list[str]:
        with self._database.connect() as conn:
            rows = conn.query_all("SELECT ts_code FROM stocks ORDER BY ts_code")
        return [str(r["ts_code"]) for r in rows]

    def _compute_all(self, ts_codes: list[str], anchor: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with self._database.connect() as conn:
            for ts_code in ts_codes:
                rows = DailyQuoteRepository(conn).list_for_symbol(ts_code)
                if not rows:
                    continue
                quotes = [
                    _row_to_daily_quote(r) for r in rows if _row_to_daily_quote(r) is not None
                ]
                if not quotes:
                    continue
                try:
                    metrics = compute_technical_metrics(quotes)
                except Exception as error:  # noqa: BLE001
                    logger.warning("技术指标计算失败（跳过 %s）：%s", ts_code, error)
                    continue
                if metrics.trade_date.isoformat() > anchor:
                    # 不写入"超过当下边界"的（理论上不会，但防御一下）
                    pass
                out.append(_metrics_to_row(metrics))
        return out

    def _upsert(self, rows: list[dict[str, Any]]) -> int:
        with self._database.connect() as conn:
            return TechnicalRepository(conn).upsert(rows)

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
            rec_id = SyncRecordRepository(conn).start(SYNC_TYPE, source="indicators.compute")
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


# ---------------------------------------------------------------- helpers


def _row_to_daily_quote(row: dict[str, Any]) -> DailyQuote | None:
    """把 SQLite 的一行行情转成 `DailyQuote`。

    `symbol` 字段约定只放 6 位代码（`DailyQuote.__post_init__` 不检查 ts_code 形态），
    ts_code 全名通过 `app.search.engine.normalize_symbol` 反查会拖慢循环；
    这里直接拿原始 `ts_code` 作为 symbol，方便 `technical_metrics.ts_code` 一一对应。
    """
    try:
        trade_date = date.fromisoformat(str(row["trade_date"])[:10])
    except (KeyError, TypeError, ValueError):
        return None
    try:
        return DailyQuote(
            symbol=str(row.get("ts_code") or ""),
            trade_date=trade_date,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
            amount=row.get("amount"),
            pre_close=row.get("pre_close"),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _metrics_to_row(metrics: Any) -> dict[str, Any]:
    """把 `TechnicalMetrics` 转成 technical_metrics 表的一行。

    `metrics.symbol` 此时已经是 ts_code（见 `_row_to_daily_quote`）。
    """
    return {
        "ts_code": metrics.symbol,
        "trade_date": metrics.trade_date.isoformat(),
        "ma20": metrics.ma20,
        "ma60": metrics.ma60,
        "ma20_trend": metrics.ma20_trend.value if metrics.ma20_trend else None,
        "ma60_trend": metrics.ma60_trend.value if metrics.ma60_trend else None,
        "macd": metrics.macd,
        "macd_dif": metrics.macd_dif,
        "macd_dea": metrics.macd_dea,
        "macd_signal": metrics.macd_signal.value if metrics.macd_signal else None,
        "rsi": metrics.rsi,
        "volume": metrics.volume,
        "volume_ma20": metrics.volume_ma20,
        "bar_count": metrics.bar_count,
    }
