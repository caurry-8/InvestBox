# InvestBox

AI 股票研究与智能选股平台。

- **当前阶段：Phase 2B-1 — A 股日线行情数据层（可替换的 Quote Provider）。**
- **当前市场：仅 A 股（CN）**，港股 / 美股为后续扩展预留（数据模型已支持）。
- **核心方向**：智能选股、财务分析、技术分析、估值、风险识别、AI 研究。

> ⚠️ **数据源状态**
> - 股票基础信息：真实数据源（Tushare）尚未连接，当前使用本地样本数据（56 只）。
> - 日线行情：真实行情源尚未连接，当前使用**人工生成的样本行情**（5 只 × 30 个交易日）。
> - 筛选指标：当前使用**人工编造的模拟数据**（16 只），既不是真实财务数据，也不是实时行情。
>
> 三类数据都会在接口响应里明确标记（`data_source.is_live` / `kind`），
> 请勿用于任何投资决策。
>
> **本阶段没有计算任何技术指标**：MA20 / MA60 / MACD / RSI 等一个都没有实现，
> 行情接口只返回数据源给出的原始 OHLCV。

## 第一原则

```text
AI 负责理解  →  把自然语言变成结构化筛选规则
程序负责计算  →  用确定性算法判断每只股票是否满足条件
```

大模型**永远不参与**「某只股票是否进入结果」的判断。
Phase 2A 甚至还没有接入真实 LLM：自然语言解析走的是确定性的 mock parser，
以免把「模型输出不稳定」的问题混进筛选核心。

## 各阶段范围

**Phase 1**：A 股股票基础数据模型、可替换的数据源 Provider、确定性股票搜索、股票 API 与前端搜索界面。

**Phase 2A**：Screening DSL、字段 / operator 体系、规则校验器、
确定性筛选执行器、自然语言解析接口（mock）、筛选 API 与前端筛选器原型。

**Phase 2B-1（当前）**：独立的 Quote 领域模型与 `QuoteProvider` 抽象、
Tushare 日线 Provider、本地样本行情 Provider、日线行情 API
（真实源与样本源走**同一套接口**）。

**尚未包含**：技术指标计算（MA20 / MA60 / MACD / RSI / KDJ）、支撑位 / 压力位、
趋势判断、复权处理、财务数据库、真实财务指标（PE / PB / ROE）、
综合评分、买卖建议、新闻分析、回测、投资组合、真实 LLM 接入、
港股 / 美股数据、业务数据落库。

---

## 技术栈

| 层 | 技术 | 版本 |
| --- | --- | --- |
| 前端 | Next.js（App Router）+ React + TypeScript | Next 16.3.5 / React 19.2.8 / TS 5.x |
| API | Node.js + Express + TypeScript | Node 22 / Express 5.2.1 |
| 分析引擎 | Python + FastAPI + Uvicorn | Python 3.13 / FastAPI 0.141.1 |
| 拼音 | pypinyin | 0.55.0 |
| 数据库 | PostgreSQL（仅配置，尚未承载数据） | 17（Docker 镜像） |
| 包管理 | npm workspaces（Node 部分） | npm 10.x |

---

## 目录结构

