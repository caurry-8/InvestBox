# InvestBox 真实数据验收报告 —— 2026-09-25 沪深 A 股日线同步

- **验收时间**：2026-09-26 20:49–20:56（GMT+8）
- **基线 commit**：`9195a1b`（验收前后一致，未提交任何改动）
- **数据源**：Tushare Pro（121 积分账号，`STOCK_PROVIDER=sqlite`）
- **数据库**：`D:\Users\PC\Desktop\database\investbox.db`
- **约束遵守**：未修改任何生产代码 / 配置 / 限流参数 / 重试策略 / 数据库结构；未切换数据源；未绕过任何限制；未 `git commit`。

---

## 0. 首要结论：2026-09-25 不是交易日

国务院办公厅《关于 2026 年部分节假日安排的通知》（国办发明电〔2025〕7 号）与沪深北交易所 2026 年休市安排均明确：

> **中秋节：9 月 25 日（星期五）至 9 月 27 日（星期日）休市，9 月 28 日（星期一）起照常开市。**

即 **2026-09-25 是法定休市日**，当天不存在任何沪深 A 股日线数据。
因此验收项「是否成功获得 2026-09-25 数据」的正确结果是**「该日无数据（休市）」**，而非同步失败。
本轮验收据此把「最新可得交易日」定位到 **2026-09-24**，并对该日的端到端链路做了完整验证。

来源：
- 国务院公报 https://www.gov.cn/gongbao/2025/issue_12406/202511/content_7048922.html
- 央广网/中国经济网 2026 年 A 股休市安排（沪深北交易所公告）

---

## A. 数据范围

| 项目 | 数值 |
| --- | --- |
| 沪深目标股票数（SSE + SZSE） | **5222**（SSE 2320 + SZSE 2902） |
| 北交所（BSE，本轮忽略） | 346 |
| stocks 表合计 | 5568 |
| 2026-09-24 有行情的沪深标的 | **5210** |
| **覆盖率（/5222）** | **99.77%** |
| 窗口内至少有一条行情的沪深标的 | 5222 / 5222 = 100% |

- 12 只沪深标的在 2026-09-24 无行情（大概率当日停牌）：
  `000016.SZ 002731.SZ 002860.SZ 300082.SZ 300096.SZ 301139.SZ 601059.SH 601198.SH 601238.SH 603400.SH 605303.SH 688496.SH`
- 与用户预期「约 5222 只」完全一致。

---

## B. 2026-09-25 同步结果

### B.1 三次执行的汇总

| 指标 | 第一次（run1） | 第二次（run2） | 第三次（run3，幂等复核） |
| --- | --- | --- | --- |
| 命令 | `python -m app.sync.cli sync` | 同左 | 同左 |
| 退出码 | 0 | 0 | 0 |
| 整体耗时 | **120 s** | **22 s** | **17 s** |
| `daily_quote` 状态 | `partial` | **`success`** | `waiting_for_source` |
| `records_synced` | 99204 | 49556 | 0 |
| `latest_trade_date` | 2026-09-24 | 2026-09-24 | 2026-09-24 |
| 40203 次数 | **0** | **0** | **0**（见 B.4 例外） |
| 40204 次数 | **0** | **0** | **0** |
| HTTP 请求总数 | 61（40×403 / 21×200） | 10（10×200） | 7（7×200） |

### B.2 2026-09-25 本身的结果

- run1 的交易日历请求失败后回退到「自然日 − 周末」，**2026-09-25（周五）因此被当成待同步日发出过请求**；
  Tushare 返回 **0 行** → 系统判定为 **`TUSHARE_DATA_NOT_PUBLISHED`（数据源尚未发布）**，
  `sync_state.sync_status = waiting_for_source`，**未写入任何数据、未推进 `latest_trade_date`**。
- run2 / run3 的交易日历请求成功，2026-09-25 不在交易日历内，**根本不会发出请求**。
- 最终 `daily_quotes` 中 `trade_date = '2026-09-25'` 的行数为 **0**（正确）。

