"""同步服务公共基类。

只放**与具体数据源无关**的辅助逻辑：

1. `SyncOutcome` / `SyncReport`：让上层（CLI、API）能拿到结构化的同步结果；
2. `SyncStatus` 与两张映射表：把「同步视角的状态」翻成数据库/前端能接受的取值；
3. `record_sync`：把一次同步的开始/结束/失败统一写进 `sync_records` 与 `sync_state`；
4. `resolve_incremental_start` / `assert_not_future`：增量起点与未来日期校验；
5. `pending_trade_dates` / `advance_frontier`：**增量边界**与「连续水位」计算；
6. `chunked`：按批切片（Tushare 接口单次最多返回 6000 行，超出会被截断）。

为什么是函数而不是基类：每类同步的 Provider 都不一样（StockProvider / QuoteProvider /
FinancialProvider / ValuationProvider / MarketProvider），强行做 OOP 继承反而要
重复构造 5 个差异很大的子类。直接用自由函数 + `SyncOutcome` 数据类，结构更清晰。

状态语义（本模块最重要的一张表）：

| `SyncStatus` | 含义 | sync_records | sync_state |
| --- | --- | --- | --- |
| `success` | 本轮要同步的都成功了 | success | success |
| `partial` | 只成功了一部分 | partial | success |
| `waiting_for_source` | 交易日已到但**数据源尚未发布** | partial | waiting_for_source |
| `throttled` | 被限频，等待配额放行 | partial | waiting_for_source |
| `unavailable` | 永久不可用（无权限 / Token 失效） | failed | failed |
| `failed` | 其它硬失败 | failed | failed |
| `skipped` | 无需执行（已是最新 / 已知不可用而跳过） | success | success |

**关键不变式**：限频（`throttled`）与尚未发布（`waiting_for_source`）都**不算**
数据源故障 —— 它们既不会让 `SyncReport.ok` 变成 False，也不会把
`sync_state.sync_status` 写成 `failed`。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, TypeVar

from app._compat import StrEnum
from app.storage.connection import Database
from app.storage.repository import (
    SyncRecordRepository,
    SyncStateRepository,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- 状态


class SyncStatus(StrEnum):
    """同步结果的状态。

    与 `sync_records.status` / `sync_state.sync_status` 的合法取值是**两套**
    受限集合，映射见 `record_status_for` / `state_status_for`。
    """

    SUCCESS = "success"
    PARTIAL = "partial"
    #: 交易日已到，但数据源还没有这一天数据 —— 不许推进 latest_trade_date
    WAITING_FOR_SOURCE = "waiting_for_source"
    #: 被限频，等配额 —— **不是**数据源故障
    THROTTLED = "throttled"
    #: 永久不可用（接口无权限 / Token 失效）—— 重试无意义
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    #: 无需执行（本地已最新，或已知不可用而跳过）
    SKIPPED = "skipped"


#: `SyncStatus` → `sync_records.status`（受 SyncRecordRepository._VALID_STATUS 约束）
_RECORD_STATUS: dict[str, str] = {
    SyncStatus.SUCCESS: "success",
    SyncStatus.PARTIAL: "partial",
    SyncStatus.WAITING_FOR_SOURCE: "partial",
    SyncStatus.THROTTLED: "partial",
    SyncStatus.UNAVAILABLE: "failed",
    SyncStatus.FAILED: "failed",
    SyncStatus.SKIPPED: "success",
}

#: `SyncStatus` → `sync_state.sync_status`（受 SyncStateRepository._VALID_STATUS 约束）
_STATE_STATUS: dict[str, str] = {
    SyncStatus.SUCCESS: "success",
    SyncStatus.PARTIAL: "success",
    SyncStatus.WAITING_FOR_SOURCE: "waiting_for_source",
    SyncStatus.THROTTLED: "waiting_for_source",
    SyncStatus.UNAVAILABLE: "failed",
    SyncStatus.FAILED: "failed",
    SyncStatus.SKIPPED: "success",
}


def record_status_for(status: str) -> str:
    """同步视角的状态 → `sync_records.status`。"""
    return _RECORD_STATUS.get(str(status), "failed")


def state_status_for(status: str) -> str:
    """同步视角的状态 → `sync_state.sync_status`。"""
    return _STATE_STATUS.get(str(status), "failed")


def is_source_fault(status: str) -> bool:
    """该状态是否应被视为「数据源故障」。

    限频 / 尚未发布**不算** —— 这正是「不要因为限频就把整个同步判成故障」的落点。
    """
    return str(status) in (SyncStatus.FAILED, SyncStatus.UNAVAILABLE)


# ---------------------------------------------------------------- 数据类


@dataclass(frozen=True, slots=True)
class SyncOutcome:
    """单类同步的执行结果。"""

    sync_type: str
    status: str  # 取值见 `SyncStatus`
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

    @property
    def is_source_fault(self) -> bool:
        return is_source_fault(self.status)


@dataclass(slots=True)
class SyncReport:
    """一次完整同步（或一组同步）的总报告。"""

    outcomes: list[SyncOutcome] = field(default_factory=list)
    total_records: int = 0
    failed_count: int = 0
    unavailable_count: int = 0
    waiting_count: int = 0

    def add(self, outcome: SyncOutcome) -> None:
        self.outcomes.append(outcome)
        self.total_records += int(outcome.records_count or 0)
        if outcome.status == SyncStatus.FAILED:
            self.failed_count += 1
        elif outcome.status == SyncStatus.UNAVAILABLE:
            self.unavailable_count += 1
        elif outcome.status in (SyncStatus.WAITING_FOR_SOURCE, SyncStatus.THROTTLED):
            self.waiting_count += 1

    @property
    def ok(self) -> bool:
        """是否算「跑成功」。

        - `failed` → 不算；
        - `unavailable`（如接口无权限）**不**计入 failed：那是账号能力的
          长期缺失，不是本次运行出错。否则每天都会报同一个错，
          真正的故障反而被淹没；
        - `throttled` / `waiting_for_source` 也不算失败 —— 等下一轮即可。
        """
        return self.failed_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "total_records": self.total_records,
            "failed_count": self.failed_count,
            "unavailable_count": self.unavailable_count,
            "waiting_count": self.waiting_count,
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

    注意：日期驱动的同步（行情 / 每日指标 / 估值）**不再靠它决定要请求哪些天**。
    它们固定回看 `bootstrap_lookback_days` 再把「本地已有的日期」减掉
    （见 `pending_trade_dates`）—— 这样被限频打断留下的缺口才能补上。
    本函数保留给财务这类「按公告日区间拉一次」的场景。
    """
    local = parse_iso_date(local_latest)
    if local is None:
        lookback = max(1, bootstrap_lookback_days)
        start = date.today() - timedelta(days=lookback)
        return start.isoformat(), True
    start = local + timedelta(days=1)
    return start.isoformat(), False