```text
InvestBox/
├─ apps/
│  ├─ web/                          # Next.js 前端
│  │  ├─ app/                       # App Router 页面
│  │  ├─ components/                # 客户端组件（渲染 + 请求）
│  │  │  ├─ stock-search.tsx        # 股票搜索界面
│  │  │  └─ screening-builder.tsx   # 筛选器原型（条件编辑 + 结果解释）
│  │  └─ lib/                       # 可独立测试的纯逻辑
│  │     └─ screening-rule.ts       # 编辑器行 ↔ Screening DSL 的转换
│  └─ api/                          # Node.js API 服务
│     ├─ src/
│     │  ├─ index.ts                # 进程入口（监听 / 优雅退出）
│     │  ├─ app.ts                  # Express 应用装配
│     │  ├─ config.ts               # 环境变量读取
│     │  ├─ db.ts                   # PostgreSQL 连接池（仅连通性检查）
│     │  ├─ routes/health.ts        # 健康检查
│     │  ├─ routes/stocks.ts        # 股票接口（校验 + 转发）
│     │  ├─ routes/stocks.test.ts   # 转发与降级测试（node:test）
│     │  ├─ routes/screening.ts     # 筛选接口（校验 + 转发）
│     │  ├─ routes/screening.test.ts
│     │  ├─ services/analysis-client.ts  # 分析服务客户端
│     │  └─ utils/errors.ts         # 统一错误信息格式化
├─ services/
│  └─ analysis/                     # Python 分析引擎（股票数据与搜索的真正实现）
│     ├─ app/
│     │  ├─ main.py                 # FastAPI 入口 + lifespan 装载索引与解析器
│     │  ├─ config.py               # pydantic-settings 配置
│     │  ├─ deps.py                 # Provider / 仓库装配
│     │  ├─ repository.py           # 股票索引仓库（装载 + 降级）
│     │  ├─ errors.py               # 统一错误结构
│     │  ├─ domain/
│     │  │  ├─ stock.py             # 股票领域模型
│     │  │  └─ quote.py             # 日线行情领域模型（Phase 2B-1）
│     │  ├─ datasource/
│     │  │  ├─ base.py              # StockProvider 抽象 + 数据源状态
│     │  │  ├─ local.py             # 本地样本股票数据源
│     │  │  ├─ tushare.py           # Tushare 股票基础信息 + 共用请求实现
│     │  │  ├─ quote_provider.py    # QuoteProvider 抽象（Phase 2B-1）
│     │  │  ├─ local_quotes.py      # 本地样本日线行情源
│     │  │  ├─ tushare_quotes.py    # Tushare daily 日线行情源
│     │  │  ├─ enrich.py            # 拼音 / 别名补全
│     │  │  ├─ aliases.py           # 本地维护的别名表
│     │  │  ├─ seed_a_share.json    # 本地样本股票（56 只）
│     │  │  └─ seed_daily_quotes.json  # ⚠️ 样本日线行情（5 只 × 30 个交易日）
│     │  ├─ search/
│     │  │  ├─ pinyin.py            # 拼音 / 首字母计算
│     │  │  └─ engine.py            # 确定性搜索引擎
│     │  ├─ screening/              # 确定性筛选引擎（Phase 2A）
│     │  │  ├─ domain/             # fields / operators / rules
│     │  │  ├─ parser/             # ScreeningParser 接口 + mock 实现
│     │  │  ├─ data/mock_metrics.json   # ⚠️ 模拟指标数据（人工编造）
│     │  │  ├─ dsl.py              # 原始 JSON → 规则树（结构层）
│     │  │  ├─ validator.py        # ScreeningValidator
│     │  │  ├─ engine.py           # ScreeningEngine（执行 + 逐条解释）
│     │  │  ├─ universe.py         # 模拟股票池加载
│     │  │  └─ codes.py            # 错误码 / 提示码
│     │  └─ routers/{health,stocks,screening}.py
│     ├─ tests/                     # pytest 测试
│     ├─ requirements.txt / requirements-dev.txt
│     └─ pyproject.toml             # ruff / pytest 配置
├─ packages/shared/                 # 跨服务共享类型与常量
├─ database/                        # PostgreSQL 配置与迁移脚本
├─ docker-compose.yml               # 本地 PostgreSQL（可选）
└─ package.json                     # npm workspaces 根
```

---

## 环境要求

| 依赖 | 版本要求 | 本机状态 |
| --- | --- | --- |
| Node.js | >= 20.9 | ✅ v22.22.2 |
| npm | >= 10 | ✅ 10.9.7 |
| Python | >= 3.11 | ✅ 3.13.12 |
| Git | 任意较新版本 | ✅ 2.55.0 |
| Docker | 可选，仅用于起 PostgreSQL | ❌ 未安装 |
| PostgreSQL / psql | 可选，尚未使用 | ❌ 未安装 |

Docker 与 PostgreSQL 未安装**不影响**当前阶段运行，三个服务均可正常启动。

---

## 安装

```bash
# 1. 安装 Node 侧依赖（npm workspaces 会同时装好 web / api / shared）
npm install

# 2. 准备环境变量（均为占位值，可直接使用默认值）
cp .env.example .env
cp apps/api/.env.example apps/api/.env
cp apps/web/.env.example apps/web/.env
cp services/analysis/.env.example services/analysis/.env

# 3. 准备 Python 虚拟环境
cd services/analysis
python -m venv .venv
source .venv/Scripts/activate        # Windows (Git Bash)；macOS/Linux 用 .venv/bin/activate
pip install -r requirements-dev.txt
cd ../..
```

> `npm install` 会通过根目录的 `postinstall` 自动构建 `packages/shared`；
> 此外 `dev:web` / `dev:api` / `build` / `typecheck` 都会先构建一次 shared。

---

## 启动

三个服务需要分别在独立终端启动。

```bash
npm run dev:web                                       # 前端        :3000
npm run dev:api                                       # API         :4000
cd services/analysis && source .venv/Scripts/activate \
  && uvicorn app.main:app --reload --port 8000        # 分析服务    :8000
```

