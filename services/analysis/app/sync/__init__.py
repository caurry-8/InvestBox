"""Tushare → SQLite 同步服务（Phase Real Data V1）。

职责：

1. 把 Tushare 的全 A 股 universe / 日线 / 每日指标 / 财务 / 估值增量同步到本地 SQLite；
2. 维护 `sync_state`（每类数据的最新交易日 + 同步状态）与 `sync_records`（审计日志）；
3. 提供统一的 CLI 入口（`python -m app.sync.cli ...`），可重复执行、幂等。

模块布局：

- `base`：通用同步帮助（record start/finish、trade_date 校验、增量起点解析）；
- `sync_universe`：股票基础信息 → `stocks`；
- `sync_quotes`：日线行情 → `daily_quotes`；
- `sync_basic`：每日指标 → `daily_basic`；
- `sync_financials`：财务 → `financial_metrics`；
- `sync_valuations`：估值 → `valuation_metrics`（从 daily_basic 派生 + 股息率）；
- `sync_technical`：技术指标 → `technical_metrics`（由 daily_quotes 计算）；
- `orchestrator`：串联以上，提供 `bootstrap_all` / `incremental_sync` / `sync_one` 三个入口；
- `cli`：`python -m app.sync.cli <command>` 入口；
- `sync_state`：状态查询辅助函数（list_all / get 等供前端 + 运维使用）。
"""

from __future__ import annotations

from app.sync.orchestrator import (
    SyncOrchestrator,
    SyncOutcome,
    SyncReport,
)
from app.sync.sync_state import (
    DataStatus,
    build_data_status,
    list_sync_states,
)

__all__ = [
    "DataStatus",
    "SyncOrchestrator",
    "SyncOutcome",
    "SyncReport",
    "build_data_status",
    "list_sync_states",
]
