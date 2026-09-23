"""Tushare → SQLite 同步服务（Phase Real Data V1）。

职责：

1. 把 Tushare 的全 A 股 universe / 日线 / 每日指标 / 财务 / 估值增量同步到本地 SQLite；
2. 维护 `sync_state`（每类数据的最新交易日 + 同步状态）与 `sync_records`（审计日志）；
3. 提供统一的 CLI 入口（`python -m app.sync.cli ...`），可重复执行、幂等。

限频与错误分类（缺了它们就不可能跑通 121 积分账号）：

- `ratelimit`：按接口独立的节流（`daily` 45 次/分钟、`daily_basic` 1 次/分钟）；
- `errors`：把 Tushare 的 40203 拆成「限频 / 无权限」，并记忆无权限接口不再请求；
- `date_loop`：日期驱动同步共用的「计划 + 状态机」
  （不重复请求、补缺口、限频/未发布分别记状态、不推进未发布的水位）。

模块布局：

- `base`：通用同步帮助（状态映射、trade_date 校验、增量边界与水位的计算）；
- `datasource`：Tushare 批量客户端（节流 + 分类重试）；
- `ratelimit`：按接口的限频器；
- `errors`：错误分类 + 无权限接口登记表；
- `date_loop`：日期驱动同步的公共取数计划与状态机；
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