- 前端首页（股票搜索）：<http://localhost:3000>
- 筛选器原型：<http://localhost:3000/screening>
- 分析服务交互式文档：<http://localhost:8000/docs>
- 数据库（可选）：`docker compose up -d postgres`

> 前端依赖 **API 服务**，API 又依赖 **分析服务**。
> 三个都启动后才能搜到结果 / 执行筛选；分析服务未启动时，API 会返回 503 而不是崩溃。

---

## 开发环境注意事项

### `localhost` 与 `127.0.0.1` 是两个不同的 origin

两个地址都会被人习惯性地使用，但它们在浏览器眼里是**不同来源**。
如果不做处理，用 `127.0.0.1:3000` 打开会出现「页面看起来完全正常，
但所有交互都没反应」——非常难排查。本项目已经处理好两处，这里记录原因：

| 需要处理的地方 | 不做会怎样 | 当前做法 |
| --- | --- | --- |
| API 的 CORS 白名单 | 所有接口调用被浏览器拦截 | `API_CORS_ORIGIN` 支持逗号分隔的多个 origin，默认同时放行两者 |
| Next.js 的 dev 资源 | **客户端 bundle 不加载 → 页面完全没水合**，输入框能打字却毫无反应 | `next.config.ts` 的 `allowedDevOrigins`（仅开发环境生效） |

> 如果日后再遇到「页面渲染正常但点了没反应」，先看前端控制台与
> `next dev` 的输出里有没有 `Blocked cross-origin request` ——
> 那通常意味着缺少 `allowedDevOrigins` 配置。

### 前端逻辑要可测

把纯逻辑放在 `apps/web/lib/`，组件只负责渲染与请求。
`lib/screening-rule.ts` 就是「编辑器行 ↔ Screening DSL」的转换逻辑，
用 Node 内置 `node:test` 测试，不引入 vitest / jest。

---

## 股票数据与搜索

### 数据模型

`services/analysis/app/domain/stock.py`（Python 侧）与 `packages/shared`（TS 侧）保持一致：

| 字段 | 说明 |
| --- | --- |
| `market` | 市场。当前仅 `CN`；`HK` / `US` 已预留 |
| `exchange` | 交易所。A 股用 `SSE` / `SZSE`，另保留 `BSE`（北交所）与 `HKEX` / `NASDAQ` / `NYSE` |
| `symbol` | 6 位代码，如 `600519` |
| `ts_code` | 带后缀代码，如 `600519.SH` |
| `name` | 股票简称，如 `贵州茅台` |
| `full_name` | 公司全称 |
| `pinyin` / `pinyin_initials` | 拼音与拼音首字母，入库时统一计算 |
| `currency` | 计价货币，缺省按市场取默认值（CN → `CNY`） |
| `status` | 上市状态：`listed` / `delisted` / `paused` / `unknown` |
| `listed_date` | 上市日期（`YYYY-MM-DD`）。**可选**：数据源未提供时为 `null`，不编造 |
| `aliases` | 常用简称，来自本地维护的别名表 |

> `listed_date` 只出现在**详情**接口（`GET /stocks/:symbol`）里。
> 搜索摘要的响应结构保持不变 —— 摘要是搜索命中的结构，
> 加减字段会改变搜索接口契约。

模型**没有**写死为「中国股票」：接入港股 / 美股时只需扩展 `Market` / `Exchange`
枚举与对应 Provider，搜索与 API 层无需改动。

### 股票基础信息数据源

数据源通过 `StockProvider` 抽象隔离，当前提供两个实现：

| Provider | 说明 | `is_live` |
| --- | --- | --- |
| `local-seed` | 本地样本数据（`seed_a_share.json`，56 只） | `false` |
| `tushare` | Tushare `stock_basic` 接口，只取股票基础信息 | 成功拉取后为 `true` |

通过 `.env` 切换：

```bash
STOCK_PROVIDER=local      # 默认，无需任何凭据
STOCK_ENABLE_FALLBACK=true

# 使用真实数据源时（Token 只放 .env，绝不入库）
STOCK_PROVIDER=tushare
TUSHARE_TOKEN=你的token

# 日线行情跟随 STOCK_PROVIDER；只有这两个是独立的
QUOTE_DEFAULT_DAYS=120    # 未指定时间窗时默认返回多少个交易日
QUOTE_MAX_DAYS=1000       # 单次请求的交易日上限
```

降级行为（**仅作用于股票基础信息**）：

- `tushare` 未配置 Token / 请求失败 → 自动降级到本地样本数据，
  响应的 `data_source.message` 会说明降级原因，`is_live` 为 `false`。
- 所有数据源都不可用 → `/stocks/*` 返回 **503**（`STOCK_DATA_UNAVAILABLE`），
  进程与 `/health` 不受影响。

