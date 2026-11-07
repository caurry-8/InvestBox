"""数据状态查询（供前端 + CLI 共用）。

不依赖 `Settings`，任何地方都能用 —— 唯一输入是 `Database`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.storage.connection import Database
from app.storage.repository import (
    DailyBasicRepository,
    DailyQuoteRepository,
    FinancialRepository,
    StockTableRepository,
    SyncRecordRepository,
    SyncStateRepository,
    SyncStateRow,
    TechnicalRepository,
    ValuationRepository,
)


@dataclass(slots=True)
class DataStatus:
    """统一对前端 / CLI / 文档暴露的"现在数据库里有什么"快照。"""

    database_path: str
    is_ready: bool
    reason: str | None
    counts: dict[str, int] = field(default_factory=dict)
    states: list[dict[str, Any]] = field(default_factory=list)
    recent_records: list[dict[str, Any]] = field(default_factory=list)
    stock_count: int = 0
    latest_trade_date: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "database_path": self.database_path,
            "is_ready": self.is_ready,
            "reason": self.reason,
            "stock_count": self.stock_count,
            "latest_trade_date": self.latest_trade_date,
            "counts": dict(self.counts),
            "sync_states": list(self.states),
            "recent_sync_records": list(self.recent_records),
        }


def _state_dict(row: SyncStateRow) -> dict[str, Any]:
    """`SyncStateRow` → 对外的 JSON 形状（前端契约，字段名与 `packages/shared` 对齐）。"""
    return {
        "data_type": row.data_type,
        "latest_trade_date": row.latest_trade_date,
        "last_synced_at": row.last_synced_at,
        "last_attempted_at": row.last_attempted_at,
        "last_successful_sync_at": row.last_successful_sync_at,
        "sync_status": row.sync_status,
        "records_synced": row.records_synced,
        "notes": row.notes,
    }


def list_sync_states(database: Database) -> list[dict[str, Any]]:
    """每类数据的最新同步状态（list 输出，便于前端表格）。"""
    database.initialize()
    with database.connect() as conn:
        rows = SyncStateRepository(conn).list_all()
    return [_state_dict(row) for row in rows]


def build_data_status(database: Database, *, require_daily_basic: bool = True) -> DataStatus:
    """构造一个完整的数据状态快照。"""
    database.initialize()
    with database.connect() as conn:
        stock_count = StockTableRepository(conn).count()
        counts = {
            "stocks": stock_count,
            "daily_quotes": DailyQuoteRepository(conn).count(),
            "daily_basic": DailyBasicRepository(conn).count(),
            "financial_metrics": FinancialRepository(conn).count(),
            "valuation_metrics": ValuationRepository(conn).count(),
            "technical_metrics": TechnicalRepository(conn).count(),
        }
        latest_quotes = DailyQuoteRepository(conn).latest_trade_date()
        latest_basic = DailyBasicRepository(conn).latest_trade_date()
        candidates = [v for v in (latest_quotes, latest_basic) if v]
        latest_trade_date = max(candidates) if candidates else None
        if not require_daily_basic:
            latest_trade_date = latest_quotes

        states = [_state_dict(row) for row in SyncStateRepository(conn).list_all()]
        recent = [
            {
                "id": rec.id,
                "sync_type": rec.sync_type,
                "trade_date": rec.trade_date,
                "started_at": rec.started_at,
                "finished_at": rec.finished_at,
                "status": rec.status,
                "records_count": rec.records_count,
                "error_code": rec.error_code,
                "error_message": rec.error_message,
                "source": rec.source,
            }
            for rec in SyncRecordRepository(conn).list_recent(limit=10)
        ]

    is_ready = (
        stock_count > 0
        and counts["daily_quotes"] > 0
        and (not require_daily_basic or counts["daily_basic"] > 0)
    )
    reason: str | None = None
    if not is_ready:
        missing = []
        if stock_count == 0:
            missing.append("股票列表")
        if counts["daily_quotes"] == 0:
            missing.append("日线行情")
        if require_daily_basic and counts["daily_basic"] == 0:
            missing.append("每日指标")
        reason = (
            "尚未同步：" + "、".join(missing) + "。请先执行 `python -m app.sync.cli bootstrap`。"
        )

    return DataStatus(
        database_path=str(database.path),
        is_ready=is_ready,
        reason=reason,
        counts=counts,
        states=states,
        recent_records=recent,
        stock_count=stock_count,
        latest_trade_date=latest_trade_date,
    )


def utc_now_iso() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