> 结论：系统对「非交易日 / 数据未发布」的处理是**正确且保守**的 —— 不造数据、不推进水位。

### B.3 其他错误（不含 40203/40204）

第一次执行的 13 个日期失败（每次退避重试 3 次，共 39 次请求）：

| 日期 | 性质 |
| --- | --- |
| 2026-04-06 / 2026-05-01 / 2026-05-04 / 2026-05-05 | **休市日**（清明 / 劳动节），本不该请求 |
| 2026-05-22 / 05-25 / 05-26 / 05-27 / 05-28 / 05-29 / 06-01 / 06-02 / 06-03 | 真实交易日，连续 9 天 |

落库错误消息为 **`Tushare 请求失败：`（冒号后为空）**，但 httpx 日志显示真实响应是 **`HTTP/1.1 403 Forbidden`**。
**原始错误信息在传递过程中丢失**（见 D 节问题 3）。这 9 个真实交易日已在第二次执行中**全部补齐成功**。

### B.4 40203 / 40204

- **`daily` / `daily_basic` 全程 0 次 40203、0 次 40204** —— 上次同步（2026-09-25 02:23）频繁出现的
  `40204 您的IP数量超限，最大数量为10个！` 本轮**未复现**。
- 唯一一次 40203 出现在 **run3 的 `trade_cal`**：
  `抱歉，您访问接口(trade_cal)频率超限(1次/分钟)` —— 这是 **trade_cal 的真实配额为 1 次/分钟**所致
  （run2 与 run3 相隔 45 秒）。详见 D 节问题 1。
- `fina_indicator` 的 40203（无权限）为已知长期状态，被正确跳过、未发请求。

---

## C. 幂等性

| 表 | baseline | run1 后 | run2 后 | 增量说明 |
| --- | --- | --- | --- | --- |
| daily_quotes | 617627 | 716831 | 766387 | +99204（18 天）/ +49556（9 天） |
| daily_basic | 5481 | 11038 | 11038 | 仅 run1 写入 5557（2026-09-24）；run2 **0 请求** |
| valuation_metrics | 5481 | 11038 | 11038 | 同上，run2 **0 请求** |
| technical_metrics | 11124 | 11124 | 11124 | upsert 覆盖，行数不变 |
| financial_metrics | 0 | 0 | 0 | 无权限，未写入 |

- **重复记录检查（主键 `(ts_code, trade_date)`）**：
  - `daily_quotes` 重复组数 = **0**
  - `daily_basic` 重复组数 = **0**
  - `valuation_metrics` 重复组数 = **0**
- **第二次执行的增量全部是原本缺失的日期**（2026-05-22 … 2026-06-03 共 9 天），没有任何重复写入。
- **结论：数据层幂等成立**（upsert + 主键约束）。
- **例外（重要）**：第三次执行时因 `trade_cal` 限频回退到自然日历，**又对 6 个休市日发出了 6 次请求**（均返回 0 行、0 写入）。
  即「重复执行不产生数据变更」成立，但**「重复执行不产生多余请求」在 trade_cal 失败时不成立**。

第三次执行后，窗口 `2026-03-10 .. 2026-09-26` 内**真实交易日缺失 0 天**。

---

## D. 技术指标

| 项目 | 结果 |
| --- | --- |
| `technical_metrics` 最新日期 | **2026-09-24** |
| 2026-09-24 沪深指标行数 | **5210** |
| 成功计算股票数 | **5568 / 5568**（三次执行均成功） |
| 异常 | 无报错、无中断 |

- 三次执行 `technical` 均为 `success`，备注「重算了 5568 / 5568 只标的（截至 2026-09-24）」。
- `technical_metrics` 表总量 11124 行（2026-09-23 / 09-24 两个完整日期 + 少量历史碎片），
  重算走 upsert 覆盖，行数不变。