> 日线行情**不参与**这套降级，见后文「日线行情」一节。

> Tushare 官方接口 <http://api.tushare.pro> 已确认可达，但本项目**没有可用 Token**，
> 因此当前 `is_live` 始终为 `false`。本地样本数据是真实存在的 A 股标的，
> 但只覆盖 56 只，**不是完整、权威的股票列表**。

### 搜索能力

搜索**完全由确定性算法完成，不使用任何大模型**，结果可复现、可解释。
每条命中都会返回 `match_type` 与 `score`。

| 输入 | 命中方式（`match_type`） |
| --- | --- |
| `600519` | `code_exact` |
| `600519.SH` / `sh600519` / `600519-SH` | `code_with_suffix` |
| `6005` | `code_prefix` |
| `贵州茅台` | `name_exact` |
| `茅台`（简称子串） | `name_contains` |
| `贵州茅台酒股份有限公司` | `full_name_contains` |
| `招行` / `中石油`（别名） | `alias_exact` |
| `guizhoumaotai` | `pinyin_exact` |
| `gzmt` | `pinyin_initials_exact` |
| `贵茅` / `gmt`（不连续子序列） | `fuzzy_subsequence` |

排序完全确定：评分降序 → 交易所顺序（SSE → SZSE → BSE）→ 代码升序。

### API

对外只暴露 Node API，Python 分析服务仅在内网被调用。

| 接口 | 说明 |
| --- | --- |
| `GET /stocks/search?q=茅台&limit=20` | 搜索。`q` 必填（空值返回 400），`limit` 取 0-50 |
| `GET /stocks/:symbol` | 按代码取详情，支持 `600519` / `600519.SH` / `SH600519` |
| `GET /stocks/:symbol/daily` | 日线行情，见下文「日线行情」 |

统一错误结构（所有服务一致，对应 `ApiErrorBody`）：

```json
{ "error": "VALIDATION_ERROR", "message": "查询关键词 q 不能为空" }
```

| 状态码 | 场景 |
| --- | --- |
| 400 | 参数校验失败（`q` 为空、`limit` 越界、起止日期颠倒） |
| 404 | 股票不存在（`NOT_FOUND`） |
| 422 | 上游 FastAPI 参数校验失败（`days` / 日期格式非法） |
| 502 | 上游返回内容无法解析（`ANALYSIS_INVALID_RESPONSE`） |
| 503 | 数据源不可用（`STOCK_DATA_UNAVAILABLE` / `QUOTE_PROVIDER_*`）或分析服务不可达（`ANALYSIS_SERVICE_UNAVAILABLE`） |

---

## 日线行情（Phase 2B-1）

### 数据流

```text
数据源（Tushare daily / 本地样本文件）
    ↓
QuoteProvider（统一接口）
    ↓
DailyQuote 领域模型（构造即校验 K 线自洽）
    ↓
API（GET /stocks/{symbol}/daily）
```

真实数据源与本地样本走**完全相同**的一条链路，上层不感知差别。

### 数据模型

`services/analysis/app/domain/quote.py` 与 `packages/shared` 的 `StockDailyQuote` 一致。
行情是**独立模型**，不塞进 `Stock`：

| 字段 | 说明 |
| --- | --- |
| `symbol` | 6 位代码 |
| `trade_date` | 交易日（`YYYY-MM-DD`） |
| `open` / `high` / `low` / `close` | 开高低收（元） |
| `volume` | 成交量（**手**） |
| `amount` | 成交额（**千元**）。数据源未提供时为 `null` |
| `pre_close` | 前收盘价（元）。数据源未提供时为 `null` |

量纲与 Tushare `daily` 接口保持一致，**不做换算** —— 静默换单位比报错更难发现。

模型在构造时就校验 K 线自洽（`low ≤ open ≤ high`、`low ≤ close ≤ high`、
`volume ≥ 0`、`high > 0`），自相矛盾的记录不会被静默接受。

**刻意不含**：任何技术指标、复权因子、复权价。复权口径属于数据层之外的决策，
提前在这里「帮忙」处理会让原始价与复权价无法区分。

### Provider

| Provider | 说明 | `is_live` |
| --- | --- | --- |
| `local-seed-quotes` | 本地样本行情（`seed_daily_quotes.json`，5 只 × 30 个交易日） | `false` |
| `tushare-daily` | Tushare `daily` 接口，只取原始 OHLCV | 成功拉取后为 `true` |

行情数据源**跟随 `STOCK_PROVIDER`**，不单独配置 —— 同一套配置下不应该出现
「股票列表来自 Tushare、行情来自本地样本」这种半真半假的组合。

`tushare-daily` 的失败路径全部明确报错，**绝不伪造行情**：

