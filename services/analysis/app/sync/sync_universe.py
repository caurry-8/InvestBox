"""股票 universe 同步。

策略（本模块的核心是「**不要**每次都请求」）：

- `stock_basic` 在 Tushare 121 积分下限制 **1 次/小时**。原来每次 `sync`
  都会先跑 universe，于是第二次 sync 必然撞 40203，还把**完好的本地股票池**
  标成 `failed` —— 数据没问题，状态却是红的。
- 因此：
  - **本地 `stocks` 已有数据（>0 行）时，普通增量 sync 不发请求**，
    直接记一条 skip 记录并把 `sync_status` 写成 `success`；
  - 只有三种情况真的请求：① `bootstrap`；② 显式 `sync --type=universe`；
    ③ `SYNC_UNIVERSE_REFRESH=true`（明确要刷新股票池）；
  - 本地为空时无论如何都要请求（否则永远拿不到股票池）。
- 真去请求时若失败，按**原因**落状态：限频 → `throttled`、
  无权限 / Token 失效 → `unavailable`、其它 → `failed`。
  **都保留 `records_synced = 本地只数`**，不把本地池说成空的。

为什么不做「按 last_updated 增量」：股票列表是低频变化（一年新增 / 退市几十只），
「增量比对」要先维护上一份快照，复杂度远高于整表 upsert；
5000+ 行的 SQLite 整表 upsert 是毫秒级。真正的成本在**网络请求配额**，
所以省请求靠上面的策略，而不是靠增量比对。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime

from app.datasource.tushare import TushareProvider
from app.domain.stock import Stock
from app.search.pinyin import normalize_key
from app.storage.connection import Database
from app.storage.repository import (
    StockTableRepository,
    SyncRecordRepository,
    SyncStateRepository,
)
from app.sync.base import (
    SyncOutcome,
    SyncStatus,
    record_status_for,
    state_status_for,
)
from app.sync.errors import TushareErrorKind, classify_tushare_error, error_code_for

logger = logging.getLogger(__name__)

SYNC_TYPE = "universe"

#: 失败分类 → 同步状态
_FAILURE_STATUS: dict[TushareErrorKind, str] = {
    TushareErrorKind.RATE_LIMITED: SyncStatus.THROTTLED,
    TushareErrorKind.NO_PERMISSION: SyncStatus.UNAVAILABLE,
    TushareErrorKind.AUTH_FAILED: SyncStatus.UNAVAILABLE,
    TushareErrorKind.NOT_PUBLISHED: SyncStatus.WAITING_FOR_SOURCE,
}

#: `stock_basic` 在 121 积分下的真实配额，写进备注方便排查
_QUOTA_HINT = "stock_basic 在 121 积分下限制 1 次/小时"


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

    async def sync(self, *, force: bool = False) -> SyncOutcome:
        """执行一次 universe 同步。

        Args:
            force: 是否强制请求 `stock_basic`。普通增量 `sync` 传 False，
                `bootstrap` / 显式 `sync --type=universe` /
                `SYNC_UNIVERSE_REFRESH=true` 传 True。
                本地为空时无视该参数（必须请求，否则永远没有股票池）。
        """
        started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        local_count = await asyncio.to_thread(self._local_stock_count)

        if not force and local_count > 0:
            logger.info("本地已有 %d 只标的，跳过 stock_basic 请求", local_count)
            return await asyncio.to_thread(self._record_skip, started_at, local_count)

        try:
            stocks = await self._provider.fetch_stocks()
        except Exception as error:  # noqa: BLE001 — 统一分类后落库
            logger.warning("拉取股票列表失败（本地 %d 只）：%s", local_count, error)
            return await asyncio.to_thread(self._record_failure, started_at, error, local_count)

        rows = [_stock_to_row(stock) for stock in stocks]
        return await asyncio.to_thread(self._write_sync, started_at, rows)

    # ------------------------------------------------------------------ thread

    def _local_stock_count(self) -> int:
        self._database.initialize()
        with self._database.connect() as conn:
            return StockTableRepository(conn).count()

    def _record_skip(self, started_at: str, local_count: int) -> SyncOutcome:
        """本地已有股票池：本轮**不请求**，状态仍记为 success。

        这是本模块要修的那个 bug 的关键：以前每次 sync 都请求 `stock_basic`，
        撞上限频之后把状态写成 `failed` —— 让人以为股票池坏了，其实完好无损。
        """
        finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        notes = (
            f"本地已有 {local_count} 只标的，本轮跳过 stock_basic 请求"
            f"（{_QUOTA_HINT}）。股票池保持不变。"
        )
        self._database.initialize()
        with self._database.connect() as conn:
            repo = SyncRecordRepository(conn)
            rec_id = repo.start(SYNC_TYPE, source="orchestrator.cache")
            repo.finish(
                rec_id,
                status=record_status_for(SyncStatus.SKIPPED),
                records_count=local_count,
                metadata={"local_count": local_count, "reused": True},
            )
            SyncStateRepository(conn).upsert(
                [
                    {
                        "data_type": SYNC_TYPE,
                        "latest_trade_date": finished_at[:10],
                        "last_synced_at": finished_at,
                        "sync_status": state_status_for(SyncStatus.SKIPPED),
                        "records_synced": local_count,
                        "notes": notes,
                    }
                ]
            )
        return SyncOutcome(
            sync_type=SYNC_TYPE,
            status=SyncStatus.SKIPPED,
            records_count=local_count,
            latest_trade_date=finished_at[:10],
            started_at=started_at,
            finished_at=finished_at,
            notes=notes,
        )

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

    def _record_failure(
        self,
        started_at: str,
        error: Exception,
        local_count: int,
    ) -> SyncOutcome:
        """按分类记录失败，**不抹掉本地已有的股票池**。"""
        kind = classify_tushare_error(
            code=getattr(error, "tushare_code", None),
            message=str(error),
            http_status=getattr(error, "http_status", None),
        )
        status = _FAILURE_STATUS.get(kind, SyncStatus.FAILED)
        error_code = error_code_for(kind)

        notes = str(error)
        if kind is TushareErrorKind.RATE_LIMITED:
            notes = (
                f"{_QUOTA_HINT}，本次刷新被限频；本地股票池仍是 {local_count} 只，未受影响。"
                "等下一个小时窗口或显式重试即可（不是数据源故障）。"
            )

        preserved_date = date.today().isoformat() if local_count > 0 else None
        finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")

        self._database.initialize()
        with self._database.connect() as conn:
            repo = SyncRecordRepository(conn)
            rid = repo.start(SYNC_TYPE, source=self._provider.name)
            repo.finish(
                rid,
                status=record_status_for(status),
                records_count=local_count,
                error_code=error_code,
                error_message=str(error),
            )
            SyncStateRepository(conn).upsert(
                [
                    {
                        "data_type": SYNC_TYPE,
                        # 本地有池子时保留「数据仍在」的事实，不要写成空
                        "latest_trade_date": preserved_date,
                        "last_synced_at": finished_at,
                        "sync_status": state_status_for(status),
                        "records_synced": local_count,
                        "notes": notes,
                    }
                ]
            )

        return SyncOutcome(
            sync_type=SYNC_TYPE,
            status=status,
            records_count=local_count,
            latest_trade_date=preserved_date,
            started_at=started_at,
            finished_at=finished_at,
            error_code=error_code,
            error_message=str(error),
            notes=notes,
        )


__all__ = ["SYNC_TYPE", "UniverseSync"]
