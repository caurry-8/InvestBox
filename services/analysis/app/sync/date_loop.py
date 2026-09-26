"""日期驱动同步的公共「计划 + 状态机」。

`daily` / `daily_basic` / 估值 这三类同步的形状完全一样：

1. 算出**回看窗口**（固定回看 N 个自然日，而不是「本地最新 + 1」）；
2. 取窗口内的交易日历；
3. 把「本地已有的日期」减掉，得到本轮真正要请求的日期；
4. 逐日请求 → 写入 → 记录每一天的结局；
5. 汇总成 `SyncOutcome` 需要的 status / error_code / notes。

以前这三份逻辑各自复制了一遍，于是「限频怎么记」「空结果怎么记」三处不一致。
抽到一个地方之后，状态机只有一份实现，三处行为天然一致。

三条硬约束（都落在这里）：

- **不重复请求**：已经在本地的日期不进 `pending`（见 `pending_trade_dates`）；
- **不推进水位**：数据尚未发布时 `latest_trade_date` 停在连续水位上
  （见 `advance_frontier`），绝不用「今天」占位；
- **限频不是数据源故障**：限频时立刻停手并记 `throttled`，下轮再补。

还有一条关于**交易日历**的硬约束（见 `fetch_window_trade_dates`）：

- **不猜交易日**：`trade_cal` 拿不到时**不许**回退到「自然日 − 周末」。
  交易日历的真实窗口实测出现过「1 次/分钟」与「1 次/小时」两种报文
  （2026-09-26 连续两次 sync 实测），按更严的算在轮内重试必然还是超限，
  所以**不重试**、直接抛 `TradeCalendarUnavailable` 明确失败 ——
  猜出来的日历会把法定节假日当成交易日去请求，白耗配额并把 `daily_quote`
  误标成 `waiting_for_source`。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from app.sync.base import (
    SyncStatus,
    advance_frontier,
    pending_trade_dates,
    window_start_iso,
)
from app.sync.datasource import (
    SINGLE_ATTEMPT,
    TushareBulkClient,
    TushareBulkFetchError,
    fetch_with_retry,
)
from app.sync.errors import TushareErrorKind, error_code_for

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- 交易日历

#: 交易日历不可用时落库的 `error_code`。
#: 与 `TUSHARE_*` 前缀保持一致，便于在 `sync_records` 里一眼定位。
TRADE_CAL_UNAVAILABLE_CODE = "TUSHARE_TRADE_CAL_UNAVAILABLE"


class TradeCalendarUnavailable(RuntimeError):
    """交易日历（`trade_cal`）不可用。

    **宁可本轮不同步，也不猜交易日。** 早期实现在 `trade_cal` 失败时静默回退到
    「自然日 − 周末」，于是法定节假日被当成交易日去请求 ——
    既白耗配额，又让 `daily_quote` 因为「节假日必然 0 行」被标成
    `waiting_for_source`（假告警，数据其实齐全）。
    见 `experiments/acceptance_2026-09-25/REPORT.md` 问题 1。
    """

    code = TRADE_CAL_UNAVAILABLE_CODE


async def fetch_window_trade_dates(
    bulk: TushareBulkClient,
    *,
    start: str,
    end: str,
) -> list[str]:
    """取 `[start, end]` 内的交易日（升序），过滤掉区间外的日期。

    失败语义（**刻意没有兜底日历**）：

    - 撞限频 → **不在本轮内重试**，直接抛 `TradeCalendarUnavailable`（带原始报文）。
      依据：`trade_cal` 的真实报文出现过两种窗口 ——
      `频率超限(1次/分钟)` 与 `频率超限(1次/小时)`（2026-09-26 连续两次 sync 实测，
      见 `experiments/fix_verify_2026-09-26/`）。按更严的「1 次/小时」算，
      等 60s 再重试**必然还是超限**，只会白等 2 分钟并多打 2 次请求
      （与 `daily_basic` 用 `SINGLE_ATTEMPT` 的理由完全一致）。
      下一次定时 sync（≥1 小时后）自然能拿到。
    - 因此**绝不**用「自然日 − 周末」伪造交易日。
    """
    try:
        days = await fetch_with_retry(
            lambda: bulk.fetch_trade_calendar(start_date=start, end_date=end),
            # 小时级窗口内重试没有意义：白等 + 白打请求
            max_attempts=SINGLE_ATTEMPT,
            # 复用 bulk 注入的 sleep（测试用假 sleep，生产用 asyncio.sleep），
            # 否则节流等待会在测试里真的睡满 60 秒。
            sleep=bulk.sleep,
        )
    except TushareBulkFetchError as error:
        logger.error("trade_cal 拉取失败，拒绝用「自然日 − 周末」猜交易日：%s", error)
        raise TradeCalendarUnavailable(f"交易日历（trade_cal）不可用：{error}") from error
    return [day for day in days if start <= day <= end]


# ---------------------------------------------------------------- 计划


@dataclass(frozen=True, slots=True)
class TradeDatePlan:
    """本轮的取数计划。"""

    start: str
    end: str
    local_latest: str | None
    #: 窗口内的全部交易日（升序）
    window_dates: list[str]
    #: 本地已有的交易日
    present: frozenset[str]
    #: 本轮要请求的交易日（升序）
    pending: list[str]
    #: 因每轮请求上限而推迟到下一轮的交易日
    deferred: list[str]

    @property
    def is_up_to_date(self) -> bool:
        return not self.pending


def build_plan(
    *,
    lookback_days: int,
    present: frozenset[str],
    window_dates: list[str],
    limit: int = 0,
    today: date | None = None,
    local_latest: str | None = None,
    window_start: str | None = None,
) -> TradeDatePlan:
    """组装取数计划。

    `local_latest` 用于对外汇报水位；不传时退化为「窗口内已有日期的最大值」。
    `window_start` 由调用方算好（可能因为「本地落后太多」而早于固定回看窗口），
    不传则按 `lookback_days` 推导。
    """
    anchor = today or date.today()
    end = anchor.isoformat()
    start = window_start or window_start_iso(lookback_days, today=anchor)
    if local_latest is None:
        local_latest = max(present) if present else None
    pending, deferred = pending_trade_dates(
        window_dates=window_dates,
        present=present,
        limit=limit,
    )
    return TradeDatePlan(
        start=start,
        end=end,
        local_latest=local_latest,
        window_dates=list(window_dates),
        present=present,
        pending=pending,
        deferred=deferred,
    )


# ---------------------------------------------------------------- 结果


@dataclass(frozen=True, slots=True)
class DateSyncResolution:
    """状态机给出的最终结论。"""

    status: str
    error_code: str | None
    error_message: str | None
    notes: str


@dataclass(slots=True)
class DateSyncRun:
    """逐日同步的状态累积器。

    调用方只负责「拿到数据 / 拿不到数据」，怎么归类由本类负责。
    """

    plan: TradeDatePlan
    synced: set[str] = field(default_factory=set)
    records: int = 0
    not_published: list[str] = field(default_factory=list)
    rate_limited: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    permission_denied: str | None = None
    empty_pages: list[str] = field(default_factory=list)

    # ---------------------------------------------------------- 记录

    def record_success(self, trade_date: str, records: int) -> None:
        self.synced.add(trade_date)
        self.records += max(0, records)

    def record_not_published(self, trade_date: str) -> None:
        """交易日已到但数据源返回 0 行 → **尚未发布**，不许推进水位。"""
        self.not_published.append(trade_date)

    def record_rate_limited(self, trade_date: str, error: BaseException) -> None:
        self.rate_limited.append(trade_date)
        logger.warning("Tushare 限频，停止本轮（%s）：%s", trade_date, error)

    def record_permission_denied(self, error: BaseException) -> None:
        self.permission_denied = str(error)
        logger.error("Tushare 接口无权限，停止本轮：%s", error)

    def record_failure(self, trade_date: str, error: BaseException) -> None:
        self.failures.append(f"{trade_date}: {error}")

    def record_error(self, trade_date: str, error: BaseException) -> None:
        """按错误分类自动分流 —— 调用方通常只需要调这一个。"""
        kind = getattr(error, "kind", None)
        if kind is TushareErrorKind.RATE_LIMITED:
            self.record_rate_limited(trade_date, error)
        elif kind is TushareErrorKind.NO_PERMISSION:
            self.record_permission_denied(error)
        else:
            self.record_failure(trade_date, error)

    # ---------------------------------------------------------- 判断

    @property
    def should_stop(self) -> bool:
        """限频 / 无权限时立刻停手：继续打只会更糟，也会污染「数据源故障」的判定。"""
        return bool(self.rate_limited) or self.permission_denied is not None

    @property
    def all_present(self) -> set[str]:
        """本地已有 + 本轮成功的全部交易日。"""
        return set(self.plan.present) | self.synced

    def frontier(self) -> str | None:
        """连续水位 —— 只有连着覆盖到的那一天才算数。"""
        return advance_frontier(
            local_latest=self.plan.local_latest,
            window_dates=self.plan.window_dates,
            present=self.all_present,
        )

    # ---------------------------------------------------------- 结论

    def resolve(self) -> DateSyncResolution:
        notes = self._build_notes()

        if self.permission_denied is not None:
            return DateSyncResolution(
                status=SyncStatus.UNAVAILABLE,
                error_code=error_code_for(TushareErrorKind.NO_PERMISSION),
                error_message=self.permission_denied,
                notes=notes,
            )

        if self.rate_limited:
            return DateSyncResolution(
                status=SyncStatus.THROTTLED,
                error_code=error_code_for(TushareErrorKind.RATE_LIMITED),
                error_message=(
                    f"{len(self.rate_limited)} 个交易日因 Tushare 限频未能同步，"
                    "将在下一轮继续（不是数据源故障）"
                ),
                notes=notes,
            )

        if self.failures:
            # 有真失败：写入过数据 → partial；颗粒无收 → failed
            if self.records > 0:
                return DateSyncResolution(
                    status=SyncStatus.PARTIAL,
                    error_code="TUSHARE_BULK_PARTIAL",
                    error_message=f"{len(self.failures)} 个交易日拉取失败",
                    notes=notes,
                )
            return DateSyncResolution(
                status=SyncStatus.FAILED,
                error_code="TUSHARE_BULK_FAILED",
                error_message=f"{len(self.failures)} 个交易日拉取失败，且本轮无任何数据写入",
                notes=notes,
            )

        if self.not_published:
            return DateSyncResolution(
                status=SyncStatus.WAITING_FOR_SOURCE,
                error_code=error_code_for(TushareErrorKind.NOT_PUBLISHED),
                error_message=(
                    f"{len(self.not_published)} 个交易日的数据源尚未发布"
                    f"（最近：{self.not_published[-1]}）"
                ),
                notes=notes,
            )

        if self.plan.deferred:
            return DateSyncResolution(
                status=SyncStatus.PARTIAL,
                error_code=None,
                error_message=None,
                notes=notes,
            )

        return DateSyncResolution(
            status=SyncStatus.SUCCESS,
            error_code=None,
            error_message=None,
            notes=notes,
        )

    # ---------------------------------------------------------- 备注

    def _build_notes(self) -> str:
        parts: list[str] = [
            f"窗口 {self.plan.start}..{self.plan.end}",
            f"待同步 {len(self.plan.pending)} 天",
            f"本轮成功 {len(self.synced)} 天",
        ]
        if self.plan.present:
            parts.append(f"本地已有 {len(self.plan.present)} 天（未重复请求）")
        if self.plan.deferred:
            parts.append(f"因每轮上限推迟 {len(self.plan.deferred)} 天到下一轮")
        if self.not_published:
            parts.append(f"尚未发布 {len(self.not_published)} 天（{self.not_published[0]}…）")
        if self.rate_limited:
            parts.append(f"限频中断 {len(self.rate_limited)} 天（{self.rate_limited[0]}）")
        if self.failures:
            parts.append("失败明细：" + "；".join(self.failures[:3]))
        return "；".join(parts)


__all__ = [
    "TRADE_CAL_UNAVAILABLE_CODE",
    "DateSyncResolution",
    "DateSyncRun",
    "TradeCalendarUnavailable",
    "TradeDatePlan",
    "build_plan",
    "fetch_window_trade_dates",
]
