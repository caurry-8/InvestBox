# InvestBox

> Windows 开发环境当前使用仓库根目录 `.venv-py313`（CPython 3.13 x64），桌面启动、模拟验收、构建及同步脚本均使用它。旧文档中的 `services/analysis/.venv` 命令保留为历史说明，不再是当前默认路径。在 `services/analysis` 下运行 Python 时请使用 `../../.venv-py313/Scripts/python.exe`；创建和安装步骤见 `apps/desktop/README.md`。旧环境不要删除或覆盖。

**A 股全市场智能选股工具。**

- 用一句话告诉它你想找什么样的股票，AI 只负责把话翻译成明确的筛选条件，
- 你确认之后，由确定性引擎逐只计算 —— 哪只股票入选由规则说了算，不是模型说了算。
- 条件可以直接改，改完点「重新筛选」就重新跑一遍，不再过一遍模型。

> **V1 范围**：自然语言 → 解析 → 确认 → 执行 → 结果 → 改条件再筛。这条闭环是 V1 的全部。
> **不做的事**：评分、排名、涨跌预测、买卖建议、回测、新闻、自选股、模拟交易、券商接口、
> 单股研究新功能。每一项都明确写在「刻意不做」的边界里。
> **支持的市场**：当前仅 A 股。港股 / 美股模型已预留，但本阶段不在 V1 范围内。

## 当前能力

`/screening` 一条自然语言（如「找 ROE 超过 15%、PE 小于 30 的股票」）就能跑出一份筛选结果，
涵盖基本面、估值、行情、技术四类条件：

| 分组 | 字段 |
| --- | --- |
| **财务** | 营收（`revenue`）、营收增速（`revenue_growth`）、净利润（`net_profit`）、净利润增速（`net_profit_growth`）、ROE（`roe`）、经营现金流（`operating_cash_flow`）、负债率（`debt_ratio`） |
| **估值** | PE（`pe`）、PB（`pb`）、股息率（`dividend_yield`）、市值（`market_cap`） |
| **行情** | 涨跌幅（`change_pct`）、换手率（`turnover_rate`）、量比（`volume_ratio`） |
| **技术** | MA20、MA60、MA20 / MA60 趋势（`rising` / `falling` / `stable`）、MACD（DIF / DEA / Histogram）、MACD 金叉 / 死叉（`golden_cross` / `death_cross`）、RSI14、当日成交量（`volume`）、成交量均线（`volume_ma20`） |

完整的当前可执行字段清单在 `GET /screening/fields`，`/screening/run` 响应里也有逐条说明。

> **自然语言只是条件输入方式**。无论是手写的 JSON 规则，还是 AI 解析出来的规则，都走同一条
> 确定性筛选引擎——计算结果完全一致。这条边界任何阶段都不动。
>
> 不做综合评分，不做趋势预测，不给买卖建议。某只股票入选，只因为你明确给出的条件
> 它满足了，与涨跌预期无关。

---

## 数据来源与「无 Token 也能跑」

`STOCK_PROVIDER` **只接受三个取值**，配置层（`app/config.py` 的 `StockProviderName`）
与工厂层（`app/deps.py` 的 `create_provider` / `create_*_provider`）必须一致：

| 取值 | 筛选时读哪里 | 用途 |
| --- | --- | --- |
| `local` | 本地样本（56 只） | 默认；开发 / 单测，无需任何凭据 |
| `sqlite` | 本地 SQLite 缓存 | **推荐生产**；由 `app.sync` 从 Tushare 落地 |
| `tushare` | Tushare 实时接口 | 已废弃，仅保留兼容 |

> ⚠️ 新增取值时必须**同时**改 `StockProviderName` 与对应 factory ——
> 只改一边会让 `STOCK_PROVIDER=<新值>` 在 `Settings()` 构造时直接
> `ValidationError`，服务根本起不来（`sqlite` 就踩过这个坑）。
> `tests/test_deps.py::TestSqliteProviderConfig` 与
> `tests/test_sync_cli_config.py` 把这两层锁在一起。

V1 项目仍然内置了一份**本地演示数据**（基础信息 56 只、行情 / 财务 / 估值 各 5 只），
**没有 Tushare Token 也能立刻启动 `STOCK_PROVIDER=local` 模式**。

Phase Real Data V1 起，推荐配置是 **`STOCK_PROVIDER=sqlite`**：
筛选引擎从本地 SQLite 读取，由 `python -m app.sync.cli bootstrap`
从 Tushare 落地数据；SQLite 库为空时明确报
`STOCK_PROVIDER_NOT_CONFIGURED` / `STOCK_DATA_UNAVAILABLE`，
**即使 `STOCK_ENABLE_FALLBACK=true` 也不会**回落到 56 只 demo 股票
（该开关只对 `tushare` 生效）。

要切换到真实数据，按以下顺序操作：

```bash
# services/analysis/.env
STOCK_PROVIDER=sqlite
TUSHARE_TOKEN=你的token
# 可选：SQLITE_PATH 指定库文件；留空则用 INVESTBOX_DB_PATH 或 database/investbox.db。
# sync CLI 与服务端读的是同一个文件，两边配置必须一致。

# 首次：初始化（拉全 A 股 + 200 自然日历史 + 财务 + 估值 + 技术指标）
cd services/analysis && source .venv/Scripts/activate
python -m app.sync.cli bootstrap

# 之后：每个交易日盘后增量同步
python -m app.sync.cli sync                # 跑全链路（universe → 行情 → 财务 → 估值 → 技术）
python -m app.sync.cli sync --type=daily_quote   # 只补今日行情
python -m app.sync.cli status              # 看当前数据底座状态
python -m app.sync.cli verify              # 校验一致性
```

Token 只放在 `.env`（`.gitignore` 已覆盖），**不要提交到 git**。

数据落地后所有筛选请求都从本地 SQLite 读，**不再实时调 Tushare**——
满足"筛选请求不得直接依赖 Tushare 网络请求"。

## 5 分钟跑起来

```bash
# 1. 装 Node 侧依赖（会自动构建 packages/shared）
npm install

# 2. 复制环境变量（全部用默认值即可，没有 Tushare Token 也能跑——见 STOCK_PROVIDER）
cp .env.example .env
cp apps/api/.env.example apps/api/.env
cp apps/web/.env.example apps/web/.env
cp services/analysis/.env.example services/analysis/.env

# 3. 装 Python 依赖
cd services/analysis
python -m venv .venv
# Windows (Git Bash)：source .venv/Scripts/activate
# macOS / Linux：    source .venv/bin/activate
pip install -r requirements-dev.txt
cd ../..

# 4. （可选）连接真实数据：先一次性 bootstrap，之后每天盘后增量 sync
cd services/analysis && source .venv/Scripts/activate
python -m app.sync.cli bootstrap           # 首次：拉全 A 股 + 历史 + 财务 + 估值 + 技术
python -m app.sync.cli status             # 检查数据底座是否就绪

# 5. 分别在三个终端启动三个服务
npm run dev:web                            # 前端        :3000
npm run dev:api                            # API         :4000
cd services/analysis && source .venv/Scripts/activate \
  && uvicorn app.main:app --port 8000      # 分析服务    :8000
```

打开 <http://localhost:3000> 就能看到首页，**核心入口是「开始智能选股」** → <http://localhost:3000/screening>。
首页与 /screening 顶部会显示「A 股股票池 / 数据日期 / 同步时间 / 状态」徽标
（来自 `GET /data/status`）。

> 前端依赖 API 服务，API 依赖分析服务。三个都起来才能执行筛选。
>
> **数据模式**（`services/analysis/.env` 的 `STOCK_PROVIDER`）：
> - `local` —— 内置样本数据，开发 / 单测；
> - `sqlite`（推荐生产）—— 本地 SQLite，由 `python -m app.sync.cli` 从 Tushare 写入；
> - `tushare` —— 已废弃，仅保留兼容。
>
> 没有 Tushare Token 时：`local` 模式可跑；`sqlite` / `tushare` 模式报 `*_PROVIDER_NOT_CONFIGURED`，
> 页面顶部徽标给出明确原因 —— 不再悄悄回落到 56 只 demo 股票。

### 盘后自动同步（已注册到 Windows 任务计划程序）

`python -m app.sync.cli sync` **幂等**可重复执行；当天已同步则秒级返回
（窗口内没有缺失交易日时**一个 `daily` 请求都不发**）。

`tasks/sync-data.ps1` 是给自动化用的**薄封装**（它自己不实现任何同步逻辑，
只负责「用 `.venv` 的解释器 + 在 `services/analysis` 下 + 记日志 + 透传退出码」）：

```powershell
# 手工跑一次增量同步（等价于 python -m app.sync.cli sync）
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tasks\sync-data.ps1

# 只跑某一类，或指定库
... -File tasks\sync-data.ps1 -Command sync -Type daily_quote
```

日志落在 `tasks/logs/sync-YYYYMMDD-<command>.log`（已被 `.gitignore` 的 `*.log` 覆盖）。

#### 已注册的计划任务

| 项 | 值 |
| --- | --- |
| 任务 | `\InvestBox\DailySync`（Task Scheduler 文件夹 `\InvestBox`） |
| 触发器 | **4 个**每日触发器：`16:00` / `17:00` / `18:00` / `19:00`（数据源分批发布，多跑几次比猜时间可靠） |
| 操作 | `C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe` |
| 参数 | `-NoProfile -ExecutionPolicy Bypass -File "D:\...\InvestBox\tasks\sync-data.ps1"` |
| 起始于 | `D:\...\InvestBox` |
| 执行用户 | 当前用户，`RunLevel=Limited`（**不需要管理员**） |
| 错过触发 | `StartWhenAvailable=true` —— 关机/休眠错过 16:00 时，开机后补跑一次 |
| 重复实例 | `IgnoreNew`（已在跑就不叠跑） |
| 单次上限 | 30 分钟 |

**它不假设哪天是交易日**：是否有新数据完全由同步逻辑自己判断
（周末/节假日 `daily` 返回 0 行 → 一行都不写）。

重新安装 / 卸载：

```powershell
# 幂等：同名任务原地覆盖，不会产生第二个
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tasks\register-scheduled-task.ps1

Unregister-ScheduledTask -TaskName DailySync -TaskPath '\InvestBox\' -Confirm:$false
```

> ⚠️ **「不登录桌面也能跑」需要管理员。** 非管理员的 `S4U` 登录类型会被
> Task Scheduler 拒绝（实测 `拒绝访问`），脚本会自动退化成 `InteractiveToken` ——
> 也就是**当前用户已登录时才会运行**（锁屏算已登录，注销/未登录不算）。
> 想要 24×7 不依赖登录，用**管理员**身份重跑一次注册脚本即可：
>
> ```powershell
> Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','D:\...\InvestBox\tasks\register-scheduled-task.ps1'
> ```
>
> 注意：`schtasks.exe` 在本机被安全策略拉黑，请用上面的 PowerShell cmdlet 方式，
> 不要用 `schtasks /Create`。

无需 Windows 服务或 Docker，也没有常驻 daemon —— 任务跑完就退出。

#### 交易日历（`trade_cal`）不可用时会怎样

`trade_cal` 只是**辅助**数据源，实测配额极不稳定（1 次/分钟 ~ 1 次/小时）。
它挂掉**不会**让当日行情丢失：`daily` 会退化为「按自然日逐日探测」——
只看「本地最新行情之后 → 今天」（默认最多 10 个自然日，`SYNC_FALLBACK_WINDOW_DAYS`），
逐日请求 `daily`，**有返回才写入**。周末与法定节假日因为只会返回 0 行而天然被排除，
全程没有任何「今天是交易日」的假设。

> `tasks/*.ps1` 必须保存为 **UTF-8 with BOM**：PS 5.1 在无 BOM 时按系统 ANSI
> 代码页解码脚本文件，里面的中文会变成乱码（ASCII-only 的脚本不受影响）。

详细命令、错误码、目录结构见下面各章节。

#### 交易日历（`trade_cal`）不可用时会怎样

`trade_cal` 只是**辅助**数据源，实测配额极不稳定（1 次/分钟 ~ 1 次/小时）。
它挂掉**不会**让当日行情丢失：`daily` 会退化为「按自然日逐日探测」——
只看「本地最新行情之后 → 今天」（默认最多 10 个自然日，`SYNC_FALLBACK_WINDOW_DAYS`），
逐日请求 `daily`，**有返回才写入**。周末与法定节假日因为只会返回 0 行而天然被排除，
全程没有任何「今天是交易日」的假设。

详细命令、错误码、目录结构见下面各章节。

## 第一原则

```text
AI 负责理解  →  把自然语言变成结构化筛选规则
程序负责计算  →  用确定性算法判断每只股票是否满足条件
```

大模型**永远不参与**「某只股票是否进入结果」的判断。

自然语言解析可以走真实 LLM（`SCREENING_PARSER=llm`），但**边界没有任何松动**：
模型只输出 Screening DSL，输出结果与用户手写规则走**同一个** `ScreeningValidator`，
执行仍然完全由确定性引擎完成。模型接触不到股票池、行情、财务或估值数据。

另一条同样重要的边界：**解析 ≠ 执行**。
解析成功只是把「我理解成了什么」摆给用户看，
真正调用 `/screening/run` 必须由用户点「确认并筛选」触发。

技术指标同样如此：全部由确定性算法算出，不含任何模型成分。

## 各阶段范围

**Phase 1**：A 股股票基础数据模型、可替换的数据源 Provider、确定性股票搜索、股票 API 与前端搜索界面。

**Phase 2A**：Screening DSL、字段 / operator 体系、规则校验器、
确定性筛选执行器、自然语言解析接口（mock）、筛选 API 与前端筛选器原型。

**Phase 2B-1**：独立的 Quote 领域模型与 `QuoteProvider` 抽象、
Tushare 日线 Provider、本地样本行情 Provider、日线行情 API
（真实源与样本源走**同一套接口**）。

**Phase 2B-2A**：纯技术指标计算层 `DailyQuote[] → TechnicalMetrics`
（MA20 / MA60 及趋势、MACD DIF / DEA / Histogram / 金叉死叉、RSI14、
成交量与成交量均线）。只做计算，不接筛选、不新增 API。

**Phase 2B-2B**：把 `TechnicalMetrics` 接入确定性筛选引擎 ——
技术字段成为可执行的筛选条件（数值、状态、字段间比较），
数据不足一律判定为不满足。仍然**不新增任何 API**，也不改自然语言 Parser。

**Phase 2B-3**：新增 `universe=a_share` 股票池 ——
把「股票列表 → 日线行情 → 技术指标 → 筛选标的」整条链路接起来，
让 A 股股票池真正能执行技术条件；同时引入**股票池能力模型**与
**逐标的数据状态**（`evaluated` / `insufficient` / `unavailable`），
并把统计口径拆成 `evaluated_count` / `skipped_count` / `data_unavailable_count`。

