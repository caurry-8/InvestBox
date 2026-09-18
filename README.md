# InvestBox

AI 股票研究与智能选股平台。

- **当前阶段：Phase 1 — A 股数据与智能股票搜索。**
- **当前市场：仅 A 股（CN）**，港股 / 美股为后续扩展预留（数据模型已支持）。
- **核心方向**：智能选股、财务分析、技术分析、估值、风险识别、AI 研究。
- **最高优先级**：后续的「智能选股引擎」。

> ⚠️ **数据源状态：真实数据源（Tushare）尚未连接。**
> 当前默认使用随仓库提交的**本地样本数据**（56 只股票，不是完整 A 股列表），
> 仅用于开发与测试。接口响应中的 `data_source.is_live` 会明确标记这一点。
> 请勿把搜索结果用于任何投资决策。

Phase 1 包含：A 股股票基础数据模型、可替换的数据源 Provider、
确定性的股票搜索引擎、股票 API 与前端搜索界面。

Phase 1 **不包含**：行情、K 线、财务指标、PE/PB/ROE、MA/MACD/RSI、
智能选股、自然语言筛选、AI 股票分析、新闻爬虫、回测、港股 / 美股数据。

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
│  │  └─ components/stock-search.tsx  # 股票搜索界面（客户端组件）
│  └─ api/                          # Node.js API 服务
│     ├─ src/
│     │  ├─ index.ts                # 进程入口（监听 / 优雅退出）
│     │  ├─ app.ts                  # Express 应用装配
│     │  ├─ config.ts               # 环境变量读取
│     │  ├─ db.ts                   # PostgreSQL 连接池（仅连通性检查）
│     │  ├─ routes/health.ts        # 健康检查
│     │  ├─ routes/stocks.ts        # 股票接口（校验 + 转发）
│     │  ├─ routes/stocks.test.ts   # 转发与降级测试（node:test）
│     │  ├─ services/analysis-client.ts  # 分析服务客户端
│     │  └─ utils/errors.ts         # 统一错误信息格式化
├─ services/
│  └─ analysis/                     # Python 分析引擎（股票数据与搜索的真正实现）
│     ├─ app/
│     │  ├─ main.py                 # FastAPI 入口 + lifespan 装载索引
│     │  ├─ config.py               # pydantic-settings 配置
│     │  ├─ deps.py                 # Provider / 仓库装配
│     │  ├─ repository.py           # 股票索引仓库（装载 + 降级）
│     │  ├─ errors.py               # 统一错误结构
│     │  ├─ domain/stock.py         # 股票领域模型
│     │  ├─ datasource/
│     │  │  ├─ base.py              # StockProvider 抽象
│     │  │  ├─ local.py             # 本地样本数据源
│     │  │  ├─ tushare.py           # Tushare 数据源
│     │  │  ├─ enrich.py            # 拼音 / 别名补全
│     │  │  ├─ aliases.py           # 本地维护的别名表
│     │  │  └─ seed_a_share.json    # 本地样本数据（56 只）
│     │  ├─ search/
│     │  │  ├─ pinyin.py            # 拼音 / 首字母计算
│     │  │  └─ engine.py            # 确定性搜索引擎
│     │  └─ routers/{health,stocks}.py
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

- 前端首页：<http://localhost:3000>
- 分析服务交互式文档：<http://localhost:8000/docs>
- 数据库（可选）：`docker compose up -d postgres`

> 前端的股票搜索依赖 **API 服务**，API 又依赖 **分析服务**。
> 三个都启动后才能搜到结果；分析服务未启动时，API 会返回 503 而不是崩溃。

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
| `aliases` | 常用简称，来自本地维护的别名表 |

模型**没有**写死为「中国股票」：接入港股 / 美股时只需扩展 `Market` / `Exchange`
枚举与对应 Provider，搜索与 API 层无需改动。

### 数据源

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
```

降级行为：

- `tushare` 未配置 Token / 请求失败 → 自动降级到本地样本数据，
  响应的 `data_source.message` 会说明降级原因，`is_live` 为 `false`。
- 所有数据源都不可用 → `/stocks/*` 返回 **503**（`STOCK_DATA_UNAVAILABLE`），
  进程与 `/health` 不受影响。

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

统一错误结构（所有服务一致，对应 `ApiErrorBody`）：

```json
{ "error": "VALIDATION_ERROR", "message": "查询关键词 q 不能为空" }
```

| 状态码 | 场景 |
| --- | --- |
| 400 | 参数校验失败（`q` 为空、`limit` 越界） |
| 404 | 股票不存在（`NOT_FOUND`） |
| 422 | 上游 FastAPI 参数校验失败 |
| 502 | 上游返回内容无法解析（`ANALYSIS_INVALID_RESPONSE`） |
| 503 | 数据源不可用（`STOCK_DATA_UNAVAILABLE`）或分析服务不可达（`ANALYSIS_SERVICE_UNAVAILABLE`） |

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
| `npm run build` | 构建 shared → api → web |
| `npm run test --workspace @investbox/api` | API 代理层测试（Node 内置 `node:test`） |

分析服务（在 `services/analysis` 下）：

| 命令 | 作用 |
| --- | --- |
| `ruff check .` / `ruff format --check .` | Python 代码检查与格式检查 |
| `pytest` | 运行测试 |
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

### 后续阶段的扩展位置

| 后续能力 | 落点 |
| --- | --- |
| 智能选股引擎 | `services/analysis/app/` + `apps/api/src/routes/` |
| 行情 / 财务数据源 | `services/analysis/app/datasource/` 新增 Provider |
| 财务 / 技术指标计算 | `services/analysis/app/` |
| 股票数据持久化 | `database/init/` 新增迁移脚本 + 仓库层改为查库 |
| 股票详情页 / K 线 | `apps/web/app/` 新增路由 |

---

## 安全约定

- 仓库中**不允许**出现真实 API Key、数据库密码、Token 等敏感信息。
- 所有 `.env` 均已被 `.gitignore` 忽略，仅提交 `.env.example`（只含占位值）。
- Tushare Token 只从 `.env` / 环境变量读取，代码中不写死。
- `NEXT_PUBLIC_` 前缀的变量会被注入浏览器端，**不得**用于存放密钥。