- 数值抽检（万科A `000002.SZ`）：`technical_metrics` 中 2026-09-24 的 `ma20 = 3.2685000000000004`，
  与用 `daily_quotes` 最近 20 个交易日（2026-08-28 → 2026-09-24）收盘价独立算出的均值
  **3.268500 完全一致**。

---

## E. 产品链路

### E.1 `GET /data/status`

```
HTTP 200
database_path     : D:\Users\PC\Desktop\database\investbox.db
is_ready          : true
reason            : null
stock_count       : 5568
latest_trade_date : 2026-09-24      ← 正确（09-25 为休市日）
counts            : daily_quotes 766387 / daily_basic 11038
                    valuation_metrics 11038 / technical_metrics 11124
                    financial_metrics 0
```

- **`latest_trade_date` 显示正确**（2026-09-24），且 `is_ready = true`。
- ⚠️ 但 `daily_quote` 的 `sync_status` 显示为 **`waiting_for_source`** —— 这是第三次执行中
  `trade_cal` 限频回退导致的**假告警**：数据其实已经完全齐全（窗口内 0 缺失）。

### E.2 `POST /screening/run`

请求：

```json
{"universe":"a_share","limit":5,"logic":"and",
 "conditions":[{"field":"ma20","operator":">","value":0},
               {"field":"rsi","operator":">","value":50}]}
```

响应（HTTP 200，耗时 25 s）：

| 字段 | 值 |
| --- | --- |
| `universe` | a_share |
| `universe_size` | 5568 |
| `evaluated_count` | 5212 |
| `skipped_count` | 10 |
| `data_unavailable_count` | 346（**全部为北交所**，见问题 4） |
| `matched_count` | 2272 |
| `returned_count` | 5（`truncated = true`） |
| `data_source` | `sqlite-stocks+sqlite-quotes`，`is_live = true`，价格口径 `raw`（未复权） |

`rule_statistics`：

```
MA20 > 0元 : passed 5212 / failed 10
RSI  > 50  : passed 2272 / failed 2950
```

**实际筛选结果（前 5 只，沪深真实标的）**：

| 代码 | 名称 | 交易所 | MA20 | RSI |
| --- | --- | --- | --- | --- |
| 000002.SZ | 万科A | SZSE | 3.2685 | 68.34 |
| 000006.SZ | 深振业A | SZSE | — | — |
| 000007.SZ | 全新好 | SZSE | — | — |
| 000011.SZ | 深物业A | SZSE | — | — |
| 000014.SZ | 沙河股份 | SZSE | — | — |

### E.3 「screening 是否使用 2026-09-24 数据」的直接证据

筛选返回万科A `000002` 的 `ma20 = 3.2685000000000004`、`rsi = 68.3407`。

独立核算：取 `daily_quotes` 中 `000002.SZ` 最近 20 个交易日

```
最早(第20根) 2026-08-28  close=3.16
最新(第1根)  2026-09-24  close=3.76
→ MA20 = 3.268500  ✓ 与筛选返回值完全一致
```

**结论：筛选链路确实使用了最新交易日 2026-09-24 的数据**（而非过期数据），端到端可用。

> 细微差异：筛选自算 RSI = 68.3407，`technical_metrics` 表内 RSI = 68.3358（差 0.005），
> 系两处 RSI 平滑种子的实现差异；两侧同侧于 50，对判断结果无影响。

---

## 发现的问题（按要求只记录、不修复）

### 问题 1【重要】`trade_cal` 配额被配置为 `UNLIMITED`，真实配额是 1 次/分钟

- `app/sync/orchestrator.py::build_rate_limit_policies` 中：`"trade_cal": UNLIMITED`。
- 实测报文：`抱歉，您访问接口(trade_cal)频率超限(1次/分钟)`（run3，距 run2 仅 45 秒）。
- 后果链条：
  1. 连续两次 `sync` → 第二次必撞 40203；
  2. `fetch_window_trade_dates` 捕获异常后**静默降级**到 `fallback_trade_dates`（自然日 − 周末）；
  3. 休市日被当成待同步日反复请求（本轮 6 个：04-06 / 05-01 / 05-04 / 05-05 / 06-19 / 09-25），**浪费配额**；
  4. 这些日期必然返回 0 行 → `daily_quote` 被标为 `waiting_for_source`，**在 `/data/status` 中形成假告警**。
