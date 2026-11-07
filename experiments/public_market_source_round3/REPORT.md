# 第三轮：EODHD 数据能力验证报告

> **状态：进行中（仍阻塞于 EODHD API Key）**
> 本轮分两天执行（用户选定「免费档，拆两天跑」）：Day 1 = 覆盖率 A–E；Day 2 = 20 只随机对账。
> **Key 尚未写入 `.env`（`EODHD_API_KEY=` 为空），Day 1 实测尚未执行**；标注「待实测」的条目会在 Key 到位后补齐。
>
> - 验证日期：**2026-09-24**
> - 未修改任何生产代码 / 数据库 / Provider / 前端 / Screening Engine；未 commit
> - API Key 仅从 `experiments/public_market_source_round3/.env` 或环境变量读取，**全程脱敏**，不进 Git / 报告 / 日志

### Day 1 执行规格（已实现为 `probe_eodhd.py day1`）

| 序 | 调用 | 成本 |
| --- | --- | --- |
| 1 | `GET /api/user`（读真实配额） | **0** |
| 2 | `GET /api/exchanges-list` | 1 |
| 3 | `GET /api/exchange-symbol-list/SHG`（沪） | 1 |
| 4 | `GET /api/exchange-symbol-list/SHE`（深） | 1 |
| 5 | `GET /api/exchange-symbol-list/BSE` —— **仅当 `BSE` 确实出现在第 2 步响应中** | 0 或 1 |
| | **合计** | **3–4（硬性 ≤5）** |

代码内已强制：**零个股 EOD 请求**、零全市场请求、白名单（SHG/SHE/BSE）外交易所只报告不请求、
超预算由 `BudgetExceeded` 立即中断、全程 Key 脱敏。
若 `SHG`/`SHE`/`BSE` 不在 exchanges-list 响应中，**连该次标的列表请求都不发**（再省 1 call）。

#### ⚠️ 指令冲突与处理（记录在案）

Day 1 清单列了「2. fields」，但同一段又要求「**不进行任何单股票 EOD 请求**」——
而本探针的 `fields` 子命令正是**单只股票的 EOD 请求**（1 call）。两者不可同时满足。

**处理**：以**显式禁令优先** —— Day 1 **不执行** `fields`。
改为在执行第 1–2 步时**顺带记录这些端点响应中实际出现的字段结构**
（`/api/user`、`/api/exchanges-list`、`/api/exchange-symbol-list` 的真实键名），
这同样是「字段验证」且**不额外消耗任何调用**；
EOD 端点的字段集验证**并入 Day 2**（20 只对账本来就会返回 EOD 响应，可零成本确认字段清单）。

---

## 0. 结论（初步）

**暂定 B —— 技术可行，但存在结构性缺口。**

**已经可以确定的关键缺口（来自官方文档，非推测）**：
EODHD 的 **End-of-Day 端点只有 7 个字段** ——
`date / open / high / low / close / adjusted_close / volume`。
官方字段清单里**没有** `previous_close`、`change_pct`、`amount`、`turnover_rate`、`market_cap`。

这对 InvestBox 的直接影响：

| InvestBox 需要的字段 | EODHD EOD 端点 | 后果 |
| --- | --- | --- |
| `open/high/low/close` | ✅ source-provided | 可直接用 |
| `volume` | ✅ source-provided（官方说明：按拆股调整） | 需确认单位（股/手） |
| `pre_close` | ⚠️ **derived**（前一根 bar 的 close） | 需自行推导并明确标注来源 |
| `amount`（成交额） | ❌ **unavailable** | **`daily_quotes.amount` 将只能为 null** |
| `change_pct` | ⚠️ **derived**（可算，但不是源字段） | 与项目「只取数据源直接给出的值」原则冲突 |
| `turnover_rate` | ❌ **unavailable** | **Phase 5.2 的 3 个市场字段之一直接失效** |
| `volume_ratio` | ❌ **unavailable** | 同上 |
| `pe/pb/ps/total_mv/circ_mv`（`daily_basic`） | ❌ EOD 端点没有 | 需 Fundamental API（**10 calls/请求**），估值链路需重做 |