| 情况 | 行为 |
| --- | --- |
| 未配置 Token | `QUOTE_PROVIDER_NOT_CONFIGURED`，且不发起任何请求 |
| HTTP 错误 / 连接失败 / 超时 | `QUOTE_PROVIDER_REQUEST_FAILED` |
| 响应不是合法 JSON / 顶层不是对象 | `QUOTE_PROVIDER_REQUEST_FAILED` |
| 业务错误码非 0（Token 失效、权限不足、限流） | `QUOTE_PROVIDER_REQUEST_FAILED`（带错误码与原因） |
| 缺少 `data` / `fields` / `items` | `QUOTE_PROVIDER_REQUEST_FAILED` |
| 单行数据异常（缺字段、非数值、K 线矛盾） | 跳过该行；若**全部**行不可解析则报错 |

返回空列表只代表「该代码在请求窗口内确实没有行情」，不代表请求失败。

> **行情不做降级。** 与股票基础信息不同，真实行情源不可用时返回 503，
> **不会**回落到样本行情 —— 把样本数据混进真实链路等于伪造行情。
> 因此 `STOCK_PROVIDER=tushare` 但没配 Token 时，
> 股票列表会降级到样本数据，而行情接口会明确返回 503。

### 接口

```text
GET /stocks/{symbol}/daily?days=120&start_date=2026-01-01&end_date=2026-09-18
```

| 参数 | 说明 |
| --- | --- |
| `symbol` | 路径参数，支持 `600519` / `600519.SH` / `sh600519` |
| `days` | 只返回最近 N 个交易日（1-1000） |
| `start_date` / `end_date` | 交易日区间（含端点），格式 `YYYY-MM-DD` |

响应：

```json
{
  "symbol": "600519",
  "ts_code": "600519.SH",
  "name": "贵州茅台",
  "count": 2,
  "items": [
    {
      "symbol": "600519",
      "trade_date": "2026-09-17",
      "open": 1593.36, "high": 1606.1, "low": 1571.62, "close": 1576.3,
      "volume": 43003, "amount": 6823909.55, "pre_close": 1603.33
    }
  ],
  "data_source": { "provider": "local-seed-quotes", "is_live": false, "message": "⚠️ 这些日线行情是人工生成的样本数据…" }
}
```

`items` 按交易日**升序**；`count` 始终等于 `items.length`（不存在截断歧义）。

**时间窗语义**（`days` 与日期区间可组合，这套规则是刻意设计的）：

| 传参 | 行为 |
| --- | --- |
| 都不给 | 返回最近 `QUOTE_DEFAULT_DAYS`（默认 120）个交易日 |
| 只给 `days` | 返回最近 N 个交易日 |
| 只给 `start_date` / `end_date` | 返回该区间内的**全部**数据，**不套用默认天数** |
| 区间 + `days` | 在区间内取最近 N 个交易日 |

> 第二、三行是关键：如果给了明确区间还套默认 120 天，
> 用户「要了半年却只拿到 120 天」而界面上没有任何提示 —— 这是典型的静默错误。

错误行为：未收录的代码返回 **404**；区间起点晚于终点返回 **400**；
行情源不可用返回 **503**（带 `QUOTE_PROVIDER_*` 错误码）。

`is_live` 只在 `data_source` 里说明一次，**不会**重复写进每一条行情记录。

### 样本行情数据

`services/analysis/app/datasource/seed_daily_quotes.json`，**5 只股票 × 30 个交易日**：

- `_meta.kind = "mock"`、`_meta.is_live = false`
- 人工**确定性生成**（固定随机种子 + 固定日期窗口，仅排除周末、不含节假日日历），
  重复生成结果完全一致
- 只含 5 只标的，**不是真实行情、也不是真实历史交易记录**
- 加载时严格校验（结构、数值、K 线自洽、日期升序去重）；
  文件损坏时明确报错，而不是静默返回「这几天没行情」

| 代码 | 名称 | 交易所 |
| --- | --- | --- |
| `600519` | 贵州茅台 | SSE |
| `000858` | 五粮液 | SZSE |
| `600036` | 招商银行 | SSE |
| `000001` | 平安银行 | SZSE |
| `000333` | 美的集团 | SZSE |

---

## 智能选股（Phase 2A：确定性筛选引擎）

### 流程

```text
用户投资想法
    ↓
自然语言理解（Parser，Phase 2A 为 mock，不调用真实 LLM）
    ↓
结构化筛选规则（Screening DSL）
    ↓
规则校验（ScreeningValidator）
    ↓
用户确认 / 修改
    ↓
确定性筛选引擎（ScreeningEngine）
    ↓
候选股票 + 逐条判断结果
```