- 建议方向（未实施）：给 `trade_cal` 配 `per_minute=1`；回退路径应可观测/可区分，不应静默。

### 问题 2【重要】HTTP 403 的原始错误信息丢失，并被误归类为可重试

- 现象：落库错误消息为 `Tushare 请求失败：`（冒号后为空），而 httpx 日志显示真实响应是 `HTTP/1.1 403 Forbidden`。
- 成因：`app/datasource/tushare.py` 中 `except httpx.HTTPError as error: raise ProviderRequestError(f"Tushare 请求失败：{error}")`
  —— 该 httpx 传输异常的 `str()` 为空，且此分支**没有传 `http_status`**；
  于是 `classify_tushare_error` 拿不到 403 → 落到 `UNKNOWN` → 被当作**可重试**。
- 后果：13 个失败日期每个白重试 3 次（39 次请求），且 403 的真实原因不可诊断。
- 环境提示：本机 shell 存在沙箱代理 `http_proxy=http://127.0.0.1:10228`，它确实在请求链路上
  （经代理 `remote_ip=127.0.0.1`，绕过代理 `remote_ip=8.140.225.26`）。
  run1 的 40 次 403 无法最终区分来自 Tushare 还是代理；但同一环境下 run2/run3 **全部 200**，
  说明该 403 是**瞬时的、与具体日期无关**，重试 3 次后即放弃反而是正确取舍。

### 问题 3【重要】北交所 920xxx 代码被误判为上交所，346 只标的全部「数据不可用」

- 北交所 346 只标的**全部使用 920xxx 新代码段**。
- `app/domain/stock.py::_CN_CODE_PREFIX_EXCHANGE` 把前缀 `"9"` 映射为 `Exchange.SSE`（历史上 900xxx 是沪市 B 股），
  但 `920xxx` 也以 `"9"` 开头 → 推断错误。
- 实测（直接调用生产函数）：

  ```
  symbol=920000  infer_exchange=SSE   → _symbol_to_ts_code='920000.SH'   ← 应为 920000.BJ
  symbol=430047  infer_exchange=BSE   → _symbol_to_ts_code='430047.BJ'   ✓
  symbol=830799  infer_exchange=BSE   → _symbol_to_ts_code='830799.BJ'   ✓
  ```

- 后果：`daily_quotes` 中北交所 346 只**各有 139 天行情**（2026-03-09 → 2026-09-24），
  但筛选链路查 `920000.SH` 查不到 → 全部判为 `data_unavailable_count = 346`。
- 说明：**写入路径正确（ts_code 由 Tushare 带 `.BJ` 后缀），读取路径的代码前缀推断有缺陷。**
- 本轮验收按要求忽略北交所，故不影响沪深结论。

### 问题 4 已知：`financial_metrics` 为 0，财务类筛选不可用

- `fina_indicator` 返回 40203「无权限」，121 积分账号不含该接口。
- 系统处理正确（登记后不再请求），但 `capabilities` 仍声明 `a_share` 具备 `financial`，
  实际财务字段取不到数据 —— 存在「能力声明与实际数据」不一致的观感风险。

### 问题 5 已知（历史遗留，本轮未触及）

- `default_database_path()` 的 `parents[5]` off-by-one 使真实库落在仓库外的
  `D:\Users\PC\Desktop\database\investbox.db`（CLI 与服务端解析同源，功能正常，但 `git status` 永远干净）。

---

## F. 最终结论

# PARTIAL —— 核心可用，但存在明确缺口

**支撑「核心可用」的证据**