def window_start_iso(
    lookback_days: int,
    *,
    today: date | None = None,
    resume_from: str | None = None,
) -> str:
    """日期驱动同步的固定回看窗口起点。

    始终回看固定天数（而不是「本地最新 + 1」），是为了让**缺口**可被补齐：
    bootstrap 被限频打断时，本地会出现「9-18 有、9-19 缺、9-20 有」这种分布，
    如果只从 `MAX+1` 往后拉，9-19 永远不会被同步。

    `resume_from` 是**兜底**：窗口会随今天一起往前滑，如果本地落后得太多
    （落后量 > `lookback_days`），老缺口会被滑出窗口、永远补不上。
    传入「本地最新 + 1」后，窗口起点取两者中更早的那个，保证缺口始终可达。
    例：`lookback_days=200`、本地停在 2026-03-09、今天是 2026-12-01 时，
    窗口起点是 2026-03-10 而不是 2026-05-15。
    """
    anchor = today or date.today()
    start = anchor - timedelta(days=max(1, lookback_days))
    resumed = parse_iso_date(resume_from) if resume_from else None
    if resumed is not None and resumed < start:
        return resumed.isoformat()
    return start.isoformat()


def next_day_iso(value: str | None) -> str | None:
    """`YYYY-MM-DD` 的次日；无法解析时返回 None。"""
    parsed = parse_iso_date(value)
    if parsed is None:
        return None
    return (parsed + timedelta(days=1)).isoformat()


