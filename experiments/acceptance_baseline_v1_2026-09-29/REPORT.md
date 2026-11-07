# InvestBox — 真实数据筛选器 Baseline v1 验收报告

- 日期：2026-09-29
- HEAD：`d6bb910`（本轮**未改任何代码**，无新 commit）
- 数据日期：**2026-09-29**（沪深 A 股真实行情）

---

## A. 环境

| 项 | 值 |
| --- | --- |
| commit | `d6bb910` `chore(sync): register Windows scheduled sync tasks` |
| 工作区 | 干净，仅 `?? experiments/` 未跟踪 |
| Python | 3.13.14（`services/analysis/.venv`） |
| Node | v22.22.2 |
| SQLite | `D:\Users\PC\Desktop\database\investbox.db`（139 MB，schema **v3**） |
| 最新数据日期 | `daily_quotes` / `daily_basic` / `valuation_metrics` / `technical_metrics` **全部 = 2026-09-29** |
| 服务 | web :3000 / api :4000 / analysis :8000 全部 200 |

## B. 数据范围

| 项 | 值 |
| --- | --- |
| 沪深 A 股（SSE + SZSE） | **5222**（SSE 2320 + SZSE 2902） |
| 北交所 BSE | **346**（在库，**不参与筛选**） |
| `stocks` 总数 | 5568 |
| `universe_size`（每次运行） | **5222** |
| 2026-09-29 行情行数 | 5559（含 BSE 346） |

**计数恒等式**（每个条件都成立）：

```
evaluated + skipped + data_unavailable == universe_size (5222)
matched   + failed                        == evaluated
```

## C. 筛选 Baseline v1

| 条件 | matched | evaluated | skipped | unavailable | 耗时 | HTTP |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| `change_pct > 3` | **519** | 5213 | 0 | 9 | 0.29–0.36 s | 200 |
| `turnover_rate > 5` | **574** | 5210 | 3 | 9 | 0.31–0.43 s | 200 |
| `volume_ratio > 2` | **113** | 5209 | 4 | 9 | 0.31–0.41 s | 200 |
| `change_pct > 3` AND `turnover_rate > 5` | **195** | 5210 | 3 | 9 | 0.32–0.45 s | 200 |
| `MA20 > 10` | **3333** | 5214 | 8 | 0 | **3.90–4.21 s** | 200 |
| （对照）`change_pct > 100` | 0 | 5213 | 0 | 9 | 0.26–0.28 s | 200 |

**没有一次 timeout，没有一次非 200。**

### 与「按引擎语义独立复算」对账（6/6 全一致）

`crosscheck` 复算**不经过筛选引擎**，直接读 SQLite，按引擎的真实定义重算：

| 条件 | API | 独立复算 |
| --- | ---: | ---: |
| `change_pct > 3` | 519 | 519 |
| `turnover_rate > 5` | 574 | 574 |
| `volume_ratio > 2` | 113 | 113 |
| `change_pct>3 AND turnover_rate>5` | 195 | 195 |
| `MA20 > 10` | 3333 | 3333 |
| `change_pct > 100` | 0 | 0 |

MA20 还做了**逐只**比对：按「该股最近 20 根 `close` 非空 bar 的均值」复算，
与 API 返回的 `actual` **0 处不一致**。

> ⚠️ 口径陷阱（我第一次就踩了）：复算**不能**锚定 `WHERE trade_date='2026-09-29'`，
> 也不能读 `technical_metrics` 表。见 H. 一般问题 1 / 2。

### 与 2026-09-24 对照（仅供参考，**不是回归**）

| 条件 | 09-24 | **09-29** |
| --- | ---: | ---: |
| `change_pct > 3` | 212 | **519** |
| `turnover_rate > 5` | 745 | **574** |
| `volume_ratio > 2` | 189 | **113** |
| 两者 AND | 146 | **195** |
| `MA20 > 10` | 3342 | **3333** |