→ 即：**EODHD 有可能替代 `daily`（行情序列），但无法替代 `daily_basic`（每日指标/估值）**。
而 InvestBox 的可筛选字段里，**行情类（涨跌幅/换手率/量比）与估值类（PE/PB/股息率/市值）都依赖后者**。
这是本轮最重要的结构性发现，最终判定需等 Day 2 对账结果确认。

---

## A. 数据覆盖 —— **待实测（Day 1，Key 到位后执行）**

执行命令：`python experiments/public_market_source_round3/probe_eodhd.py day1`（3–4 calls）

- `GET /api/user`（0 call）→ 先读真实 `dailyRateLimit`，据此确认是否在免费档；
- `GET /api/exchanges-list`（1 call）→ **以该响应为依据**判断是否存在 `SHG` / `SHE` / `BSE`；
- `GET /api/exchange-symbol-list/SHG`（1 call）→ 沪市标的；
- `GET /api/exchange-symbol-list/SHE`（1 call）→ 深市标的；
- `GET /api/exchange-symbol-list/BSE`（**仅当 BSE 出现在上一步响应中**，否则不发请求）。

统计口径（SH / SZ / BJ 分别）：EODHD 标的数、本地数、匹配数、缺失数、多余数。

**已知（来自第二轮官方证据）**：
- EODHD 官方交易所清单包含 **Shanghai Stock Exchange（SHG / XSHG）** 与 **Shenzhen Stock Exchange（SHE / XSHE）**；
- 官方标的页可查到真实标的（如 `688325.SHG`、`688347.SHG`），Country = China；
- **该 70+ 交易所清单中未出现北京证券交易所（BSE）** → 北交所预计不覆盖，待 Day 1 用 `/exchanges-list` 做定论。

**代码格式（已确认）**：EODHD 用 `代码.交易所` —— 沪 `600519.SHG`、深 `000001.SHE`；
InvestBox 用 `600519.SH` / `000001.SZ` / `920201.BJ`。映射表已写在探针里
（`.SH → SHG`、`.SZ → SHE`、`.BJ → BSE`）。

---

## B. 字段完整性

### B.1 官方文档确认（已确认，非推测）

> 来源：<https://eodhd.com/financial-apis/api-for-historical-data-and-volumes/>

| Field | Description |
| --- | --- |
| `date` | Trading date, YYYY-MM-DD |
| `open` | Opening price, as traded — **not adjusted** |
| `high` | Highest price of the period, as traded |
| `low` | Lowest price of the period, as traded |
| `close` | Closing price, as traded — **not adjusted** |
| `adjusted_close` | Closing price adjusted for **both splits and dividends** |
| `volume` | Traded volume, **adjusted for splits** |

CSV 表头：`Date,Open,High,Low,Close,Adjusted_close,Volume`

口径原文：
> The OHLC fields are **raw** … The `adjusted_close` field is adjusted for both splits and dividends. The `volume` field is adjusted for **splits only**.

→ 与 Tushare `daily`（未复权）的 **OHLC 口径一致**，可直接对比。

`filter` 参数（官方称列表穷尽）：`last_date / last_open / last_high / last_low / last_close / last_volume`。

### B.2 12 个目标字段的分类（基于官方文档）

