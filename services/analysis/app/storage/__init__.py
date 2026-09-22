"""InvestBox 真实数据底座的 SQLite 持久化层。

本包为 Phase Real Data V1 的唯一本地落库位置。
筛选时 Provider 直接从这里读取，不再每次实时请求 Tushare。

模块划分：

- `schema`：DDL 与 schema 版本号
- `connection`：连接工厂与生命周期管理（线程安全、WAL）
- `repository`：每张事实表一个 Repository，封装 CRUD / upsert
- `migrations`：轻量迁移（仅记录 schema_version）

公开入口：`Database`（顶层封装）+ 7 张表的 Repository 类。
"""

from __future__ import annotations

from app.storage.connection import Database, DatabaseConnection, default_database_path
from app.storage.repository import (
    DailyBasicRepository,
    DailyQuoteRepository,
    FinancialRepository,
    StockTableRepository,
    SyncRecordRepository,
    SyncStateRepository,
    TechnicalRepository,
    ValuationRepository,
)

__all__ = [
    "Database",
    "DatabaseConnection",
    "DailyBasicRepository",
    "DailyQuoteRepository",
    "FinancialRepository",
    "StockTableRepository",
    "SyncRecordRepository",
    "SyncStateRepository",
    "TechnicalRepository",
    "ValuationRepository",
    "default_database_path",
]