### Screening DSL

规则树是**递归**的：节点要么是条件（叶子），要么是逻辑组。

```text
rule      := condition | group
condition := { field, operator, value }
group     := { logic: "and" | "or" | "not", conditions: [rule, ...] }
```

顶层 `logic` 可省略（默认 `and`），因此下面两种写法等价：

```json
{ "conditions": [ { "field": "roe", "operator": ">=", "value": 15 } ] }
```

```json
{
  "logic": "and",
  "conditions": [
    { "field": "roe", "operator": ">=", "value": 15 },
    { "logic": "or", "conditions": [
        { "field": "pe", "operator": "<=", "value": 30 },
        { "field": "pb", "operator": "<=", "value": 4 }
    ] }
  ]
}
```

条件不是写死的 if/else，而是「字段 × 比较符 × 值」的通用组合：
新增字段只需在 `fields.py` 注册，执行器无需改动。

### 字段体系

完整清单见 `GET /screening/fields`。`kind` 决定当前是否可执行：

| kind | 字段 | 当前可执行 |
| --- | --- | --- |
| 财务 | `revenue` `revenue_growth` `net_profit` `net_profit_growth` `roe` `operating_cash_flow` `debt_ratio` | ✅ |
| 估值 | `pe` `pb` `dividend_yield` `market_cap` | ✅ |
| 趋势 | `revenue_trend` `net_profit_trend` `roe_trend` | ❌ 需要历史序列 |
| 技术 | `ma20` `ma60` `macd` `rsi` `volume` `support` `resistance` | ❌ 算法尚未实现 |

不可执行**不等于非法**：它们在语法上合法，校验时会返回
`UNSUPPORTED_CONDITION` 并说明原因，而不是含糊地报「字段不存在」。

技术条件连**字段间比较**都能表达，包括需求里给出的 `MA20 > MA60`：

```json
{ "field": "ma20", "operator": ">", "value": { "field_ref": "ma60" } }
```

它同样会在校验阶段以 `UNSUPPORTED_CONDITION` 明确拒绝执行 ——
规则类型已就位，等 Phase 2B 实现指标计算后把 `executable` 置为 true 即可生效。

### operator

| 分组 | 取值 | 说明 |
| --- | --- | --- |
| 数值比较 | `>` `>=` `<` `<=` `=` `between` `above` `below` | `above` / `below` 是 `>` / `<` 的同义写法 |
| 趋势状态 | `rising` `falling` `stable` | 只用于趋势字段，表达「状态」而非量级 |
| 逻辑组合 | `and` `or` `not` | |

> 量级比较（`above` / `below`）与状态判断（`rising` / `falling` / `stable`）刻意分开：
> 趋势字段只回答「在涨 / 在跌 / 平稳」，不回答「涨了多少」。

### value 的三种形态

| 形态 | 例子 | 适用 |
| --- | --- | --- |
| 数值 | `{ "field": "roe", "operator": ">=", "value": 15 }` | 绝大多数条件 |
| 区间数组 | `{ "field": "roe", "operator": "between", "value": [15, 40] }` | `between` |
| 枚举字符串 | `{ "field": "macd", "operator": "=", "value": "golden_cross" }` | 声明了 `allowed_values` 的字段 |
| 字段引用 | `{ "field": "ma20", "operator": ">", "value": { "field_ref": "ma60" } }` | 字段间比较，如 `MA20 > MA60` |

字段是否接受数值比较由字段元数据里的 `numeric_comparable` 决定：
MACD 两者都支持（`macd > 0` 与 `macd = golden_cross` 都合法），
趋势字段为 `false`（只能取 `rising` / `falling` / `stable`）。

### 校验器

`ScreeningValidator` 检查：字段是否存在、operator 是否适用于该字段、
value 类型是否正确、数值范围是否合法、AND/OR/NOT 结构是否合法、
是否存在空条件、是否存在无法执行的技术条件。

主要错误码：

| 错误码 | 含义 |
| --- | --- |
| `UNKNOWN_FIELD` / `UNKNOWN_OPERATOR` | 字段或比较符不存在 |
| `OPERATOR_NOT_ALLOWED` | 该 operator 不适用于此字段 |
| `MISSING_VALUE` / `INVALID_VALUE_TYPE` | 缺少 value / 类型不对 |
| `VALUE_OUT_OF_RANGE` / `VALUE_NOT_ALLOWED` | 数值越界 / 枚举取值非法 |
| `INVALID_RANGE` | `between` 的区间非法 |
| `EMPTY_CONDITIONS` / `INVALID_STRUCTURE` / `INVALID_LOGIC` | 结构问题 |
| `NOT_ARITY` | `NOT` 必须且只能有一个子条件 |
| `TOO_MANY_CONDITIONS` / `TOO_DEEP` | 条件数 / 嵌套层数超限 |
| `UNSUPPORTED_CONDITION` | 字段合法但当前阶段无法执行 |

