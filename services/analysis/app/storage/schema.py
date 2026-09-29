"""本地真实数据底座（Phase Real Data V1）的 SQLite DDL。

设计原则：

1. **缺失必带比例**。所有数值字段都允许 NULL，且以 `NULL` 表示「数据源没有给」。
   整型字段也允许 NULL（用 INTEGER 但应用层写 `None`）。
2. **强主键**。每张事实表都至少有一个明确的 `PRIMARY KEY`，避免重复装载时
   出现「同一交易日插了两条」的数据漂移。
3. **时间锚点显式**。`trade_date` / `report_period` / `ann_date` 都用 ISO 8601 字符串
   存储，避免浮点 epoch、时区混淆；应用层用 `app.domain` 的日期类型解析。
4. **不做触发器 / 不做应用层外的计算**。技术指标由应用层
   `app.indicators.compute_technical_metrics` 算完后写入 `technical_metrics`；
   估值列从 `daily_basic` 直接派生，不再在数据库里写 JOIN 视图。
5. **审计日志独立**。`sync_records` / `sync_state` 单独成表，与事实表解耦，
   删除事实表不会丢历史同步记录。

注意：sqlite3 标准库自带，无需额外依赖。
"""

from __future__ import annotations

#: schema 版本号，每次破坏性变更要 +1。
#:
#: - v1：Real Data V1 底座初始 schema。
#: - v2：`daily_quotes` 增加 `pct_chg`（涨跌幅）—— 按数据契约，
#:   涨跌幅来自 `daily`，不是 `daily_basic`。**追加可空列，不删除、不重建数据。**
#: - v3：`sync_state` 增加 `last_attempted_at` / `last_successful_sync_at` ——
#:   把「最近一次**尝试**」与「最近一次**成功**」分开。此前只有一个
#:   `last_synced_at`，且**失败也会写**，于是前端把一次失败的尝试显示成
#:   「同步时间」，看起来像数据刚更新过。**同样只追加可空列。**
SCHEMA_VERSION = 3

#: 增量迁移：为已存在的表**追加可空列**（幂等）。
#:
#: `CREATE TABLE IF NOT EXISTS` 不会给已存在的表加列，所以历史库需要单独补。
#: 只允许「追加可空列」这种向后兼容的变更 —— 旧行自动为 NULL，
#: 表示「这一列当时还没有采集」，而不是 0。
#: 每项为 `(表名, 列名, 列类型)`。
COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("daily_quotes", "pct_chg", "REAL"),
    ("sync_state", "last_attempted_at", "TEXT"),
    ("sync_state", "last_successful_sync_at", "TEXT"),
)

#: 追加列之后要跑的**幂等**回填（每次 `initialize()` 都会执行，条件自带 guard）。
#:
#: 历史库里的 `last_synced_at` **是「最近一次尝试」**（含失败），所以：
#:
#: - `last_attempted_at` 直接继承它 —— 语义完全一致，是纯粹的改名补位；
#: - `last_successful_sync_at` 只在 `sync_status = 'success'` 时继承它 ——
#:   那一行的 `last_synced_at` 确实由一次成功的同步写下；`failed` 的行
#:   继承不了，宁可留 NULL（= 「尚未成功同步」），也不拿失败时间冒充成功。
COLUMN_BACKFILLS: tuple[str, ...] = (
    "UPDATE sync_state SET last_attempted_at = last_synced_at "
    "WHERE last_attempted_at IS NULL AND last_synced_at IS NOT NULL",
    "UPDATE sync_state SET last_successful_sync_at = last_synced_at "
    "WHERE last_successful_sync_at IS NULL "
    "AND sync_status = 'success' AND last_synced_at IS NOT NULL",
)

