"""同步编排：串联 6 类同步，提供 bootstrap / incremental / sync_one 入口。

入口语义：

- `bootstrap_all()`：**首次运行** —— 拉 universe + 历史行情 + daily_basic +
  financials + valuation + technical。受 Tushare 限频约束，
  单轮只处理有限个交易日（见 `sync_daily_max_dates_per_run` /
  `sync_daily_basic_max_dates_per_run`），剩下的下一轮继续；
- `incremental_sync()`：**日常运行** —— 只处理窗口内「本地还没有」的交易日；
  已经同步过的日期不会重复请求；
- `sync_one(name)`：**单类同步**，便于运维手动触发或排查。
  永远真的去试（不做「已知无权限就跳过」，人为意图优先）。

调用顺序（bootstrap / incremental 都按这个跑）：

1. universe（必须先有 stocks，否则后续 sync 找不到 ts_code 对应关系）
2. daily_quote
3. daily_basic
4. financial
5. valuation（依赖 daily_basic）
6. technical（依赖 daily_quote）

注意：每类同步**独立** `sync_records` 行 + `sync_state` 行，单类失败不影响其他类。
另一个重要约定：**限频 / 数据未发布都不算数据源故障** ——
`SyncReport.ok` 只被真正的 `failed` 影响（见 `app.sync.base`）。

关于「不要每次都请求」：

- **universe**：`stock_basic` 在 121 积分下限制 **1 次/小时**。
  本地 `stocks` 非空时，普通 `sync` 直接跳过（记 `skipped` + `success`），
  只有 `bootstrap`、显式 `sync --type=universe`、
  或 `SYNC_UNIVERSE_REFRESH=true` 才真的请求。
  曾经每次 sync 都请求，导致第二次必然撞 40203 并把完好的股票池标成 failed。
- **daily_basic（121 积分低成本模式）**：实测配额是 **1 次/小时**，
  所以默认走 `latest_only` 策略（`SYNC_DAILY_BASIC_LATEST_ONLY=true`）：
  **只同步最新可用交易日**，一次 sync 最多 1 个日期，
  绝不为了补历史缺口去请求 2026-03-10 之类的旧日期。
  最新交易日已在本地 → 0 次请求；尚未发布 → `waiting_for_source`；
  限频 → `throttled`（映射 `waiting_for_source`）。
  历史缺口（例如 `2026-03-09 → 最新交易日`）是**允许存在**的，
  已有历史数据不会被删除。
  想回到「缺口补齐」就设 `SYNC_DAILY_BASIC_LATEST_ONLY=false`
  （`app.sync.date_loop` 的通用能力一直保留，`daily_quote` 仍在用）。
- **valuation**：只从本地 `daily_basic` 派生（跟随 `latest_only`），
  **不为了估值单独请求 Tushare**。
- **daily_quote**：不受影响 —— 仍然按窗口做增量 + 缺口修复。
- **无权限接口**：
  - 进程内 —— `TushareBulkClient` 撞到一次 40203-无权限后就登记，
    之后同一进程内一个请求都不再发（`app.sync.errors.UNAUTHORIZED_APIS`）；
  - 跨进程 —— `_run_sequence` 先看 `sync_records` 里该类型的上一次结论，
    若为 `TUSHARE_NO_PERMISSION`，本轮直接跳过并发一条审计记录，连一次请求都不发
    （可用 `SYNC_SKIP_KNOWN_DENIED=false` 关掉）；
    `bootstrap` 的上一次结论为无权限时，同样直接跳过。
    显式 `sync --type=X` 不受这条约束（人为意图优先）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.config import Settings, get_settings
from app.datasource.tushare import TushareProvider
from app.storage.connection import Database
from app.storage.repository import SyncRecordRepository
from app.sync.base import SyncOutcome, SyncReport, SyncStatus, record_status_for
from app.sync.datasource import TushareBulkClient
from app.sync.errors import UNAUTHORIZED_APIS, TushareErrorKind, error_code_for
from app.sync.ratelimit import UNLIMITED, RateLimitPolicy
from app.sync.sync_basic import DailyBasicSync
from app.sync.sync_financials import FinancialSync
from app.sync.sync_quotes import DailyQuoteSync
from app.sync.sync_technical import TechnicalSync
from app.sync.sync_universe import UniverseSync
from app.sync.sync_valuations import ValuationSync

logger = logging.getLogger(__name__)


VALID_SYNC_NAMES = ("universe", "daily_quote", "daily_basic", "financial", "valuation", "technical")

#: 上次以这些 error_code 收尾时，本轮的**全链路**同步直接跳过该类型。
#: 只放「无权限」这类永久性结论；Token 失效是可修的，应当每次重试。
PERMANENT_DENIAL_CODES = frozenset({error_code_for(TushareErrorKind.NO_PERMISSION)})


def build_rate_limit_policies(settings: Settings) -> dict[str, RateLimitPolicy]:
    """把配置翻成「按接口」的限频策略。"""
    wait = max(0.0, settings.sync_rate_limit_wait_seconds)
    return {
        # 每次同步只调一次，限频没有意义
        "stock_basic": UNLIMITED,
        # trade_cal 实测报文出现过 `频率超限(1次/分钟)` 与 `频率超限(1次/小时)`。
        # 不能配成 UNLIMITED —— 连续两次 sync 之间只隔十几秒时，第二个进程的
        # 节流器是全新的，必然撞 40203，然后被静默降级成「自然日 − 周末」
        # 把节假日当交易日。轮内重试没有意义（按 1 次/小时算必然还超限），
        # 见 `sync.date_loop.fetch_window_trade_dates`。
        "trade_cal": RateLimitPolicy(
            per_minute=max(0, settings.sync_trade_cal_per_minute),
            retry_wait_seconds=wait,
        ),
        "daily": RateLimitPolicy(
            per_minute=max(0, settings.sync_daily_per_minute),
            retry_wait_seconds=wait,
        ),
        "daily_basic": RateLimitPolicy(
            per_minute=max(0, settings.sync_daily_basic_per_minute),
            # 实测配额就是 1 次/小时（40203：`频率超限(1次/小时)`）。
            # 两个窗口都配上，间隔取更严的 3600s。
            per_hour=max(0, settings.sync_daily_basic_per_hour),
            retry_wait_seconds=wait,
        ),
        "fina_indicator": RateLimitPolicy(
            per_minute=max(0, settings.sync_financial_per_minute),
            retry_wait_seconds=wait,
        ),
        "dividend": RateLimitPolicy(
            per_minute=max(0, settings.sync_financial_per_minute),
            retry_wait_seconds=wait,
        ),
    }


@dataclass(slots=True)
class SyncOrchestrator:
    """同步编排器。

    ```python
    orchestrator = SyncOrchestrator.from_settings()
    report = await orchestrator.bootstrap_all()
    if not report.ok:
        print("真正的失败：", report.failed_count)
    ```
    """

    database: Database
    tushare_provider: TushareProvider
    bulk_client: TushareBulkClient
    settings: Settings
    #: 各类同步共用的 sleep。默认 `asyncio.sleep`；测试注入假 sleep 后，
    #: 「撞限频 → 等待一个窗口 → 重试」的路径（含 `trade_cal`）也不会真的睡。
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        database: Database | None = None,
        transport: Any = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> SyncOrchestrator:
        """按配置构造 orchestrator。

        - `database` 不传 → 使用 `default_database_path()`；
        - `transport` 仅供测试注入 `httpx.MockTransport`；
        - `clock` / `sleep` 仅供测试注入假时钟 —— 否则 `daily_basic`
          1 次/分钟的节流会让测试真的等 60 秒；
        - 未配置 `TUSHARE_TOKEN` 时 `TushareProvider` 仍可构造，
          但首次 `fetch_stocks()` 会抛 `ProviderNotConfiguredError`。
        """
        active = settings or get_settings()
        db = database or Database()
        provider = TushareProvider(
            active.tushare_token,
            timeout=active.stock_request_timeout,
            transport=transport,
        )
        bulk = TushareBulkClient(
            active.tushare_token,
            timeout=active.stock_request_timeout,
            transport=transport,
            policies=build_rate_limit_policies(active),
            clock=clock,
            sleep=sleep,
        )
        return cls(
            database=db,
            tushare_provider=provider,
            bulk_client=bulk,
            settings=active,
            sleep=sleep,
        )

    # ------------------------------------------------------------- bootstrap

    async def bootstrap_all(self) -> SyncReport:
        """首次运行：拉全部数据（受每轮请求上限约束，可能要多跑几轮）。"""
        report = SyncReport()
        for outcome in await self._run_sequence("bootstrap"):
            report.add(outcome)
        return report

    async def incremental_sync(self) -> SyncReport:
        """增量运行：只补窗口内缺失的交易日。"""
        report = SyncReport()
        for outcome in await self._run_sequence("incremental"):
            report.add(outcome)
        return report

    async def sync_one(self, name: str) -> SyncOutcome:
        """单类同步。

        显式指定 → 不受两条「自动跳过」规则约束：

        - 不查「上次已确认无权限」（人为意图优先，可能刚买了权限）；
        - universe 会**强制**请求 `stock_basic`（显式刷新股票池）。
          注意进程内已知无权限的接口仍会被 `TushareBulkClient` 短路。
        """
        if name not in VALID_SYNC_NAMES:
            raise ValueError(f"未知 sync 类型：{name!r}；可选：{', '.join(VALID_SYNC_NAMES)}")
        return await self._build_sync(name, universe_force=True)()

    # ------------------------------------------------------------- 内部

    def _build_sync(self, name: str, *, universe_force: bool = False) -> Any:
        """返回一个零参数的异步可调用对象。"""
        settings = self.settings
        if name == "universe":
            sync = UniverseSync(self.database, self.tushare_provider)
            return lambda: sync.sync(force=universe_force)
        if name == "daily_quote":
            return DailyQuoteSync(
                self.database,
                self.bulk_client,
                bootstrap_lookback_days=settings.sync_lookback_days,
                max_dates_per_run=settings.sync_daily_max_dates_per_run,
                fallback_window_days=settings.sync_fallback_window_days,
                sleep=self.sleep,
            ).sync
        if name == "daily_basic":
            return DailyBasicSync(
                self.database,
                self.bulk_client,
                bootstrap_lookback_days=settings.sync_lookback_days,
                max_dates_per_run=settings.sync_daily_basic_max_dates_per_run,
                latest_only=settings.sync_daily_basic_latest_only,
                sleep=self.sleep,
            ).sync
        if name == "financial":
            return FinancialSync(self.database, self.bulk_client).sync
        if name == "valuation":
            return ValuationSync(
                self.database,
                self.bulk_client,
                bootstrap_lookback_days=settings.sync_lookback_days,
                latest_only=settings.sync_valuation_latest_only,
                sleep=self.sleep,
            ).sync
        if name == "technical":
            return TechnicalSync(self.database).sync
        raise RuntimeError(f"unreachable: {name}")  # pragma: no cover

    async def _run_sequence(self, mode: str) -> list[SyncOutcome]:
        """通用同步序列：universe → quotes → basic → financials → valuation → technical。

        `mode` 只影响一件事：**universe 要不要真的请求 `stock_basic`**。

        - `bootstrap`：要（首次必须拿到股票池）；
        - `incremental`：本地已有股票池就不要 —— `stock_basic` 限 1 次/小时，
          每次 sync 都请求必然撞 40203，还会把完好的股票池标成 failed；
          想强制刷新就设 `SYNC_UNIVERSE_REFRESH=true`。
        """
        universe_force = mode == "bootstrap" or self.settings.sync_universe_refresh
        outcomes: list[SyncOutcome] = []

        logger.info("同步序列开始 (mode=%s, universe_force=%s)", mode, universe_force)
        for name in VALID_SYNC_NAMES:
            outcomes.append(await self._run_one_guarded(name, universe_force=universe_force))
        logger.info(
            "同步序列完成 (mode=%s, total=%d, 限频累计等待 %.1fs)",
            mode,
            len(outcomes),
            self.bulk_client.total_rate_limit_wait_seconds(),
        )
        return outcomes

    async def _run_one_guarded(self, name: str, *, universe_force: bool = False) -> SyncOutcome:
        """带「已知无权限则跳过」判断地跑一类同步。"""
        reason = self._known_denial(name)
        if reason is not None:
            logger.info("跳过 %s：上次已确认无权限（不再请求）", name)
            return self._record_skip(name, reason)
        return await self._build_sync(name, universe_force=universe_force)()

    def _known_denial(self, name: str) -> str | None:
        """查 `sync_records` 里该类型上一次的结论，判断是否永久不可用。"""
        if not self.settings.sync_skip_known_denied:
            return None
        self.database.initialize()
        with self.database.connect() as conn:
            record = SyncRecordRepository(conn).latest_for_type(name)
        if record is None or record.error_code not in PERMANENT_DENIAL_CODES:
            return None
        return record.error_message or record.error_code

    def _record_skip(self, name: str, reason: str) -> SyncOutcome:
        """为「跳过」写一条审计记录。

        刻意**不**改 `sync_state` —— 上一次的 `failed` 结论仍然成立，
        写成 success 会让前端以为这类数据已经好了。
        """
        now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
        code = error_code_for(TushareErrorKind.NO_PERMISSION)
        notes = f"上次已确认无权限，本次跳过（不发请求）：{reason}"
        self.database.initialize()
        with self.database.connect() as conn:
            repo = SyncRecordRepository(conn)
            rec_id = repo.start(name, source="orchestrator.skip")
            repo.finish(
                rec_id,
                status=record_status_for(SyncStatus.UNAVAILABLE),
                records_count=0,
                error_code=code,
                error_message=reason,
            )
        return SyncOutcome(
            sync_type=name,
            status=SyncStatus.UNAVAILABLE,
            records_count=0,
            latest_trade_date=None,
            started_at=now,
            finished_at=now,
            error_code=code,
            error_message=reason,
            notes=notes,
        )

    def denied_apis(self) -> dict[str, str]:
        """本进程内已确认无权限的接口（供 CLI 输出）。"""
        return UNAUTHORIZED_APIS.snapshot()