**Phase 2B-4B**：A 股估值数据层 —— 独立的 `ValuationMetrics` 领域模型与
`ValuationProvider` 抽象、Tushare 估值 Provider（`daily_basic`）、
本地样本估值 Provider，4 个估值字段（PE / PB / 股息率 / 市值）接入筛选。
`universe=a_share` 的能力从 `technical + financial` 扩展为
`technical + financial + valuation`，并按规则实际需要的维度取数。
仍然**不新增任何 API、不改前端、不改指标算法**。

**Phase 2B-5**：Screening 全链路验收与稳定化 —— 不新增功能、不改
ScreeningEngine 的 AND / OR / NOT 语义、不新增数据源、不做 UI 改造；只做：

- **字段完整性验收**：财务 7 + 估值 4 + 技术 11 = 22 个可执行字段，5 个不可执行字段
  （3 个财务趋势 + 支撑位 / 压力位），与 `/screening/fields` 响应严格一致；
- **DSL 全面回归**：数值 / 趋势 / 字段间 / between / AND / OR / NOT / 嵌套 / 混合
  全覆盖，每一类非法规则都有明确的 `code`；
- **三维按需取数**：纯财务 / 纯估值 / 纯技术 / 财务+技术 / 三域同时 ——
  数据来源标记只点出实际用到的维度；
- **缺失值与异常值**：`None` / `NaN` / `Infinity` / `"N/A"` / `"-"` / `"null"` /
  `bool` 全部拒绝进入筛选引擎；显式的 `PE = 0` / `PE < 0` / `market_cap = 0`
  按合法数值处理；
- **数据源失败与熔断**：单只失败不拖垮整池；连续失败触发熔断；
  全部不可用返回 503，绝不降级到样本数据；
- **API 契约验收**：`/screening/fields` / `/screening/validate` /
  `/screening/run` / `/screening/parse` 的请求 / 响应 schema 冻结；
- **业务级回归**：固定 5 个用例在 `mock` 与 `a_share` 上稳定通过。

新增测试 97 个，全部通过；pytest 总数 1071 → 1168。该阶段**未发现需要修改
的功能性 bug**，仅补充验收测试与文档。

**Phase 3.1**：LLM Screening Parser —— 第一条真正跑起来的 AI 链路，
但 AI **永远停在 Screening DSL 这一层**：

```text
用户自然语言 → LLMScreeningParser → Screening DSL → Validator → 结构化规则
```

- 新增 `LLMScreeningParser`（`app/screening/parser/llm.py`），与
  `MockScreeningParser` 实现同一个 `ScreeningParser` 接口，由
  `SCREENING_PARSER` 配置二选一；**默认仍是 `mock`**，未配置 LLM 的环境不受影响；
- 新增 `LLMTransport` 抽象（`llm_transport.py`）+ OpenAI 兼容实现，
  HTTP / 鉴权 / 超时 / 错误码映射与解析逻辑分离，测试注入
  `MockLLMTransport`，**永不依赖真实 API**；
- system prompt 由**字段注册表生成**（`prompt.py`），只暴露可执行的 22 个字段，
  字段一变提示词立刻跟着变，不存在第二份手写清单；
- 模型输出沿用项目既有的 DSL JSON（不另造一套），外层套 `assumptions` /
  `warnings` 元信息，失败时返回 `{"error": {...}}`；
- **输出必须过 `ScreeningValidator`**，与用户手写规则走完全相同的校验 ——
  不会因为「来自 AI」而放行；
- 模糊表述（「ROE 比较高」）一律返回 `PARSER_AMBIGUOUS`，
  **绝不自行编造用户没说的阈值**；
- `/screening/parse` 的响应 schema 未变，前端零改动。

该阶段**只做 Parser**：不执行筛选、不自动 run、不产生评分 / 推荐 / 买卖建议，
仍然没有接触任何股票数据。

新增测试 112 个（LLM 解析 107 + 装配 5），全部通过；pytest 总数 1168 → 1280。
Node API 新增 2 条透传测试，总数 36 → 38。

**Phase 3.2**：把上面那条链路接成**用户闭环** ——
「解析」与「执行」明确分成两步，**用户确认是执行筛选的必要步骤**：

```text
自然语言
   ↓
Parser（mock / llm，由服务端 SCREENING_PARSER 决定）
   ↓
展示 AI 理解的结构化条件（递归展开，不给用户看 JSON）
   ↓
用户确认  ←── 关键：到这里为止一条 /screening/run 请求都没有发出去
   ↓
确定性筛选（复用解析出来的那份 rule，不重新问模型）
   ↓
结果（统计口径 + 匹配股票 + 逐条判断）
```

- 新增 `apps/web/lib/screening-flow.ts`：工作流的**纯逻辑**（reducer + 守卫 +
  错误文案 + 规则递归展示 + 请求封装）。抽出来的理由和 `screening-rule.ts`
  一样 —— 「没确认就不执行」这件事靠肉眼看页面是看不出问题的，
  必须能用单元测试直接断言「某个时刻发出了几个请求」；
- `apps/web/components/screening-builder.tsx` 重组为四个区域：
  **输入区 → AI 理解区 → 手动调整（可选）→ 结果区**；
- **不确认就不执行**：解析成功只是进入 `needs_confirmation`，
  此时没有任何 `/screening/run` 请求；只有点击「确认并执行」才执行；
- **改输入即作废**：输入一变，之前解析出来的规则立刻失效，
  不能拿着 A 的规则去跑 B 的输入；
- **执行复用解析结果**：执行时直接用 `parseResult.rule`，不会重新过一遍模型 ——
  同一句话重复解析可能得到不同规则，「我确认的到底是哪条」必须唯一；
- 错误分两层展示（解析类 503 / 执行类），全部转成中文可读提示，
  不做 stack trace 透出；
- 顺带修掉一个**集成层的隐形 bug**：Node 代理的通用超时是 5 秒，
  而 `LLM_TIMEOUT` 默认 30 秒 —— llm 模式下所有解析都会在代理层被掐断。
  现在 `/screening/parse` 走独立的 `ANALYSIS_PARSE_TIMEOUT_MS`（默认 45 秒）。

本阶段前端零外部依赖（没有引入状态管理库或 UI 框架），
后端只改了代理超时配置与阶段标识。

新增测试 82 个（Web 80 + API 2），全部通过；Web 测试 25 → 105，Node API 38 → 40。

**Phase 4.1**：单股研究页 —— 把**已经有**的数据变成一页可用的研究页。

```text
股票搜索 → 点击某只股票 → /stocks/{symbol}
```

- 新增 `GET /stocks/{symbol}/research`：一次返回股票基础信息、日线行情
  （含最新一根与完整序列）、技术指标、财务、估值，以及**逐域的 data_status**；
- **只装配，不新增计算**：技术指标复用 `app.indicators.compute_technical_metrics`，
  财务 / 估值分别复用既有的 `FinancialProvider` / `ValuationProvider`；
  没有复制任何计算逻辑（有一条测试逐字段比对接口结果与直接调用指标层的结果）；
- **局部不可用不影响整体**：某一域拿不到数据时接口仍返回 200，
  该域在 `data_status` 里标成 `unavailable`，数值为 `null` ——
  「财务源没配置」不会表现成「这只股票打不开」；
- **缺失一律 `null`，绝不用 `0` 顶替**；前端把它们统一显示为「暂无数据」，
  而真正的 `0` 照常显示为 0（两条规则都有测试守住）；
- 新增页面 `/stocks/[symbol]`：股票头部 → 财务概览（盈利能力 → 成长能力 →
  现金流 → 风险）→ 估值 → 技术状态 → 股价走势折线图 → 数据状态；
- 走势图只画「日期 + 收盘价」：不做 K 线、不做复权、不做缩放、不叠加指标；
  **涨红跌绿**（中国市场口径）；
- 搜索结果的点击目标改为单股研究页（复用现有搜索组件，没有另写一套）；
- 当前数据源不提供行业字段，页面明说「暂未收录」，**不编造一个行业**。

本阶段不新增数据库、不引入新数据源、不改技术指标算法、不改 ScreeningEngine /
DSL / 自然语言确认逻辑，也不做评分、排名、预测或买卖建议。

新增测试 102 个（Python 38 + Web 53 + API 8 + 其他 3），全部通过；
pytest 1280 → 1318，Web 105 → 158，Node API 40 → 48。

**Phase 4.1 起单股研究页已冻结**：后续阶段不再往里加功能。

**Phase 4.2（当前）**：把 `/screening` 做成 InvestBox 的**核心产品页面**。
本阶段**只改前端展示**，后端一个字节都没动 —— 没有新接口、没有新字段、
没有新数据源。

```text
自然语言 → 解析 → 展示 AI 理解的条件 → 用户确认 → 确定性执行 → 结果 → 改条件 → 再筛选
```

页面结构从「工具式表单」重排成「一句话 → AI 的理解 → 结果」三层：

1. **输入区**：标题直接问「你想找什么样的股票？」，多行输入 + 三条可点击示例 +
   股票池选择 + 解析按钮。示例**全部用默认的 mock 解析器验证过确实能解析出来** ——
   点一条解析不出结果的示例，比不放示例更糟。
2. **AI 理解区**：扁平「且」规则按字段分类渲染成**条件卡片**
   （财务 / 估值 / 趋势 / 技术，顺序固定）；含 `或` / `非` / 嵌套时自动改用
   **缩进表格** —— 分类摊平会把 `A 且（B 或 C）` 读成 `A 且 B 且 C`，那是篡改条件。
   `assumptions` 以「你说的是「ROE 高」→ 净资产收益率 ≥ 15%」的形式逐条列出并标「请确认」。
   解析器偶尔多包一层同逻辑嵌套（`AND(AND(x), OR(y,z))`）时，
   展示层按结合律与单元素恒等式折叠掉多余的层级；**`NOT` 一律不合并**
   （`NOT(NOT(x))` 等于 `x`，但不等于 `NOT(x)`）。该简化只喂展示层，
   执行时用的始终是 `parseResult.rule` 原文。
3. **结果区**：执行后成为页面主体。

   - 顶部横幅按状态分三种：`ok` / `empty`（「没有找到符合当前条件的股票」+
     可操作建议）/ `degraded`（「本次筛选没有可用的数据」）。
     **`degraded` 优先于 `empty`** —— 一只标的都没进过判断时说「没有符合条件」，
     用户会去放宽阈值，但放宽也没用；
   - 统计口径沿用后端四分类（参与计算 / 数据不足 / 数据不可用 / 匹配数量）；
   - 结果表的**列就是筛选条件本身**，单元格是后端算出的实际值 + ✓/✗，
     因此「为什么这只股票被筛出来」就是它那一行 ——
     **表头与「AI 理解的筛选条件」逐条对应，前端不重算任何指标**；
   - `actual === null` 统一显示「无数据」并标 `—`，绝不显示 `NaN` / `null` / `0`；
   - 「数据不足」与「数据不可用」是全页分开的两件事，文案不合并；
   - 「数据覆盖情况」折叠区列出到底有哪些标的没参与判断（而不是只给一个数字）。
4. **条件编辑器**默认收起，由「修改条件」打开（并把解析结果填进去）。
   改完点「重新筛选」直接走 `/screening/run`，**不经过模型** ——
   把 `ROE ≥ 15` 调成 `ROE ≥ 12` 没必要让 LLM 再理解一遍，
   多一次调用只会多一次「同样的输入得到不同规则」的机会。

`canRun` 这条守卫（**不确认就不执行**）在 Phase 3.2 就钉死了，本阶段没有碰它：
「确认并筛选」仍然直接复用 `parseResult.rule`，改输入仍然立刻作废旧规则。

本阶段不新增评分 / 排名 / 预测 / 买卖建议 / 回测 / 自选股 / 数据库 / 缓存 /
AI 个股报告，也没有继续开发单股研究页。

新增测试 42 个（Web 158 → 200），全部通过。
Node API 48 条、pytest 1318 条均未变 —— 后端确实没动。

**尚未包含**：可交互编辑的「默认假设」、解析结果持久化 / 分享、
多轮对话式细化、AI 结果解释、风险分析、评分 / 排名 / 预测、买卖信号、
回测、新闻公告、自选股、港股 / 美股数据、财务与行情落库。

---

## 技术栈

| 层 | 技术 | 版本 |
| --- | --- | --- |
| 前端 | Next.js（App Router）+ React + TypeScript | Next 16.3.5 / React 19.2.8 / TS 5.x |
| API | Node.js + Express + TypeScript | Node 22 / Express 5.2.1 |
| 分析引擎 | Python + FastAPI + Uvicorn | Python 3.13 / FastAPI 0.141.1 |
| 拼音 | pypinyin | 0.55.0 |
| 数据库 | SQLite（WAL；推荐生产） | 标准库自带，无需安装 |
| 包管理 | npm workspaces（Node 部分） | npm 10.x |

---

## 目录结构