每个错误都带 `code` + `path` + 可读 `message`，前端可直接定位到具体条件行。

### 执行器

`ScreeningEngine` **不返回简单的 true/false**，每只股票都会给出：

```json
{
  "name": "贵州茅台",
  "symbol": "600519",
  "passed": false,
  "passed_rules": ["净资产收益率 >= 15%", "市盈率 <= 30倍", "净利润增长率 > 10%"],
  "failed_rules": ["市净率 <= 4倍"],
  "conditions": [
    { "path": "conditions[3]", "label": "市净率 <= 4倍", "expected": 4, "actual": 9.1, "passed": false }
  ]
}
```

另外返回 `rule_statistics`（每条条件在整个股票池上的通过 / 不通过数量）。

关于结果条数，有三个字段，含义不同、不要混用：

| 字段 | 含义 |
| --- | --- |
| `matched_count` | 符合条件的**总数**，**不受 `limit` 影响** |
| `returned_count` | 本次实际返回的条数 |
| `truncated` | 是否因为 `limit` 被截断 |

这样即使用 `limit` 限制返回量，前端也能如实告诉用户「找到 9 只，本次展示前 3 只」，
而不是把 3 说成总数。

两条语义约定：

1. 某个条件所需的指标缺失时判定为**不满足**，同时 `actual` 为 `null`，
   以便区分「没数据」与「不达标」。
2. `passed_rules` / `failed_rules` 只是逐个叶子条件的结果，用于解释；
   **股票是否入选只看 `passed`**。在 OR / NOT 结构下，出现 failed 的叶子不代表被淘汰。

> **筛选与评分严格分离**：本阶段只回答「是否满足用户明确给出的条件」，
> 不做任何综合评分、权重排序或投资建议 —— 那属于后续阶段。

### 自然语言解析

`ScreeningParser` 是一个接口，Phase 2A 只实现确定性的 `MockScreeningParser`。

| 类型 | 例子 | `kind` | 需要确认 |
| --- | --- | --- | --- |
| 明确表述 | `ROE 大于 15` | `literal` | 否 |
| 模糊表述 | `ROE 较高` | `assumption` | **是** |

模糊表述**不会被静默转换**：解析结果里会写明「暂按 ROE ≥ 15% 理解」，
并把 `requires_confirmation` 置为 true，由用户确认或修改。

真实 LLM 接入属于后续阶段：届时新增一个 `ScreeningParser` 实现即可，
上层链路（校验 → 确认 → 执行）不用改动。

### 模拟数据

筛选指标来自 `services/analysis/app/screening/data/mock_metrics.json`，
共 16 只标的，全部是**人工编造的测试数据**。

- `_meta.kind = "mock"`、`_meta.is_live = false`
- **`GET /screening/fields` 与每次筛选响应都会带 `data_source`**，
  因此前端在用户「动手筛选之前」就已经提示了这是模拟数据，
  而不是等执行完才告知
- 股票池是进程级缓存的，指标以只读映射暴露，避免被调用方改坏
- 不提供任何技术指标数值（避免出现类似真实行情的数据）

### API

| 接口 | 说明 |
| --- | --- |
| `GET /screening/fields` | 字段与 operator 注册表 |
| `POST /screening/validate` | 校验规则。**规则不合法也返回 200**，用 `valid` 表达结论 |
| `POST /screening/run` | 执行筛选。规则不合法返回 400，`details.errors` 带完整问题列表 |
| `POST /screening/parse` | 自然语言 → 结构化规则 |

`run` 的请求体就是 DSL 本身，另可带 `universe`（当前仅 `mock`）、
`limit`（1-200）、`include_failed`（默认 true）。

---

## 健康检查

| 服务 | 接口 | 说明 |
| --- | --- | --- |
| API | `GET http://localhost:4000/health` | 存活检查，只反映进程状态 |
| API | `GET http://localhost:4000/health/db` | 数据库连通性；不可用时返回 503 |
| 分析服务 | `GET http://localhost:8000/health` | 存活检查 |

返回结构统一遵循 `@investbox/shared` 中的 `HealthReport`。

---

## 常用命令

在仓库根目录执行：

| 命令 | 作用 |
| --- | --- |
| `npm run dev:web` / `npm run dev:api` | 启动开发服务器 |
| `npm run lint` | ESLint 检查 web + api |
| `npm run typecheck` | TypeScript 类型检查（shared + api + web） |
| `npm test` | 跑 api 与 web 的测试（Node 内置 `node:test`） |
| `npm run build` | 构建 shared → api → web |

