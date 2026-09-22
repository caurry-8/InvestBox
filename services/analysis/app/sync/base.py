"""同步服务公共基类。

只放**与具体数据源无关**的辅助逻辑：

1. `SyncOutcome` / `SyncReport`：让上层（CLI、API）能拿到结构化的同步结果；
2. `record_sync`：把一次同步的开始/结束/失败统一写进 `sync_records` 与 `sync_state`；
3. `resolve_incremental_start` / `assert_not_future`：增量起点与未来日期校验；
4. `chunked`：按批切片（Tushare 接口单次最多返回 6000 行，超出会被截断）。

为什么是函数而不是基类：每类同步的 Provider 都不一样（StockProvider / QuoteProvider /
FinancialProvider / ValuationProvider / MarketProvider），强行做 OOP 继承反而要
重复构造 5 个差异很大的子类。直接用自由函数 + `SyncOutcome` 数据类，结构更清晰。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, TypeVar

from app.storage.connection import Database
from app.storage.repository import (
    SyncRecordRepository,
    SyncStateRepository,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- 数据类


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    """单类同步的执行结果。"""

    sync_type: str
    status: str  # 'success' / 'partial' / 'failed' / 'skipped'
    records_count: int
    latest_trade_date: str | None
    started_at: str
    finished_at: str
    error_code: str | None = None
    error_message: str | None = None
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sync_type": self.sync_type,
            "status": self.status,
            "records_count": self.records_count,
            "latest_trade_date": self.latest_trade_date,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "notes": self.notes,
        }


@dataclass(slots=True)
class SyncReport:
    """一次完整同步（或一组同步）的总报告。"""

    outcomes: list[SyncOutcome] = field(default_factory=list)
    total_records: int = 0
    failed_count: int = 0

    def add(self, outcome: SyncOutcome) -> None:
        self.outcomes.append(outcome)
        self.total_records += int(outcome.records_count or 0)
        if outcome.status == "failed":
            self.failed_count += 1

    @property
    def ok(self) -> bool:
        """全部成功（含 partial）算 OK；只要有一个 failed 就不 OK。"""
        return self.failed_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "total_records": self.total_records,
            "failed_count": self.failed_count,
            "outcomes": [outcome.to_dict() for outcome in self.outcomes],
        }


# ---------------------------------------------------------------- helpers


def today_iso() -> str:
    """今天的日期（YYYY-MM-DD）。用于和 Tushare 返回的 trade_date 比较，
    防止把未来日期写进数据库。"""
    return date.today().isoformat()


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except (TypeError, ValueError):
        return None


def assert_not_future(trade_date: date | str | None, *, source: str) -> date | None:
    """如果 trade_date 在今天之后，**抛错**而不是截断。

    防止：
    - 误以为今天的数据已经发布；
    - 把"看似今天的日期"实际是 Tushare 占位/未来日期的脏数据写进本地。

    返回规范化后的 date（方便调用方直接用），None → None。
    """
    if trade_date is None:
        return None
    parsed = trade_date if isinstance(trade_date, date) else parse_iso_date(trade_date)
    if parsed is None:
        raise ValueError(f"{source} 给出的 trade_date 无法解析：{trade_date!r}")
    today = date.today()
    if parsed > today:
        raise ValueError(
            f"{source} 给出的 trade_date {parsed.isoformat()} 在今天 {today.isoformat()} 之后，"
            f"疑似未来数据 / 占位日期，不允许入库"
        )
    return parsed


def resolve_incremental_start(
    *,
    local_latest: str | None,
    bootstrap_lookback_days: int,
) -> tuple[str, bool]:
    """根据本地最新交易日，计算本次同步的起始日。

    返回 `(start_date, is_bootstrap)`：

    - 本地无数据 → `is_bootstrap=True`，起点为「`bootstrap_lookback_days` 个自然日前」；
    - 本地有数据 → `is_bootstrap=False`，起点为「`local_latest + 1` 个自然日」。

    为什么不直接用本地最新交易日 + 1：节假日 / 周末会让 `+1` 跳到非交易日，
    增量同步会因此「空跑一次」。而先算 `+1`，再交给数据源去对账，更稳。
    """
    local = parse_iso_date(local_latest)
    if local is None:
        lookback = max(1, bootstrap_lookback_days)
        start = date.today() - timedelta(days=lookback)
        return start.isoformat(), True
    start = local + timedelta(days=1)
    return start.isoformat(), False


# ---------------------------------------------------------------- record_sync


T = TypeVar("T")


def record_sync(
    *,
    database: Database,
    sync_type: str,
    source: str,
    run: callable,  # type: ignore[valid-type]
) -> SyncOutcome:
    """统一的「开 / 收」包装：

    1. 在 `sync_records` 插入一条 running；
    2. 调用 `run(conn)` 让上层在事务内做事实表写入；
    3. 收尾：把 records_count / status / error 写回 sync_records 与 sync_state。

    `run` 的契约：

    ```python
    def run(conn: DatabaseConnection) -> tuple[int, str | None, str | None, str | None]:
        # 返回 (records_count, latest_trade_date, error_code, error_message)
        # 任一字段为 None 表示「这次同步无最新日期可更新 / 没有错误」
    ```

    这个函数被 `sync_*` 模块共用，避免每类同步重复 bookkeeping 代码。
    """
    started_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
    database.initialize()
    with database.connect() as conn:
        rec_repo = SyncRecordRepository(conn)
        record_id = rec_repo.start(sync_type, source=source)

        error_code: str | None = None
        error_message: str | None = None
        records_count = 0
        latest_trade_date: str | None = None
        notes: str | None = None
        status = "success"

        try:
            with conn.transaction():
                records_count, latest_trade_date, error_code, error_message, notes = run(conn)
        except Exception as error:  # noqa: BLE001 — 顶层包住再分类
            error_message = str(error) or error.__class__.__name__
            error_code = error_code or "SYNC_UNEXPECTED_ERROR"
            status = "failed"
            logger.exception("同步 %s 失败：%s", sync_type, error)

        # 状态收尾（run 自己抛错时，状态由 except 决定）
        if status != "failed":
            if error_message:
                # run 内部选择把这次同步标记为 partial / failed
                if error_code and error_code.upper().startswith("RATE_LIMIT"):
                    status = "failed"
                else:
                    status = "partial"
            else:
                status = "success"

        finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")

        # 把 sync_records 收尾
        rec_repo.finish(
            record_id,
            status=status,
            records_count=records_count,
            error_code=error_code,
            error_message=error_message,
            metadata={"latest_trade_date": latest_trade_date} if latest_trade_date else None,
        )

        # 更新 sync_state（即便失败也写入 latest_trade_date = 当前本地最新，让下次增量可继续）
        SyncStateRepository(conn).upsert(
            [
                {
                    "data_type": sync_type,
                    "latest_trade_date": latest_trade_date,
                    "last_synced_at": finished_at,
                    "sync_status": _state_status_from_outcome(status),
                    "records_synced": int(records_count or 0),
                    "notes": notes,
                }
            ]
        )

        return SyncOutcome(
            sync_type=sync_type,
            status=status,
            records_count=int(records_count or 0),
            latest_trade_date=latest_trade_date,
            started_at=started_at,
            finished_at=finished_at,
            error_code=error_code,
            error_message=error_message,
            notes=notes,
        )


def _state_status_from_outcome(outcome_status: str) -> str:
    """sync_records.status → sync_state.sync_status。

    - success → success
    - partial → success（部分写入，但当前最新交易日已推进）
    - failed → failed
    """
    if outcome_status in ("success", "partial"):
        return "success"
    return "failed"


# ---------------------------------------------------------------- chunked


def chunked(items: Sequence[T], size: int) -> Iterable[list[T]]:
    """把列表切成 size 大小的小批。size <= 0 时整段返回。"""
    if size <= 0 or len(items) <= size:
        yield list(items)
        return
    for start in range(0, len(items), size):
        yield list(items[start : start + size])


def dumps_json(metadata: dict[str, Any] | None) -> str | None:
    if metadata is None:
        return None
    return json.dumps(metadata, ensure_ascii=False, sort_keys=True)
