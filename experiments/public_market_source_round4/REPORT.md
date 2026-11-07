# A股数据源 Round 4 调研报告

> **调研日期**：2026-09-26（UTC+8）
> **性质**：只读调研。**未修改任何生产代码 / 数据库 / Provider / 前端 / Screening Engine / Screening DSL**；未新增依赖；未 commit。
> **未做**：未调用东方财富（push2/push2his）、未调用 Yahoo Finance、未调用 Stooq、未调用任何无明确授权的网页接口；未注册付费服务；未索取或读取任何 API Key/Token；未下载完整市场；未做 5568×N 次请求。
> **本轮实际对外请求**：仅查询**官方网站页面、官方文档、官方条款、robots.txt**（约 30 次 HTTP GET，全部为静态页面/文本，非数据接口）。**未向任何数据接口发起请求。**
> **EODHD**：本轮因无 API Key **未测试**，仅作为既有候选保留在总表中。

---

## 1. 结论摘要

### 最值得进一步验证的候选（仅 1–2 个）

| 排序 | 候选 | 一句话理由（**客观条件**，非投资意义上的"最好"） |
| --- | --- | --- |
| **第 1** | **BaoStock（证券宝）** | 唯一做到「**0 元 + 0 注册 + 0 Token**」且**官方文档明确写明支持把数据保存到本地**的 A 股日线源；字段一次性给出 OHLCV + preclose + pctChg(涨跌幅) + turn(换手率) + peTTM + pbMRQ + amount。**硬伤**：官方仅有一份《免责声明》，**没有**数据使用许可/服务条款，上游授权链未明示；且缺 `volume_ratio`(量比) 与 `market_cap`(市值)；北交所覆盖官方未列。 |
| **第 2** | **聚宽 JQData** | 全部候选里**授权链条最完整**：官方《用户协议》明文载明数据来源含**上海证券交易所、深圳证券交易所**，并规定「须先获得试用/付费**授权**后方可使用」、账号限本人；官方 SDK 支持本地化；试用额度按行计费 **100 万条/天**，对「每日增量 5,568 行」绰绰有余。**代价**：需填表申请，北交所覆盖未知。 |

**补充说明（不进入下一轮实验，但值得记账）**：**理杏仁开放平台**是唯一「覆盖沪**深京** + 一次性给齐 PE/PB/股息率/市值/换手率/成交额/涨跌幅 + 批量 100 只」的源，且《免责声明》明文写「**可以用于任何非商业用途的引用、展示、研究或者辅助决策**」。但它**不提供 OHLC**，只能做 `daily_basic` 类字段的**补充源**，不能做行情主源 —— 因此排在上述两者之后。

### 关键结构性结论（本轮最重要）

1. **「免费」与「授权明确」在 A 股日线这个品类上高度互斥。** 免费且无需注册的来源（BaoStock、AkShare 系）都缺少书面的数据使用许可；有书面许可的来源（JQData / RQData / EODHD / 理杏仁 / Infoway）全部要求注册、申请或付费。
2. **北交所是筛选器。** 本轮实测只有 **理杏仁**（页面实证 `bj/920xxx`）与 **Infoway**（官方文档自称含 BSE）明确覆盖北交所；BaoStock / JQData / RQData / EODHD 均**未在官方文档中出现北交所**。
3. **Tushare 之外的「OHLCV + 换手率 + PE/PB + 市值」一次性覆盖，没有免费的。** 想要全字段，必须组合两个源，或升级 Tushare 积分（¥200/年）。

---

## 2. 候选数据源总表

> 结论仅取四值：**值得验证** / **暂不验证** / **排除** / **信息不足**。
> 「免费额度」一栏写「未知」表示**官方页面未取到数值**，不代表没有。