分析服务（在 `services/analysis` 下）：

| 命令 | 作用 |
| --- | --- |
| `ruff check .` / `ruff format --check .` | Python 代码检查与格式检查 |
| `pytest` | 运行测试（含筛选引擎的全部场景） |
| `uvicorn app.main:app --reload` | 启动开发服务器 |

---

## 架构约定

1. **端口**：web `3000` / api `4000` / analysis `8000` / postgres `5432`。
2. **环境变量**：每个服务只读取自己目录下的 `.env`；根目录 `.env` 供 `docker-compose` 与查阅使用。
3. **共享契约**：跨服务通用的类型与常量放在 `packages/shared`。线上字段统一用 `snake_case`，
   与 Python 侧原生字段一致，避免在代理层做字段转换。
4. **健康检查**：新增服务统一实现 `/health`，返回结构复用 `HealthReport`。
5. **数据源**：新增数据源实现 `StockProvider` 并在 `deps.create_provider` 中注册，
   不要绕过仓库直接访问网络。
6. **搜索**：保持在 `services/analysis/app/search/`，必须确定性、可解释，禁止引入大模型。
7. **数据库**：新增表结构按 `database/init/00N_xxx.sql` 递增编号追加，不修改历史脚本。
8. **前端**：页面在 `apps/web/app/`，可复用组件在 `apps/web/components/`。
   可测试的纯逻辑放 `apps/web/lib/`，组件不要塞业务规则。
   前端**只与 Node API 通信**，不直连 Python 分析服务。
9. **筛选引擎**：
   - 新字段一律在 `screening/domain/fields.py` 注册，不要在引擎里写 if/else 分支。
   - 执行器必须**可解释**：返回逐条条件的判断结果，不能只给 true/false。
   - **筛选与评分分离**：不要往 `engine.py` 里加综合评分或排序权重。
   - `parser/` 只负责「把话翻译成规则」，不得判断股票是否符合条件。
   - 新增解析器实现时，继承 `ScreeningParser` 并在 `deps.create_screening_parser` 注册。
10. **日线行情**：
    - 新增行情源实现 `QuoteProvider` 并在 `deps.create_quote_provider` 注册。
    - 行情与股票基础信息是**两个独立接口**，不要把行情字段塞进 `Stock`。
    - **行情不做降级**：真实源不可用就返回 503，绝不回落到样本行情。
    - **只放原始行情**：技术指标、复权价、趋势标签都不属于 `DailyQuote`。
    - 行情不参与启动期全量装载（按代码、按时间窗按需拉取）；
      全市场历史行情不可能也不应该载入内存。
    - 时间窗语义改动时，同步更新 `/stocks/{symbol}/daily` 的文档与测试
      （尤其是「给了区间就不套默认天数」这条）。
11. **数据完整性**：宁可报错也不要静默少给数据。
    典型反面例子：`quotes[-days:]` 在 `days == 0` 时退化成「取全部」；
    `matched_count = len(matched)` 在截断后失真。两者都已显式拦住并加测试。

### 后续阶段的扩展位置

| 后续能力 | 落点 |
| --- | --- |
| 真实财务数据源 | `services/analysis/app/datasource/` 新增 Provider |
| 复权处理（前复权 / 后复权） | 行情层之上新增独立模块；**不要**改 `DailyQuote` 的语义 |
| 技术指标计算（MA / MACD / RSI / KDJ） | 新增独立指标计算层，输入是 `DailyQuote` 序列，输出标量；再把 `screening/domain/fields.py` 里对应字段的 `executable` 置为 true |
| 趋势判断（需要历史序列） | 同上；建议在指标层就把趋势算成 `rising / falling / stable` 再交给筛选引擎，不要让序列进入执行器 |
| 行情落库 / 缓存 | `database/init/` 递增迁移脚本 + 在 Provider 内实现，保持对外接口不变 |
| 综合评分 | 新增独立模块，**不要**混进 `engine.py` |
| 真实 LLM 解析 | 新增 `ScreeningParser` 实现，替换 `deps.create_screening_parser` |
| 筛选结果持久化 / 股票详情页 | `database/init/` 迁移脚本 + `apps/web/app/` 新路由 |

---

## 安全约定

- 仓库中**不允许**出现真实 API Key、数据库密码、Token 等敏感信息。
- 所有 `.env` 均已被 `.gitignore` 忽略，仅提交 `.env.example`（只含占位值）。
- Tushare Token 只从 `.env` / 环境变量读取，代码中不写死。
- `NEXT_PUBLIC_` 前缀的变量会被注入浏览器端，**不得**用于存放密钥。