```text
InvestBox/
├─ apps/
│  ├─ web/                          # Next.js 前端
│  │  ├─ app/                       # App Router 页面
│  │  │  ├─ page.tsx                # 首页：股票搜索
│  │  │  ├─ screening/page.tsx      # 智能选股（自然语言 → 确认 → 结果）
│  │  │  └─ stocks/[symbol]/page.tsx  # 单股研究页（Phase 4.1）
│  │  ├─ components/                # 客户端组件（渲染 + 请求）
│  │  │  ├─ stock-search.tsx        # 股票搜索界面（点击进入单股研究）
│  │  │  ├─ stock-research.tsx      # 单股研究页（Phase 4.1）
│  │  │  └─ screening-builder.tsx   # 智能选股：一句话 → AI 理解 → 确认 → 结果
│  │  └─ lib/                       # 可独立测试的纯逻辑（不依赖 React）
│  │     ├─ screening-rule.ts       # 编辑器行 ↔ Screening DSL 的转换
│  │     ├─ screening-flow.ts       # 解析/确认/执行的 reducer 与守卫（Phase 3.2）
│  │     ├─ screening-view.ts       # 选股页展示派生：条件卡片 / 结果表 / 空结果（Phase 4.2）
│  │     └─ stock-research.ts       # 单股研究的展示逻辑与走势图（Phase 4.1）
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
│     │  │  ├─ quote.py             # 日线行情领域模型（Phase 2B-1）
│     │  │  └─ financial.py         # 财务领域模型（Phase 2B-4A）
│     │  ├─ research/              # 单股研究装配（Phase 4.1）
│     │  │  ├─ models.py           # StockResearch + 逐域 data_status
│     │  │  └─ service.py          # collect_research：取数 + 隔离 + 汇总
│     │  ├─ datasource/
│     │  │  ├─ base.py              # StockProvider 抽象 + 数据源状态
│     │  │  ├─ local.py             # 本地样本股票数据源
│     │  │  ├─ tushare.py           # Tushare 股票基础信息 + 共用请求实现
│     │  │  ├─ quote_provider.py    # QuoteProvider 抽象（Phase 2B-1）
│     │  │  ├─ local_quotes.py      # 本地样本日线行情源
│     │  │  ├─ tushare_quotes.py    # Tushare daily 日线行情源
│     │  │  ├─ financial_provider.py   # FinancialProvider 抽象（Phase 2B-4A）
│     │  │  ├─ local_financials.py     # 本地样本财务源
│     │  │  ├─ tushare_financials.py   # Tushare income / fina_indicator / cashflow
│     │  │  ├─ enrich.py            # 拼音 / 别名补全
│     │  │  ├─ aliases.py           # 本地维护的别名表
│     │  │  ├─ seed_a_share.json    # 本地样本股票（56 只）
│     │  │  ├─ seed_daily_quotes.json  # ⚠️ 样本日线行情（5 只 × 30 个交易日）
│     │  │  └─ seed_financials.json    # ⚠️ 样本财务数据（5 只，同一报告期）
│     │  ├─ indicators/            # 技术指标计算层（Phase 2B-2A）
│     │  │  ├─ models.py           # TechnicalMetrics + 枚举 + 输入错误
│     │  │  ├─ series.py           # 纯数列数学：SMA / EMA / RSI / MACD 信号
│     │  │  └─ technical.py        # 输入校验 + compute_technical_metrics
│     │  ├─ search/
│     │  │  ├─ pinyin.py            # 拼音 / 首字母计算
│     │  │  └─ engine.py            # 确定性搜索引擎
│     │  ├─ screening/              # 确定性筛选引擎（Phase 2A）
│     │  │  ├─ domain/             # fields / operators / rules
│     │  │  ├─ parser/             # ScreeningParser 接口 + mock / LLM 实现
│     │  │  │  ├─ base.py          # 接口 + 错误分层（环境类 503 / 输出类 422）
│     │  │  │  ├─ mock.py          # 确定性词表解析器（默认）
│     │  │  │  ├─ llm.py           # LLMScreeningParser（Phase 3.1）
│     │  │  │  ├─ llm_transport.py # LLMTransport 抽象 + OpenAI 兼容实现
│     │  │  │  └─ prompt.py        # 由字段注册表生成 system prompt
│     │  │  ├─ universes/          # 筛选股票池（Phase 2B-3）
│     │  │  │  ├─ base.py          # 能力模型 / 数据状态 / Provider 抽象
│     │  │  │  ├─ mock.py          # universe=mock（财务 / 估值模拟指标）
│     │  │  │  └─ a_share.py       # universe=a_share（行情 → 技术指标）
│     │  │  ├─ data/mock_metrics.json   # ⚠️ 模拟指标数据（人工编造）
│     │  │  ├─ technical_adapter.py     # DailyQuote → 筛选取值（Phase 2B-2B）
│     │  │  ├─ dsl.py              # 原始 JSON → 规则树（结构层）
│     │  │  ├─ validator.py        # ScreeningValidator
│     │  │  ├─ engine.py           # ScreeningEngine（执行 + 逐条解释）
│     │  │  ├─ universe.py         # 模拟股票池数据文件加载
│     │  │  └─ codes.py            # 错误码 / 提示码
│     │  ├─ datasource/
│     │  │  ├─ sqlite/             # ★ Phase Real Data V1：5 个 SQLite-backed Provider
│     │  │  └─ ... (local_*/tushare_* 不变)
│     │  ├─ storage/                # ★ Phase Real Data V1：SQLite 持久化层
│     │  │  ├─ schema.py            # DDL + schema_version
│     │  │  ├─ connection.py        # Database / DatabaseConnection（WAL + busy_timeout）
│     │  │  └─ repository.py       # 7 张事实表 + sync_records + sync_state 的 Repository
│     │  ├─ sync/                   # ★ Phase Real Data V1：Tushare → SQLite 同步
│     │  │  ├─ orchestrator.py      # SyncOrchestrator（bootstrap / incremental / sync_one）
│     │  │  ├─ sync_universe.py     # stock_basic → stocks
│     │  │  ├─ sync_quotes.py       # daily → daily_quotes（按 trade_date 批量）
│     │  │  ├─ sync_basic.py        # daily_basic → daily_basic
│     │  │  ├─ sync_financials.py    # fina_indicator → financial_metrics
│     │  │  ├─ sync_valuations.py    # daily_basic 派生 + dividend → valuation_metrics
│     │  │  ├─ sync_technical.py     # compute_technical_metrics(daily_quotes) → technical_metrics
│     │  │  ├─ sync_state.py        # DataStatus / build_data_status（前端 + CLI 共用）
│     │  │  ├─ datasource.py        # TushareBulkClient（按 trade_date / period 批量拉取）
│     │  │  ├─ base.py              # SyncOutcome / SyncReport / assert_not_future / chunked
│     │  │  └─ cli.py               # `python -m app.sync.cli {bootstrap,sync,status,verify}`
│     │  └─ routers/{health,stocks,screening,data}.py   # ★ data.py 新增
│     ├─ tests/                     # pytest 测试
│     │  ├─ test_storage.py         # ★ 17 个 SQLite 落库测试
│     │  ├─ test_sqlite_providers.py# ★ 9 个 SQLite-backed Provider 测试
│     │  ├─ test_sync.py            # ★ 11 个 sync / MockTransport 测试
│     │  └─ fixtures/               # 指标测试用的确定性行情 fixture（非真实行情）
│     ├─ requirements.txt / requirements-dev.txt
│     └─ pyproject.toml             # ruff / pytest 配置
├─ packages/shared/                 # 跨服务共享类型与常量
├─ database/                        # ★ Phase Real Data V1 改为 SQLite 落库位置
│                                     （默认 <仓库根>/database/investbox.db；
│                                     INVESTBOX_DB_PATH 可覆盖）
└─ package.json                     # npm workspaces 根
```

---

## 环境要求

| 依赖 | 版本要求 | 本机已验证 |
| --- | --- | --- |
| Node.js | >= 20.9 | ✅ v22.22.2 |
| npm | >= 10 | ✅ 10.9.7 |
| Python | >= 3.11 | ✅ 3.13.12 |
| Git | 任意较新版本 | ✅ 2.55.0 |
| Tushare Token | 可选；`STOCK_PROVIDER=sqlite/local` 不需要；`sqlite+tushare` 模式必须 | — |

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
- 单股研究页：<http://localhost:3000/stocks/600519>（首页搜索后点击任意结果即可进入）
- 智能选股：<http://localhost:3000/screening>
- 分析服务交互式文档：<http://localhost:8000/docs>
- 数据库（可选）：`docker compose up -d postgres`

> 前端依赖 **API 服务**，API 又依赖 **分析服务**。
> 三个都启动后才能搜到结果 / 执行筛选；分析服务未启动时，API 会返回 503 而不是崩溃。

## 数据同步架构（Phase Real Data V1）

```text
                ┌──────────────────────────────────────────────┐
                │  Tushare (api.tushare.pro)                    │
                │  stock_basic / daily / daily_basic /         │
                │  fina_indicator / dividend / trade_cal       │
                └──────────────┬───────────────────────────────┘
                               │  批量：按 trade_date 取全 A 股
                               │  按 report_period 取全 A 股财报
                               ▼
   ┌─────────────────────────────────────────────────────────────┐
   │  services/analysis/app/sync/  (Python, 仅 sync 路径)         │
   │  UniverseSync → DailyQuoteSync → DailyBasicSync →           │
   │  FinancialSync → ValuationSync → TechnicalSync              │
   │                                                             │
   │  · 增量边界：local latest_trade_date + 1（用 trade_cal 算） │
   │  · 幂等：INSERT ... ON CONFLICT DO UPDATE                  │
   │  · 审计：sync_records 表（status / records_count /          │
   │    error_code / metadata）                                  │
   │  · 状态：sync_state 表（每类数据 latest / last_synced）       │
   │  · 校验：assert_not_future 拒绝未来日期                     │
   └────────────────────────┬────────────────────────────────────┘
                            ▼
               ┌────────────────────────────┐
               │  database/investbox.db     │
               │  7 张表 + WAL 模式          │
               └─────────────┬──────────────┘
                             │  每次筛选从本地读
                             ▼
   ┌─────────────────────────────────────────────────────────────┐
   │  services/analysis/app/datasource/sqlite/                    │
   │  SqliteStockProvider / SqliteQuoteProvider /                 │
   │  SqliteFinancialProvider / SqliteValuationProvider /         │
   │  SqliteMarketProvider                                        │
   │                                                             │
   │  实现 StockProvider / QuoteProvider /                       │
   │  FinancialProvider / ValuationProvider / MarketProvider       │
   │  与原 LocalSeed*/Tushare* Provider 同一接口                   │
   └────────────────────────┬────────────────────────────────────┘
                            ▼
                ┌───────────────────────────┐
                │  ScreeningUniverseProvider│
                │  （按需取数 / 熔断 / 缺失值）│
                └───────────────────────────┘
                            │
                            ▼
                ┌───────────────────────────┐
                │  GET /screening/run       │
                │  5000+ 只标的逐一判断     │
                └───────────────────────────┘
```

**关键约定**：

- `STOCK_PROVIDER=sqlite` 时筛选请求**绝不**触发网络请求 —— 数据全在本地；
- Tushare 仅在 `app.sync` 子系统中作为数据来源被使用；
- 同步失败（任意一类）**不**让其它类停止；`sync_records.status` 与
  `sync_state.sync_status` 分别记录每类同步的状态；
- 当天的 `trade_date` 必须由数据源实际返回才能推进 `latest_trade_date`，
  不会"假设今天是交易日"就硬推进；
- 单只标的 `None` 字段**不**用 `0` 顶替 —— 引擎层的"符合 / 不符合 /
  数据不足 / 数据不可用"四分类语义完全保持。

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
用 Node 内置 `node:test` 测试，不引入 vitest / jest。

| 模块 | 职责 |
| --- | --- |
| `lib/screening-rule.ts` | 编辑器行 ↔ Screening DSL 的转换（取值类型、between、嵌套能否无损展开） |
| `lib/screening-flow.ts` | **工作流状态机**：解析 → 待确认 → 执行；守卫 `canRun`；错误文案；请求封装 |
| `lib/screening-view.ts` | **展示派生**：条件分类卡片、结果表、空结果 / 部分数据的状态判定、规则展示简化 |
| `lib/stock-research.ts` | 单股研究的展示逻辑：缺失值文案、字段分组、走势图点位、加载状态、样式完整性 |

`lib/screening-flow.ts` 存在的理由值得单独说：**「没确认就不执行」这件事靠肉眼看页面
是看不出问题的**。它把 `fetch` 作为参数注入，测试用一个只记录调用的假实现
驱动整条流程，直接断言「某个时刻到底发了几个请求、发的是哪个」——
这类断言才真正锁住了行为，而「按钮是灰的」只是一次肉眼观察。

Phase 4.2 把展示派生拆到 `lib/screening-view.ts`，是为了让上面那层**保持冻结**：
那一层全是「把已有数据换个排法」，改它不该有任何机会碰到「什么时候允许发请求」。
两个模块的测试也分开 —— `screening-flow.test.ts` 只问行为，`screening-view.test.ts`
只问口径（缺失值不能变 0、`insufficient` 与 `unavailable` 不能混为一谈、
「数据全挂」和「条件太严」不能给同一句文案）。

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
| `tushare` | Tushare `stock_basic` 接口，只取股票基础信息（**已废弃**，仅保留兼容） | 成功拉取后为 `true` |
| `sqlite`（推荐生产） | 本地 SQLite（`database/investbox.db`） | 数据库非空为 `true` |

通过 `.env` 切换：

```bash
STOCK_PROVIDER=local          # 默认，无需任何凭据
STOCK_ENABLE_FALLBACK=true

# 推荐生产：本地 SQLite 缓存，由 sync 服务从 Tushare 写入
STOCK_PROVIDER=sqlite
TUSHARE_TOKEN=你的token        # 用于 sync，**不**用于运行时筛选
# 首次：
cd services/analysis && source .venv/Scripts/activate
python -m app.sync.cli bootstrap

# 旧版直连 Tushare（已废弃，仅保留兼容）
STOCK_PROVIDER=tushare
TUSHARE_TOKEN=你的token

# 日线行情跟随 STOCK_PROVIDER；只有这两个是独立的
QUOTE_DEFAULT_DAYS=120    # 未指定时间窗时默认返回多少个交易日
QUOTE_MAX_DAYS=1000       # 单次请求的交易日上限
```

降级行为（**仅作用于股票基础信息；`sqlite` 模式永远不降级**）：

- `tushare` 未配置 Token / 请求失败 → 自动降级到本地样本数据，
  响应的 `data_source.message` 会说明降级原因，`is_live` 为 `false`。
- `sqlite` 模式下数据库为空 → 抛 `STOCK_PROVIDER_NOT_CONFIGURED`（或
  `STOCK_DATA_UNAVAILABLE`），**不**回落到本地样本。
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
| `GET /stocks/:symbol/research` | 单股研究数据，见下文「单股研究页」 |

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

## 技术指标计算（Phase 2B-2A）

### 数据流

```text
DailyQuote[]  →  compute_technical_metrics  →  TechnicalMetrics
```

`services/analysis/app/indicators/`：

| 文件 | 职责 |
| --- | --- |
| `models.py` | `TechnicalMetrics`、`TrendState` / `MacdSignal` / `PriceBasis`、`IndicatorInputError` |
| `series.py` | 纯数列数学：SMA / EMA / Wilder RSI / DIF-DEA 交叉判定 |
| `technical.py` | 输入校验 + `compute_technical_metrics`（固定参数与可用性门槛） |

**纯计算层**：不联网、不读配置、不写库、不调用大模型、不做主观判断。
给定同一份输入，输出永远一致。

> **本阶段刻意不接筛选**：`screening/domain/fields.py` 里技术字段的 `executable`
> 仍是 `false`，`/screening/run` 的行为与 Phase 2A 完全一致。
> 也**没有新增任何 API** —— 指标目前只通过单元测试验证。
>
> （这两条在 Phase 2B-2B 与 2B-3 中先后被打破：技术字段已可执行，
> 且 `universe=a_share` 会用行情算出技术指标。指标层本身没有变。）

### 固定参数

| 指标 | 参数 |
| --- | --- |
| 均线 | MA20 / MA60，简单移动平均 |
| MACD | fast 12 / slow 26 / signal 9 |
| RSI | 14，Wilder 平滑 |
| 成交量均线 | 20 日简单移动平均 |

价格口径固定为 `raw`（**未复权**）。本模块不读取复权因子，也不自己推导复权价。

### 输出字段与可用性门槛

`TechnicalMetrics` 输出的是**标量**（最新交易日一条），不是序列。
数据不足时对应字段为 `None` —— 绝不用不足的数据冒充 N 日指标：

| 字段 | 类型 | 可用门槛（K 线根数） |
| --- | --- | --- |
| `ma20` | `float \| None` | ≥ 20 |
| `ma60` | `float \| None` | ≥ 60 |
| `ma20_trend` | `rising` / `falling` / `stable` | ≥ 21（需要两个 MA 值才能比较） |
| `ma60_trend` | 同上 | ≥ 61 |
| `macd_dif` / `macd_dea` / `macd` | `float \| None` | ≥ 34 |
| `macd_signal` | `golden_cross` / `death_cross` / `none` | ≥ 35（还要前一日的 DIF/DEA） |
| `rsi` | `float \| None` | ≥ 15 |
| `volume` | `float \| None` | ≥ 1 |
| `volume_ma20` | `float \| None` | ≥ 20 |