| 数据源 | A股覆盖 | API/SDK | 免费额度 | 日线 | OHLCV | 换手率 | 成交额 | PE/PB | 本地缓存 | 商业授权 | 当前结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **BaoStock（证券宝）** | 沪深 ✅；京 **未列**（第三方称支持 `bj.`） | ✅ 官方 Python SDK | ✅ 免费 + **无需注册** | ✅ | ✅ | ✅ `turn` | ✅ `amount` | ✅ `peTTM`/`pbMRQ` | ✅ 官方文档明示可保存本地 | **未确认**（无使用许可条款） | **值得验证** |
| **聚宽 JQData** | 沪深 ✅（协议载明来源）；京 **未提** | ✅ 官方 `jqdatasdk` | ✅ 试用需申请，**100 万条/天** | ✅ | ✅ | ⚠️ 需实测字段名 | ✅ `money` | ✅ 财务/估值接口 | ✅ 官方支持本地化 | ✅ 有付费正式版（联系运营） | **值得验证** |
| **理杏仁开放平台** | 沪深 **京** ✅（`bj/920xxx` 实证） | ✅ 官方 REST API + Token | ⚠️ 价格/额度**未取到**（第三方称注册免费 1 周） | ❌ **无 OHLC** | ❌ | ✅ `to_r` | ✅ `ta` | ✅ `pe_ttm`/`pb`/`dyr` | ⚠️ 条款存在张力（见 §3.3） | ⚠️ 免责声明：非商业用途允许；商业需授权 | **值得验证（补充源）** |
| **米筐 RQData** | 沪深 ✅；京 **未提** | ✅ 官方 `rqdatac` | ✅ **教育版免费**（须高校师生，200M/天） | ✅ | ✅ | ⚠️ 需实测 | ⚠️ 需实测 | ✅ 财务数据 | ⚠️ **教育条款要求到期后彻底删除** | ✅ 正式版付费（商务） | **值得验证（限师生）** |
| **EODHD** | 沪深 ✅（官方清单 SHG/SHE）；京 ❌ 清单无 | ✅ 官方 REST + OpenAPI | ❌ 免费仅 **20 calls/天** | ✅ | ✅ | ❌ | ❌ `amount` 无 | ❌ EOD 端点无；需 Fundamental(10 calls/只) | ✅ 条款明文允许 store | ✅ €19.99/月 起（学生 5 折） | **值得验证**（待 Key，round3 已立） |
| **Infoway API** | 沪深 **京** ✅（官方文档自称 SSE/SZSE/**BSE**） | ✅ 官方 REST + WS + Python SDK | ⚠️ 7 天试用（60 calls/min，历史 6 个月） | ✅ | ✅ | ❌ | ✅ `vw` | ❌ 仅 basic company info | ❌ 条款含 "reprocessing … strictly prohibited" | ✅ 99/199/399 USDT/月 | **暂不验证** |
| **掘金量化 MyQuant** | A股 ✅（含日线全历史） | ⚠️ 需安装 **Windows 终端 + 客户端登录**，非纯 API | ✅ 基础版免费（免费权益：近 5 天 tick / 近 6 月分钟 / **上市以来全部日线**） | ✅ | ✅ | ⚠️ 需实测 | ⚠️ 需实测 | ⚠️ 需实测 | **未确认**（条款原文未取到） | ✅ 专业版/机构版付费 | **暂不验证** |
| **Tushare Pro（升级积分）** | 沪深京 ✅（现有源） | ✅ | ✅ 120 积分（0 元）但**仅非复权日线** | ✅ | ✅ | ✅ | ✅ | ✅（2000 积分档） | ✅ | ✅ 机构价另议 | **值得验证**（成本对照/基线） |
| **上证所信息网络 / 深证信息** | 全市场 | ✅ 但仅面向机构 | ❌ 无个人档 | — | — | — | — | — | ❌ | ✅ **Level-1 15 万 + 15 万/年**，申请主体须注册资金 ≥50 万的信息经营单位 | **排除（个人不可申请）** |
| **同花顺 iFinD / Wind** | 全市场 | ✅ 有 API，需授权 | ❌ 无个人免费 API；高校版依赖学校采购 | — | ✅ | ✅ | ✅ | ✅ | ⚠️ 视采购协议 | ✅ 机构签约 | **暂不验证** |
| **通联数据 DataYes** | 全市场 | ✅ Open API | ❌ 需书面联系 | ✅ | ✅ | ⚠️ | ⚠️ | ✅ | **信息不足** | ✅ 面向券商/资管/高校 | **信息不足** |
| **AkShare / adata / efinance** | 全市场（聚合） | ✅ Python 库 | ✅ 免费 | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ 上游条款继承 | ❌ | **排除** |
| **mootdx / pytdx** | 全市场 | ✅ 私有协议 | ✅ 免费 | ✅ | ✅ | — | — | — | ❌ 协议逆向 | ❌ | **排除** |
| **东方财富 push2/push2his** | 全市场 | ❌ 非公开 | — | — | — | — | — | — | ❌ robots `Disallow: /` | ❌ | **排除**（round1 已定，本轮未测） |
| **Stooq / Yahoo Finance** | 海外 | — | — | — | — | — | — | — | ❌ robots 拒绝 | ❌ | **排除**（round2 已定，本轮未测） |

---

## 3. 每个候选的详细证据

> 标签约定：**【官方明确】**＝有官方页面原文可引；**【第三方信息】**＝非官方来源（含社区、博客、GitHub），仅作线索；**【推测/未知】**＝无证据或仅能推断。
> 每条证据附 **URL + 页面标题 + 查询日期**（统一 2026-09-26）。

---

### 3.1 BaoStock（证券宝）— 结论：**值得验证**

- **官方网站**：<http://baostock.com/>（页面标题「Baostock」）
- **官方文档**：<http://baostock.com/baostock/index.php/平台介绍>（「Baostock知识库 - 平台介绍」）；A 股 K 线接口文档见「A股K线数据」条目
- **授权/服务条款**：**仅有** <https://www.baostock.com/disclaimer>（「免责声明」）—— **未见**用户协议 / 数据许可 / API 使用条款页

**【官方明确】**

1. 平台定位（平台介绍页原文）：「**证券宝 www.baostock.com 是一个 免费、开源 的 证券数据平台 (无需注册)。**」
2. 本地存储（平台介绍页原文）：「同时**支持通过 BaoStock 的数据存储功能，将数据全部保存到本地后进行分析**。」
3. 语言要求：「目前版本 Baostock 目前只支持 Python3.5 及以上」。
4. 免责声明中的知识产权条款（原文）：「网站内容(包括文字、图片、代码、设计等)**版权归我们所有，未经书面许可不得复制、传播或用于商业用途**。」
5. 免责声明中的管辖条款（原文）：「本声明适用中华人民共和国法律。因本声明引起的争议，由我们**所在地(上海市)**有管辖权的人民法院管辖。」
6. 官方站点有独立的「**平台访问规则(访问统计)**」入口，自述「展示**已受限制的互联网IP**、**限制规则说明**、互联网IP查询方法等等」→ 官方**承认存在 IP 级访问限制机制**。
7. 联系方式：QQ 群 714707478（问题答疑）/ 邮箱 baostock@163.com。

**【第三方信息】**

1. A 股 K 线接口 `query_history_k_data_plus(code, fields, start_date, end_date, frequency, adjustflag)`；`fields` 常见串为
   `date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST`
   （来源：多篇社区文章与 <https://github.com/lzwme/finance-quant-skills/blob/main/skills/baostock/references/api.md>「BaoStock API 参考文档」）。
2. 代码格式：`sh.600000` / `sz.000001` / **`bj.430047`（北交所）**，来源同上（GitHub 文档页 + <https://skillhub.cn/skills/baostock>）。
3. 更新节奏：交易日 **17:30** 完成日 K 入库、18:00 复权因子、20:00/20:30 分钟 K、次日 1:30 财务数据；周六 17:30 周 K、每月 1 号 17:30 月 K（多个来源复述「官网披露」，本轮**未从官网页面直接取得该表**）。
4. 错误码 `10001011` = 「**IP 已加入黑名单**，联系 BaoStock 官方解除」——说明限频以拉黑 IP 的方式落地。
5. 库以 **BSD License** 授权（第三方页面转述，本轮**未在官方页面取得 LICENSE 原文**）。
6. 非线程安全，「并行下载请使用多进程而非多线程」。

**【推测/未知】**

- **上游数据授权链：未知。** 官方页面**没有**写明数据源是交易所直供、授权转售还是聚合；免责声明亦无数据来源声明。
- **是否覆盖北交所：未知（须实测）。** 官方「数据范围」文字只出现沪深；`bj.` 支持仅见于第三方文档。
- **限频具体阈值：未知。** 官方「平台访问规则」页为前端渲染页面，本轮**未取到具体数值**（未做规避尝试）。
- **是否为「长期自动化同步」所允许：未知。** 官方文档允许"保存到本地"，但**没有**任何关于自动化/批量/商用/再分发的正面或负面条款。
- **`turn` 与 Tushare 的 `turnover_rate` 是否同口径（单位 %、分母口径）：未验证。**

---

### 3.2 聚宽 JQData — 结论：**值得验证**

- **官方网站**：<https://www.joinquant.com/>
- **官方 API/产品文档**：<https://www.joinquant.com/view/community/detail/c7e0cce097139a895d1195eef299d5ff>（「JQData | 量化界最好用的本地量化金融数据」）
- **官方授权/条款**：<https://www.joinquant.com/help/api/doc?id=9825>（「用户协议」）

**【官方明确】**

1. 数据来源（《用户协议》第 1.1 条原文）：「『聚宽JQData』是公司根据**来源于上海证券交易所，深圳证券交易所**，第三方数据提供商以及市场上其他公开可得的原始数据，经过公司专业的字段设计和数据整理生成。」
2. 授权前置（第 2.1 条原文）：「用户通过公司提供的**试用申请、付费购买**两种渠道获得**试用或者正式的**聚宽JQData **使用授权通知后**，方可使用聚宽JQData数据。」
3. 使用范围受限（第 2.2 条原文）：「用户只能在公司**授权的使用范围内**使用聚宽JQData数据，包括但不限于使用期限、数据品种、时间范围、**调用条数限制**等。」
4. 账号与数据不得外传（原文）：「**账号仅限本人使用**，用户不得将本人账号交于他人使用，或将使用本人账号获取的聚宽JQData数据**交给第三方使用**。**单人只允许注册一个账号。一台设备仅支持一个账号使用。**」
5. 不得超范围（第 3.2 条原文）：「未经公司事先**书面许可**，用户不得将聚宽JQData及其相关技术文档、信息资料**提供给第三方**，或用于本协议下约定之外的目的。」
6. 计费口径（产品页原文）：「JQData 普通试用版账号是**每日100万条的调用权限**……**不管一行内有多少个字段，仍然一行算一条**。」
7. 高校版：「`高校版账号`由老师向管理员申请，所带学生全部享受高校版服务。」
8. 传输方式：「采用 **RPC 协议**传输，并压缩成特有数据格式」。
9. 签约主体：**北京小龙虾科技有限公司**。

**【第三方信息】**

1. 试用账号有效期 1 年、可查询 2005 年至今、单账号并发 3 个连接（多篇社区文章一致，但**官方产品页未写"1 年"**）。
2. 字段可用 `get_price(..., fields=['open','high','low','close','pre_close','volume','money','paused'])`，`money` 即成交额。
3. 天行情每日 **19:00** 更新（第三方转述）。

**【推测/未知】**

- **是否覆盖北交所：未知。** 协议只写沪深；官方产品页未提北交所。
- **试用账号有效期究竟是 1 年还是其他：未确认**（官方页未写）。
- **`turnover_ratio` / `volume_ratio` / `market_cap` 的确切字段名与可用性：未验证。**
- **是否允许长期保留本地副本：条款未直接表述**，只能从"授权范围内使用 + 不得外传"间接理解。

---

### 3.3 理杏仁开放平台 — 结论：**值得验证（作为估值/换手率补充源）**

- **官方网站**：<https://www.lixinger.com/>（页面标题「理杏仁 - 用数据认知世界」）
- **官方 API 文档**：<https://www.lixinger.com/api/open-api/html-doc/cn/company/fundamental/non_financial>（「基本面数据API」）
- **官方定价页**：<https://www.lixinger.com/open/api/price-tier>（「购买|开放平台 - 理杏仁」）
- **官方授权/条款**：<https://www.lixinger.com/marketing/user-agreement>（「理杏仁用户协议」）+ <https://www.lixinger.com/marketing/disclaimer>（「免责声明」）

**【官方明确】**

1. 接口形态（API 文档原文）：`POST https://open.lixinger.com/api/cn/company/fundamental/non_financial`，参数含 `token`（「我的Token页有用户专属且唯一的Token」）、`stockCodes`（**数组，长度 ≥1 且 ≤100**）、`date` / `startDate` / `endDate`、`metricsList`。
2. 可用指标（API 文档「当前支持」原文列举）：`pe_ttm`（PE-TTM）、`d_pe_ttm`（扣非 PE-TTM）、`pb`、`pb_wo_gw`、`ps_ttm`、`pcf_ttm`、**`dyr`（股息率）**、`ev_ebit_r`、`ev_ebitda_r`、`ey`、**`sp`（股价）**、**`spc`（涨跌幅）**、`spa`（股价振幅）、**`tv`（成交量）**、**`ta`（成交金额）**、**`to_r`（换手率）**、`shn`、**`mc`（总市值）**、`mc_om`（A 股市值）、**`cmc`（流通市值）**、`ecmc`（自由流通市值）、融资买入/偿还/净买入/余额、融券系列、陆股通持仓与净买入等。
3. 还提供「估值统计指标」（原文）：PE-TTM / PB / PS-TTM / 股息率在「上市以来 / 20 年 / 10 年 / 5 年 / 3 年 / 1 年」周期下的「分位点% / 20% 分位点值 / 50% 分位点值 / 80% 分位点值 / 最小值 / 最大值 / 最大正值 / 平均值」。
4. **授权（免责声明原文，最关键）**：「本网站所有数据(除公开基础数据)**版权归北京乾谦慧科技公司所有**。本公司所有数据、图表**可以用于任何非商业用途的引用、展示、研究或者辅助决策**。任何个人、公司**不得擅自将网站数据直接用于任何商业行为**。」——**这是本报告全部候选里对"个人研究"最正面的一条表述。**
5. 数据来源构成（免责声明原文）：「本网站中的数据均来主要源于以下几部分但不限于：**购买的整理好的结构化标准数据**；我司通过程序从PDF中解析的数据；我司数据清洗团队清洗的数据；我司算法处理计算的数据；上市公司指数等公开数据。」
6. 账号条款（用户协议原文）：「您注册账户后账号，**不得以任何商业行为在第三方平台上销售供他人使用**。一经发现，此类共享商用账户理杏仁将被查封，永不解封。」
7. 运营主体：**北京乾谦慧科技有限公司**（京ICP备16057978号）。

**【第三方信息】**

1. 「每个新注册账户仅可以免费试用一周」（第三方站点转述，**官方定价页未取到数值**）。

**【推测/未知】**

- **价格与免费额度：未确认。** 官方定价页为前端动态渲染，本轮**未取到任何数字**。
- **上游「购买的整理好的结构化标准数据」是否具备交易所授权链条：未确认。** 官方只说明"购买"，未说明授权来源。
- **是否提供 open / high / low：官方指标清单中未出现**，仅有 `sp`（股价）、`spc`、`spa` → **推测无完整 OHLC，需实测确认**（推断，非事实）。
- **是否提供 `volume_ratio`（量比）：官方清单中未出现 → 未确认。**
- **条款内部张力（需注意）**：免责声明说"非商业用途的研究可以使用"，而用户协议同时写「注册者……只有在获理杏仁或其他相关权利人的授权之后才能使用这些内容，而不能擅自**复制、再造**这些内容、或创造与内容有关的派生产品」→ **"本地落库"是否属于"复制/再造"未明确**。这是把理杏仁数据持久化进 SQLite 时的**主要法律不确定性**，建议以官方书面答复为准。
- **A 股是否包含北交所：官方 API 路径为 `/api/cn/company/...`（未按交易所分路径），但页面「快速链接」中出现 `bj/920202`、`bj/920201`、`bj/920025`、`bj/920229` 等北交所个股 → 判定为覆盖北交所（实证来自官方站点链接，非文档声明）。**

---

### 3.4 米筐 RQData — 结论：**值得验证（仅限高校师生）**

- **官方网站**：<https://www.ricequant.com/>
- **官方数据文档**：<https://www.ricequant.com/doc/rqdata/python/index-rqdatac>（「RQData Python API 手册」）
- **官方教育专区**：<https://www.ricequant.com/welcome/edu>（「教育专区」）
- **官方教育条款 PDF**：<https://assets.ricequant.com/welcome/米筐科技教育专区RQSDK教育优惠特别条款.5195924e.pdf>（「米筐科技教育专区 RQSDK 教育优惠特别条款」）
- **官方定价页**：<https://www.ricequant.com/welcome/pricing>（「RQSDK米筐量化工具套件」）

**【官方明确】**

1. 数据品种（API 手册原文）：「**中国 A 股**：基本信息；过去 10 多年以来历史日、分钟、tick 行情、其他市场数据；实时 tick、分钟行情；上市以来的所有财务数据。」
2. 教育版许可范围（特别条款原文）：「本公司许可用户在账号有效期内，**无偿使用**……**RQData 金融数据 API** 及其中包含的金融数据和其他信息，且用户**每日可获取流量上限至 200M** 的金融数据」，数据类型含「中国 A 股、ETF、中国期货……所有基本信息和**每日市场数据/分钟数据**，A 股上市的**财务数据**和场内基金数据，宏观数据」。
3. **用途限制（特别条款原文，关键）**：「本产品**仅限授权许可在高校内本人的学习、科研的范围内使用**，不得传播给您（个人或单一机构团体）以外的其他人员，不得将本产品及包含的金融数据向第三方进行不善意的使用、讲解或对软件进行分析、**数据复制**等，**不得以营利为目的用于商业用途**。」
4. **网络环境限制（原文）**：「中国内地高校在职教职工及在读学生账户**仅可在校内网 IP 段使用**本产品；其它地区及国家……**仅可通过教育邮箱账户使用**。」
5. **到期处理（原文）**：「账户有效期结束后……用户有义务**同时停止使用本产品并应在该等载体设备上彻底删除**已安装的本产品以及其中包含的**全部数据**和其他信息。」
6. 设备限制（原文）：「本公司授予用户的每个许可证**仅限于在 1 台**用户拥有的载体设备上使用。」
7. 试用（官方页面原文）：RQData「填写以下资料提交申请，即可获得 **30 天试用**权限」；教育版「账号有效期：从申请通过时间起至在职或者在读期结束」。
8. 正式版（官方 PDF 原文）：付费开通，「详情请与我们的商务人员联系」；「功能模块组合按需付费（年费）」。
9. 运营主体：**深圳米筐科技有限公司**（客服 0755-26569969）。

**【第三方信息】**

- 无（本轮不用第三方；上述全部来自官方页面与官方 PDF）。

**【推测/未知】**

- **是否覆盖北交所：未知。** 官方 API 手册与教育条款均只写"中国 A 股"，未逐交易所列明。
- **`turnover_rate` / `amount` / `volume_ratio` / `market_cap` 的确切字段名与可用性：未验证。**
- **教育版的"数据复制"限制是否禁止"持久化到本地 SQLite 供自己研究"：未明确** —— 条款禁止"数据复制"与"传播给他人"，同时要求到期彻底删除。**这对 InvestBox 的"长期本地保留"是实质性约束。**
- **非师生是否另有低价个人档：未确认。**

---

### 3.5 EODHD — 结论：**值得验证**（本轮无 Key，未测试）

- 详细官方文档核查（限额、成本、时效、字段、条款原文）见上一轮成果：
  `experiments/public_market_source_round3/raw/official_docs_findings.md`

**【官方明确（上一轮已固化，本轮不重复抓取）】**

1. 条款：「Non-Professional Users are **permitted to store, manipulate, and analyze** the data for private, non-commercial purposes.」
2. 官方交易所清单含 Shanghai(SHG/XSHG)、Shenzhen(SHE/XSHE)；**无 BSE**。
3. EOD 端点字段仅 7 个：`date/open/high/low/close/adjusted_close/volume` → **无** `previous_close`/`change_pct`/`amount`/`turnover_rate`/`market_cap`。
4. Free Starter **20 calls/day**；€19.99/月起 100,000 calls/day；学生/学术最多 5 折。
5. EOD 于「收盘后 **2-3 小时**」更新。

**【推测/未知】**：北交所是否可经 `BSE.*` 取到（须实测）；volume 单位；沪深标的真实数量。

---

### 3.6 Infoway API — 结论：**暂不验证**

- **官方网站**：<https://infoway.io/>（「实时金融行情数据API」）
- **官方 A 股文档**：<https://docs.infoway.io/en-docs/readme/china-a-shares-data-api>（「China A-Shares Data API」）
- **官方条款**：<https://www.infoway.io/en/terms-and-conditions>（「Terms of Service」）
- **官方定价**：<https://www.infoway.io/en/stock-api>（「Stock Market Data API」）

**【官方明确】**

1. 覆盖（官方文档原文）：「covering more than 5,000 listed securities across the **Shanghai Stock Exchange (SSE)** and **Shenzhen Stock Exchange (SZSE)**」；官方博客进一步列「A-Share (China) **SSE, SZSE, BSE** 5,000+ stocks」→ **自称含北交所**。
2. 行情字段（官方文档实例响应）：「`{ "s": "002594.SZ", "respList": [ { "t": ..., "h": ..., "o": ..., "l": ..., "c": ..., "v": "1410", "vw": "460900.80", "pc": "0.00%", "pca": "0.000" } ] }`」→ 有 OHLC、`v`(成交量)、`vw`(**turnover value 成交额**)、`pc`(**涨跌幅**)、`pca`(涨跌额)。
3. 批量（官方博客原文）：端点 `POST https://data.infoway.io/stock/v2/batch_kline`，「`codes`: Comma-separated ticker symbols」「`klineNum`: Number of candles to return (**max 500 per request**)」。
4. 基本面能力（官方 FAQ 原文）：「We currently provide basic company information but **not detailed financial fundamentals**.」
5. **授权条款（原文，关键）**：
   - 「We grant you a limited, non-exclusive, non-transferable license to access and use our services for **personal and non-commercial purposes**. Without our prior written consent, you may not copy, modify, distribute, resell, or otherwise misuse any part of our services.」
   - 「**Data Usage: You may use our data only for personal analysis, learning, and investment research. Commercial use, redistribution, resale, or reprocessing of the data without authorization is strictly prohibited.**」
   - 限制条款：「You may not use our services for any unlawful activities, malicious attacks, excessive requests, **data scraping**, or actions that disrupt normal service operation.」
6. 免费/定价（官方定价页原文）：免费档「Free — Rate Limits: **60 API calls /min (1/sec)** … **Historical Data (Last 6M)**」，7 天试用；Basic **99 USDT/月**（历史 1Y）、Premium 199 USDT/月（2Y）、Professional 399 USDT/月（3Y）。

**【推测/未知】**

- **公司主体与司法辖区：未确认。** 条款的管辖条款原文为「These Terms shall be governed by the laws of **[applicable jurisdiction]**」——**占位符未被替换**，属模板未完成。这既说明条款不严谨，也使"数据授权链条"无法追溯。
- **数据来源授权：未确认。** 未说明上游是交易所直供还是转售。
- **是否允许把数据落本地库：倾向不允许。** 条款把 "copy" 与 "**reprocessing**" 并列禁止 → 若把 `pc` 换成自主计算的 `change_pct`、或把数据用于自定义筛选，可被解释为 reprocessing。**风险过高，故判"暂不验证"。**
- **batch 上限内含多少只标的：未确认**（`klineNum` 的 500 是"candles per request"还是"per symbol"未写明）。

---

### 3.7 掘金量化 MyQuant — 结论：**暂不验证**

- **官方网站**：<https://www.myquant.cn/>（「覆盖投资全流程的专业终端」）
- **官方社区答疑**：<https://bbs.myquant.cn/thread/3689>（「刚来的新用户如何快速熟悉掘金」）

**【官方明确】**

1. 产品定位（官网原文）：「掘金量化终端可为用户**免费**提供策略生产、研究、交易、分析、管理的专业量化服务」；「支持系统：**Windows**」。
2. 免费版数据权益（官方社区管理员帖原文）：「**回测只支持掘金提供的数据，免费版本的数据权益是近 5 天的 tick，近 6 个月的分钟线，上市以来的所有日线。**超出会报错，可购买升级掘金专业版和机构版」。
3. 注册要求（原文）：「注册使用手机号，记得密码，因为**登录终端**要用到」。
4. 免费版数据权益可自助扩容：「免费版用户可直接在数据商城自助购买，支付后权限自动绑定」；「分钟线：近 2 年全市场」套餐「约 1,000 元/年」。

**【第三方信息】**

1. API 限流：「每 **30 秒**内最多请求 **60** 次，若调用频率超出限制……则会返回流控错误」（第三方汇总文章）。
2. 期货版 8,800 元/年；专业版约 2,000–2,999 元/年；机构版 ≥1 万元/年（多个第三方来源，数值不一致）。

**【推测/未知】**

- **数据使用条款原文：未取到。** 官网与社区均为产品介绍/操作答疑，**没有**关于"是否允许把数据落本地库长期保留 / 是否允许自动化批量拉取 / 商业使用如何授权"的条款页。→ 这是判"暂不验证"的**首要原因**。
- **形态不适配：** 需要安装 Windows GUI 终端并保持客户端登录，属"**客户端型**"数据源，与 InvestBox 的"服务端定时任务无界面同步"形态不匹配（推断，基于官方"支持系统：Windows"与"登录终端"的表述）。
- **北交所覆盖：未知。**

---

### 3.8 Tushare Pro（升级积分）— 结论：**值得验证（作为成本对照基线）**

- **官方积分表**：<https://tushare.pro/document/2?doc_id=290>（「积分与频次权限对应表」）
- **官方套餐页**：<https://tushare.pro/weborder/#/combo>（「选购数据套餐，尊享专属权益」）

**【官方明确】**

1. 两种权限模式（原文）：「1、需要积分的接口，此类接口需要达到一定的积分门槛，只要满足积分要求，都可以调取。类似各类资产的日线行情、基础数据等。2、**需要单独开权限的接口**，此类接口是单独开权限，**跟积分没有关系**。」
2. 积分档位表（原文）：

   | 积分数 | 每分钟频次 | 每天总量上限 | 价格(元/年) |
   | --- | --- | --- | --- |
   | 120 | 50 | 8000 次 | **0**（"非复权日线数据，其他接口无法调取"） |
   | 2000 以上 | 200 | 100000 次/个 API | 200 |
   | 5000 以上 | 500 | 常规数据无上限 | 500 |
   | 10000 以上 | 500 | 常规数据无上限，特色数据 300 次/分 | 1000 |
   | 15000 以上 | 500 | 特色数据无总量限制 | 1500 |

3. 平台成本说明（原文）：「由于 Pro 版是 Tushare 社区自己生产、开发和维护数据……因此我们设置了积分门槛。」

**【推测/未知】**

- **升级到 2000 积分是否即解锁当前受限的 `daily_basic`（1 次/小时）与 `fina_indicator`（无权限）：未验证。** 现有账号是 121 积分、存在 IP 相关记录（`40204 您的IP数量超限，最大数量为10个！`），升积分能否解决需实测。
- **机构/商业使用的授权口径：官方页面未写**（第三方称"机构客户费用是个人的 10 倍"）。

---

### 3.9 交易所官方渠道（上证所信息网络 / 深证信息）— 结论：**排除（个人不可申请）**

- **官方申请指引**：<https://bsp.sseinfo.com/business/?id=1671080829401092098>（「上证所信息网络有限公司 | 上证所Level-1行情」）
- **官方价格表**：<https://www.sseinfo.com/services/cpfwjg/>（「上证所信息网络有限公司 | 产品服务价格」）
- **上交所开门办服务**：<https://www.sse.com.cn/transparency/services/index.shtml>（「开门办服务 | 上海证券交易所」）

**【官方明确】**

1. 申请主体（原文）：「**任何合法成立的信息经营单位**，符合全部以下条件，可提出申请：具有固定的营业场所；持有目前信息经营所需的全部相关资质和合法许可；**注册资金50万元人民币以上(含)**，财务状况良好……」
2. 价格（原文）：「境内 **Level-1 行情许可**……**展示许可费 15 万元/年**，**用户使用费 15 万元/年**（币种：人民币）」（用户使用费按终端类型累加）；股票期权行情 5 万 + 5 万/年。
3. 经营要求（原文）：「不得分许可或转许可。未经上证所信息网络有限公司书面许可，保证不将全部或部分上证所证券信息传播到许可证指定以外的任何单位和个人及用于许可证指定以外的任何地方和用途。」

**【官方明确（round2 已固化）】**「任何需要**接收、使用**上海证券交易所、深圳证券交易所证券信息的机构或个人，均须分别向上证所信息网络有限公司、深圳证券信息有限公司**申请许可**。」

**【结论依据】**：申请主体限定为「信息经营单位」且需注册资金 ≥50 万 → **个人研究者不存在可行路径**；费用 30 万元/年起。**排除。**

---

### 3.10 其他（本轮未深挖，给结论与理由）

| 候选 | 结论 | 理由（已确认部分） |
| --- | --- | --- |
| **同花顺 iFinD / Wind** | 暂不验证 | 无个人免费 API；高校使用依赖**学校图书馆采购**（如北航「截至 2026-08-31」、中山大学「校园网 IP + 学校邮箱申请」，见 <https://sem.buaa.edu.cn/info/1136/12711.htm>、<https://library.sysu.edu.cn/article/3645>）。iFinD 有数据接口但需签约授权；官方未公布个人 API 价格。 |
| **通联数据 DataYes** | 信息不足 | 第三方汇总仅称「使用通联数据的 Open API 需**书面联系**通联数据」，适用对象为「券商、资管机构、高校等」；**未取到官方条款与价格页**。 |
| **AkShare / adata / efinance** | 排除 | 库本身开源，但**数据非自有**：AkShare 自述为「全网公开数据爬虫聚合」（第三方描述其调用新浪/网易/东财等公开网页接口）。上游一旦是被 robots 拒绝的站点（如东方财富 `Disallow: /`），条款即被继承。**「Python 能调用」≠ 合规。** |
| **mootdx / pytdx** | 排除 | 走通达信**私有协议**，属协议逆向范畴。 |
| **东方财富 push2 / push2his** | 排除（轮次外复述） | round1 实测两域 robots.txt 均 `Disallow: /`；用户协议要求交易所书面同意方可复制行情；另有条款明文禁止脚本/爬虫取数。**本轮未再测试。** |
| **Stooq / Yahoo Finance** | 排除（轮次外复述） | Stooq robots `Disallow: /`；Yahoo robots 403 且官方公告中国大陆不可访问。**本轮未再测试。** |

---

## 4. 对 InvestBox 的适配度

> 适配基准（InvestBox 实际用法）：**服务端定时任务 → 按交易日取全 A 股 → 落本地 SQLite → 长期保留（供技术指标与筛选）→ 每日盘后自动增量 → 未来可能商业化**。

| 适配维度 | BaoStock | JQData | 理杏仁 | RQData(教育) | EODHD | Infoway | 掘金 | Tushare 2000 分 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 全 A 股覆盖 | 沪深 ✅ / 京 ❓ | 沪深 ✅ / 京 ❓ | 沪深京 ✅ | 沪深 ✅ / 京 ❓ | 沪深 ✅ / 京 ❌ | 沪深京（自称） | A 股 ✅ / 京 ❓ | 沪深京 ✅ |
| 日线 OHLCV | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 当日收盘后更新 | 17:30（第三方） | 19:00（第三方） | 未知 | 未知 | 收盘后 2–3h（官方） | 未知 | 未知 | 已具备 |
| change_pct | ✅ `pctChg` | 需实测 | ✅ `spc` | 需实测 | ❌（需自算） | ✅ `pc` | 需实测 | ✅ |
| turnover_rate | ✅ `turn` | 需实测 | ✅ `to_r` | 需实测 | ❌ | ❌ | 需实测 | ✅ |
| volume_ratio | ❌ | 需实测 | ❓未列 | 需实测 | ❌ | ❌ | 需实测 | ✅ |
| amount | ✅ `amount` | ✅ `money` | ✅ `ta` | 需实测 | ❌ | ✅ `vw` | 需实测 | ✅ |
| PE / PB | ✅ `peTTM`/`pbMRQ` | ✅ | ✅ `pe_ttm`/`pb` | ✅ | ❌（EOD） | ❌ | 需实测 | ✅ |
| market_cap | ❌ | 需实测 | ✅ `mc`/`cmc`/`ecmc` | 需实测 | ❌ | ❌ | 需实测 | ✅ |
| 技术指标所需数据 | ✅ 够（OHLCV+preclose） | ✅ 够 | ❌ 缺 OHLC | ✅ 够 | ✅ 够 | ✅ 够 | ✅ 够 | ✅ 够 |
| 本地 SQLite 缓存 | ✅ **官方明示可保存本地** | ✅ 支持本地化 | ⚠️ 条款张力 | ⚠️ **到期须彻底删除** | ✅ 条款明文允许 | ❌ **禁止 reprocessing** | ❓ 未取到条款 | ✅ |
| 每日自动同步 | ✅ 形态匹配（纯 SDK，无 GUI） | ✅ 形态匹配 | ✅ 形态匹配 | ✅ 形态匹配 | ✅ 形态匹配 | ✅ 形态匹配 | ❌ **需 Windows GUI 终端** | ✅ 形态匹配 |
| 未来商业化路径 | **未确认** | ✅ 有付费正式版 | ⚠️ 非商业免费 / 商业需授权 | ✅ 付费正式版 | ✅ 付费档 | ✅ 付费档 | ✅ 专业/机构版 | ✅（机构价另议） |

**适配度小结**

- **BaoStock** 在「形态 + 成本 + 本地存储许可」三项上最贴 InvestBox，但**缺 2 个字段**（`volume_ratio`、`market_cap`）且**授权口径未定**。→ 适合作**行情主源候选**。
- **理杏仁** 在「字段缺口」上最贴 InvestBox（换手率/PE/PB/市值/股息率/成交额/涨跌幅一把给齐，且含北交所），但**无 OHLC**、**价格未知**、**落库条款有张力**。→ 适合作**`daily_basic` 补充源候选**。
- **JQData** 在「授权明确度 + 额度」上最优，可同时覆盖行情与财务。→ 适合作**全栈候选**。
- **Agents 型（掘金）与海外转售型（Infoway）** 明确不适配。

---

## 5. 配额计算（**纯数学估算，未执行任何请求**）

设 InvestBox 全市场 **5,568** 只、每交易日一次增量；每只每天 1 行日线 + 1 行估值。

| 调用模式 | 单日调用次数 | 说明 |
| --- | --- | --- |
| **A. 单股票逐只请求** | **5,568 次/表/天**（日线 + 估值 = 11,136 次/天） | 最差形态 |
| **B. 按交易日请求**（接口支持 `trade_date`） | **1 次/表/天** | 最优形态 |
| **C. 批量接口（100 只/次）** | **≈ 56 次/表/天** | 上限 `ceil(5568/100)` |
| **D. 全市场/整所接口** | **2–3 次/天**（沪 + 深 [+ 京]） | 最省 |

### 各候选在 InvestBox 下的实际可承受度

| 候选 | 免费额度 | InvestBox 单日需求 | 结论 |
| --- | --- | --- | --- |
| **BaoStock** | 无明确配额（有 IP 黑名单机制） | **约 5,568 次/天**（无批量/无按日接口 → 逐只） | ⚠️ **额度不是瓶颈，吞吐是瓶颈**：串行按 ~50–100ms/次估算约 **5–10 分钟/天**；若并发受限（官方称非线程安全）需多进程。可行，但需实测稳定性。 |
| **JQData** | 100 万条/天（行计费） | 当日增量 ≈ **5,568 行** | ✅ 仅占 **0.56%**。但**首次历史初始化** 5,568 × ~4,900 交易日 ≈ **2,728 万行 → 需 ≈28 天**（按 100 万/天）。→ **历史回填是主要约束**。 |
| **理杏仁** | 未知（推测免费 1 周） | 批量 100 只 → **≈ 56 次/天** | ✅ 形态极省；但**额度未知**，且**不提供历史 OHLC**。 |
| **RQData 教育版** | 200M 流量/天 | 日线全历史 5,568 只 × 10 年 ≈ 数值量级 **GB 级** | ⚠️ **200M/天** 决定了首次全历史需分多天拉取；日增量无压力。 |
| **EODHD** | **20 calls/天** | 逐只 **5,568 calls/天** | ❌ **差 278 倍**。免费档**不能满足**；须 €19.99/月（100k/天，或 Bulk 整所 100 calls/所 → 200/天）。 |
| **Infoway** | 60 calls/min，历史 6 个月 | 批量 → 约 **56 次**，约 1 分钟 | ⚠️ 额度够，但**免费档历史仅 6 个月**，且条款禁止 reprocessing。 |
| **Tushare（升级 2000 积分）** | 200 次/分、10 万次/天/API | 批量 ≈ 56 次/天 | ✅ 秒级完成。 |

> **特别标注（按要求）**：
> **若免费额度只有几十次/天（EODHD 20/day、Alpha Vantage 25/day 一类），即使 API 本身很好，也绝不可能满足 InvestBox 的"全市场每日自动同步"。** 这类源只能用于抽样验证，不能进入生产。
> **反过来，BaoStock 的瓶颈不是额度而是"没有按交易日/批量接口"** —— 每天必须发约 5,568 次请求。这是评估它时的核心风险点，必须在下一步实验中量测。

---

## 6. 下一步实际验证方案（仅 2 个候选）

> 两套方案均**不修改任何生产代码**、**不下载完整市场**、**不注册付费服务**、**不超过 20 次请求**、**不索取/读取任何 Token**（BaoStock 免 Token；JQData 由你自行申请后放置于实验目录，不进 Git）。

### 候选 1：BaoStock（推荐优先执行 —— 无凭据门槛，可立即做）

**要验证的问题**：字段是否如第三方所述、单位口径、代码映射、是否真能取北交所、连续请求是否稳定。

| 步 | 动作 | 请求数 |
| --- | --- | --- |
| 1 | `bs.login()` | 0（不计数据请求） |
| 2 | `bs.query_all_stock(day="2026-09-24")` → 全市场代码清单，**检查是否出现 `bj.` 前缀** | 1 |
| 3 | `bs.query_trade_dates(start_date, end_date)` → 交易日历 | 1 |
| 4 | `bs.query_stock_basic()` → 代码 ↔ 名称 ↔ 上市状态映射 | 1 |
| 5 | `bs.query_history_k_data_plus(code, "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST", start=end="2026-09-24", frequency="d", adjustflag="3")`，取 **10 只**（沪主板 3 / 深主板 2 / 创业板 1 / 科创板 1 / **北交所 2** / 沪市退市或停牌 1） | 10 |
| 6 | 同 1 只（如 `sh.600519`）**重复请求 2 次** → 验证幂等/稳定性 | 2 |
| 7 | `bs.logout()` | 0 |
| | **合计** | **≈ 15** |

**判定项**
1. **字段实测清单**：实际返回列名是否与文档一致；`turn`/`pctChg`/`peTTM`/`pbMRQ` 是否有值。
2. **日期正确性**：`date` 是否等于 `2026-09-24`；是否可能返回空。
3. **A 股代码映射**：`sh.`/`sz.`/`bj.` ↔ InvestBox `600519.SH` 的映射规则；北交所是否真的可取。
4. **单位换算**：`volume`（手 or 股）、`amount`（元 or 千元）—— 与本地 `daily_quotes` 的 `volume`/`amount` 对比后**记录换算关系**（Tushare `amount` 为千元）。
5. **与现有 Tushare 数据一致性**：上述 10 只逐字段比对 `open/high/low/close/preclose/volume/amount/pctChg/turn/pe`，记 `exact / tolerance / mismatch / unavailable`。
6. **重复请求稳定性**：同 1 只连打 2 次结果是否逐字节一致。
7. **额外观察**：单次请求耗时（用于估算 §5 中"5,568 次/天"的总耗时）。

### 候选 2：聚宽 JQData（需你先填表申请试用账号）

**要验证的问题**：授权范围内的字段清单、是否含北交所、`turnover_ratio`/`market_cap` 的确切字段名、与 Tushare 的一致性。

| 步 | 动作 | 请求数 |
| --- | --- | --- |
| 1 | `jqdatasdk.auth(user, pwd)` | 0 |
| 2 | `get_all_securities(types=['stock'], date='2026-09-24')` → universe，检查是否含 `.BJ` 后缀 | 1 |
| 3 | `get_trade_days(start, end)` | 1 |
| 4 | `get_price(codes_10只, start_date=end_date='2026-09-24', frequency='daily', fields=['open','high','low','close','pre_close','volume','money','paused'])` | 10 |
| 5 | `get_fundamentals(query(valuation.pe_ratio, valuation.pb_ratio, valuation.market_cap, valuation.turnover_ratio).filter(...))` → 验证 PE/PB/市值/换手率字段名与可用性 | 2 |
| 6 | 同 1 只**重复请求 2 次** → 稳定性 | 2 |
| | **合计** | **≈ 16** |

**判定项**：字段名与可用性、北交所覆盖、单位（`money` 是否为元、`volume` 是否为股）、与本地 2026-09-24 数据的一致性、行数消耗量（用于校准 100 万条/天的额度模型）。

**前置动作**：<https://www.joinquant.com/> → JQData 试用申请表（官方页面底部）。账号密码放 `experiments/public_market_source_round5/.env`（该目录须先建 `.gitignore`），**不进 Git、不进报告、不进日志**。

---

## 7. 明确不能确定的事情

> 以下问题**本轮没有证据**，**不做推断**。这是下一轮必须解决或向官方书面确认的清单。

1. **BaoStock 的上游数据授权链条**：数据是交易所直供、授权转售还是聚合？官方页面**未写**。
2. **BaoStock 是否存在"允许 API 程序化访问 + 允许长期本地保留"的正式许可**：官方仅有《免责声明》，**未见**服务条款/数据许可/API 使用条款。
3. **BaoStock 的真实限频阈值**（QPS / 日上限 / 拉黑阈值）：官方「平台访问规则」页为前端渲染，**本轮未取到数值**（未尝试任何规避手段）。
4. **BaoStock 是否覆盖北交所**：官方数据范围文字仅沪深；`bj.` 支持仅见第三方。
5. **理杏仁的官方价格与免费额度**：定价页为动态渲染，**未取到任何数字**。
6. **理杏仁"本地落库"是否被允许**：免责声明允许"非商业用途的研究"，用户协议又限制"复制、再造" → **两条存在张力，未定**。
7. **理杏仁是否提供 open/high/low 与 `volume_ratio`**：官方指标清单中均未出现（属"未列"，非"确认没有"）。
8. **理杏仁上游「购买的整理好的结构化标准数据」是否具备交易所授权**：未确认。
9. **JQData 是否覆盖北交所**；**试用账号真实有效期**；**`turnover_ratio`/`volume_ratio`/`market_cap` 的确切字段名**。
10. **RQData 教育版是否覆盖北交所**；**"数据复制"限制是否禁止本地 SQLite 持久化**；**非师生个人档价格**。
11. **Infoway 的公司主体与司法辖区**（条款占位符 `[applicable jurisdiction]` 未被替换）；**其数据来源授权**；**batch 的标的数上限**。
12. **掘金量化的数据使用条款原文**（是否允许落本地库长期保留、是否允许自动化批量拉取）：官方页面**未提供条款**。
13. **EODHD 是否可经 `BSE.*` 取到北交所**（官方清单无 BSE）。
14. **Tushare 升级到 2000 积分能否解除 `daily_basic` 的 1 次/小时与 `fina_indicator` 无权限**；机构/商业授权口径。
15. **所有候选的"北交所覆盖数量"**：本轮仅从官方站点链接（理杏仁）、官方文档自述（Infoway）得到间接证据，**均未实测**。
16. **通联数据 DataYes 的官方条款与价格**：未取到。

---

## 附录 A：本轮引用的官方来源清单（证据要求）

| # | 数据源 | 官方 URL | 页面标题 | 查询日期 |
| --- | --- | --- | --- | --- |
| 1 | BaoStock | <http://baostock.com/> | Baostock | 2026-09-26 |
| 2 | BaoStock | <https://www.baostock.com/disclaimer> | 免责声明 | 2026-09-26 |
| 3 | BaoStock | <http://baostock.com/baostock/index.php/平台介绍> | Baostock知识库 · 平台介绍 | 2026-09-26 |
| 4 | 聚宽 JQData | <https://www.joinquant.com/help/api/doc?id=9825> | 用户协议 | 2026-09-26 |
| 5 | 聚宽 JQData | <https://www.joinquant.com/view/community/detail/c7e0cce097139a895d1195eef299d5ff> | JQData \| 量化界最好用的本地量化金融数据 | 2026-09-26 |
| 6 | 理杏仁 | <https://www.lixinger.com/marketing/disclaimer> | 免责声明 | 2026-09-26 |
| 7 | 理杏仁 | <https://www.lixinger.com/marketing/user-agreement> | 理杏仁用户协议 | 2026-09-26 |
| 8 | 理杏仁 | <https://www.lixinger.com/api/open-api/html-doc/cn/company/fundamental/non_financial> | 基本面数据API | 2026-09-26 |
| 9 | 理杏仁 | <https://www.lixinger.com/open/api/price-tier> | 购买\|开放平台 - 理杏仁 | 2026-09-26 |
| 10 | 米筐 RQData | <https://www.ricequant.com/doc/rqdata/python/index-rqdatac> | RQData Python API 手册 | 2026-09-26 |
| 11 | 米筐 RQData | <https://www.ricequant.com/welcome/edu> | 教育专区 | 2026-09-26 |
| 12 | 米筐 RQData | <https://assets.ricequant.com/welcome/米筐科技教育专区RQSDK教育优惠特别条款.5195924e.pdf> | 米筐科技教育专区 RQSDK 教育优惠特别条款 | 2026-09-26 |
| 13 | 米筐 RQData | <https://www.ricequant.com/welcome/pricing> | RQSDK米筐量化工具套件 | 2026-09-26 |
| 14 | Infoway | <https://docs.infoway.io/en-docs/readme/china-a-shares-data-api> | China A-Shares Data API | 2026-09-26 |
| 15 | Infoway | <https://www.infoway.io/en/terms-and-conditions> | Terms of Service | 2026-09-26 |
| 16 | Infoway | <https://www.infoway.io/en/stock-api> | Stock Market Data API | 2026-09-26 |
| 17 | 掘金量化 | <https://www.myquant.cn/> | 覆盖投资全流程的专业终端 | 2026-09-26 |
| 18 | 掘金量化 | <https://bbs.myquant.cn/thread/3689> | 刚来的新用户如何快速熟悉掘金 | 2026-09-26 |
| 19 | Tushare | <https://tushare.pro/document/2?doc_id=290> | 积分与频次权限对应表 | 2026-09-26 |
| 20 | Tushare | <https://tushare.pro/weborder/#/combo> | 选购数据套餐，尊享专属权益 | 2026-09-26 |
| 21 | 上证所信息网络 | <https://bsp.sseinfo.com/business/?id=1671080829401092098> | 上证所信息网络有限公司 \| 上证所Level-1行情 | 2026-09-26 |
| 22 | 上证所信息网络 | <https://www.sseinfo.com/services/cpfwjg/> | 上证所信息网络有限公司 \| 产品服务价格 | 2026-09-26 |
| 23 | 上海证券交易所 | <https://www.sse.com.cn/transparency/services/index.shtml> | 开门办服务 \| 上海证券交易所 | 2026-09-26 |
| 24 | EODHD（上一轮固化） | <https://eodhd.com/financial-apis/api-limits/> 、<https://eodhd.com/financial-apis/terms-conditions/> | API Limits / Terms & Conditions | 2026-09-25（见 round3 证据文件） |

**robots.txt 本轮实测（2026-09-26）**：

| 域名 | 结果 |
| --- | --- |
| `baostock.com` / `www.baostock.com` | HTTP 200，返回 SPA 首页（**不存在 robots.txt**，未声明任何规则） |
| `myquant.cn` | HTTP 200，返回 SPA 首页（**不存在 robots.txt**） |
| `ricequant.com` | **`User-Agent: *` / `Disallow: /`**，仅 `Allow: /$`、`/welcome/`、`/doc/` |
| `uqer.datayes.com` | **`User-agent: *` / `Disallow: /`** + `Crawl-delay: 10` |
| `www.10jqka.com.cn` | 部分 Disallow（管理路径等） |
| `www.iwencai.com` | 部分 Disallow（`/ajax/stock`、快照路径等） |
| `www.datayes.com` / `www.cninfo.com.cn` / `www.sseinfo.com` / `www.resset.cn` | 404（无 robots.txt） |
| `www.szsi.cn` | SSL handshake failure（未取到） |
| `www.gtarsc.com`（国泰安 CSMAR） | 证书校验失败（未取到） |

> 注：**`robots.txt` 不存在 ≠ 允许**。BaoStock / 掘金虽无 robots 规则，但它们的授权结论仍以其官方条款为准（见 §3.1、§3.7）。

## 附录 B：本轮"未做"清单（合规声明）

| 项 | 状态 |
| --- | --- |
| 调用东方财富（push2 / push2his） | **未做**（本轮零请求） |
| 调用 Yahoo Finance / Stooq | **未做** |
| 调用任何无明确授权的网页接口 | **未做** |
| 向任何数据 API 发起数据请求 | **未做**（仅抓官方静态页面/文档/robots） |
| 注册任何服务 | **未做** |
| 索取或读取任何 API Key / Token | **未做** |
| 绕过登录 / 验证码 / IP 限制 / robots / 权限控制 | **未做** |
| 修改生产代码 / 数据库 / Provider / 前端 / DSL | **未做** |
| 新增依赖 | **未做** |
| 完整 A 股下载 / 5568×N 次测试 | **未做** |
| `git commit` | **未做** |