| # | 字段 | 分类 | 说明 |
| --- | --- | --- | --- |
| 1 | `code` | **source-provided** | 由请求路径的 symbol 提供（EOD 端点单标的） |
| 2 | `date` | **source-provided** | 字段 `date` |
| 3 | `open` | **source-provided** | 原始未复权 |
| 4 | `high` | **source-provided** | 原始未复权 |
| 5 | `low` | **source-provided** | 原始未复权 |
| 6 | `close` | **source-provided** | 原始未复权 |
| 7 | `previous_close` | **derived** | 端点无此字段；可由**前一根 bar 的 close** 推导。**不得当作源字段** |
| 8 | `volume` | **source-provided** | 官方说明按拆股调整 |
| 9 | `amount` | **unavailable** | 端点无成交额字段。`volume × close` 只是估算，**不等于真实成交额** |
| 10 | `change_pct` | **derived** | 可由 `close / 前收 - 1` 推导；**源不提供** |
| 11 | `turnover_rate` | **unavailable** | 需流通股本/总股本，EOD 端点不提供 |
| 12 | `market_cap` | **unavailable（EOD）** | Fundamental API 有 `MarketCapitalization`，成本 **10 calls/请求** |

### B.3 待实测复核

- EOD 响应里**实际**出现的键是否严格等于文档 7 个（是否有文档未列的额外字段）——`probe_eodhd.py fields`（1 call）；
- `volume` 的真实单位（股 / 手）：靠与本地 Tushare 值对比**观察比值**推断；
- `market_cap` 是否值得用 Fundamental API（10 calls/请求 × 5568 只 = 55,680 calls/天，成本与配额评估）。

---

## C. 20 只准确性对账 —— **待实测（Day 2，20 calls）**

计划：
- 从本地 `daily_quotes` 的 **2026-09-24** 随机抽 20 只，**按沪/深/北分层**（本地可用池：SZ 2896 / SH 2314 / BJ 346，三市均可覆盖）；
- 每只请求 `GET /api/eod/{symbol}?from=2026-09-17&to=2026-09-24&period=d`（1 call，区间仍算 1 call）；
- 对比字段：`open / high / low / close / previous_close(derived) / volume / amount(unavailable)`；
- 结果分类：**exact / tolerance / mismatch / unavailable**；
- 单位换算：**不因为单位不同直接判错** —— 先记录源值与本地原始值，再记录观察比值，换算后单独出一列结论。

**判定容差（预先声明）**：`exact` = 完全相等；`tolerance` = 相对误差 ≤ 1e-4 或绝对差 ≤ 0.01；其余为 `mismatch`。

---

## D. 北交所 —— **待实测（Day 1）**

必须明确回答的四点（`probe_eodhd.py universe` 会输出）：

1. EODHD 是否有北交所？→ 查 `/api/exchanges-list` 中是否存在 `BSE`／名称含 Beijing；
2. 有哪些证券？→ 若存在，拉 `/api/exchange-symbol-list/BSE`；
3. 是否能获取 2026-09-24 日线？→ 用 1 只北交所标的验证（成本 1 call，视 Day 1 余额决定）；
4. 与本地 346 只北交所证券匹配多少？

**预判（来自第二轮官方证据，非本轮实测）**：EODHD 官方 70+ 交易所清单中**未出现北交所**；
若确认无覆盖，**不会去补抓其他来源**（按任务要求）。

**本地事实**：InvestBox `stocks` 含北交所 **346** 只（`exchange=BSE`，`list_status=listed`），
其中 **346 只**在 2026-09-24 都有行情 → 北交所缺口 = 346 只无法覆盖。

---

## E. 请求限制（第六步，**已确认**，官方文档）

来源：<https://eodhd.com/financial-apis/api-limits/>

| 限额 | 计数对象 | 默认值 | 重置 |
| --- | --- | --- | --- |
| Minute request limit | **HTTP requests** | **1,000 / minute** | 每分钟 |
| Daily call limit | **API calls** | **Free 20 / day**；付费 **≥100,000 / day** | **Midnight GMT** |
| Marketplace quota | API calls（按产品） | 100,000 / 产品 | 首次请求后 24h |

**端点成本（官方表格）**：

| 端点 | Cost |
| --- | --- |
| End-of-Day | **1** |
| Search / Exchanges List / **Exchange Symbol List** / Calendar | **1** |
| Intraday / Technical / News / Screener | 5 |
| **Fundamental Data** | **10** |
| Options / Bond / Macro / Insider | 10 |
| **Bulk（整所）** | **100** |
| Bulk with `symbols` | 100 + N |
| `/api/user`（额度查询） | **0** |