1. 沪深日线同步端到端跑通：窗口 `2026-03-10 .. 2026-09-26` 内**真实交易日缺失 0 天**，
   沪深覆盖 5222/5222（最新交易日 2026-09-24 当日 5210/5222 = 99.77%，缺口为当日停牌股）。
2. 数据层**幂等成立**：主键约束下三张表重复记录均为 0；第二次执行只补缺失日期，`daily_basic` / `valuation` 零请求。
3. 全链路 0 次 40203 / 0 次 40204（`daily` 与 `daily_basic` 均未再撞 IP 超限）。
4. 技术指标可基于最新交易日重算：5568/5568 成功，数值与独立核算一致。
5. 产品链路可用：`/data/status` 正确返回 `latest_trade_date = 2026-09-24` 且 `is_ready = true`；
   `screening/run` 25 秒返回 2272 只真实沪深标的，且**被证明确实使用 2026-09-24 的数据**。

**构成「明确缺口」的问题**

1. 验收目标日 **2026-09-25 是法定休市日**，该日数据客观不存在（非缺陷，但意味着当日无法验收）。
2. `trade_cal` 配额被配成 `UNLIMITED`（真实 1 次/分钟）→ 连续同步必撞 40203 → 静默回退自然日历 →
   休市日空转 + `daily_quote` 假 `waiting_for_source`。
3. HTTP 403 的错误信息丢失且被误归类为可重试 → 每个失败日期白重试 3 次、原因不可诊断。
4. 北交所 920xxx 读取路径推断错误 → 346 只标的被误判为「无数据」（写入侧正常）。
5. `financial_metrics = 0`，财务类筛选实际不可用。

**判定**：沪深日线 + 技术/估值链路已达到个人可用水平，但上述 2–5 项是**明确缺口**，
尤其问题 2 会在每次连续同步时稳定产生假告警与无效配额消耗，问题 4 会让北交所完全不可用。
故给出 **PARTIAL**，不建议直接宣布「进入 V1 可用阶段」，建议先处理问题 1–3。

---

## 证据文件

| 文件 | 内容 |
| --- | --- |
| `baseline.json` | 同步前完整只读快照 |
| `after1.json` / `after2.json` / `after3.json` / `final.json` | 各阶段快照（`final` 验证筛选为只读） |
| `run1.stdout.log` / `run1.stderr.log` | 第一次同步输出与 httpx/限频日志 |
| `run2.*` / `run3.*` | 第二、三次同步输出与日志 |
| `run{1,2,3}.timing.txt` | 三次同步的退出码与耗时 |
| `data_status.json` | `GET /data/status` 原始响应 |
| `fields.json` | `GET /screening/fields` 原始响应 |
| `screen_run.json` | `POST /screening/run` 原始响应 |
| `snapshot.py` | 只读快照脚本（不 import 生产 app 包） |
| `diag_missing_dates.py` | 窗口内缺失日期诊断脚本 |

### 复现方式

```bash
# 同步（生产默认参数，未做任何调整）
cd services/analysis
./.venv/Scripts/python.exe -m app.sync.cli sync

# 只读快照
python experiments/acceptance_2026-09-25/snapshot.py out.json <label>

# 服务与筛选
./.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
curl --noproxy '*' http://127.0.0.1:8000/data/status
curl --noproxy '*' -X POST http://127.0.0.1:8000/screening/run \
     -H "Content-Type: application/json" \
     -d '{"universe":"a_share","limit":5,"logic":"and","conditions":[{"field":"ma20","operator":">","value":0},{"field":"rsi","operator":">","value":50}]}'
```

---

## 生产代码改动确认

```
$ git status --short
?? experiments/

$ git rev-parse --short HEAD
9195a1b

$ git status --short -- apps services packages database | wc -l
0

$ git diff --stat HEAD
(空)
```

**生产代码零改动，未提交任何 Git 变更。** 本轮新增文件全部位于未跟踪的 `experiments/acceptance_2026-09-25/`。
