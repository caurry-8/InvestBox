# 候选数据源清单（第二轮）

判定标准（**先看授权，再看技术**）：

| 等级 | 含义 |
| --- | --- |
| **A** | 技术可行 + 授权条件明确且**允许本项目的用法**（程序化访问 + 本地存储 + 个人研究）→ 可进入下一阶段 |
| **B** | 技术可行，但**授权 / 成本 / 覆盖**存在关键问题 |
| **C** | 技术上或合规前置上不可行 |
| **?** | 本轮**无法判定**（未获访问授权 / 官方条款未取到） |

> **本项目的用法基线**（作为判定尺子）：InvestBox 需要「按交易日批量取全市场日线 → 落地本地 SQLite → 长期保留（用于技术指标与筛选）+ 每日自动增量更新」。
> 因此「不允许下载 / 不允许存储 / 订阅结束须删除 / 免费档不含 A 股」都会直接把候选打到 B。

---

## 总览

| # | 候选 | 官方 API/文档 | 明确允许程序化访问 | 沪深覆盖 | 北交所 | 允许本地存储 | 免费额度足够？ | 等级 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | **EODHD** | ✅ 官方 REST + OpenAPI + 文档 | ✅ 条款明文允许 store/manipulate/analyze（个人非商业） | ✅ SHG/SHE | ❌ 官方清单无 BSE | ✅ | ❌ 免费 20 次/天 | **A** |
| 2 | **聚宽 JQData** | ✅ 官方 SDK + 文档 | ✅ 用户协议（授权后使用，账号限本人） | ✅（协议载明来源为沪深交易所） | **?** 未提 | ✅ 明确支持本地化 | ⚠️ 试用版 100 万条/天（需申请） | **A** |
| 3 | Finnhub | ✅ | ✅ 但仅 Personal Use | ? 官方未列中国 | **?** | ❌ 订阅结束**必须删除** | ❌ 免费档仅美国市场 | **B** |
| 4 | Twelve Data | ✅ | ✅ 允许 store（Internal Use） | ❌ 免费档仅 3 个市场 | **?** | ⚠️ 受 Documentation 时限约束 | ❌ 免费档不含 A 股 | **B** |
| 5 | Financial Modeling Prep | ✅ | ⚠️ 个人档**明文禁止 copy/download** | **?** | **?** | ❌ 禁止下载 | — | **B** |
| 6 | Alpha Vantage | ✅ | ✅（免费 25 次/天；OSS/教育可申请无限） | **?** | **?** | **?** | ❌ 25 次/天 | **B** |
| 7 | Marketstack | ✅ | **?** 官方条款未取到 | **?** | **?** | **?** | ❌（100 次/月，未确认） | **B**（含未确认项） |
| 8 | BaoStock | 有官方站点（**本轮未访问**） | **?** | **?** | **?** | **?** | 声称免费 | **?** |
| 9 | Stooq | ❌ 无官方 API | ❌ robots.txt `Disallow: /` | — | — | — | — | **C** |
| 10 | Yahoo Finance | ❌ 官方 API 已停 | ❌ robots 403 + 中国大陆不可访问 | — | — | — | — | **C** |
| 11 | 上交所 / 深交所官网 | ❌ 无开放 API | ❌ **须申请许可**（见下） | 全市场 | 全市场 | ❌ | — | **C** |
| 12 | AkShare / adata / efinance | 库开源，**数据非自有** | ❌ 继承上游条款 | — | — | — | — | **C** |
| 13 | mootdx / pytdx | ❌ 通达信非公开协议 | ❌ 属协议逆向 | — | — | — | — | **C** |
| 14 | 北交所官网 | ❌ | ❌ 站点 403 拒绝访问 | — | — | — | — | **C** |
| — | *Tushare Pro（基准，本轮未调用）* | ✅ | ✅ | ✅ | ✅ | ✅ | 现有 121 积分不足 | 对照 |

---

## 逐项说明

### 1. EODHD — **A（推荐进入下一轮）**
- **请求方式**：官方 REST `https://eodhd.com/api/eod/{TICKER}.{EXCHANGE}?api_token=…&fmt=json&from=…&to=…`；官方提供 OpenAPI 3.1 规范、Python SDK、文档。
- **覆盖**：官方交易所清单含 **Shanghai Stock Exchange（SHG/XSHG）** 与 **Shenzhen Stock Exchange（SHE/XSHE）**；官方标的页实测列出 `688325.SHG` 等真实标的，Country = China。**北交所（BSE）不在清单内**。
- **字段**：EOD endpoint 提供 `date/open/high/low/close/adjusted_*/volume`；`change_pct`、`turnover_rate`、`pre_close` 需确认（EOD 响应通常不含 pre_close/turnover_rate）→ **待实测**。
- **授权**：条款明文「Non-Professional Users are **permitted to store, manipulate, and analyze** the data for private, non-commercial purposes」→ 与本项目用法**吻合**；禁止再分发/共享账号。
- **成本**：Free €0（**20 次/天**，不够 5568 只）；All World **€19.99/月**（10 万次/天、1000 次/分、个人使用）。
- **注意**：北交所缺失 → 若 InvestBox 要覆盖北交所 346 只，需另行补源或接受缺口。