其余官方要点：
> **Multiple tickers multiply the cost.**
> **The filter parameter does not reduce the cost.**
> **Failed lookups are charged.**（404 也照收）

**超限行为**：日额度耗尽 → **HTTP 402**；超分钟请求数 → **HTTP 429** + `Retry-After`；
token 无效 → 401（不计限频）。官方提示按 `X-RateLimit-Limit` / `X-RateLimit-Remaining` 响应头自适应。

**并发**：官方只定义上述两种限额，**未见按并发/线程数的限制条款**；官方建议
「Spread requests evenly across the minute」→ 按速率平滑。**是否存在未公开的并发限制：未确认。**

**缓存/本地存储**：
- 条款允许（「permitted to **store**, manipulate, and analyze the data for private, non-commercial purposes」）；
- 但官方警告 `adjusted_close` 会被重算而不存储：「**Never treat an adjusted close as a stable key**, … re-download the series rather than patching the tail onto it.」
  → 落库应缓存**原始 `close`**，不要拿 `adjusted_close` 当稳定键。

**本轮调用预算**（已验证并写入探针的守卫）：Day 1 = `user`(0) + `fields`(1) + `universe`(3~4) ≈ **4~5 calls**；
Day 2 = `accuracy`(20) = **20 calls**，各日均在 20 次额度内。

---

## F. 更新时效（第六步，**已确认**，官方文档）

来源：<https://eodhd.com/financial-apis/api-for-historical-data-and-volumes/>

> We update each stock exchange **2-3 hours after the market closes**. Major US exchanges, NYSE and NASDAQ, are updated **within 15 minutes** after the market closes.

- **日线更新时间**：按官方规则，A 股（沪深交易所）为**收盘后 2–3 小时** → 15:00 收盘 → 约 **17:00–18:00（北京时间）**。
  （官方未逐交易所列出时刻，这是依据原文规则的**区间推算**；**交易所级具体时刻未确认**。）
- **能否拿到当日收盘数据**：可以（EOD 在收盘后按上述节奏更新）。
- **是否支持历史数据**：支持且很深（官方举例 S&P 500 起 1927-12-30；「With no date range, the response is the instrument's entire history.」）。
- **是否存在数据延迟**：**未确认**有无额外延迟说明；唯一明确的是上述 2–3 小时更新节奏。
  官方另有一句「prices are indicative and not appropriate for trading purposes」是**针对 CFD/外汇**的，不适用于交易所个股 EOD。

---

## G. 成本（**已确认**，官方定价页）

来源：<https://eodhd.com/>

| 计划 | 价格 | API calls/day | Requests/min | 数据范围 | 用途 |
| --- | --- | --- | --- | --- | --- |
| **Free Starter** | €0 | **20 / day** | 20 / min | Past year | Personal use |
| EOD Historical Data — All World | **€19.99 / mo** | 100,000 / day | 1,000 / min | 30+ years | Personal use |
| EOD + Intraday — All World Extended | €29.99 / mo | 100,000 / day | 1,000 / min | 30+ years | Personal use |
| All In One Package | €99.99 / mo | 100,000 / day | 1,000 / min | 30+ years | Personal use |

官方补充：最短承诺期 **1 个月**；学生/学术用途**最高 5 折**；订阅费**不退款**。

**对 InvestBox 的量化含义**（按 5568 只、每只 1 call 估算）：

| 场景 | 所需 calls/天 | 免费档 20/day | €19.99 档 100,000/day |
| --- | --- | --- | --- |
| 全市场每日增量（逐只 EOD） | 5,568 | ❌ 277 倍超限 | ✅ 5.6% 占用 |
| 全市场每日增量（Bulk 整所） | 100 × 2 交易所 = 200 | ❌ | ✅ 0.2% |
| 首次历史初始化（120 交易日） | 5,568（每只 1 call 拿全历史） | ❌ | ✅ |
| 估值/市值（Fundamental，10 calls/只） | 55,680 | ❌ | ⚠️ 55.7% 占用 |