另含 `symbol` / `trade_date` / `bar_count` / `price_basis` 四个元信息字段。
**同一个字段不会出现数字与字符串混用**。

### 计算口径

**均线趋势**：只看最新两个有效 MA，`变大 → rising`、`变小 → falling`、`相等 → stable`。
不引入斜率阈值、百分比阈值或 AI 判断。

**MACD**：

```text
DIF       = EMA12 − EMA26
DEA       = EMA9(DIF)
macd      = 2 × (DIF − DEA)      ← Histogram，固定含义
```

`macd` 数值字段**始终**表示 Histogram，不会有时表示 DIF。
三者同时输出（`macd_dif` / `macd_dea` / `macd`），不存在歧义。

**EMA 初始化规则**（`series.py` 中有注释，测试逐条钉住）：

- 取**第一组完整的 N 个有效值**的简单平均作为初始 EMA；
- 之后 `EMA_t = v_t × k + EMA_{t-1} × (1 − k)`，`k = 2 / (N + 1)`。

刻意**不**采用「第一个值作为 EMA 初值」的常见写法：那种初始化会让前期数值
严重偏离真实水平，且同一指标换个起点就换个值，无法解释也无法测试。

**金叉 / 死叉**（比较的是 `DIF − DEA` 的符号变化）：

- 前一日 `DIF <= DEA` 且当日 `DIF > DEA` → `golden_cross`
- 前一日 `DIF >= DEA` 且当日 `DIF < DEA` → `death_cross`
- 其余 → `none`

因此**连续多日位于 DEA 上方时只有穿越当天是金叉**，之后每天都是 `none` ——
金叉是事件，不是状态。

**RSI14**（Wilder 平滑）：前 14 个涨跌幅的算术平均建立初始平均涨幅 / 跌幅，
之后按 `avg_t = (avg_{t-1} × 13 + 今日值) / 14` 递推。

| 情况 | RSI |
| --- | --- |
| 平均跌幅为 0（只涨不跌） | `100` |
| 平均涨幅为 0（只跌不涨） | `0` |
| 涨幅与跌幅平均都为 0（完全平盘） | `50` |

结果恒在 `0-100` 闭区间内，不会出现 NaN 或 Infinity。

**成交量**：`volume` 取最新交易日，`volume_ma20` 取最近 20 个交易日成交量均值。
本阶段不做量比、OBV、量价背离或放量 / 缩量判断。

### 输入校验

`prepare_quotes` 在计算前先做四件事，不合法就直接报 `IndicatorInputError`，
而不是算出一个「看起来正常」的错误结果：

1. 空输入报错；
2. 按 `trade_date` **升序排列**（乱序输入是允许的，会被规范化）；
3. 拒绝**重复交易日**；
4. 拒绝混入**多只标的**（否则会算出一条跨股票的均线且毫无提示）。

随后逐根校验 K 线：`close > 0`、`high >= max(open, close)`、`low <= min(open, close)`、`volume >= 0`。

> **不补交易日、不把缺口当 0**：K 线里没有哪一天，就是没有哪一天。

### 测试 fixture

`services/analysis/tests/fixtures/technical_quotes.json`：1 只股票 × 100 个交易日，
确定性生成（20 个交易日一个周期，前 10 天每日 +1.5、后 10 天每日 -1.3）。

- 仅用于指标单元测试，**不是真实行情，也不接入任何生产链路**
- 生成规则写在文件的 `_meta.generator` 里，并有测试断言「fixture 与声明的规则一致」
- 测试里同时用测试侧**独立实现**的 EMA / MACD / RSI 做交叉验证

---

## 技术指标接入筛选（Phase 2B-2B）

### 数据流与职责边界

```text
DailyQuote[]
    ↓  app.indicators.compute_technical_metrics      ← 唯一的算法来源
TechnicalMetrics
    ↓  app.screening.technical_adapter               ← 只做字段映射
ScreeningTarget.technical
    ↓  app.screening.engine                          ← 只做「取值 → operator 判断」
matched / unmatched
```

**执行器不计算任何指标**：`engine.py` 不 import `app.indicators`，
也不定义任何指标函数（这条由测试用 AST 静态校验，见下）。
适配层只调用指标引擎的入口，不碰数列层（`app.indicators.series`）。

### 字段映射

| 筛选字段 | `TechnicalMetrics` | 类型 | 比较方式 |
| --- | --- | --- | --- |
| `ma20` / `ma60` | `ma20` / `ma60` | 数值 | 数值比较 |
| `ma20_trend` / `ma60_trend` | 同名 | 状态 | `rising` / `falling` / `stable` |
| `macd_dif` / `macd_dea` | 同名 | 数值 | 数值比较 |
| `macd` | `macd` | 数值 | 数值比较（**Histogram**） |
| `macd_signal` | `macd_signal` | 状态 | `golden_cross` / `death_cross` / `none` |
| `rsi` | `rsi` | 数值 | 数值比较 |
| `volume` / `volume_ma20` | 同名 | 数值 | 数值比较 |

映射表写在 `technical_adapter.TECHNICAL_FIELD_SOURCES` 里，并有**双向一致性测试**：
既要求「登记为可执行的技术字段」与「已接线字段」完全相同，
也要求 `TechnicalMetrics` 的每个指标字段都被接线 —— 忘接线会立刻失败。

### 支持的条件写法

```json
{ "field": "rsi", "operator": ">", "value": 70 }
{ "field": "ma60", "operator": "between", "value": [30, 50] }
{ "field": "ma20", "operator": ">", "value": { "field_ref": "ma60" } }
{ "field": "ma20_trend", "operator": "rising" }
{ "field": "ma20_trend", "operator": "=", "value": "rising" }
{ "field": "macd_signal", "operator": "=", "value": "golden_cross" }
```

状态类条件由**字段的枚举值**确定性判断，不重新实现成数值比较；
也没有新增 `cross_up` / `cross_down` 之类的 operator。

### MACD 交叉事件

`macd_signal` 表示「当日是否发生穿越」，所以：

```text
前一日 DIF <= DEA 且当日 DIF > DEA  →  golden_cross
前一日 DIF >= DEA 且当日 DIF < DEA  →  death_cross
其余                                →  none
```

**DIF 连续多日位于 DEA 上方时只有穿越当天是 `golden_cross`**，
之后每天都是 `none`。因此 `macd_signal = golden_cross` 只在事件当天匹配，
不会因为「当前 DIF 在 DEA 上方」而命中。

`none` 是一个正常取值（「比较过、没有发生交叉」），
与「数据不足所以无法判断」的 `null` 是两件事。

### 数据不足的处理

| 情况 | `actual` | 条件结果 |
| --- | --- | --- |
| 有取值 | 数值 / 状态字符串 | 按 operator 正常判断 |
| 指标因数据不足为 None | `null` | **不满足** |
| 被引用字段缺失 | 左侧值照常回传 | **不满足** |

一律**不报错、不当成 0、不缩短窗口、不自动补数据**。
AND / OR / NOT 沿用既有布尔语义，**不引入三值逻辑**。

「完全没有行情的标的」由上游股票池拦在引擎之外，见下一节。

---

## 筛选股票池（Phase 2B-3 起）

### 两个股票池，能力互补但都不完整

| 股票池 | 数据来源 | 能力 | 说明 |
| --- | --- | --- | --- |
| `mock` | `data/mock_metrics.json` | `financial`、`valuation` | 16 只标的的**人工编造**指标；**没有行情**，算不出技术指标 |
| `a_share` | 股票列表 + 日线行情 + 财务 + 估值 | `technical`、`financial`、`valuation` | 技术指标由**真实行情**算出，财务 / 估值指标由**真实数据源**给出；估值只接了 PE / PB / 股息率 / 市值四个字段 |

`GET /screening/fields` 会返回 `universes`，前端可在用户动手之前就知道该用哪个池子。

> `mock` 的能力是 `financial` + `valuation`，**不包含 `technical`**；
> `a_share` 的能力是 `technical` + `financial` + `valuation`。
> 这一点是如实声明而不是保守：`mock_metrics.json` 里没有任何行情，
> 声称它能做技术筛选只会让用户拿到一个看起来正常的空结果。
> 估值数据层（Phase 2B-4B 起）已接入 PE / PB / 股息率 / 市值四个字段，
> `a_share` 上的估值条件会真实去拉数据。

### 数据流

```text
StockProvider → StockRepository              股票列表（56 只样本）
      ↓
QuoteProvider                                逐只取日线行情（每只 120 个交易日）
      ↓
DailyQuote[]
      ↓  app.indicators.compute_technical_metrics      ← 指标算法唯一来源
TechnicalMetrics
      ↓  app.screening.technical_adapter               ← 只做字段映射
ScreeningTarget.technical
      │
      │     FinancialProvider                          逐只取财务数据（同一报告期）
      ↓           ↓
FinancialMetrics
      ↓  app.screening.financial_adapter               ← 只做字段映射
ScreeningTarget.financial
      ↓
ScreeningEngine                              只做「取值 → operator 判断」
```

每一段都复用已有组件：`a_share` 不重写 Tushare 请求，也不重算任何指标
（`app/screening/universes/a_share.py` 既不 import `app.indicators`、也不出现 HTTP 客户端，
并由测试用 AST 静态校验）。

按规则实际需要的能力取数（`required_capabilities`）：纯技术条件不会去拉财务，
纯财务条件也不会去拉行情 —— 财务源挂掉时一条 `RSI < 70` 不会因此失败。

### 能力闸门（执行之前）

用某个股票池不具备的能力去筛选时，`/screening/run` 返回 **400 `UNSUPPORTED_DATA_CAPABILITY`**：

```json
{
  "error": "UNSUPPORTED_DATA_CAPABILITY",
  "message": "股票池 a_share 不提供以下字段所需的数据：pe（需要 valuation）。该股票池当前具备的数据能力：financial, technical。为避免把「没有数据」误报成「没有一只符合条件」，本次筛选未执行。…",
  "details": {
    "universe": "a_share",
    "unsupported_fields": ["pe"],
    "capabilities": ["financial", "technical"]
  }
}
```

| 请求 | 结果 |
| --- | --- |
| `universe=mock` + `ROE >= 15` | 正常执行 |
| `universe=mock` + `RSI < 70` | 400 `UNSUPPORTED_DATA_CAPABILITY` |
| `universe=a_share` + `RSI < 70` | 正常执行（真实行情链路） |
| `universe=a_share` + `ROE >= 15` | 正常执行（真实财务链路，Phase 2B-4A 起） |
| `universe=a_share` + `PE <= 30` | 正常执行（真实估值链路，Phase 2B-4B 起） |
| `universe=mock` + `PE <= 30` | 正常执行（模拟估值指标，与 a_share 重叠） |
| `universe=a_share` + `ROE >= 15 AND PE <= 30` | 正常执行（财务 + 估值混合） |

闸门在**拉取数据之前**执行：注定跑不通的规则不会先白白请求一遍全市场行情与财务。
`PE <= 30 AND RSI < 70` 这类混合条件整体拒绝，而不是「先算 RSI、再把 PE 当 false」——
后者会返回一个看起来很正常的 0，正是最难被察觉的误导。

`/screening/validate` **不做**能力判断：它只回答「规则本身写对了吗」，
否则同一份规则会因为请求里带不带 `universe` 而拿到不同的 `valid`。

### 逐标的数据状态

| 状态 | 含义 | 是否进入执行器 |
| --- | --- | --- |
| `evaluated` | 行情与规则所需指标都齐全 | ✅ |
| `insufficient` | 有行情，但某些指标因 K 线不足而无值 | ✅（缺值条件判为不满足） |
| `unavailable` | 数据源没有提供这只标的的行情 | ❌ |

「数据够不够」是**相对规则**而言的：同一只只有 45 根 K 线的股票，
在 `MA20 > 10` 下是 `evaluated`，在 `MA60 > 10` 下才是 `insufficient`。

`unavailable` 的标的**不进执行器**。否则一条 `NOT (RSI > 70)` 会因为
该标的 `RSI` 为 `None` 而判成满足，得出一只「完全没有数据」的股票入选的荒谬结论。

### 统计口径

| 字段 | 口径 |
| --- | --- |
| `universe_size` | 本轮考虑的标的总数（含没有行情的） |
| `evaluated_count` | 行情与规则所需指标都齐全、判断结果可信 |
| `skipped_count` | 有行情但指标不全（`insufficient`） |
| `data_unavailable_count` | 数据源没有提供行情，**未参与判断** |
| `matched_count` | 符合条件的总数，不受 `limit` 影响 |

`evaluated_count + skipped_count + data_unavailable_count == universe_size`。

分开统计的原因是「筛出来 0 只」必须能区分两种完全不同的情况：
**真的没有一只满足**，还是**数据根本没拿到**。把它们都算成「不匹配」，
用户就永远无法发现数据侧的故障。

### 默认取数窗口

`a_share` 默认每只标的取 **120 个交易日**（`SCREENING_QUOTE_DAYS`），
直接把 `days=120` 交给 `QuoteProvider`，由它按交易日切片：

- 这是**取数窗口**，不是指标参数。MA20 / MA60 / MACD(12-26-9) / RSI14 的窗口
  写死在 `app.indicators` 里，不受这个值影响，也没有任何理由在本阶段改动。
- **不会**用「最近 120 个自然日」硬凑，**不会**给周末 / 节假日补一根成交量 0 的假 K 线
  ——那会直接污染 `volume_ma20`。
- 缺数据就是缺数据：30 根 K 线时 `MA60` 为 `null`，绝不会被补出来或改成 MA30。

### 失败处理与熔断

| 情况 | 行为 |
| --- | --- |
| 单只标的请求抛错（行情 / 财务） | 标记 `unavailable`，其余标的照常判断 |
| 请求成功但没有该标的的数据 | 同上（这是正常结果，**不计入**熔断计数） |
| 连续 5 次行情请求抛错（`SCREENING_QUOTE_FAILURE_THRESHOLD`） | 熔断，判定行情源整体不可用 → **503** |
| 连续 5 次财务请求抛错（`SCREENING_FINANCIAL_FAILURE_THRESHOLD`） | 熔断，判定财务源整体不可用 → **503** |
| 全部请求都失败 | 同上，即使未达熔断阈值 |
| 行情源未配置（例如缺 `TUSHARE_TOKEN`） | 原样抛出 → 503 `QUOTE_PROVIDER_NOT_CONFIGURED` |
| 财务源未配置（例如缺 `TUSHARE_TOKEN`） | 原样抛出 → 503 `FINANCIAL_PROVIDER_NOT_CONFIGURED` |

