"""SQLite-backed 数据源 Provider（Phase Real Data V1）。

设计原则：

- 与现有 `local_seed_*` / `tushare_*` 同样实现 `app.datasource` 包下的抽象，
  上层（路由、screening universe）不感知差异；
- 启动期不发起任何网络请求 —— 数据来自本地同步好的 SQLite；
- 数据**未同步**时（如 `stocks` 表为空）应明确报 "STOCK_DATA_UNAVAILABLE"，
  不悄悄回落到样本数据（满足规范第 13 条）。

包内模块：

- `stock_provider`：股票列表；
- `quote_provider`：日线行情；
- `financial_provider`：财务；
- `valuation_provider`：估值；
- `market_provider`：当日行情指标。
"""

from __future__ import annotations

from app.datasource.sqlite.financial_provider import SqliteFinancialProvider
from app.datasource.sqlite.market_provider import SqliteMarketProvider
from app.datasource.sqlite.quote_provider import SqliteQuoteProvider
from app.datasource.sqlite.stock_provider import SqliteStockProvider
from app.datasource.sqlite.valuation_provider import SqliteValuationProvider

__all__ = [
    "SqliteFinancialProvider",
    "SqliteMarketProvider",
    "SqliteQuoteProvider",
    "SqliteStockProvider",
    "SqliteValuationProvider",
]