#: 全量 DDL，按依赖顺序排列（外键虽然没启用，仍按逻辑顺序写，便于迁移）
SCHEMA_DDL: tuple[str, ...] = (
    # --------------------------------------------------------------- 元信息
    """
    CREATE TABLE IF NOT EXISTS schema_meta (
      key   TEXT PRIMARY KEY,
      value TEXT NOT NULL
    )
    """,
    # --------------------------------------------------------------- 同步状态
    """
    CREATE TABLE IF NOT EXISTS sync_state (
      data_type          TEXT PRIMARY KEY,
      latest_trade_date  TEXT,
      last_synced_at     TEXT,
      last_attempted_at       TEXT,
      last_successful_sync_at TEXT,
      sync_status        TEXT NOT NULL DEFAULT 'pending',
      records_synced     INTEGER NOT NULL DEFAULT 0,
      notes              TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sync_records (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      sync_type       TEXT NOT NULL,
      trade_date      TEXT,
      started_at      TEXT NOT NULL,
      finished_at     TEXT,
      status          TEXT NOT NULL,
      records_count   INTEGER NOT NULL DEFAULT 0,
      error_code      TEXT,
      error_message   TEXT,
      source          TEXT,
      metadata_json   TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sync_records_started_at ON sync_records(started_at)",
    "CREATE INDEX IF NOT EXISTS idx_sync_records_type_status ON sync_records(sync_type, status)",
    # --------------------------------------------------------------- 股票列表
    """
    CREATE TABLE IF NOT EXISTS stocks (
      ts_code          TEXT PRIMARY KEY,
      symbol           TEXT NOT NULL,
      name             TEXT NOT NULL,
      fullname         TEXT,
      exchange         TEXT NOT NULL,
      market           TEXT NOT NULL,
      list_status      TEXT NOT NULL,
      list_date        TEXT,
      curr_type        TEXT,
      pinyin_initials  TEXT,
      updated_at       TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_stocks_symbol ON stocks(symbol)",
    "CREATE INDEX IF NOT EXISTS idx_stocks_exchange ON stocks(exchange)",
    "CREATE INDEX IF NOT EXISTS idx_stocks_list_status ON stocks(list_status)",
    # --------------------------------------------------------------- 日线行情
    """
    CREATE TABLE IF NOT EXISTS daily_quotes (
      ts_code     TEXT NOT NULL,
      trade_date  TEXT NOT NULL,
      open        REAL,
      high        REAL,
      low         REAL,
      close       REAL,
      pre_close   REAL,
      pct_chg     REAL,
      volume      REAL,
      amount      REAL,
      updated_at  TEXT NOT NULL,
      PRIMARY KEY (ts_code, trade_date)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_daily_quotes_trade_date ON daily_quotes(trade_date)",
    # --------------------------------------------------------------- 每日指标
    """
    CREATE TABLE IF NOT EXISTS daily_basic (
      ts_code          TEXT NOT NULL,
      trade_date       TEXT NOT NULL,
      close            REAL,
      pct_chg          REAL,
      turnover_rate    REAL,
      turnover_rate_f  REAL,
      volume_ratio     REAL,
      pe               REAL,
      pe_ttm           REAL,
      pb               REAL,
      ps               REAL,
      ps_ttm           REAL,
      total_share      REAL,
      float_share      REAL,
      free_share       REAL,
      total_mv         REAL,
      circ_mv          REAL,
      updated_at       TEXT NOT NULL,
      PRIMARY KEY (ts_code, trade_date)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_daily_basic_trade_date ON daily_basic(trade_date)",
    # --------------------------------------------------------------- 财务
    """
    CREATE TABLE IF NOT EXISTS financial_metrics (
      ts_code              TEXT NOT NULL,
      ann_date             TEXT NOT NULL,
      report_period        TEXT NOT NULL,
      revenue              REAL,
      revenue_growth       REAL,
      net_profit           REAL,
      net_profit_growth    REAL,
      roe                  REAL,
      operating_cash_flow  REAL,
      debt_ratio           REAL,
      updated_at           TEXT NOT NULL,
      PRIMARY KEY (ts_code, report_period)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_financial_metrics_report_period "
    "ON financial_metrics(report_period)",
    # --------------------------------------------------------------- 估值
    """
    CREATE TABLE IF NOT EXISTS valuation_metrics (
      ts_code          TEXT NOT NULL,
      trade_date       TEXT NOT NULL,
      pe               REAL,
      pb               REAL,
      ps               REAL,
      total_mv         REAL,
      circ_mv          REAL,
      dividend_yield   REAL,
      updated_at       TEXT NOT NULL,
      PRIMARY KEY (ts_code, trade_date)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_valuation_metrics_trade_date ON valuation_metrics(trade_date)",
    # --------------------------------------------------------------- 技术指标
    """
    CREATE TABLE IF NOT EXISTS technical_metrics (
      ts_code       TEXT NOT NULL,
      trade_date    TEXT NOT NULL,
      ma20          REAL,
      ma60          REAL,
      ma20_trend    TEXT,
      ma60_trend    TEXT,
      macd          REAL,
      macd_dif      REAL,
      macd_dea      REAL,
      macd_signal   TEXT,
      rsi           REAL,
      volume        REAL,
      volume_ma20   REAL,
      bar_count     INTEGER,
      updated_at    TEXT NOT NULL,
      PRIMARY KEY (ts_code, trade_date)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_technical_metrics_trade_date ON technical_metrics(trade_date)",
)