行情与财务**分开计数**：两路数据源互不相干，「只筛技术条件」不会因为财务源挂掉而失败。
**任何情况下都不会降级到样本数据**。拿不到真实行情就明确失败，
拿不到真实财务也明确失败；`data_source.is_live` 要求股票列表、行情、财务**三侧都是真实在线数据**，
任何一侧是样本数据都为 `false`。

### 性能与扩展点

本阶段刻意使用最直白的顺序 `await`，以正确、可测试、可扩展为先，
不引入并发池（那也容易触发数据源限流）。`ScreeningUniverseProvider`
这个抽象就是留给后续加批量拉取 / 缓存 / 落库的位置 ——
新实现只需在 `app/screening/universes/__init__.py` 的注册表里登记，
路由与执行器都不用改。

---

## 财务数据层（Phase 2B-4A）

本节承接「筛选股票池（Phase 2B-3 起）」中的「财务」那一支数据流，
解释「财务数据从哪儿来、怎么映射到筛选字段、缺失怎么处理」。

### 这一版覆盖哪些字段

| 字段 | 单位 | 字段注册表分类 |
| --- | --- | --- |
| `revenue` | 亿元 | `financial` |
| `revenue_growth` | % | `financial` |
| `net_profit` | 亿元 | `financial` |
| `net_profit_growth` | % | `financial` |
| `roe` | % | `financial` |
| `operating_cash_flow` | 亿元 | `financial` |
| `debt_ratio` | % | `financial` |

**未覆盖**：估值（PE / PB / 股息率 / 市值）、财务趋势（`revenue_trend` / `net_profit_trend` / `roe_trend`）。
估值字段在字段注册表里已经登记为可执行，但**没有数据源** —— 所以 `a_share` 不声明
`valuation` 能力，用到 PE 的规则会被能力闸门整条拒绝，而不是返回「0 只符合」；
`universe=mock` 用人工编造的估值指标兜底（仅用于联调）。

### 数据流

```text
FinancialProvider.fetch_financials(symbol)
        ↓
FinancialMetrics                ← 一份 = 一个报告期 + 一只标的
        ↓  app.screening.financial_adapter        ← 只做字段映射
ScreeningTarget.financial
        ↓
ScreeningEngine                 ← 只做「取值 → operator 判断」
```

财务 provider 与行情 provider **完全并列**：各自的接口、错误类型、熔断计数都互不干涉。
`ScreeningTarget` 用三个**互不重叠**的命名空间（`financial` / `valuation` / `technical`）
而不是混在一个字典里 —— 这样「这个值为什么是空的」能直接由命名空间是否为空来回答。

### 领域模型：FinancialMetrics

```python
@dataclass(frozen=True, slots=True)
class FinancialMetrics:
    symbol: str
    report_period: date          # 财务数据所属的报告期（期末日）
    ann_date: date | None        # 公告日期；数据源未提供时为 None，不猜测

    revenue: float | None = None
    revenue_growth: float | None = None
    net_profit: float | None = None
    net_profit_growth: float | None = None
    roe: float | None = None
    operating_cash_flow: float | None = None
    debt_ratio: float | None = None
```

#### 报告期 vs 公告日 —— 不能混

| 字段 | 含义 | 例子 |
| --- | --- | --- |
| `report_period` | 财务数据**所属**的报告期（期末日） | `2026-06-30`（2026 年中报） |
| `ann_date` | 该财务数据的**公告日期** | `2026-08-25` |

构造时会校验：`ann_date` 不允许早于 `report_period` —— 报表不可能在期末之前公告。
一旦出现，要么是数据源串了行，要么是把这两个字段填反了。

#### 缺失值 —— 严格 `None`，绝不用 `0` 顶替

- 一份 `FinancialMetrics` 里**所有非空字段都属于同一个 `report_period`**。
  不允许为了「看起来最新」把不同报告期的字段拼在一起。
- 缺失一律是 `None`，**绝不**用 `0` 代替：`roe = 0` 与 `roe = 缺失` 是两件完全不同的事 —
  `roe >= 15` 下两者结论一样（都不满足），但 `roe <= 0` / `roe < 5` 下会得出相反结论。
- 适配层只把**有值**的字段写入 `ScreeningTarget.financial`，命名空间里「有键」就代表有值；
  缺失一律由 `ScreeningTarget.value_of()` 返回 `None`，执行器判定为不满足，
  `actual` 字段如实记为 `null`。

### Provider 抽象

```python
class FinancialProvider(ABC):
    name: str
    is_live: bool                # 本地样本必须为 False

    async def fetch_financials(self, symbol: str) -> FinancialMetrics | None: ...
    def describe(self) -> DataSourceInfo: ...
```

错误类型与 Quarter Provider 用同一套继承树（`StockDataError` → `FinancialDataError`）：

| 错误码 | 含义 |
| --- | --- |
| `FINANCIAL_DATA_UNAVAILABLE` | 财务数据源异常基类 |
| `FINANCIAL_PROVIDER_NOT_CONFIGURED` | 未配置 Token |
| `FINANCIAL_PROVIDER_REQUEST_FAILED` | HTTP / 超时 / 限流 / 返回结构异常 / 报告期无法解析 |

**三种「没有数据」必须分清**（沿用行情口径）：

| 情况 | 表现 |
| --- | --- |
| 数据源没有这只标的的财务数据 | 返回 `None`（正常结果，不是故障） |
| 单个字段缺失 | `FinancialMetrics` 里该字段为 `None` |
| 请求本身失败 | 抛出 `FinancialDataError` 子类 |

任何情况下都**不得返回编造的财务数据**，也不得用 `0` 顶替缺失值。

### Tushare 财务 Provider

`TushareFinancialProvider` 调三个接口：

| Tushare 接口 | 取字段 |
| --- | --- |
| `income`（利润表） | `revenue`、`n_income_attr_p`、`ann_date` |
| `fina_indicator`（财务指标） | `roe`、`debt_to_assets`、`revenue_yoy`、`net_profit_yoy` |
| `cashflow`（现金流量表） | `n_cashflow_act` |

Token **只从 `.env` / 环境变量**读取，代码中不写死：

| 情况 | 行为 |
| --- | --- |
| 未配置 Token | `FinancialProviderNotConfiguredError`，**不发起任何请求** |
| HTTP 状态异常 / 超时 / 限流 | `FinancialRequestError` |
| 响应不是合法 JSON | `FinancialRequestError` |
| 业务错误码非 0（Token 失效、积分不足、限流） | `FinancialRequestError` |
| 缺少 data / fields / items | `FinancialRequestError` |
| 有数据但所有报告期都无法解析 | `FinancialRequestError` |

返回 `None` 只代表「该代码确实没有财务数据」，不代表请求失败。

#### 报告期的选择规则（最重要的实现细节）

**先定报告期，再取数：**

1. 三个接口各拉一次（不按日期过滤，只按 `ts_code`）；
2. 汇总所有接口返回记录里出现过的 `end_date`，取**最大值**作为 `report_period`；
3. 只从「该报告期」的行里取值，其它报告期的数据一律不用。

因此：

- 一份 `FinancialMetrics` 里的**所有非空字段都属于同一个报告期**，
  绝不会出现「收入取 Q2、ROE 取 Q1」的情况；
- 某个接口还没更新到最新报告期时，对应字段就是 `None`，
  **不会从上个报告期借一个值**，也不会用 `0` 顶替。

#### 单位换算

Tushare 金额字段单位是**元**，字段注册表与模拟数据统一用**亿元**。
换算只发生在 Tushare Provider 层一次（`/ 1e8`）：
比率字段（增长率 / ROE / 资产负债率）Tushare 本身就是百分数，不做换算。

### 本地样本财务 Provider

`LocalSeedFinancialProvider` 从随代码提交的 `seed_financials.json` 取数（5 只 A 股标的、
同一报告期 2026 年中报），用于让「财务 provider → 股票池 → 筛选引擎」这条链路
在真实财务源尚未连接时依然完整可测。

- 始终声明 `is_live = False`，API 响应里的 `data_source` 会带上文件里的警示语；
- 与行情的 `LocalSeedQuoteProvider` 是**互相独立**的 Provider —— 数据源、更新频率、失败模式都不同；
- `STOCK_PROVIDER=local` 时两者都使用本地样本，`STOCK_PROVIDER=tushare` 时都走 Tushare，
  不会出现「股票列表来自 Tushare、财务来自本地样本」这种半真半假的组合。

### 财务字段接入筛选

`app/screening/financial_adapter.py` 是财务接入筛选的**唯一适配层**，职责刻意收得很窄：

```python
FINANCIAL_FIELD_SOURCES: Mapping[str, str] = MappingProxyType({
    "revenue": "revenue",
    "revenue_growth": "revenue_growth",
    "net_profit": "net_profit",
    "net_profit_growth": "net_profit_growth",
    "roe": "roe",
    "operating_cash_flow": "operating_cash_flow",
    "debt_ratio": "debt_ratio",
})
```

两边同名，但仍然显式写出来：这张表就是「字段注册表」与「领域模型」之间的**契约**，
让「登记了字段却忘了接线」变成一眼可见的事。

**不做的事**（防止作用域蔓延）：

- 不做计算 —— 增长率、ROE、资产负债率都由数据源直接给出，本模块不会用「本期 / 上期」自己推一个；
- 不做年化、不做同比、不做行业对比；
- 不做条件判断，不读配置，不访问网络，不落库；
- 不做报告期选择 —— 那是 Provider 的职责。

`ScreeningTarget` 由 `target_adapter.build_target` 把 `TechnicalMetrics` 与 `FinancialMetrics`
合并为同一个目标：

```python
ScreeningTarget(
    symbol=...,
    financial=MappingProxyType(financial_values(financials)),  # 缺失字段不出现在字典里
    valuation=MappingProxyType(valuation_values(valuations)),  # Phase 2B-4B 起接入估值数据
    technical=MappingProxyType(technical_values(technical)),   # 技术字段由 technical_adapter 提供
)
```

### 字段扩展路径

后续要加新财务字段时，三处必须同步：

1. `app/domain/financial.py` 的 `FinancialMetrics` 与 `FINANCIAL_FIELDS`；
2. `app/screening/financial_adapter.py` 的 `FINANCIAL_FIELD_SOURCES`；
3. `services/analysis/app/screening/domain/fields.py` 的字段注册表（`category=FieldCategory.FINANCIAL`）。

缺失其中一个，**测试**会立刻发现：`test_financial_domain.py` 校验字段集与适配层的契约一致。

---

## 估值数据层（Phase 2B-4B）

本节承接「筛选股票池（Phase 2B-3 起）」中的「估值」那一支数据流，
解释「估值数据从哪儿来、怎么映射到筛选字段、缺失怎么处理」。

这一版**只接入四个估值字段**，刻意不再多；估值语义相对估值数据源的口径
高度敏感，自行拼接（在 PE / PB 缺失时用净利润 / 净资产重算）会与数据源
公开口径不一致。**口径必须以数据源为准 —— 本项目**不**重新计算**。

### 这一版覆盖哪些字段

| 字段 | 字段注册表分类 | 字段单位（内部） | Tushare `daily_basic` 字段 |
| --- | --- | --- | --- |
| `pe` | `valuation` | 倍数（PE-TTM） | `pe_ttm` |
| `pb` | `valuation` | 倍数（PB-MRQ） | `pb` |
| `dividend_yield` | `valuation` | 百分数 | `dv_ratio` |
| `market_cap` | `valuation` | **人民币元**（内部统一） | `total_mv`（原始单位是**万元**） |

**未覆盖**：PEG、PS、EV/EBITDA、DCF、FCF 估值、行业估值、同业比较、综合评分。
这些都需要不同的数据源口径或算法层，留待后续阶段。

### 数据流

```text
ValuationProvider.fetch_valuations(symbol)
        ↓
ValuationMetrics                ← 一份 = 一个交易日 + 一只标的
        ↓  app.screening.valuation_adapter        ← 只做字段映射
ScreeningTarget.valuation
        ↓
ScreeningEngine                 ← 只做「取值 → operator 判断」
```

估值 provider 与行情 / 财务 provider **完全并列**：各自的接口、错误类型、
熔断计数都互不干涉。`ScreeningTarget` 用三个**互不重叠**的命名空间
（`financial` / `valuation` / `technical`）而不是混在一个字典里 —— 这样
「这个值为什么是空的」能直接由命名空间是否为空来回答。

### 领域模型：ValuationMetrics

```python
@dataclass(frozen=True, slots=True)
class ValuationMetrics:
    symbol: str
    as_of_date: date | None       # 估值数据对应的行情交易日

    pe: float | None = None       # PE-TTM：亏损公司为负或空
    pb: float | None = None       # PB-MRQ
    dividend_yield: float | None = None   # 百分数
    market_cap: float | None = None       # **人民币元**
```

`market_cap` 内部统一为人民币元，Tushare 的 `total_mv` 是万元，
单位换算只在 `TushareValuationProvider` 内做一次（`× 1e4`）。
**Engine 与 Adapter 都不接触 `万元 / 亿元` 这类数据源单位**。

### 缺失与异常值 —— 严格 `None`

PE / 股息率在**亏损公司 / 新股未盈利**上**本身就不可用**，
必须保持 `None` 而不是 `0`。把 `pe = 缺失` 写成 `pe = 0` 会让
`pe < 30` 把所有亏损公司错误地塞进候选名单：

| 数据源返回 | 内部 `ValuationMetrics` | `pe < 30` 判定 |
| --- | --- | --- |
| `pe_ttm = 24.5` | `pe = 24.5` | 判断正常执行 |
| 亏损公司，`pe_ttm` 为空 / NaN / `"N/A"` / `True` | `pe = None` | **不满足**，`actual = null` |
| 显式 `pe_ttm = 0.0` | `pe = 0.0` | 不满足（值有效，0 不是缺失） |
| 显式 `pe_ttm = -12.3`（亏损但接口返回负值） | `pe = -12.3` | 不满足（值有效） |

`total_mv` 同理：`0.0` 是退市 / 极端情况的有效值，**不**当作「没有市值」。
`market_cap` 缺失时同样 `None`，由执行器判不满足。

### 最新时点的选择规则（与「先定报告期」并列的实现细节）

`daily_basic` 接口几乎每个交易日都有一条记录，估值也是**按交易日、高频**的数据。
本模块的实现**不显式按 `trade_date` 过滤**：

1. 调 `daily_basic`（不指定 `trade_date`，Tushare 默认按日期倒序）；
2. 解析所有行的 `trade_date`，取**最大值**作为 `as_of_date`；
3. 只从该日的记录取值，其它日期的数据一律不用；
4. **`items` 里没有任何 row** 与**有 row 但 `trade_date` 全部无法解析**
   是两件不同的事：前者返回 `None`（正常情况），后者必须明确报错，
   不能当成「没有数据」。

这样可以避开「Tushare 接口字段语义猜测」，并保证取到的就是「最新」一条。

### Provider 抽象

