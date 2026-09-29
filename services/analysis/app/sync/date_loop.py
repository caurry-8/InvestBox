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
  所以**不重试**、直接抛 `TradeCalendarUnavailable`。
  猜出来的日历会把法定节假日当成交易日去请求，白耗配额并把 `daily_quote`
  误标成 `waiting_for_source`。

**但是**「不猜交易日」不等于「就此放弃 daily」（见 `fallback_candidate_dates`）：

`trade_cal` 只是一种**辅助**数据源，它不可用不应该让当日行情永远进不来。
真正的判据是 `daily` 自己的返回 —— 有数据的那一天就是交易日。
所以 `trade_cal` 失败时改走一条**不依赖任何日历**的路：

1. 只看「本地最新行情日期之后 → 今天」这一段**自然日**（最多 10 天，不无限回溯）；
2. 逐日请求 `daily`；
3. **返回有行** → 这一天确实开市且有数据 → 正常写入（幂等 upsert）；
4. **返回 0 行** → 不写任何东西，**继续检查后面的日期**
   （中间某天没数据绝不中止：周日没数据、周一有数据是常态）；
5. 全程没有任何「今天是交易日」的假设，也没有任何手写日期。

周末与法定节假日因此**天然被排除**：它们只会返回 0 行，不会产生任何写入。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.sync.base import (
    SyncStatus,
    advance_frontier,
    parse_iso_date,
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
    """本轮的取数计划。

    `window_dates` 是**要探测的日期**，两种来源都装得下：

    - `trade_cal` 可用 → 交易日历给出的**交易日**；
    - `trade_cal` 不可用 → `fallback_candidate_dates` 给出的**自然日候选**
      （此时哪些是真交易日**由 `daily` 的返回决定**）。
    """

    start: str
    end: str
    local_latest: str | None
    #: 窗口内要探测的日期（升序）
    window_dates: list[str]
    #: 本地已有的日期
    present: frozenset[str]
    #: 本轮要请求的日期（升序）
    pending: list[str]
    #: 因每轮请求上限而推迟到下一轮的日期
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


# ---------------------------------------------------------------- 自然日回退

#: `trade_cal` 不可用时要探测的自然日上限。
#:
#: 10 天足够覆盖「周末 + 小长假」的最坏情况，又不会浪费 `daily` 配额
#: （`daily` 是 45 次/分钟，10 次探测远在窗口内）。**绝不无限回溯** ——
#: 真正的历史缺口由 `trade_cal` 主路径的「固定回看窗口」负责，
#: 回退路径只解决「最近几天能不能进来」。
DEFAULT_FALLBACK_WINDOW_DAYS = 10


def fallback_candidate_dates(
    *,
    local_latest: str | None,
    today: date | None = None,
    window_days: int = DEFAULT_FALLBACK_WINDOW_DAYS,
) -> list[str]:
    """`trade_cal` 不可用时的**自然日**候选窗口（升序，左闭右闭）。

    窗口 = `[max(本地最新 + 1, 今天 − (window_days − 1)), 今天]`：

    - 起点优先从「本地最新行情日期之后」开始 —— 已经同步过的日期不会再请求
      （与 `pending_trade_dates` 的减集合同一语义，只是这里已经先裁掉了
      `local_latest` 及更早的日期）；
    - 但若本地落后超过 `window_days`，起点回到「最近 `window_days` 个自然日」，
      避免一次探测几十天；
    - 本地一条行情都没有（冷启动）→ 起点就是「最近 `window_days` 个自然日」。

    **这个函数只产出「候选」**，不声称任何一天是交易日。
    哪一天真的有行情，由 `daily` 的返回决定（见模块说明）。
    """
    anchor = today or date.today()
    span = max(1, window_days)
    earliest = anchor - timedelta(days=span - 1)

    resume = parse_iso_date(local_latest)
    if resume is not None:
        next_day = resume + timedelta(days=1)
        if next_day > earliest:
            earliest = next_day

    if earliest > anchor:
        return []
    days = (anchor - earliest).days + 1
    return [(earliest + timedelta(days=offset)).isoformat() for offset in range(days)]


def build_fallback_plan(
    *,
    candidates: list[str],
    present: frozenset[str],
    local_latest: str | None,
    today: date | None = None,
    limit: int = 0,
) -> TradeDatePlan:
    """把自然日候选组装成取数计划（形状与 `build_plan` 完全一致）。

    已经在本地的候选日期（例如上周已经同步过的交易日）不进 `pending` ——
    回退路径同样**不重复请求**。
    """
    anchor = today or date.today()
    pending, deferred = pending_trade_dates(
        window_dates=candidates,
        present=present,
        limit=limit,
    )
    return TradeDatePlan(
        start=candidates[0] if candidates else anchor.isoformat(),
        end=candidates[-1] if candidates else anchor.isoformat(),
        local_latest=local_latest,
        window_dates=list(candidates),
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

    `fallback=True` 表示本轮走的是「`trade_cal` 不可用 → 按自然日逐日探测
    `daily`」那条路。两处行为因此不同，都写在方法里：

    - `frontier()`：候选是**自然日**，用「连续水位」会立刻卡在第一个周末上，
      所以直接取实际最大日期（与 `latest_only` / `build_data_status` 同口径）；
    - `resolve()`：0 行的候选日期只是「没数据」，**不是**「数据源未发布」的
      强断言，所以只要本轮真的写进了数据就不降级成 `waiting_for_source`；
      一天都没写进去才报 `waiting_for_source`（既可能是非交易日，
      也可能是尚未发布 —— 无日历可依赖时这两种情形本来就无法区分）。
    """

    plan: TradeDatePlan
    #: 是否走「无交易日历」的回退路径（见类说明）
    fallback: bool = False
    synced: set[str] = field(default_factory=set)
    records: int = 0
    not_published: list[str] = field(default_factory=list)
    rate_limited: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    permission_denied: str | None = None
    empty_pages: list[str] = field(default_factory=list)
    #: 额外写进 notes 的说明（例如「交易日历不可用，已回退」）
    extra_notes: list[str] = field(default_factory=list)

    # ---------------------------------------------------------- 记录

    def add_note(self, text: str) -> None:
        if text:
            self.extra_notes.append(text)

    def record_success(self, trade_date: str, records: int) -> None:
        self.synced.add(trade_date)
        self.records += max(0, records)

    def record_not_published(self, trade_date: str) -> None:
        """交易日已到但数据源返回 0 行 → **尚未发布**，不许推进水位。

        回退路径下这一天也可能是**非交易日**（周末 / 节假日）——
        两种情况都不写数据，所以归类一致；区别只写在 notes 的措辞里。
        """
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
        """水位（本地已经同步到哪一天）。

        - 主路径（`trade_cal`）：**连续水位** —— 只有连着覆盖到的那一天才算数，
          同一轮里 D3 成功而 D2 失败时水位停在 D2 之前，让空洞显式化；
        - 回退路径：候选是**自然日**，连续水位会立刻卡在第一个周末上
          （周末永远不会有行情），所以直接取实际最大日期 ——
          与 `latest_only` 以及 `build_data_status` 按表取 `MAX` 的口径一致。
        """
        if self.fallback:
            present = self.all_present
            return max(present) if present else self.plan.local_latest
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

        if self.not_published and not (self.fallback and self.synced):
            # 主路径：交易日返回 0 行 → 确定是「数据源尚未发布」。
            # 回退路径：只要本轮**真的写进了数据**，0 行的候选日就只是
            # 「非交易日 / 这一天没有数据」，不能因此把已经成功的同步
            # 降级成 waiting_for_source（否则周末加一天数据会让状态自相矛盾）。
            return DateSyncResolution(
                status=SyncStatus.WAITING_FOR_SOURCE,
                error_code=error_code_for(TushareErrorKind.NOT_PUBLISHED),
                error_message=self._not_published_message(),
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

    def _not_published_message(self) -> str:
        latest = self.not_published[-1]
        if self.fallback:
            return (
                f"回退探测的 {len(self.not_published)} 个自然日候选都没有行情数据"
                f"（最近：{latest}）—— 无交易日历可依赖时，「非交易日」与"
                "「数据源尚未发布」无法区分，本轮不写入任何数据"
            )
        return f"{len(self.not_published)} 个交易日的数据源尚未发布（最近：{latest}）"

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
            label = "候选日无数据" if self.fallback else "尚未发布"
            parts.append(f"{label} {len(self.not_published)} 天（{self.not_published[0]}…）")
        if self.rate_limited:
            parts.append(f"限频中断 {len(self.rate_limited)} 天（{self.rate_limited[0]}）")
        if self.failures:
            parts.append("失败明细：" + "；".join(self.failures[:3]))
        parts.extend(self.extra_notes)
        return "；".join(parts)


__all__ = [
    "DEFAULT_FALLBACK_WINDOW_DAYS",
    "TRADE_CAL_UNAVAILABLE_CODE",
    "DateSyncResolution",
    "DateSyncRun",
    "TradeCalendarUnavailable",
    "TradeDatePlan",
    "build_fallback_plan",
    "build_plan",
    "fallback_candidate_dates",
    "fetch_window_trade_dates",
]