### 2. 聚宽 JQData — **A（推荐进入下一轮）**
- **请求方式**：官方 SDK `jqdatasdk`（`pip install jqdatasdk`），RPC 协议；官方 API 文档完善。字段名 `code/open/high/low/close/pre_close/volume/money/paused` + `get_price(..., fields=...)`；`turnover_ratio`、`pre_close` 有；`amount` 对应 `money`。
- **覆盖**：协议 1.1 载明数据来源为**上海证券交易所、深圳证券交易所**及第三方；**北交所未提及** → 需实测确认。
- **授权**：用户协议明确——须先获得**试用或付费授权通知**；**账号仅限本人使用**、不得将数据交给第三方；不得用于协议约定之外的目的。
  - 对本项目（个人本机研究工具、不对外分发）**不冲突**。
- **成本**：普通**试用版每日 100 万条**调用权限（需填表申请）；高校版免费。
- **时效**：官方称「天行情每日 19:00 更新」，适合盘后同步。

### 3. Finnhub — **B**
- 条款明确允许 API 调用、个人使用；**但**「All data must be deleted should your subscription to that data ends」→ 与「长期保留本地历史」冲突。
- 官方定价页显示免费档只有 **美国** 市场数据；国际数据（TSX/LSE/Euronext/DB）在 All-In-One 档，**未列中国市场** → A 股覆盖**未确认**。

### 4. Twelve Data — **B**
- 条款明确「Access, receive, process, **and store** Data solely for Internal Use」→ 存储允许（须遵守 Documentation 时限），但免费档**禁止商用**、禁止超时缓存。
- 官方定价页：Basic 免费档 **3 个市场**（美股/外汇/加密），**不含 A 股**；Grow $29/月起 27 个市场（是否含沪深需注册后确认 → 未知）。

### 5. Financial Modeling Prep — **B**
- 条款明文「**The Customer may not copy or download any content from the Services except with the prior written approval of FMP**」→ 与"落地本地 SQLite"直接冲突，即使付费个人档也一样。
- 中国覆盖**未确认**（官方条款/定价页未列明）。

### 6. Alpha Vantage — **B**
- 官方 Support 页：免费 **25 次/天**；「unlimited API requests for verified open-source or educational projects」。
- 25 次/天无法支撑全市场（5568 只）；A 股覆盖与条款 PDF 本轮**未确认**。

### 7. Marketstack — **B（含未确认项）**
- 官方 `marketstack.com/terms` 跳转 apilayer 法务页，**未取到条款正文** → 授权条款**未确认**。
- 免费额度 100 次/月仅见第三方文章 → **未确认**。在条款确认前不应考虑。

### 8. BaoStock — **?（本轮无法验证）**
- 属于"免费 + 无需注册 + 有官方站点与 Python SDK"的形态，**理论上最契合**。
- **但本轮对该域名的网络访问未获授权，因此未做任何请求、未验证其条款、覆盖与字段。**
- 要判定它，需要：① 允许访问 `baostock.com`；或② 由你提供其官方文档/用户协议的原文。

### 9. Stooq — **C**
- `robots.txt` 对 `User-agent: *` 声明 `Disallow: /` → 明确拒绝自动化访问。不进入候选。

### 10. Yahoo Finance — **C**
- `finance.yahoo.com/robots.txt` → HTTP **403**；官方页面另载「**Yahoo's suite of services will no longer be accessible from mainland China**」。
- 无官方 API、无授权条款、中国大陆不可访问。

### 11. 上交所 / 深交所官网 — **C（决定性排除）**
- 上交所《法律声明》：**非商业目的可浏览、下载**本网站内容；但禁止以出售牟利为目的的使用（含"电子抓取系统获取"）。
- **上证所信息网络有限公司《授权书》（关键）**：
  > 「上海证券交易所、深圳证券交易所市场产生的证券信息（包括但不限于**行情信息**…）分别归上海证券交易所、深圳证券交易所所有。**未经证券交易所许可，任何人不得对证券交易所证券信息进行任何形式的复制、传输、转让、使用、许可他人使用和开发金融、信息产品。**」
  > 「任何需要**接收、使用**上海证券交易所、深圳证券交易所证券信息的机构或个人，均须分别向**上证所信息网络有限公司、深圳证券信息有限公司**申请许可。」
- → 即使是数据所有者的官网，**行情信息的使用也须申请许可**。交易所官网不是免费程序化取数渠道。

### 12–13. 开源聚合库 / 通达信协议库 — **C**
- 库开源 ≠ 数据可自由使用；上游（东财/新浪/腾讯）条款继承，第一轮已证明不可用。
- `mootdx`/`pytdx` 走通达信私有协议，属于协议逆向范畴，直接排除。

### 14. 北交所官网 — **C**
- `www.bse.cn/robots.txt` 返回 403；无开放数据 API。

---

## 与"降低 Tushare 依赖"的关系（重要判断）

**中国市场行情数据的源头只有两个：交易所。**
沪深交易所已把证券信息的独家经营权分别授予**上证所信息网络有限公司**与**深圳证券信息有限公司**，
任何"接收、使用"行情信息的机构或个人都须向其**申请许可**。
这解释了一个规律：

- **免费的、无需注册的、A 股日线全市场**来源，几乎必然落在
  「未授权转售/抓取」或「私有协议逆向」两类里 → 不可用于产品；
- **合规的来源**必然是**授权渠道**（交易所信息公司 / Choice / Wind / 聚宽 / EODHD 等），
  代价是注册、配额或付费。

所以本轮的结论方向是：**降 Tushare 依赖 = 换一个已授权渠道**，而不是"找一个免费接口"。
