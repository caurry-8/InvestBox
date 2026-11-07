# 修复验收：筛选链路 3 项缺陷（基线 `6b4496e`）

诊断报告：上一轮只读诊断（`experiments/fix_verify_2026-09-26/`）。
本次**只修诊断确认的 3 项**，未换数据源、未重新同步、未改 DSL / 自然语言解析 /
前端 / Screening Engine；真实库始终只读（`mode=ro`）。

---

## 1. 修改的文件

**生产代码（9 个文件，全部在 `services/analysis/`）**

| 文件 | 改了什么 |
| --- | --- |
| `app/storage/schema.py` | `SCHEMA_VERSION` 1→2；新增 `COLUMN_MIGRATIONS`；`daily_quotes` DDL 加 `pct_chg REAL` |
| `app/storage/connection.py` | 新增 `_migrate_columns()`（幂等追加可空列），在 `initialize()` 里紧跟 `_create_schema` 执行 |
| `app/storage/repository.py` | `DailyQuoteRepository.upsert` 增写 `pct_chg`（含 `ON CONFLICT` 更新） |
| `app/sync/datasource.py` | `daily` 的 `fields` 加 `pct_chg`（单日 + 区间两条路径） |
| `app/sync/sync_quotes.py` | `_prepare_rows` 原样透传 `pct_chg` |
| `app/datasource/market_provider.py` | 抽象基类新增 `fetch_market_metrics_many`（默认 = 逐只循环） |
| `app/datasource/sqlite/market_provider.py` | 一个连接 + 两条批量 SQL；`change_pct` 改读 `daily_quotes.pct_chg`；删除死代码 `_compute_change_pct` |
| `app/datasource/quote_provider.py` | 抽象基类新增 `fetch_daily_quotes_many`（默认 = 逐只循环） |
| `app/datasource/sqlite/quote_provider.py` | 一个连接跑完全部查询；顺手去掉 `_row_to_quote` 被调用两次的浪费 |
| `app/screening/universes/a_share.py` | 行情指标 / 行情序列两路按「数据源是否覆写批量取数」走批量路径 |

**测试（2 改 + 4 新）**

| 文件 | 说明 |
| --- | --- |
| `tests/test_sqlite_providers.py`（改） | 涨跌幅来源回归、批量与逐只等价、缺失语义 |
| `tests/test_storage.py`（改） | `schema_version` 断言改用常量 |
| `tests/test_screening_market_sqlite.py`（新，9） | 5222 只全市场 `change_pct` 端到端 + 批量调用 + 连接数 |
| `tests/test_screening_technical_sqlite.py`（新，7） | 技术筛选批量取行情 + MA20 独立复核 + 连接数 |
| `tests/test_storage_migration.py`（新，8） | 迁移幂等、不丢数据、旧行为 NULL |
| `tests/test_sync_daily_pct_chg.py`（新，4） | `daily` 请求字段 → 透传 → 落库三段链路 |

## 2. schema 是否迁移

**是，且已在真实库上生效**（`schema_meta.schema_version = 2`）。
迁移只做「追加可空列」：`ALTER TABLE daily_quotes ADD COLUMN pct_chg REAL`。
不重建、不清空、不改任何已有行；旧行为 `NULL`（≠ 0）。幂等（重复 `initialize` 只加一次）。

## 3. 每个问题怎么修的

### 问题 1：`/screening/run` 5 秒超时
**没有提高任何 timeout**（`apps/api/.env` 的 `ANALYSIS_TIMEOUT_MS=5000` 一字未动），
而是按用户要求「先靠批量查询把正常执行时间压下去」：

| 规则 | 修复前（Analysis 直连） | 修复后 | 修复后（经 API） |
| --- | --- | --- | --- |
| `change_pct > 3`（行情指标路） | 10.1 – 12.0 s | **0.31 – 0.35 s** | **HTTP 200**，0.28 – 0.36 s |
| `ma20 > 0`（技术路） | 22.75 s | **5.39 – 5.58 s** | 仍 **HTTP 503**（5.02 s 处 abort） |

**技术路仍稳定超过 5 秒**，因此按你的要求**没有**新增 `ANALYSIS_RUN_TIMEOUT_MS`，
而是把量化依据留给你决定（见第 6 节的耗时分解）。

### 问题 2：`change_pct` 数据来源错误
严格按项目契约（`app/datasource/tushare_market.py` 头部那张表）：
`change_pct ← daily.pct_chg`、`turnover_rate / volume_ratio ← daily_basic`。

1. `daily_quotes` 加 `pct_chg` 列（迁移）；
2. `daily` 请求 `fields` 加 `pct_chg`；
3. `DailyQuoteRepository.upsert` 保存 `pct_chg`；
4. `SqliteMarketProvider` 的 `change_pct` 改读 `daily_quotes.pct_chg`；
5. 删掉从未被调用的 `_compute_change_pct`（避免形成第二套口径）。

**没有**用 `close / pre_close` 自行推导，**没有**改涨跌幅定义，**没有**动数据源。
回归测试刻意让 `daily_basic.pct_chg = -99` 与 `daily_quotes.pct_chg = 5` 不同值，
所以「从哪张表读」是可证伪的。

### 问题 3：5222 次逐只查询 → 批量 SQL
- **行情指标路**：`daily_basic` + `daily_quotes` 两条批量 SQL、**一个连接**。实测 9.7 s → **0.12 s**。
- **行情序列路**：确认是**同一瓶颈**（不是查询，是 `sqlite3.connect()` × 5222），因此按你的授权同样批量化：

