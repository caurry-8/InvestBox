"""股票 universe 同步。

每次同步**全量**拉一次 `stock_basic`（L/D/P 三个上市状态一起），
upsert 进 `stocks` 表。`ts_code` 是天然主键，重复执行天然幂等。

为什么不增量：股票列表是低频变化（一年新增 / 退市几十只），
「按 last_updated 增量」反而要保留上一份更新时间戳并维护比对逻辑，
复杂度远高于直接整表 upsert。整表覆盖对 5000+ 行级别的 SQLite
也不是性能瓶颈（实测毫秒级）。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from app.datasource.tushare import TushareProvider
from app.domain.stock import Stock
from app.search.pinyin import normalize_key
from app.storage.connection import Database
from app.storage.repository import (
    StockTableRepository,
    SyncRecordRepository,
    SyncStateRepository,
)
from app.sync.base import SyncOutcome

logger = logging.getLogger(__name__)

SYNC_TYPE = "universe"


def _stock_to_row(stock: Stock) -> dict[str, object]:
    return {
        "ts_code": stock.ts_code,
        "symbol": stock.symbol,
        "name": stock.name,
        "fullname": stock.full_name,
        "exchange": stock.exchange.value,
        "market": stock.market.value,
        "list_status": stock.status.value,
        "list_date": stock.listed_date.isoformat() if stock.listed_date else None,
        "curr_type": stock.currency,
        "pinyin_initials": normalize_key(stock.pinyin_initials or ""),
    }


class UniverseSync:
    """A 股股票列表同步。"""

    def __init__(self, database: Database, tushare_provider: TushareProvider) -> None:
        self._database = database
        self._provider = tushare_provider

    async def sync(self) -> SyncOutcome:
        """执行一次 universe 同步。

        - 失败时返回 `status='failed'`，但**不会**让数据库处于半写入状态：
          `executemany` 是单事务，要么全部 upsert 成功、要么回滚；
        - 整个过程在 `sync_records` 与 `sync_state` 留痕。
        """
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        try:
            stocks = await self._provider.fetch_stocks()
        except Exception as error:  # noqa: BLE001
            logger.exception("拉取股票列表失败：%s", error)
            return await self._record_failure_sync(started_at, error)

        rows = [_stock_to_row(stock) for stock in stocks]
        return await asyncio.to_thread(self._write_sync, started_at, rows)

    # ------------------------------------------------------------------ thread

    def _write_sync(self, started_at: str, rows: list[dict[str, object]]) -> SyncOutcome:
        """同步线程内的 SQLite 写入。"""
        self._database.initialize()
        with self._database.connect() as conn:
            rec_repo = SyncRecordRepository(conn)
            record_id = rec_repo.start(SYNC_TYPE, source=self._provider.name)

            finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
            try:
                with conn.transaction():
                    inserted = StockTableRepository(conn).upsert(rows)
            except Exception as error:  # noqa: BLE001
                rec_repo.finish(
                    record_id,
                    status="failed",
                    records_count=0,
                    error_code="STORAGE_WRITE_FAILED",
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
                    error_code="STORAGE_WRITE_FAILED",
                    error_message=str(error),
                )

            notes = f"本次同步覆盖 {inserted} 只标的（L/D/P）"
            rec_repo.finish(record_id, status="success", records_count=inserted)
            SyncStateRepository(conn).upsert(
                [
                    {
                        "data_type": SYNC_TYPE,
                        "latest_trade_date": finished_at[:10],
                        "last_synced_at": finished_at,
                        "sync_status": "success",
                        "records_synced": inserted,
                        "notes": notes,
                    }
                ]
            )
            return SyncOutcome(
                sync_type=SYNC_TYPE,
                status="success",
                records_count=inserted,
                latest_trade_date=finished_at[:10],
                started_at=started_at,
                finished_at=finished_at,
                notes=notes,
            )

    async def _record_failure_sync(self, started_at: str, error: Exception) -> SyncOutcome:
        def _run() -> SyncOutcome:
            self._database.initialize()
            finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
            with self._database.connect() as conn:
                rec_repo = SyncRecordRepository(conn)
                rid = rec_repo.start(SYNC_TYPE, source=self._provider.name)
                rec_repo.finish(
                    rid,
                    status="failed",
                    records_count=0,
                    error_code=getattr(error, "code", None) or "TUSHARE_FETCH_FAILED",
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
                    error_code=getattr(error, "code", None) or "TUSHARE_FETCH_FAILED",
                    error_message=str(error),
                )

        return await asyncio.to_thread(_run)