```python
class ValuationProvider(ABC):
    name: str
    is_live: bool                # 本地样本必须为 False

    async def fetch_valuations(self, symbol: str) -> ValuationMetrics | None: ...
    def describe(self) -> DataSourceInfo: ...
```

错误类型与行情 / 财务 provider 共用 `StockDataError` 继承树：

| 错误码 | 含义 |
| --- | --- |
| `VALUATION_DATA_UNAVAILABLE` | 估值数据源异常基类 |
| `VALUATION_PROVIDER_NOT_CONFIGURED` | 未配置 Token |
| `VALUATION_PROVIDER_REQUEST_FAILED` | HTTP / 超时 / 限流 / 返回结构异常 / 估值日期无法解析 |

**三种「没有数据」必须分清**（沿用行情 / 财务口径）：

| 情况 | 表现 |
| --- | --- |
| 数据源没有这只标的的估值数据 | 返回 `None`（正常结果，不是故障） |
| 单个字段缺失 / 不可用 | `ValuationMetrics` 里该字段为 `None` |
| 请求本身失败 | 抛出 `ValuationDataError` 子类 |

任何情况下都**不得返回编造的估值数据**，也不得用 `0` 顶替缺失值。

### Tushare 估值 Provider

`TushareValuationProvider` 调一个接口：

| Tushare 接口 | 取字段 |
| --- | --- |
| `daily_basic`（每日指标） | `pe_ttm`、`pb`、`dv_ratio`、`total_mv` |

Token **只从 `.env` / 环境变量**读取，代码中不写死：

| 情况 | 行为 |
| --- | --- |
| 未配置 Token | `ValuationProviderNotConfiguredError`，**不发起任何请求** |
| HTTP 状态异常 / 超时 / 限流 | `ValuationRequestError` |
| 响应不是合法 JSON | `ValuationRequestError` |
| 业务错误码非 0（Token 失效、积分不足、限流） | `ValuationRequestError` |
| 缺少 data / fields / items | `ValuationRequestError` |
| 有数据但所有交易日期都无法解析 | `ValuationRequestError` |

返回 `None` 只代表「该代码确实没有估值数据」，不代表请求失败。

### 本地样本估值 Provider

`LocalSeedValuationProvider` 从随代码提交的 `seed_valuations.json` 取数，
供测试与未配置 Token 的本地联调使用。

- 始终声明 `is_live = False`；
- 与行情 / 财务的本地样本 Provider 是**互相独立** —— 数据源、更新频率、失败模式都不同；
- `STOCK_PROVIDER=local` 时三者都用本地样本，`STOCK_PROVIDER=tushare` 时都走 Tushare，
  不会出现「股票列表来自 Tushare、估值来自本地样本」这种半真半假的组合。

### 估值字段接入筛选

`app/screening/valuation_adapter.py` 是估值接入筛选的**唯一适配层**，职责刻意收得很窄：

```python
VALUATION_FIELD_SOURCES: Mapping[str, str] = MappingProxyType({
    "pe": "pe",
    "pb": "pb",
    "dividend_yield": "dividend_yield",
    "market_cap": "market_cap",
})
```

两边同名，但仍然显式写出来：这张表就是「字段注册表」与「领域模型」之间的**契约**，
让「登记了字段却忘了接线」变成一眼可见的事。

**不做的事**（防止作用域蔓延）：

- **不重新计算 PE / PB / 股息率** —— 一律用数据源给的字段值，不从 EPS / BVPS / 股息自己拼；
- 不做条件判断，不读配置，不访问网络，不落库；
- 不做单位换算（`total_mv` 万元 → 元在 Provider 内部完成一次）；
- 不做时点选择 —— 那是 Provider 的职责。

`ScreeningTarget` 由 `target_adapter.build_target` 把 `TechnicalMetrics`、
`FinancialMetrics`、`ValuationMetrics` 合并为同一个目标：

```python
ScreeningTarget(
    symbol=...,
    financial=MappingProxyType(financial_values(financials)),    # 缺失字段不出现在字典里
    valuation=MappingProxyType(valuation_values(valuations)),    # 缺失字段不出现在字典里
    technical=MappingProxyType(technical_values(technical)),    # 技术字段由 technical_adapter 提供
)
```

适配层有意**不写入 `None`**：命名空间里「有键」就代表有值，
`ScreeningTarget.value_of()` 对缺失字段统一返回 `None`，执行器判定为不满足，
`actual` 字段如实记为 `null`。

### 字段扩展路径

后续要加新估值字段时，三处必须同步：

1. `app/domain/valuation.py` 的 `ValuationMetrics` 与 `VALUATION_FIELDS`；
2. `app/screening/valuation_adapter.py` 的 `VALUATION_FIELD_SOURCES`；
3. `services/analysis/app/screening/domain/fields.py` 的字段注册表（`category=FieldCategory.VALUATION`）。

缺失任何一个，**测试**会立刻发现：`test_valuation_domain.py` 与
`test_screening_valuation.py` 校验字段集与适配层的契约一致。

### 跨域确定性筛选（截至本阶段的能力）

至此 `a_share` 股票池**同时具备技术 / 财务 / 估值三路能力**，可以执行
跨域确定性筛选，例如：

```text
ROE >= 15
AND net_profit_growth >= 20
AND PE < 30
AND MA20 > MA60
AND RSI < 70
```

`universe=mock` 仍只覆盖财务 / 估值（人工指标，**无行情**），不参与跨域组合。
两个股票池的能力现在**部分重叠**（都有 valuation），但**数据来源完全不同**
（mock 是人工编造、a_share 是真实 Tushare），保证「永远不会被混淆」。

后续阶段在「后续阶段扩展位置」一节列出。

---

## 智能选股（Phase 2A：确定性筛选引擎）

### 流程

```text
用户投资想法
    ↓
自然语言理解（Parser：mock 词表 或 LLM，由 SCREENING_PARSER 切换）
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

完整清单见 `GET /screening/fields`。能否执行以字段的 `executable` 为准
（`executable_kinds` 是从注册表推导出来的，不是硬编码）：

| 分组 | 字段 | 当前可执行 |
| --- | --- | --- |
| 财务 | `revenue` `revenue_growth` `net_profit` `net_profit_growth` `roe` `operating_cash_flow` `debt_ratio` | ✅ |
| 估值 | `pe` `pb` `dividend_yield` `market_cap` | ✅ |
| 行情 | `change_pct` `turnover_rate` `volume_ratio` | ✅ |
| 财务趋势 | `revenue_trend` `net_profit_trend` `roe_trend` | ❌ 财务历史序列尚未落库 |
| 技术（数值） | `ma20` `ma60` `macd_dif` `macd_dea` `macd` `rsi` `volume` `volume_ma20` | ✅ |
| 技术（状态） | `ma20_trend` `ma60_trend` `macd_signal` | ✅ |
| 技术（未实现） | `support` `resistance` | ❌ 确定性算法尚未实现 |

不可执行**不等于非法**：它们在语法上合法，校验时会返回
`UNSUPPORTED_CONDITION` 并说明原因，而不是含糊地报「字段不存在」。
**没有算法就不登记为可执行**，不为了「字段完整」而伪造支持。

技术条件支持**字段间比较**，包括需求里给出的 `MA20 > MA60`：

```json
{ "field": "ma20", "operator": ">", "value": { "field_ref": "ma60" } }
```

被引用字段同样从当前标的取值，任一侧缺失都判定为不满足。
技术条件已从 Phase 2B-2B 起真正可执行，细节见后文「技术指标接入筛选」。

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
| 枚举字符串 | `{ "field": "macd_signal", "operator": "=", "value": "golden_cross" }` | 声明了 `allowed_values` 的字段 |
| 字段引用 | `{ "field": "ma20", "operator": ">", "value": { "field_ref": "ma60" } }` | 字段间比较，如 `MA20 > MA60` |

字段是否接受数值比较由字段元数据里的 `numeric_comparable` 决定：
`macd` / `macd_dif` 这类数值字段为 `true`（可做量级比较），
状态字段为 `false`（只能取 `allowed_values` 里的枚举值）。

> `macd` 是**数值**字段（Histogram），不接受字符串取值；
> 金叉 / 死叉属于 `macd_signal`。`macd = golden_cross` 会明确报错，
> 而不是被悄悄解释成 DIF 或交叉事件。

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
| `UNSUPPORTED_CONDITION` | 字段合法但当前阶段无法执行（例如支撑位 / 压力位还没有算法） |

> `UNSUPPORTED_CONDITION` 与 `UNSUPPORTED_DATA_CAPABILITY` 是两种不同的错误：
> 前者**换哪个股票池都执行不了**，后者**换一个股票池就能执行**
> （例如 `a_share` 上的财务条件）。混成一个会让用户不知道该改条件还是改股票池。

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

`ScreeningParser` 是一个接口，当前有两个实现，由配置 `SCREENING_PARSER` 二选一：

| 实现 | 配置 | 依赖 | 说明 |
| --- | --- | --- | --- |
| `MockScreeningParser` | `SCREENING_PARSER=mock`（**默认**） | 无 | 确定性词表，不调用任何大模型 |
| `LLMScreeningParser` | `SCREENING_PARSER=llm` | OpenAI 兼容的模型服务 | 自然语言 → Screening DSL |

**默认是 `mock`**：没有配置 LLM 的环境完全不受影响。
两者的接口、返回结构、错误出口完全一致，上层链路（校验 → 确认 → 执行）不用改动。

| 类型 | 例子 | `kind` | 需要确认 |
| --- | --- | --- | --- |
| 明确表述 | `ROE 大于 15` | `literal` | 否 |
| 模糊表述（mock 词表已收录） | `ROE 较高` | `assumption` | **是** |

mock 模式下，已收录的模糊表述**不会被静默转换**：解析结果里会写明
「暂按 ROE ≥ 15% 理解」，并把 `requires_confirmation` 置为 true，由用户确认或修改。

---

## LLM Screening Parser（Phase 3.1）

### 唯一职责

```text
用户自然语言
      ↓
LLMScreeningParser          ← 模型只做这一件事
      ↓
Screening DSL（Condition / ConditionGroup）
      ↓
ScreeningValidator          ← 守门人：与人工输入完全相同的校验
      ↓
结构化解析结果
```

**模型不做什么**（这是本阶段最重要的约束）：

- 不接触 `ScreeningEngine`、不接触股票池、不接触行情 / 财务 / 估值数据；
- 不执行筛选、不自动 run；
- 不产生股票列表、评分、推荐或买卖建议；
- 不自行编造用户没有给出的数值阈值。

`POST /screening/parse` 在 llm 模式下同样**只返回规则** ——
响应里不含 `matched_count` / `universe` / `data_source`
（测试里有一条专门断言这一点）。

### 模块拆分

| 文件 | 职责 |
| --- | --- |
| `parser/base.py` | `ScreeningParser` 接口 + 错误分层 |
| `parser/llm.py` | 提示词 → 模型文本 → DSL 的转换与校验 |
| `parser/llm_transport.py` | `LLMTransport` 抽象 + OpenAI 兼容实现（HTTP / 鉴权 / 超时） |
| `parser/prompt.py` | 由**字段注册表生成** system prompt |
| `parser/mock.py` | 确定性词表解析器（默认） |

HTTP 细节与语义解析分开，因此：

- 测试注入 `MockLLMTransport`（`tests/fakes.py`）即可，**绝不依赖真实 API**；
- 换服务商（DeepSeek / OpenAI / 自建 vLLM）不需要动业务代码。

### 输出协议

沿用项目既有的 DSL JSON（**不另造一套**），外层套可选的元信息：

```json
{
  "conditions": [ { "field": "roe", "operator": ">=", "value": 15 } ],
  "logic": "AND",
  "assumptions": [
    { "phrase": "A股", "applied_as": "market = CN", "note": "当前仅支持 A 股" }
  ],
  "warnings": [ "..." ]
}
```

嵌套逻辑直接用 DSL 的组结构，例如
`ROE >= 15 AND (PE < 30 OR PB < 3)`：

```json
{
  "conditions": [
    { "field": "roe", "operator": ">=", "value": 15 },
    { "logic": "OR", "conditions": [
      { "field": "pe", "operator": "<", "value": 30 },
      { "field": "pb", "operator": "<", "value": 3 }
    ] }
  ],
  "logic": "AND"
}
```

无法完成解析时，模型返回：

```json
{ "error": { "code": "ambiguous", "message": "...", "phrase": "ROE比较高" } }
```

模型偶尔把 JSON 包在 ```json 代码块里或前后加一句寒暄 —— 这些会被容忍
（剥围栏、取首个 `{` 到末个 `}`），但 JSON 本身的合法性不放宽。

### 提示词由注册表生成

字段清单**不是**手写的第二份清单，而是每次从 `app/screening/domain/fields.py`
生成一次。因此：

- `fields.py` 一改，提示词立刻跟着变，不存在两份清单漂移；
- 只暴露 **22 个可执行字段**；`support` / `resistance` / `revenue_trend` 等
  不可执行字段**不出现**在提示词里 —— 否则模型会以为能筛，
  解析出来却在校验阶段被拒，用户看到的是「模型说能筛，系统说不行」；
- 测试里有一条直接比对「提示词列出的字段 == 注册表里 executable 的字段」。

### 模糊表述：宁可 ambiguous，不编阈值

用户说「ROE 比较高」时，模型**必须**返回 `code="ambiguous"`，
而不是自行决定按 15 理解。

> 编一个用户没说的数字，比明确告诉用户「请补充阈值」危险得多 ——
> 前者会安安静静地筛出一批用户从未要求的股票。

已知的「模糊表述 → 默认阈值」映射只存在于 `MockScreeningParser` 的
`PHRASE_MAPPINGS`（每条都带 `requires_confirmation=True`），
**刻意不交给 LLM**：两套阈值体系并存，用户将无法判断自己看到的是哪一套。

`assumptions` 字段只用于记录**非数值**的合理推断（例如把「A 股」理解为
`market = CN`），不能用来记录编造的数值。

### 错误分层

解析失败分两类，必须能被调用方区分 —— 否则「模型挂了」会被误读成
「你的话没法解析」，用户会一直改措辞而不知道问题在服务端：

| 层 | 含义 | 状态码 | 错误码 |
| --- | --- | --- | --- |
| 环境 / 依赖 | 解析器本身不工作 | 503 | `LLM_NOT_CONFIGURED` / `LLM_REQUEST_FAILED` / `LLM_TIMEOUT` |
| 输出不可用 | 上游有响应但内容用不了 | 422 | `LLM_EMPTY_RESPONSE` / `LLM_INVALID_JSON` / `LLM_INVALID_SCHEMA` / `LLM_UNPARSABLE` / `UNSUPPORTED_FIELD` / `UNSUPPORTED_OPERATOR` / `PARSER_AMBIGUOUS` / `VALIDATOR_ERROR` |

**绝不吞异常然后返回一个「看起来成功」的结果。** 特别是：
选了 `llm` 却没配 `LLM_API_KEY` 时返回 503 `LLM_NOT_CONFIGURED`，
**不会**悄悄退回 mock parser —— 那会让调用方误以为拿到的是模型结果。