| 取法（都只读真实库，沪深 5222 只、每只最近 120 天） | 耗时 |
| --- | --- |
| A 现状：每只各开一个连接 | **16.60 s** |
| B 一个连接 + 同样的 5222 条 SQL | **1.03 s** |
| C 一条窗口函数 SQL 取回全池 | 2.11 s（更慢，且语义不等价 → 未采用） |

`a_share` 只在数据源**覆写**了批量方法时才走批量路径（`_supports_bulk_market` /
`_supports_bulk_quotes`）；其余数据源（HTTP 接口、测试替身）保持逐只路径与
「单只失败只影响那一只」的容错。财务 / 估值两路未动。

## 4. 质量门禁

| 项目 | 结果 |
| --- | --- |
| pytest 全量 | **1684 passed**（基线 1646，+38），0 failed，72 s |
| ruff check | All checks passed |
| ruff format --check | 155 files already formatted |
| Web / API lint | 通过（eslint 无输出） |
| TypeScript typecheck | 通过（api + web） |
| Node tests | **309 passed / 0 failed**（`npm test`） |
| `git diff --check` | 干净 |
| `git status` | 仅 `services/analysis/**` 改动 + `?? experiments/` |

**未改 Web / API**：`apps/`、`packages/` 零改动（上面 lint / typecheck / tests 是「未改动也要仍然通过」的确认）。

## 5. 真实验收（当前真实库，**未重新同步**）

条件：`change_pct > 3%`，股票池 `a_share`。连续各 2 次。

| | Analysis 直连 | API（5 秒超时层） |
| --- | --- | --- |
| HTTP | 200 / 200 | **200 / 200** |
| 耗时 | 0.353 s / 0.313 s | 0.360 s / 0.277 s |
| `universe_size` | 5222 | 5222 |
| `evaluated_count` | **0** | **0** |
| `skipped_count` | 5210 | 5210 |
| `data_unavailable_count` | 12 | 12 |
| `matched_count` | 0 | 0 |

- **股票池 = 5222**（SSE 2320 + SZSE 2902），**BSE 不参与**（`data_source.message` 明写「不含北交所」）。
- 计数口径不变：`evaluated + skipped + unavailable == universe_size`（0 + 5210 + 12 = 5222）。
- **`evaluated_count` 仍是 0，原因如实报告**：真实库里 `daily_quotes.pct_chg`
  **766387 行全为 NULL**（迁移刚加的列从未回填）。`skipped=5210` 就是「该字段本地没有值」，
  **不是**「代码没修好」。按要求**没有**为了验收重新同步数据库。

**决定性旁证（同一 provider、同一批量 SQL、同一 5222 池，只换字段）**

| 条件 | HTTP | 耗时 | evaluated | matched |
| --- | --- | --- | --- | --- |
| `turnover_rate > 5` | 200 / 200 | 0.234 / 0.237 s | **5210** | **745** |

`matched_count = 745` 与独立 SQL 统计（`turnover_rate > 5` 的沪深化 745 只）**完全一致**
→ 批量路径确实把真实数值灌进了执行器。唯一的差别是 `change_pct` 那一列没有数据。

### 为什么普通 `sync` 不会回填
`sync` 的口径是「只补缺失交易日」，而 2026-09-24 已在 `daily_quotes` 里 →
`pending` 为空 → **一个 `daily` 请求都不会发**，旧行的 `pct_chg` 保持 NULL。
`pct_chg` 会从**下一个新交易日**（2026-09-28 起）开始自动带上。
若要补 2026-09-24，需要一次定向重取（`bootstrap` 或等价操作）—— 本次按约束未执行。

### 结论（问题 2 的交付口径）
> **代码已修复，但当前旧库尚未回填 `pct_chg`。**

## 6. 技术路仍超 5 秒的量化依据（供决定是否要单独的 run timeout）

`ma20 > 0`（5222 只，120 天窗口）总耗时 5.4 – 5.6 s，分解如下：

| 环节 | 耗时 | 是否在本次范围内 |
| --- | --- | --- |
| SQL + `dict(row)` 转换（721,130 行） | 1.97 s | 已批量（原本 16.6 s 里的连接开销已消除） |
| `DailyQuote` 构造 + 120 天窗口 | 2.00 s | 属 provider，可再优化但会改变「先转换后切窗」的既有语义 |
| 指标计算 + 引擎评估（5212 只 × 120 根） | ≈ 1.4 s | **超出范围**（改算法会改数值，改引擎违反约束） |

即：即使把 provider 压到极限，技术路的下限仍在 5 s 附近 —— 想彻底解决需要
`ANALYSIS_RUN_TIMEOUT_MS`（或指标层优化），二者都**不在**本次授权范围内，故未实施。

## 7. 校验命令与证据

```
git diff --check          # 干净
git status --short        # 仅 services/analysis/** + ?? experiments/
git rev-parse --short HEAD  # 提交前 6b4496e
```

证据文件（`experiments/fix_verify_2026-09-27/`）：
`verify.py` / `verify_output.txt`（12 次真实请求的逐次记录）、`measure_quotes.py`（瓶颈拆解）、
`analysis_*.json` / `api_*.json`（原始响应）、`analysis-service.log`。
