# InvestBox

AI 股票研究与智能选股平台。

- **当前阶段：Phase 0 — 项目初始化**，只搭建可运行的工程骨架。
- **当前市场：仅 A 股（CN）**，港股 / 美股为后续扩展预留。
- **核心方向**：智能选股、财务分析、技术分析、估值、风险识别、AI 研究。
- **最高优先级**：后续的「智能选股引擎」。

> Phase 0 **不包含任何业务功能**：没有股票搜索、行情、财务指标、PE/PB/ROE、MA/MACD/RSI、智能选股、AI 分析、新闻爬虫、回测，也没有接入任何真实股票数据源。

---

## 技术栈

| 层 | 技术 | 版本 |
| --- | --- | --- |
| 前端 | Next.js（App Router）+ React + TypeScript | Next 16.3.5 / React 19.2.8 / TS 5.x |
| API | Node.js + Express + TypeScript | Node 22 / Express 5.2.1 |
| 分析引擎 | Python + FastAPI + Uvicorn | Python 3.13 / FastAPI 0.141.1 |
| 数据库 | PostgreSQL（本阶段仅配置，未接入数据） | 17（Docker 镜像） |
| 包管理 | npm workspaces（Node 部分） | npm 10.x |

---

## 目录结构

```text
InvestBox/
├─ apps/
│  ├─ web/                    # Next.js 前端
│  │  ├─ app/                 # App Router 页面
│  │  ├─ next.config.ts
│  │  └─ package.json
│  └─ api/                    # Node.js API 服务
│     ├─ src/
│     │  ├─ index.ts          # 进程入口（监听 / 优雅退出）
│     │  ├─ app.ts            # Express 应用装配
│     │  ├─ config.ts         # 环境变量读取
│     │  ├─ db.ts             # PostgreSQL 连接池（仅连通性检查）
│     │  └─ routes/health.ts  # 健康检查路由
│     └─ package.json
├─ services/
│  └─ analysis/               # Python 分析引擎
│     ├─ app/
│     │  ├─ main.py           # FastAPI 入口
│     │  ├─ config.py         # pydantic-settings 配置
│     │  └─ routers/health.py
│     ├─ tests/
│     ├─ requirements.txt
│     ├─ requirements-dev.txt
│     └─ pyproject.toml       # ruff / pytest 配置
├─ packages/
│  └─ shared/                 # 跨服务共享类型与常量
│     ├─ src/index.ts
│     └─ tsconfig.json
├─ database/
│  ├─ init/001_init.sql       # 最小初始化脚本（无股票表）
│  └─ README.md
├─ docker-compose.yml         # 本地 PostgreSQL（可选）
├─ package.json               # npm workspaces 根
├─ .env.example               # 环境变量示例（仅占位值）
└─ .gitignore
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
| PostgreSQL / psql | 可选，Phase 0 不依赖 | ❌ 未安装 |

Docker 与 PostgreSQL 未安装**不影响** Phase 0 运行，三个服务均可正常启动。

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
# Windows (Git Bash)
source .venv/Scripts/activate
# macOS / Linux
# source .venv/bin/activate
pip install -r requirements-dev.txt
cd ../..
```

> `npm install` 会通过根目录的 `postinstall` 自动构建 `packages/shared`；
> 此外 `dev:web` / `dev:api` / `build` / `typecheck` 都会先构建一次 shared，
> 因此正常情况下无需手动执行 `npm run build:shared`。

---

## 启动

三个服务需要分别在独立终端启动。

### 1. 前端（http://localhost:3000）

```bash
npm run dev:web
```

### 2. API 服务（http://localhost:4000）

```bash
npm run dev:api
```

### 3. 分析服务（http://localhost:8000）

```bash
cd services/analysis
source .venv/Scripts/activate   # Windows；macOS/Linux 用 .venv/bin/activate
uvicorn app.main:app --reload --port 8000
```

交互式 API 文档：<http://localhost:8000/docs>

### 4. PostgreSQL（可选）

```bash
docker compose up -d postgres
```

---

## 健康检查

| 服务 | 接口 | 说明 |
| --- | --- | --- |
| API | `GET http://localhost:4000/health` | 存活检查，只反映进程状态 |
| API | `GET http://localhost:4000/health/db` | 数据库连通性；不可用时返回 503 |
| 分析服务 | `GET http://localhost:8000/health` | 存活检查 |

API 与分析服务的健康检查返回结构统一遵循 `@investbox/shared` 中的 `HealthReport`：

```json
{
  "status": "ok",
  "service": "api",
  "version": "0.1.0",
  "timestamp": "2026-09-18T13:09:56.000Z",
  "environment": "development"
}
```

---

## 常用命令

在仓库根目录执行：

| 命令 | 作用 |
| --- | --- |
| `npm run dev:web` | 启动前端开发服务器 |
| `npm run dev:api` | 启动 API 开发服务器（热重载） |
| `npm run lint` | ESLint 检查 web + api |
| `npm run typecheck` | TypeScript 类型检查（shared + api + web） |
| `npm run build` | 构建 shared → api → web |

分析服务（在 `services/analysis` 下）：

| 命令 | 作用 |
| --- | --- |
| `ruff check .` | Python 代码检查 |
| `pytest` | 运行测试 |
| `uvicorn app.main:app --reload` | 启动开发服务器 |

---

## 架构约定

1. **端口**：web `3000` / api `4000` / analysis `8000` / postgres `5432`。
2. **环境变量**：每个服务只读取自己目录下的 `.env`，互不干扰；根目录 `.env` 供 `docker-compose` 与统一查阅使用。
3. **共享契约**：跨服务通用的类型与常量放在 `packages/shared`，不要在各服务里重复定义。
4. **健康检查**：新增服务时统一实现 `/health`，返回结构复用 `HealthReport`。
5. **数据库**：新增表结构按 `database/init/00N_xxx.sql` 递增编号追加，不修改历史脚本。
6. **扩展新功能**：业务路由放在 `apps/api/src/routes/`，分析逻辑放在 `services/analysis/app/`，两者通过 HTTP 通信。

### 后续阶段的扩展位置

| 后续能力 | 落点 |
| --- | --- |
| 智能选股引擎 | `services/analysis/app/` + `apps/api/src/routes/` |
| 财务 / 技术指标计算 | `services/analysis/app/` |
| 数据源接入（行情、财报） | 新增 `services/analysis/app/datasource/` |
| 股票数据表 | `database/init/` 新增迁移脚本 |
| 前端页面 | `apps/web/app/` |

---

## 安全约定

- 仓库中**不允许**出现真实 API Key、数据库密码、Token 等敏感信息。
- 所有 `.env` 均已被 `.gitignore` 忽略，仅提交 `.env.example`（只含占位值）。
- `NEXT_PUBLIC_` 前缀的变量会被注入浏览器端，**不得**用于存放密钥。
