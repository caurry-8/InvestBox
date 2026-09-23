"""「只同步最新交易日」策略（121 积分低成本模式）。

与 `app.sync.date_loop` 的「固定回看窗口 + 缺口补齐」是**两种并列策略**，
不是替换关系：

| 策略 | 谁在用 | 单轮请求量 | 目标 |
| --- | --- | --- | --- |
| 缺口补齐（`date_loop`） | `daily_quote` | 窗口内所有缺失交易日 | 历史序列完整 |
| 最新优先（本模块） | `daily_basic` / `valuation` | **最多 1 个交易日** | 最新交易日可筛 |

为什么 `daily_basic` 要单独一套：121 积分账号下的真实配额是 **1 次/小时**
（实测 40203 原文：`访问接口(daily_basic)频率超限(1次/小时)`）。
补齐 138 个交易日的缺口需要 138 小时 ≈ 5.8 天连续每小时请求一次 ——
而产品核心是「最新交易日全 A 股筛选」，不是历史回补 / 回测。
所以放弃补历史缺口，把每天仅有的一两次配额全部花在最新交易日上。

四条硬约束（都落在这里）：

1. **只请求最新交易日** —— 绝不为了补历史缺口去请求旧日期；
2. **最新交易日已存在 → 一个请求都不发**；
3. **最新数据尚未发布 → `waiting_for_source`**：不推进最新日期、不造当天数据、
   也不回头补旧日期，等下一次 sync 重新检查；
4. **限频 → `throttled`**（映射到 `waiting_for_source`），**不是**数据源故障。

「最新交易日」怎么确定：**以 `daily_quotes` 的实际可用日期为准**。

理由：`daily` 在同一个 sync 里先跑（见 `app.sync.orchestrator` 的调用顺序），
且配额宽松（45 次/分钟），所以 `daily_quotes.MAX(trade_date)` 就是
「市场已经开过、且数据已经发布」的那一天。用它当目标有三重好处：

- 不需要为了确定目标额外打一次 `trade_cal`（121 积分下每次请求都要省）；
- 不会把系统「今天」当成交易日 —— 周末 / 节假日自动被排除；
- **不可能**指向未来日期（行情表里不可能有未来行，写入侧另有
  `assert_not_future` 把关）。

只有在本地完全没有行情日期可用（冷启动）时，才退一步去问交易日历。

注意：本模块**不**删除、不替换 `date_loop` 的缺口补齐能力 ——
`daily_quote` 仍然按窗口补齐缺口，`DailyBasicSync(latest_only=False)`
也仍然走老路径。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from app.sync.base import SyncStatus
from app.sync.date_loop import DateSyncResolution
from app.sync.errors import TushareErrorKind, error_code_for

logger = logging.getLogger(__name__)

#: 目标的来源（写进 notes，便于运维一眼看出「最新交易日」是怎么定的）
SOURCE_DAILY_QUOTES = "daily_quotes"
SOURCE_TRADE_CAL = "trade_cal"
#: 目标来自**上游表**（例如 valuation 跟随本地 daily_basic）——
#: 这种情况下不额外请求 Tushare。
SOURCE_UPSTREAM = "upstream"
SOURCE_NONE = "none"

_SOURCE_LABELS = {
    SOURCE_DAILY_QUOTES: "本地 daily_quotes 最新交易日",
    SOURCE_TRADE_CAL: "交易日历（本地无行情时可用的最后一天）",
    SOURCE_UPSTREAM: "上游表最新交易日（本地派生，不请求 Tushare）",
    SOURCE_NONE: "无法确定",
}


# ---------------------------------------------------------------- 目标


def resolve_latest_target(
    *,
    quote_latest: str | None,
    calendar_dates: Sequence[str] = (),
    today: date | None = None,
) -> tuple[str | None, str]:
    """确定「最新可用交易日」。

    优先用 `daily_quotes` 的实际可用日期；只有在它不可用时才看交易日历。
    返回 `(target, source)`，`target` 为 None 表示无法确定。

    - 候选一律先过滤掉**晚于今天**的日期 —— 绝不请求未来交易日；
    - `calendar_dates` 由调用方按需提供（冷启动才去拉），
      所以正常路径下本函数是**纯函数、零请求**。
    """
    anchor = (today or date.today()).isoformat()

    if quote_latest and quote_latest <= anchor:
        # 行情表里的日期一定是「已开过且有数据」的交易日 —— 直接采信
        return quote_latest, SOURCE_DAILY_QUOTES

    usable = [day for day in calendar_dates if day <= anchor]
    if usable:
        return max(usable), SOURCE_TRADE_CAL
    return None, SOURCE_NONE


# ---------------------------------------------------------------- 计划


@dataclass(frozen=True, slots=True)
class LatestDatePlan:
    """本轮的取数计划：**最多一个**目标交易日。"""

    #: 目标交易日（要请求的那一天），None = 无法确定
    target: str | None
    #: 目标是怎么来的（`SOURCE_*`）
    source: str
    #: 本地该表的 `MAX(trade_date)`
    local_latest: str | None
    #: 最新交易日是否已经有数据（不需要请求）
    already_present: bool
    #: 「不需要请求」的原因（写进 notes）
    present_reason: str | None = None

    @property
    def is_up_to_date(self) -> bool:
        """无需请求 Tushare 即可收工。"""
        return self.target is None or self.already_present

    @property
    def source_label(self) -> str:
        return _SOURCE_LABELS.get(self.source, self.source)


def build_latest_plan(
    *,
    target: str | None,
    source: str,
    local_latest: str | None,
    target_exists: bool = False,
) -> LatestDatePlan:
    """组装 latest-only 取数计划。

    「不需要请求」有两种情况，都记在 `present_reason` 里以便区分：

    1. 目标日期**已经有数据** → 「最新交易日已同步」；
    2. 目标日期**不晚于本地最新**（表里已经有更新的日期）→ 没有更新的可拿。
    """
    if target is None:
        return LatestDatePlan(
            target=None,
            source=source,
            local_latest=local_latest,
            already_present=False,
            present_reason=None,
        )

    if target_exists:
        return LatestDatePlan(
            target=target,
            source=source,
            local_latest=local_latest,
            already_present=True,
            present_reason=f"最新交易日 {target} 已在本地，未请求 Tushare",
        )

    if local_latest is not None and target <= local_latest:
        return LatestDatePlan(
            target=target,
            source=source,
            local_latest=local_latest,
            already_present=True,
            present_reason=(
                f"最新可用交易日 {target} 不晚于本地最新 {local_latest}，没有更新的交易日可拿"
            ),
        )

    return LatestDatePlan(
        target=target,
        source=source,
        local_latest=local_latest,
        already_present=False,
        present_reason=None,
    )


# ---------------------------------------------------------------- 状态机


@dataclass(slots=True)
class LatestDateRun:
    """latest-only 同步的状态累积器（与 `DateSyncRun` 同构，但只针对一天）。

    调用方只负责「拿到数据 / 拿不到数据」，怎么归类由本类负责。
    """

    plan: LatestDatePlan
    records: int = 0
    synced: bool = False
    not_published: bool = False
    rate_limited: str | None = None
    permission_denied: str | None = None
    failure: str | None = None
    extra_notes: list[str] = field(default_factory=list)

    # ---------------------------------------------------------- 记录

    def record_success(self, records: int) -> None:
        self.synced = True
        self.records += max(0, records)

    def record_not_published(self) -> None:
        """交易日已到但数据源返回 0 行 → **尚未发布**，不许推进最新日期。"""
        self.not_published = True

    def record_rate_limited(self, error: BaseException) -> None:
        self.rate_limited = str(error)
        logger.warning("Tushare 限频，本轮停止（latest-only）：%s", error)

    def record_permission_denied(self, error: BaseException) -> None:
        self.permission_denied = str(error)
        logger.error("Tushare 接口无权限：%s", error)

    def record_failure(self, error: BaseException) -> None:
        self.failure = str(error)

    def record_error(self, error: BaseException) -> None:
        """按错误分类自动分流 —— 调用方只需要调这一个。"""
        kind = getattr(error, "kind", None)
        if kind is TushareErrorKind.RATE_LIMITED:
            self.record_rate_limited(error)
        elif kind is TushareErrorKind.NO_PERMISSION:
            self.record_permission_denied(error)
        else:
            self.record_failure(error)

    def add_note(self, text: str) -> None:
        if text:
            self.extra_notes.append(text)

    # ---------------------------------------------------------- 判断

    @property
    def should_stop(self) -> bool:
        """限频 / 无权限时立刻停手 —— 继续打只会更糟，也会污染「数据源故障」判定。"""
        return bool(self.rate_limited) or self.permission_denied is not None

    def latest_trade_date(self) -> str | None:
        """对外汇报的水位。

        latest-only 下「本地最新」就是该表的 `MAX(trade_date)`——
        与 `build_data_status` 按表取 MAX 的口径**完全一致**，
        不会出现两个数字互相打架。历史缺口（如 2026-03-09 → 2026-09-24）
        是**允许存在**的，所以这里刻意不用「连续水位」。
        """
        if self.synced and self.plan.target:
            return self.plan.target
        return self.plan.local_latest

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
                    "目标交易日因 Tushare 限频未能同步，等下一个小时窗口重试"
                    "（121 积分下 daily_basic 为 1 次/小时，不是数据源故障）"
                ),
                notes=notes,
            )

        if self.failure:
            return DateSyncResolution(
                status=SyncStatus.FAILED,
                error_code="TUSHARE_BULK_FAILED",
                error_message=self.failure,
                notes=notes,
            )

        if self.not_published:
            return DateSyncResolution(
                status=SyncStatus.WAITING_FOR_SOURCE,
                error_code=error_code_for(TushareErrorKind.NOT_PUBLISHED),
                error_message=(
                    f"目标交易日 {self.plan.target} 的数据源尚未发布（返回 0 行），"
                    "保持 waiting_for_source，等下一次 sync 重新检查"
                ),
                notes=notes,
            )

        if self.plan.target is None:
            return DateSyncResolution(
                status=SyncStatus.SKIPPED,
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
        plan = self.plan
        if plan.target is None:
            parts = [
                "latest-only 模式（不补历史缺口）",
                "目标交易日：无法确定（本地无行情日期、交易日历也没有可用交易日）",
                "本轮不请求 Tushare",
                f"本地最新：{plan.local_latest or '（空）'}",
            ]
        else:
            parts = [
                "latest-only 模式（不补历史缺口）",
                f"目标交易日 {plan.target}（来源：{plan.source_label}）",
            ]
            if plan.already_present:
                parts.append(plan.present_reason or "本地已存在，未请求 Tushare")
            if self.synced:
                parts.append(f"本轮已写入 {self.records} 行")
            if self.not_published:
                parts.append("数据源尚未发布，保持 waiting_for_source，不回头补历史缺口")
            if plan.local_latest and plan.local_latest != plan.target:
                parts.append(f"本地最新：{plan.local_latest}（历史缺口保留，不主动回补）")
        if self.rate_limited:
            parts.append("处于限频窗口，等下一个小时窗口，不重试、不补历史")
        if self.permission_denied:
            parts.append("接口无权限，重试无意义")
        if self.failure:
            parts.append(f"失败：{self.failure}")
        parts.extend(self.extra_notes)
        return "；".join(parts)


__all__ = [
    "SOURCE_DAILY_QUOTES",
    "SOURCE_NONE",
    "SOURCE_TRADE_CAL",
    "SOURCE_UPSTREAM",
    "LatestDatePlan",
    "LatestDateRun",
    "build_latest_plan",
    "resolve_latest_target",
]