def pending_trade_dates(
    *,
    window_dates: Sequence[str],
    present: Iterable[str],
    limit: int = 0,
) -> tuple[list[str], list[str]]:
    """算出本轮真正需要请求的交易日。

    返回 `(pending, deferred)`：

    - `pending`：窗口内**本地还没有**的交易日（升序，保证缺口从旧到新补）；
    - `deferred`：因为 `limit`（每轮请求上限）而推迟到下一轮的日期。

    **已经同步过的日期不会出现在 `pending` 里** —— 这就是「已经成功同步的
    数据不得重复请求」的落点。`limit <= 0` 表示不限制。
    """
    seen = set(present)
    missing = [day for day in window_dates if day not in seen]
    if limit and limit > 0 and len(missing) > limit:
        return missing[:limit], missing[limit:]
    return missing, []


def advance_frontier(
    *,
    local_latest: str | None,
    window_dates: Sequence[str],
    present: Iterable[str],
) -> str | None:
    """计算「水位」：本地已经同步到哪一天（只前移，不倒退）。

    规则（**只禁止「跳过缺失的最新日期」**，不会因为窗口里早就有的空洞而倒退）：

    - 从 `local_latest`（= 表里的 `MAX(trade_date)`）出发；
    - 按升序看窗口内更晚的交易日，**连续**有数据才继续前移；
    - 遇到第一个缺失的日期就停下 —— 所以「今天还没发布」时水位停在昨天。

    为什么要这一层而不是直接用 `MAX`：如果在同一轮里 D3 拉成功但 D2 失败，
    `MAX` 会跳到 D3，看起来像「已经同步到 D3」，而 D2 的空洞被藏了起来。
    这个水位会停在 D2 之前，让空洞显式化。

    与 `sync_state.latest_trade_date` / `build_data_status` 的关系：
    它反映的是**同一张表的 MAX 与前移判定**，所以和 `build_data_status`
    里按表取 `MAX` 的口径一致，不会出现两个数字互相打架。
    实际「要请求哪些天」由 `pending_trade_dates` 按窗口算 ——
    窗口内的空洞无论水位在哪，下一轮都会被补上。
    """
    ordered = list(window_dates)
    seen = set(present)

    frontier = local_latest
    if frontier is None:
        first = next((day for day in ordered if day in seen), None)
        if first is None:
            return None
        frontier = first

    for day in ordered:
        if day <= frontier:
            continue
        if day not in seen:
            break
        frontier = day
    return frontier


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
        status: str = SyncStatus.SUCCESS

        try:
            with conn.transaction():
                records_count, latest_trade_date, error_code, error_message, notes = run(conn)
        except Exception as error:  # noqa: BLE001 — 顶层包住再分类
            error_message = str(error) or error.__class__.__name__
            error_code = error_code or "SYNC_UNEXPECTED_ERROR"
            status = SyncStatus.FAILED
            logger.exception("同步 %s 失败：%s", sync_type, error)

        # 状态收尾（run 自己抛错时，状态由 except 决定）
        if status != SyncStatus.FAILED:
            # run 内部若带回 error_message，说明这次只成功了一部分
            status = SyncStatus.PARTIAL if error_message else SyncStatus.SUCCESS

        finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")

        # 把 sync_records 收尾（status 必须落在 sync_records 的合法集合里）
        rec_repo.finish(
            record_id,
            status=record_status_for(status),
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
                    "sync_status": state_status_for(status),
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