### 配置

```bash
SCREENING_PARSER=mock          # mock（默认）| llm
LLM_API_KEY=                   # 仅 llm 模式需要；切勿提交真实 Key
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
LLM_TIMEOUT=30
```

`LLM_BASE_URL` 是 OpenAI 兼容协议的地址（不含 `/chat/completions`），
可以指向 DeepSeek、OpenAI 或任何自建网关。

---

## 智能选股页（Phase 4.2 起是核心产品页）

核心约束只有一句：

> **解析和运行是两个明确的步骤；用户确认是执行筛选的必要步骤。**

页面结构（Phase 4.2 重排，视觉层级是「一句话 → AI 的理解 → 结果」）：

```text
┌──────────────────────────────────────────────┐
│ ① 你想找什么样的股票？            徽标：待确认 │
│   「找 ROE 高、估值合理的股票」                │
│   试试： [找 ROE 高、估值合理的股票]           │
│         [ROE 大于 15，PE 低于 30]             │
│         [找高股息、低负债、现金流健康的公司]     │
│   [股票池 ▾]  [解析筛选条件]                   │
└──────────────────────────────────────────────┘
                    ↓ POST /screening/parse
┌──────────────────────────────────────────────┐
│ ② AI 理解的筛选条件          解析器：mock      │
│   ┌── 财务 ──────┐ ┌── 估值 ──────┐           │
│   │ ROE ≥ 15%   │ │ PE ≤ 30倍   │           │
│   └─────────────┘ └─────────────┘           │
│   逻辑关系：且                                 │
│   你说的是「roE高」→ 净资产收益率 ≥ 15%        │
│                       [默认假设 · 请确认]      │
│   —— 以上是 AI 的理解结果，还没有执行任何筛选    │
│   [确认并筛选]  [修改条件]                     │
└──────────────────────────────────────────────┘
                    ↓ 只有点了「确认并筛选」才发生
        POST /screening/run（复用解析出来的 rule，不重新问模型）
                    ↓
┌──────────────────────────────────────────────┐
│ ③ 筛选结果（执行后成为页面主体）                │
│   「找到 2 只符合条件的股票」                  │
│   股票池 / 股票总数 / 参与计算 /               │
│   数据不足 / 数据不可用 / 匹配数量              │
│   ┌──────────┬──────────┬────────┬──────┐   │
│   │ 股票     │ ROE≥15%  │ PE<30  │ 结果 │   │
│   ├──────────┼──────────┼────────┼──────┤   │
│   │ 贵州茅台 │ 18.6  ✓  │ 24.5 ✓ │ 符合 │   │
│   └──────────┴──────────┴────────┴──────┘   │
│   每条条件的通过情况 / 数据覆盖情况（折叠）      │
│   [修改条件]  [用原条件再筛一次]                │
└──────────────────────────────────────────────┘
                    ↓ 改完条件
    POST /screening/run（**不经过模型**：改个阈值没必要再让 AI 理解一遍）
```

条件展示有两种模式，按规则形态自动切换：

| 规则形态 | 展示 |
| --- | --- |
| 扁平「且」，全是叶子条件 | **分类卡片**（财务 / 估值 / 趋势 / 技术，顺序固定） |
| 含 `或` / `非` / 嵌套 | **缩进表格**（带连接词与层级） |

不做「一律分类」是刻意的：把 `A 且（B 或 C）` 按分类摊平会读成 `A 且 B 且 C`，
等于篡改用户的条件。判断逻辑在 `conditionGroups()` 里，`described.logic !== "且"`
或出现任何分组行时直接返回 `null`，交给缩进表格。

### 四条不会松动的规则

| 规则 | 为什么 |
| --- | --- |
| **解析成功不发 `/screening/run`** | 解析只代表「我理解成了什么」，不代表用户想执行。没有这一步，用户会在不知情的情况下拿到一批自己没要过的股票 |
| **改输入即作废** | 用户把输入从 A 改成 B 之后，A 的规则必须失效。否则「我确认的」和「我输入框里的」是两回事 |
| **执行复用解析结果** | 执行时直接用 `parseResult.rule`，不会重新过一遍模型 —— 同一句话重复解析可能得到不同规则 |
| **不问模型要结论** | 结果由确定性引擎算出；模型不参与任何「这只股票是否入选」的判断 |

### 状态机

```text
idle ──解析──→ parsing ──成功──→ needs_confirmation ──确认──→ running ──→ success
                  │                 │（recognized=false → 徽标「未识别出条件」）  │
                  └──失败───────────┴────────────失败───────────────────────→ error
                                                                              │
                                                  重新输入 / 点「知道了」──────┘
```

结果区在 `success` 之后还分三种**结果状态**（`describeResultState`），
它们对用户的含义完全不同，所以文案也不同：

| 结果状态 | 触发条件 | 文案 |
| --- | --- | --- |
| `ok` | `matched_count > 0` | 「找到 N 只符合条件的股票」 |
| `empty` | 判断过，但 0 命中 | 「没有找到符合当前条件的股票」+ 建议放宽条件 |
| `degraded` | `evaluated + skipped === 0` | 「本次筛选没有可用的数据」+ 建议稍后重试 / 换股票池 |

**`degraded` 优先于 `empty`**：一只标的都没进过判断时说「没有符合条件」，
用户会去放宽阈值，但放宽也没用 —— 那是数据问题。这两种状态的标题与提示
都有测试断言「不能相同」。

另外，只要有标的因数据原因没参与判断（或指标不全），结果区会带 `partial`
说明，并在「数据覆盖情况」折叠区**列出具体是哪些标的** ——
只给一个「51 只不可用」的数字等于把用户挡在黑箱外。

`apps/web/lib/screening-flow.ts` 里的 `canRun(state)` 是「不确认就不执行」的
技术保证：

```ts
state.parseResult?.rule != null          // 有可执行的规则
  && state.parsedText === state.text     // 而且这份规则对应当前输入
```

`confirmAndRun()` 在 `canRun` 为假时**直接返回 `blocked` 并且一个请求都不发**。
测试用假 fetch 驱动整条流程，断言的就是「此刻请求数仍然是 0」。

### 股票池的选择

页面的**股票池下拉默认选中 `a_share`**（技术 + 财务 + 估值三路能力）。

这与后端 API 的默认值（`mock`）刻意不同：直接调 `/screening/run` 不带 `universe`
时仍然是 `mock`；但本页面的主场景是自然语言描述，而自然语言里经常同时出现
财务条件与技术条件（「ROE 大于 15 且 MA20 高于 MA60」），`mock` 没有行情，
技术条件会被能力闸门拒绝。下拉里随时可以切回 `mock`。

### 错误怎么展示

- **解析类**：`PARSER_AMBIGUOUS` / `UNSUPPORTED_FIELD` / `LLM_NOT_CONFIGURED` /
  `LLM_TIMEOUT` … 都有对应的中文提示（见 `PARSE_ERROR_TITLES`），
  后端的 `message` 作为明细附在下面；不透出 stack trace。
- **执行类**：`UNSUPPORTED_DATA_CAPABILITY`（提示换股票池）、503 系列
  （提示稍后重试）、400 / 422（提示条件不合法）。规则校验的逐条问题会列出来。
- **解析完成但什么都没识别出来**：徽标显示「未识别出条件」，
  区域里给出「换一种更明确的说法」的提示与解析器的 warnings —— 而不是留一片空白。
  注意这条路走下去是 **HTTP 200 + `recognized: false`**（默认的 mock 解析器如此），
  与 llm 模式下抛 `PARSER_AMBIGUOUS`（422）是**两条不同的路径**，两条都要处理。
- **0 条结果**：不是一片空白，而是明确的「没有找到符合当前条件的股票」+
  「可以放宽某个阈值，或去掉一个条件」+ 一个「修改条件」按钮。
- **数据全挂**：与「0 条结果」分开说，见上文的结果状态表。

### 结果表的口径

结果表的列**就是筛选条件本身**，单元格是后端算出的实际值。
这不是设计偏好，而是为了回答用户唯一真正关心的问题：
**「为什么这只股票被筛出来？」**

```text
股票       ROE ≥ 15%     PE ≤ 30倍     结果
贵州茅台   18.6   ✓      24.5   ✓      符合
```

- 列来自 `run` 返回的逐条条件判定（`conditions[].label` / `.actual` / `.passed`），
  **前端不重算任何指标**；
- 表头与「AI 理解的筛选条件」逐条对应 —— 同一份规则，两种排法；
- `actual === null` → 单元格显示「无数据」+ `—`（琥珀色），
  绝不显示 `NaN` / `null` / `undefined` / `0`；
- 「数据不足」与「数据不可用」的标的在「数据覆盖情况」里分开列出，不合并。

### 关于超时

Node 代理的通用超时是 5 秒，而 llm 模式下解析要等一次真实模型调用
（`LLM_TIMEOUT` 默认 30 秒）。因此 `/screening/parse` 单独使用
`ANALYSIS_PARSE_TIMEOUT_MS`（默认 45000）：

```bash
ANALYSIS_TIMEOUT_MS=5000          # 其余接口的通用超时
ANALYSIS_PARSE_TIMEOUT_MS=45000   # /screening/parse 专用，必须 > LLM_TIMEOUT
```

---

## 单股研究页（Phase 4.1）

```text
股票搜索（首页）→ 点击某一条结果 → /stocks/{symbol}
```

把**已经有**的数据装成一页：不新增数据源、不新增数据库、不复制任何计算逻辑。

### 接口

```http
GET /stocks/{symbol}/research?days=120
```

```json
{
  "stock":     { "symbol": "600519", "ts_code": "600519.SH", "name": "贵州茅台", "...": "..." },
  "quote":     { "count": 30, "latest": { "trade_date": "2026-09-18", "close": 1578.09 }, "items": [] },
  "technical": { "ma20": 1530.2, "ma60": null, "rsi": 57.13, "macd": null, "...": "..." },
  "financial": { "report_period": "2026-06-30", "roe": 18.6, "debt_ratio": 21.3 },
  "valuation": { "as_of_date": "2026-09-19", "pe": 24.5, "pb": 8.1 },
  "data_status": { "overall": "partial", "domains": [ "..." ] },
  "data_source": { "provider": "local-seed+...", "is_live": false, "message": "..." }
}
```

`days`（1-1000，默认 120）同时决定走势图的点数与技术指标能算到哪一步 ——
**它不是指标参数**：MA20 / MA60 / MACD(12-26-9) / RSI14 的窗口写死在指标层里。

### 复用，不复制

| 数据块 | 来源 | 说明 |
| --- | --- | --- |
| 行情 | `QuoteProvider` | 与 `/stocks/{symbol}/daily` 同一路 |
| 技术指标 | `app.indicators.compute_technical_metrics` | **不在研究模块里另算一套** |
| 财务 | `FinancialProvider` | 与筛选股票池同一路 |
| 估值 | `ValuationProvider` | 与筛选股票池同一路 |

「没复制计算逻辑」有一条测试守着：把接口返回的技术字段与**直接调用指标层**
算出的结果逐字段比对，哪天有人在研究模块里「顺手」重写一份 MA，这里立刻会失败。

### 缺数据时到底显示什么

这是本页最容易做错的地方，所以规则写得比较死：

| 情况 | 接口 | 页面 |
| --- | --- | --- |
| 该字段没有值（PE 缺失、MA60 因 K 线不足无值） | `null` | 该行显示「暂无数据」，其他行照常 |
| 整个域没有数据（没有财报 / 没有估值 / 没有行情） | 该块为 `null`，域状态 `unavailable` | 区块显示空状态说明 |
| 拿到了数据但缺一部分字段 | 域状态 `partial` | 状态标签显示「数据不足」+ 具体缺哪一项 |
| 数据源请求失败 / 未配置 | 域状态 `unavailable` + 失败原因 | 「数据不可用」+ 原因原文 |

三条硬规矩：

1. **缺失一律 `null`，绝不用 `0` 顶替。** `PE: null` 与 `PE: 0` 是两件完全不同的事，
   后者是在替数据源编一个数字。前端同理：真正的 `0` 照常显示成 0，
   不会因为 falsy 就被当成缺数据（两条都有测试）。
2. **数据不足 ≠ 数据不可用。** 30 根 K 线导致 MA60 没有值，与「行情源整个挂掉」
   对用户的含义完全不同，所以状态分成三级。
3. **没有的字段不编。** 当前数据源不提供行业，页面就写「暂未收录（当前数据源不提供
   行业字段）」，不猜一个行业填进去。

### 局部不可用不影响整体

任何一个数据域出问题，接口仍然返回 200：

- 不抛异常把整页打成 503 ——「财务源没配置」不该表现成「这只股票打不开」；
- 不用 `0` 或样本数据顶替 —— 那是编数据；
- 在 `data_status` 里如实标注该域，数值保持 `null`。

> 「不做降级」与「不整体失败」是两件事：不做降级指的是**不拿假的顶替真的**；
> 局部不可用就明确说局部不可用，恰恰是诚实的做法。

### 页面结构

| 区块 | 内容 |
| --- | --- |
| 股票头部 | 名称 / 代码 / 市场 / 交易所 / 上市状态 / 最新价与交易日 / 公司全称 / 行业（暂未收录） |
| 财务概览 | 按 **盈利能力 → 成长能力 → 现金流 → 风险** 分组，附报告期 |
| 估值 | PE / PB / 股息率 / 总市值（展示为亿元）+ 估值时点 |
| 技术状态 | MA20 / MA60、MACD DIF / DEA / 柱、RSI14、成交量与均量、趋势与交叉事件 + 计算依据 |
| 股价走势 | 收盘价折线（日期 + 收盘价，未复权）。不做 K 线、不做缩放、不叠加指标 |
| 数据状态 | 数据来源 + 是否真实在线数据 + 逐域可用性说明 |

走势图用原生 SVG 画（没有引入图表库）；**涨红跌绿**是中国市场口径，
与国际习惯相反，所以颜色是刻意写死的。

本页不含评分、排名、预测，也不给任何买入 / 卖出建议。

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
| `GET /screening/fields` | 字段 / operator 注册表 + 可用股票池与能力 |
| `POST /screening/validate` | 校验规则。**规则不合法也返回 200**，用 `valid` 表达结论。不做能力判断 |
| `POST /screening/run` | 执行筛选。规则不合法返回 400，`details.errors` 带完整问题列表 |
| `POST /screening/parse` | 自然语言 → 结构化规则（mock / llm，由 `SCREENING_PARSER` 切换） |

`POST /screening/parse` **不执行筛选**。要执行，调用方拿 `rule` 再调
`/screening/run` —— 两步显式分开，模型永远不碰执行环节。
前端也不做例外：见上文「确认式筛选流程（Phase 3.2）」。

`run` 的请求体就是 DSL 本身，另可带 `universe`（`mock` / `a_share`，默认 `mock`）、
`limit`（1-200）、`include_failed`（默认 true）。