→ **免费档只够做验证，不足以支撑产品**；€19.99/月档在配额上**完全够用**（甚至可用 Bulk API 压到 200 calls/天）。

---

## H. 授权条件（**已确认**，第二轮已核实）

来源：<https://eodhd.com/financial-apis/terms-conditions/>

> **Non-Professional Users are permitted to store, manipulate, and analyze the data for private, non-commercial purposes.** However, they are prohibited from: Sharing access to their account with others, including within groups. Selling, reselling, retransmitting, redistributing, displaying, or granting access to the Information or Services, whether in its original or repackaged form.

| 事项 | 结论 |
| --- | --- |
| 是否允许 API 调用 / 自动化 | ✅ 允许（这是官方 API 产品本身） |
| 是否允许个人研究 | ✅ 允许（Non-Professional User） |
| 是否允许本地存储 | ✅ 明确允许（store / manipulate / analyze） |
| 是否限制商业使用 | ✅ 有限制：商业使用属 Professional User，需另行授权（官方要求联系 sales） |
| 是否限制再分发 | ✅ **禁止**：不得转售/转发/再分发/展示给第三方 |
| 是否限制缓存 | ❌ 未见禁止；但 `adjusted_close` 不适合当稳定键（见 E 节） |

→ InvestBox 若能保持「本机个人研究工具、不对外提供数据」，落在允许范围内；
**一旦对外提供数据（哪怕只是给他人看筛选结果里的行情），就触碰再分发红线。**

---

## I. 是否值得进入生产集成 —— **待 Day 1/Day 2 实测后定论**

初步判断（待确认）：**B —— 技术可行但有关键缺口**，且缺口的性质决定它**只能部分替代 Tushare**：

1. **可替代部分**：`daily_quotes` 的 `open/high/low/close/volume`（OHLC 口径与 Tushare 一致）；
2. **无法替代部分**：
   - `amount`（成交额）→ EOD 无此字段；
   - `turnover_rate` / `volume_ratio` → 无股本数据，无法产生；
   - `pe / pb / dividend_yield / market_cap`（估值类）→ EOD 无，需 Fundamental API（10 calls/只）；
3. **覆盖缺口**：北交所（本地 346 只）预计不覆盖；
4. **成本**：需 €19.99/月起（免费档仅够验证）。

结论方向：**如果目标是"降低 Tushare 依赖"，EODHD 可以承担行情序列部分，
但 InvestBox 的筛选能力（市场类 + 估值类字段）仍需另一个源或保留 Tushare** ——
即"换源"会变成"双源"，复杂度与合规面都会上升。最终判定待 A/C/D 实测结果。

---

## 附：实验文件与安全

| 文件 | 说明 |
| --- | --- |
| `probe_eodhd.py` | 探针（只读本地库 + 官方 API；含 Key 脱敏与调用预算守卫） |
| `.env` | **API Key 存放处**（被根 `.gitignore` 与本地 `.gitignore` 双重忽略） |
| `.gitignore` | 兜底：`.env` / `*.token` / `*.key` / `__pycache__` |
| `raw/official_docs_findings.md` | 官方文档原文摘录（限制 / 时效 / 字段 / 成本 / 授权） |
| `raw/requests_*.json` | 逐请求记录（URL 已脱敏 + `X-RateLimit-*` 头） |
| `results/*.json` | 结构化结果 |
| `REPORT.md` | 本报告 |

**安全声明**：API Key 只从 `.env`／环境变量读取；所有打印与落盘字符串统一经 `Redactor` 处理，
token 被替换为 `<REDACTED>`；`raw/requests_*.json` 中的 URL 与 `params` 均已脱敏。
`git status --untracked-files=all` 中**不出现** `.env` 或任何 token 相关文件。
**未修改任何生产文件，未 commit。**
