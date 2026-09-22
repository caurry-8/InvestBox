"""同步编排：串联 6 类同步，提供 bootstrap / incremental / sync_one 入口。

入口语义：

- `bootstrap_all()`：**首次运行** —— 拉 universe + 拉全量历史行情 + daily_basic +
  financials + technical。耗时取决于 Tushare 限频（每分钟约 80 次），5000+ 标的 ×
  全部历史 ≈ 数分钟到数十分钟；
- `incremental_sync()`：**日常运行** —— 只同步本地最新交易日之后到今天的数据；
  `universe` 永远全量重拉（list 变化极慢）；
- `sync_one(name)`：**单类同步**，便于运维手动触发或排查。

调用顺序（bootstrap / incremental 都按这个跑）：

1. universe（必须先有 stocks，否则后续 sync 找不到 ts_code 对应关系）
2. daily_quote
3. daily_basic
4. financial
5. valuation（依赖 daily_basic）
6. technical（依赖 daily_quote）

注意：每类同步**独立** `sync_records` 行 + `sync_state` 行，单类失败不影响其他类。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.config import Settings, get_settings
from app.datasource.tushare import TushareProvider
from app.storage.connection import Database
from app.sync.base import SyncOutcome, SyncReport
from app.sync.datasource import TushareBulkClient
from app.sync.sync_basic import DailyBasicSync
from app.sync.sync_financials import FinancialSync
from app.sync.sync_quotes import DailyQuoteSync
from app.sync.sync_technical import TechnicalSync
from app.sync.sync_universe import UniverseSync
from app.sync.sync_valuations import ValuationSync

logger = logging.getLogger(__name__)


VALID_SYNC_NAMES = ("universe", "daily_quote", "daily_basic", "financial", "valuation", "technical")


@dataclass(slots=True)
class SyncOrchestrator:
    """同步编排器。

    ```python
    orchestrator = SyncOrchestrator.from_settings()
    report = await orchestrator.bootstrap_all()
    if not report.ok:
        print("部分失败：", report.failed_count)
    ```
    """

    database: Database
    tushare_provider: TushareProvider
    bulk_client: TushareBulkClient

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        database: Database | None = None,
        transport: Any = None,
    ) -> SyncOrchestrator:
        """按配置构造 orchestrator。

        - `database` 不传 → 使用 `default_database_path()`；
        - `transport` 仅供测试注入 `httpx.MockTransport`；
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
        )
        return cls(database=db, tushare_provider=provider, bulk_client=bulk)

    # ------------------------------------------------------------- bootstrap

    async def bootstrap_all(self) -> SyncReport:
        """首次运行：拉全部数据。"""
        report = SyncReport()
        for outcome in await self._run_sequence("bootstrap"):
            report.add(outcome)
        return report

    async def incremental_sync(self) -> SyncReport:
        """增量运行：只补缺失交易日。"""
        report = SyncReport()
        for outcome in await self._run_sequence("incremental"):
            report.add(outcome)
        return report

    async def sync_one(self, name: str) -> SyncOutcome:
        """单类同步。"""
        if name not in VALID_SYNC_NAMES:
            raise ValueError(f"未知 sync 类型：{name!r}；可选：{', '.join(VALID_SYNC_NAMES)}")
        if name == "universe":
            return await UniverseSync(self.database, self.tushare_provider).sync()
        if name == "daily_quote":
            return await DailyQuoteSync(self.database, self.bulk_client).sync()
        if name == "daily_basic":
            return await DailyBasicSync(self.database, self.bulk_client).sync()
        if name == "financial":
            return await FinancialSync(self.database, self.bulk_client).sync()
        if name == "valuation":
            return await ValuationSync(self.database, self.bulk_client).sync()
        if name == "technical":
            return await TechnicalSync(self.database).sync()
        raise RuntimeError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------- 内部

    async def _run_sequence(self, mode: str) -> list[SyncOutcome]:
        """通用同步序列：universe → quotes → basic → financials → valuation → technical。

        `mode` 当前只用于日志，逻辑上无差异（每类模块自己判断 bootstrap / 增量）。
        """
        outcomes: list[SyncOutcome] = []

        logger.info("同步序列开始 (mode=%s)", mode)
        outcomes.append(await UniverseSync(self.database, self.tushare_provider).sync())
        outcomes.append(await DailyQuoteSync(self.database, self.bulk_client).sync())
        outcomes.append(await DailyBasicSync(self.database, self.bulk_client).sync())
        outcomes.append(await FinancialSync(self.database, self.bulk_client).sync())
        outcomes.append(await ValuationSync(self.database, self.bulk_client).sync())
        outcomes.append(await TechnicalSync(self.database).sync())
        logger.info("同步序列完成 (mode=%s, total=%d)", mode, len(outcomes))
        return outcomes