市场数据换了交易日，这组数字本来就会变；**09-29 的数值即 Baseline v1**。

## D. 逻辑验收

| 项 | 结论 | 证据 |
| --- | --- | --- |
| 单条件正常 | ✓ | 3 个 conditions 各 3 次运行，matched 稳定、HTTP 200 |
| 多条件 AND 正常 | ✓ | matched 195；**逐只**断言每条叶子 `passed=true` 且 `actual != null`，0 例外 |
| 条件不被静默忽略 | ✓ | `rule_statistics` 两条都在（519 / 574），AND 后 195 < min(519,574) 说明确实取交集 |
| 缺失数据不当成满足 | ✓ | 3 只 `data_status=insufficient` 落在 `failed_stocks`，不入选 |
| 「无数据」与「无匹配」区分 | ✓ | `change_pct>100`：matched=0 但 evaluated=5213（正常参与判断），unavailable 仍是 9，互不混淆 |
| BSE 不进结果 | ✓ | 5 个条件 + 对照，结果里 BSE 计数**全为 0** |
| 结果数与 API 一致 | ✓ | 结果表 195 行 = API `matched_count` 195 = 独立复算 195 |

## E. 排序验收（真实浏览器）

| 点击 | aria-sort | 表头 | 首三行 | 行数 | `/screening/run` 调用数 |
| --- | --- | --- | --- | ---: | ---: |
| 初始 | none | `涨跌幅 > 3% ↕` | 万科A 9.97% / 深物业A 9.98% / 沙河股份 3.13% | 195 | 1 |
| 1 次 | descending | `涨跌幅 > 3% ↓` | 众捷股份 20.01% / 迈信林 20.01% / 迅捷兴 20.01% | 195 | **1** |
| 2 次 | ascending | `涨跌幅 > 3% ↑` | 联泰环保 3.08% / 沙河股份 3.13% / 北京文化 3.17% | 195 | **1** |
| 3 次 | none | `涨跌幅 > 3% ↕` | 万科A 9.97%（回到默认） | 195 | **1** |

- 按 **raw numeric value** 排序（降序 20.01 → …；升序 3.08 → 3.13 → 3.17 严格单调；
  若按格式化字符串比，"9.97%" 会排在 "20.01%" 前面，实际没有）
- 排序**不改变**命中数量、**不重新请求** `/screening/run`（全程恒为 1 次）
- 「缺失值排最后」：本次 195 行**无缺失值**，该性质由单测
  `screening-view.test.ts::sortResultTable` 覆盖（真实结果上无法观测，如实标注）

## F. 前端验收（Chrome CDP，真实渲染）

| 项 | 结论 |
| --- | --- |
| 数据日期 | **2026-09-29**（首页 / 筛选页一致） |
| 状态 | **已更新**；最近成功同步 `2026-09-29 19:06`（本地时间，UTC 11:06 + 8） |
| 股票池 | **5,222** 只 |
| 北交所说明 | 「库内标的 5,568 只（含北交所 **346** 只，不计入筛选）」—— 与实现一致 |
| 筛选结果数量 | 「找到 **195** 只符合条件的股票」，表格 195 行 = API |
| 指标格式 | 390/390 单元格合规：`9.97%` / `8.26%` 这种 **2 位小数 + 单位** |
| 无数据 | 图例「无数据 表示该标的没有这个值，缺失部分按不满足处理」+「数据不足（N 只）」区块；`NaN`/`undefined`/`null`/`Infinity` 泄漏 **0 处** |
| 无匹配 vs 数据异常 | 「没有找到符合当前条件的股票」；统计格分别给出「数据不足 0 / 数据不可用 9」；**页面不含「数据异常」** |
| 排序 | 见 E |
| console | 捕获 4 条事件，**error 级 0 条**（只有 React DevTools 提示 + `[HMR] connected`） |

截图：`home.png`、`result-and.png`、`result-sorted.png`、`no-match.png`

## G. 测试