| 状态码 | 场景 |
| --- | --- |
| 400 `UNSUPPORTED_UNIVERSE` | 不支持的股票池 |
| 400 `INVALID_RULE` | 规则不合法（含字段不可执行） |
| 400 `UNSUPPORTED_DATA_CAPABILITY` | 股票池不具备规则所需的数据能力（在取数据之前拒绝） |
| 400 `VALIDATION_ERROR` | `limit` 等参数不合法 |
| 503 `SCREENING_DATA_UNAVAILABLE` | 股票池、行情源或财务源整体不可用（**不降级**） |
| 503 `QUOTE_PROVIDER_NOT_CONFIGURED` | 行情源未配置（例如缺 `TUSHARE_TOKEN`） |
| 503 `FINANCIAL_PROVIDER_NOT_CONFIGURED` | 财务源未配置（例如缺 `TUSHARE_TOKEN`） |
| 503 `MARKET_PROVIDER_NOT_CONFIGURED` | 当日行情指标源未配置（涨跌幅 / 换手率 / 量比） |
| 503 `VALUATION_PROVIDER_NOT_CONFIGURED` | 估值源未配置 |

`POST /screening/parse` 的失败出口（仅 llm 模式会产生前两行）：

| 状态码 | 场景 |
| --- | --- |
| 400 `VALIDATION_ERROR` | `text` 为空 |
| 503 `LLM_NOT_CONFIGURED` | 选了 llm 但未配置 `LLM_API_KEY`（**不退回 mock**） |
| 503 `LLM_REQUEST_FAILED` | 模型服务请求失败（网络 / 限流 / 返回结构异常） |
| 503 `LLM_TIMEOUT` | 模型服务超时 |
| 422 `LLM_EMPTY_RESPONSE` | 模型返回空内容 |
| 422 `LLM_INVALID_JSON` | 模型返回的内容不是合法 JSON |
| 422 `LLM_INVALID_SCHEMA` | 模型返回的 JSON 结构不符合约定 |
| 422 `LLM_UNPARSABLE` | 模型判定这段话里没有可执行的筛选条件 |
| 422 `UNSUPPORTED_FIELD` | 自然语言里的概念没有对应字段（含**不可执行**的字段） |
| 422 `UNSUPPORTED_OPERATOR` | operator 不存在或不能用在对应字段上 |
| 422 `PARSER_AMBIGUOUS` | 表述模糊且没给出具体数值 —— 不编造阈值，请用户补充 |
| 422 `VALIDATOR_ERROR` | 结构合法但没通过既有的 `ScreeningValidator` |

Node API 层原样透传这些状态码与错误码（`apps/api/src/services/analysis-client.ts`），
前端不需要为 LLM 单开一套错误分支。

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
12. **技术指标**：
    - 指标算法只放 `app/indicators/`，**不要**塞进筛选引擎或数据源层。
    - 新增指标一律进 `series.py`（纯数列）+ `technical.py`（门槛与装配），
      并在 `README` 的可用性门槛表与 `TechnicalMetrics` 里同步。
    - **指标只输出标量**：序列不进 `TechnicalMetrics`，更不要进执行器。
    - **不引入黑盒指标库**：EMA / RSI 的初始化规则必须写在代码里并能被测试断言。
    - **不做逐步 round**：全程完整浮点精度，精度处理留给展示层。
    - 修改任何指标算法后，必须同步更新 fixture 相关测试与门槛文档。
13. **指标与筛选的分工**（Phase 2B-2B）：
    - **执行器不算指标**：`screening/engine.py` 不得 import `app.indicators`，
      也不得定义任何指标函数（有 AST 静态校验兜底）。
    - **适配层只做映射**：`screening/technical_adapter.py` 只调用
      `compute_technical_metrics`，不碰 `app.indicators.series`，也不做条件判断。
    - 新增技术字段必须同时改三处：字段注册表、适配层映射表、指标模型 ——
      三者的双向一致性有测试保证。
    - **登记为可执行的前提是真的有算法**：没有算法就保持 `executable=False`
      并写明原因，不要为了「字段完整」而伪造支持。
    - **取值缺失一律判定为不满足**：不引入三值逻辑，也不自动补数据。
14. **筛选股票池**（Phase 2B-3 起）：
    - 新增股票池实现 `ScreeningUniverseProvider`，在
      `screening/universes/__init__.py` 的注册表里登记；路由与执行器都不用改。
    - **能力必须如实声明**：`capabilities` 描述「这个池子有没有这组数据」，
      与字段的 `executable` 是两个维度。缺数据就写缺，不要为了让接口看起来更全而声称有。
    - **执行器不知道数据来源**：`engine.py` 不得出现 Tushare / 取数窗口 / 交易日 /
      报告期之类的概念 —— 那些都属于股票池层。
    - **不做降级**：`universe=a_share` 拿不到真实行情或真实财务就 503，
      绝不回落到样本数据。
    - **单只失败不拖垮整池**，但整体故障要熔断并明确报错（行情与财务分开计数）。
    - **数据状态必须可区分**：`evaluated` / `insufficient` / `unavailable` 三者
      不能合并成「不匹配」，否则「筛出来 0 只」永远无法归因。
    - `unavailable` 的标的**不进执行器**（否则 `NOT` 规则会把它误判成入选）。
    - **按需取数**：调用 `load(required=...)` 时只取规则实际需要的能力维度
      （`required_capabilities`），纯技术条件不会去拉财务，纯财务条件也不会去拉行情。
15. **财务数据**（Phase 2B-4A）：
    - 新增财务源实现 `FinancialProvider` 并在 `deps.create_financial_provider` 注册，
      **不要**绕开抽象直接调 HTTP。
    - 财务数据源**跟随 `stock_provider`**：`local` 用本地样本、`sqlite` 读本地
      SQLite（生产）、`tushare` 走 Tushare —— 不允许「股票列表来自 Tushare、
      财务来自本地样本」这种半真半假的组合。
    - **报告期选择是 Provider 的职责**：一份 `FinancialMetrics` 里的所有非空字段都必须同属
      一个报告期；适配层不做报告期选择、不做年化、不做同比推算、不做行业对比。
    - **缺失值严格 `None`**：不允许用 `0` 顶替，也不允许从上一个报告期借值；
      `ScreeningTarget.financial` 里「有键」就代表有值，缺失由 `value_of()` 返回 `None`。
    - **命名空间隔离**：`ScreeningTarget` 的 `financial` / `valuation` / `technical` 三套
      命名空间互不重叠；同一字段名不允许同时出现在两个命名空间里。
    - **不做降级**：真实财务拿不到即返回 503，绝不回落到样本报表 —— 与行情口径一致。
    - 新增财务字段必须三处同步：`app/domain/financial.py` 的 `FinancialMetrics`、
      `app/screening/financial_adapter.py` 的 `FINANCIAL_FIELD_SOURCES`、
      `screening/domain/fields.py` 的字段注册表；三处的双向一致性由测试保证。
16. **LLM 解析器**（Phase 3.1）：
    - 模型**只**产出 Screening DSL。不得让它接触 `ScreeningEngine`、股票池、
      行情 / 财务 / 估值数据，也不得让它产生股票列表、评分、推荐或买卖建议。
    - 模型输出必须过 `ScreeningValidator` —— 与用户手写规则**完全相同**的校验。
      任何为「AI 输出」开的后门都是本阶段最严重的回归。
    - **不得为模糊表述编造阈值**：用户没给数字就返回 `PARSER_AMBIGUOUS`。
      已知的默认阈值映射只存在于 `mock.py` 的 `PHRASE_MAPPINGS`，不要复制给 LLM。
    - HTTP / 鉴权 / 超时 / 协议错误映射属于 `LLMTransport`，
      **不要**写进 `llm.py`；测试一律注入 `MockLLMTransport`，绝不依赖真实 API。
    - system prompt 里的字段清单必须由 `fields.py` **生成**，
      不得手写第二份；新增字段不需要改提示词。
    - 模型输出的 JSON 结构沿用既有 DSL，不另造一套 schema。
    - 解析失败**必须抛出**，不能返回一个 `recognized=False` 的
      「看起来成功」的结果；缺 Key 也不许悄悄退回 mock。
    - `SCREENING_PARSER` 默认值保持 `mock`，未配置 LLM 的环境行为不变。
17. **确认式筛选流程**（Phase 3.2）：
    - **解析与执行是两个步骤。** 解析成功**不得**自动调用 `/screening/run`；
      只有用户显式确认才执行。这是本阶段最重要的一条，也是最容易被
      「顺手接一下」破坏的一条。
    - `/screening/parse` **不得**改成会顺带执行筛选；两步的分离是接口契约，
      不是 UI 细节。
    - 执行时**复用**解析出来的 `rule`，不得重新调用解析器 ——
      同一句话重复过模型可能得到不同规则。
    - 输入一变，之前解析出来的规则立刻作废（`text_changed` 会清掉
      `parseResult`），不得让用户拿着 A 的规则去跑 B 的输入。
    - 工作流的纯逻辑（状态机、`canRun` 守卫、错误文案、规则递归展示）
      放在 `apps/web/lib/screening-flow.ts`，组件只负责渲染与请求。
      「没确认就不执行」必须由单元测试断言「请求数仍为 0」来锁住，
      而不是靠肉眼看按钮是不是灰的。
    - **不要**为了这个流程引入状态管理库或 UI 框架：一个页面级 reducer 就够。
    - `/screening/parse` 的代理超时必须独立配置（`ANALYSIS_PARSE_TIMEOUT_MS`），
      且大于 `LLM_TIMEOUT`；否则 llm 模式会在代理层被静默掐断。
18. **单股研究页**（Phase 4.1）：
    - **只装配，不新增计算。** 技术指标的唯一来源是
      `app.indicators.compute_technical_metrics`；财务 / 估值分别走各自的 Provider。
      在研究模块里重写一份 MA 或直接读数据集都是回归。
    - **局部不可用不影响整体。** 某个数据域拿不到数据时，接口仍返回 200，
      该域在 `data_status` 里标成 `unavailable` 并带上失败原因；
      不要为「某个源挂了」把整页打成 503。
    - **缺失一律 `null`，绝不用 `0` 顶替。** 后端与前端各守一遍：
      后端不写 `0`，前端把 `null` 显示成「暂无数据」。反过来，
      真正的 `0` 必须照常显示 —— 别为了「缺数据要好看」把 0 也吞掉。
    - **数据不足（`partial`）与数据不可用（`unavailable`）必须分开。**
      K 线不足导致 MA60 没有值，与行情源挂掉，是两件完全不同的事。
    - **没有的字段不编。** 数据源不提供行业就不要显示行业；
      要在页面上明说「暂未收录」，而不是留空或猜一个。
    - 展示逻辑（缺失值文案、字段分组、走势图点位、加载状态）放
      `apps/web/lib/stock-research.ts`，组件只负责渲染与请求。
    - 走势图**只画日期 + 收盘价**：不做 K 线、不做复权、不做缩放、不叠加指标。
      颜色用**涨红跌绿**（中国市场口径，与欧美相反）。
    - 本页**不含**评分、排名、预测或任何买入 / 卖出建议。

### 后续阶段的扩展位置

| 后续能力 | 落点 |
| --- | --- |
| 估值趋势（`pe_trend` / `pe_band` 等）| 新接口或本地缓存能拿到多个交易日序列后接入；**不要**在估值 Provider 之外拼接序列 |
| 复权处理（前复权 / 后复权） | 行情层之上新增独立模块；**不要**改 `DailyQuote` 的语义，也不要改指标算法 |
| 单股研究新增数据块（例如行业 / 新闻） | 先在领域模型与 Provider 里把数据取到，再在 `app/research/service.py` 加一块 + `data_status` 一条；**不要**在路由里直接取数 |
| 研究页的 K 线 / 缩放 / 指标叠加 | 独立组件，**不要**把 `lib/stock-research.ts` 的 `buildPriceChart` 改成「顺便支持 K 线」 |
| 批量取数 / 行情缓存 / 落库 | 实现新的 `ScreeningUniverseProvider` 并在 `app/screening/universes/__init__.py` 登记；研究页同样走 Provider，**不要**为了「少几次请求」把 `collect_research` 改成并发或直连数据库 |
| 指标对外接口 | 单股研究已经复用指标层，**不要**再为它开一个只算指标的接口 |
| KDJ / 支撑压力位等新指标 | 加在 `app/indicators/series.py` + `technical.py`，同步 `TechnicalMetrics`、适配层映射、`app/research/service.py` 的核心字段清单与门槛文档 |
| 趋势形态判断（需要历史序列） | 建议在指标层就算成枚举再交给筛选引擎，不要让序列进入执行器 |
| 综合评分 | 新增独立模块，**不要**混进 `engine.py`，也**不要**加进单股研究页 |
| 解析结果展示成自然语言摘要 | 扩展 `lib/screening-flow.ts` 的 `describeRule`；**不要**把 DSL JSON 丢给用户 |
| 选股结果页新增展示块（排序 / 分组 / 导出） | 加在 `lib/screening-view.ts`（纯函数 + 测试）再由 `screening-builder.tsx` 渲染；**不要**把派生逻辑写进组件，也**不要**在这里引入 UI 框架或状态管理库 |
| 可交互编辑「默认假设」的阈值 | 把 `interpretations` 的 `applied_as` 关联回 `rule` 的叶子节点，改完走 `/screening/run`；**不要**为了这个再调一次 `/screening/parse` |
| 「已确认 / 未确认」以外的状态 | 扩展 `ScreeningFlowStatus` 与 `screeningFlowReducer`，同步 `flowStatusLabel` 与测试；**不要**在组件里用额外的布尔量拼出状态 |
| 更换模型服务商 | 实现新的 `LLMTransport`，在 `deps.create_screening_parser` 装配；**不要**把 HTTP 逻辑写进 `llm.py` |
| 新增自然语言解析器 | 继承 `ScreeningParser`，在 `deps.create_screening_parser` 注册并给 `SCREENING_PARSER` 加取值 |
| Prompt 调整 | 改 `app/screening/parser/prompt.py`；**不要**把字段清单手写进去（必须由注册表生成），否则会与 `fields.py` 漂移 |
| 解析结果持久化 / 分享 | 存 `normalized_rule` 而不是原文；**不要**存模型输出，否则没法复现当时的规则 |
| 筛选结果 / 研究结果持久化 | `database/init/` 迁移脚本 + 新增 Provider；**不要**把缓存写进路由 |
| PEG / PS / EV/EBITDA / DCF / FCF / 行业估值 / 同业比较 | 各自属于独立阶段：先确认数据源口径 + 计算需求，再决定放 Provider 还是 Adapter |

---

## 安全约定

- 仓库中**不允许**出现真实 API Key、数据库密码、Token 等敏感信息。
- 所有 `.env` 均已被 `.gitignore` 忽略，仅提交 `.env.example`（只含占位值）。
- Tushare Token 只从 `.env` / 环境变量读取，代码中不写死。
- `NEXT_PUBLIC_` 前缀的变量会被注入浏览器端，**不得**用于存放密钥。