| 套件 | 结果 |
| --- | --- |
| analysis `pytest` | **1726 passed**（0 failed） |
| analysis `ruff check` / `ruff format --check` | All checks passed / 156 files already formatted |
| API `lint` / `typecheck` / `test` | clean / clean / **48 passed** |
| web `lint` / `typecheck` / `test` | clean / clean / **361 passed** |

**没有需要归因的失败**。`next build` 未跑（已知沙箱会拦 `.next/types/validator.ts`）。

## H. 问题

### 阻断
**无。** 筛选器在 2026-09-29 真实数据上可正常使用，结果与独立复算完全一致。

### 一般

1. **个别标的的指标取自它自己更早的交易日，页面看不出来。**
   12 只沪深标的在 09-29 没有行情行（停牌等），引擎按
   `market_provider._merge_one` 的规则**取该股自己的最新交易日**：
   `600293.SH 三峡新材` 用的是 **09-28** 的 `+3.97%` 通过了 `涨幅 > 3%`，
   但页面顶部写着「数据日期 2026-09-29」。
   这是**既有设计**（好处：不会把 `daily_quotes` 与 `daily_basic` 两个源
   在同一只标的上跨日拼起来），不是本轮引入的 bug；
   影响面 1/519（涨幅）~ 16/3333（MA20）。
   复现：`change_pct > 3`，在结果里找 `600293.SH`，其 `actual=3.9683` 来自 09-28。
   最小修复方向（**未做**，属产品口径，需走 Phase 流程）：给「取值日 ≠ 数据日期」
   的单元格加一个轻提示。

2. **`technical_metrics` 表每天全量重算，但筛选链路根本不读它。**
   技术指标在运行期由 `QuoteProvider` → `compute_technical_metrics` 现算
   （`app/screening/technical_adapter.py`），`technical_metrics` 只被
   `sync_technical` 写入。这意味着每天多了一次无用写入 ——
   不影响结果正确性（我最初的复算就是误用了这张表，才出现 3328 vs 3333 的假差异）。
   建议先确认有无其它消费方，再决定是否停写。

### 建议

1. **MA20 余量只有约 0.8 s**（峰值 4.21 s vs `ANALYSIS_TIMEOUT_MS = 5000`）。
   机器有并发负载时会贴线（本轮之前实测过 4.9–5.1 s / 偶发 503）。
   是否小幅上调 timeout 是已知待决项，**本轮按约定未动**。
2. `daily_basic` / `valuation` 走 latest-only，允许落后于 `daily_quotes`；
   一旦落后，换手率/量比会整列变「数据不可用」。这是有意的「不跨日混用」，
   但值得在页面上更显眼地说明（当前只在「数据覆盖情况」里）。
3. 排序的「缺失值排最后」在真实结果上**观测不到**（AND 规则下命中行必然全有值）。
   若想真机覆盖，需要 OR 规则（当前编辑器不支持，属已知设计边界）。

## I. Git

```
$ git status --short
?? experiments/
```

- 未修改 `experiments/` 里任何既有内容（本轮的证据全部写在新目录
  `experiments/acceptance_baseline_v1_2026-09-29/`）
- **没有阻断性 bug → 未提交任何 commit**，HEAD 仍为 `d6bb910`

## 本轮产物

```
experiments/acceptance_baseline_v1_2026-09-29/
├── REPORT.md                        # 本报告
├── run_baseline.py                  # 5 条件 HTTP 采集 + 断言 + 引擎语义复算
├── crosscheck_engine_semantics.py   # 按引擎语义独立复算并逐只对账
├── investigate_mismatch.py          # 首版口径差异的定位脚本（保留过程）
├── verify_ui.mjs                    # 端到端：首页 → 筛选 → 结果 → 排序 + console
├── verify_ui_focus.mjs              # 聚焦：数值格式 / 无数据 / 无匹配措辞
├── data_scope.json / baseline_v1.json / crosscheck.json
└── home.png / result-and.png / result-sorted.png / no-match.png
```
