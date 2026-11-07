# 诊断：为什么 2026-09-29 仍然只有 2026-09-24 的行情

诊断时间：2026-09-29 18:00~18:10（北京时间）｜HEAD `70f15d8`｜**未改任何代码、未写数据库**

---

## 结论（一句话）

**不是 trade_cal 挡住了 09-28/29，而是「自动每日同步」从头到尾就没有被配置过。**

`sync` 是一个**纯手动 CLI**。README 里描述的「Windows 任务计划程序」机制只是**建议**：
`tasks/` 目录不存在（`sync-data.ps1` 从未创建），任务计划程序里也没有对应条目，
WorkBuddy 侧没有任何自动化。**09-26 21:59（北京）跑完最后一次之后，09-27/28/29 一次都没跑过**，
所以 09-28/29 的数据**从未被请求过**。

trade_cal 40203 只解释了「09-26 那一次为什么记成 failed」，**不是** 28/29 缺失的原因。

---

## 一、证据链

### 1. 数据库：行情确实停在 09-24

```
daily_quotes 最近 12 个交易日
  2026-09-24  5557     ← 最新
  2026-09-23  5556
  2026-09-22  5554
  2026-09-21  5553
  ...

2026-09-20 起逐日计数
  daily_quotes : 09-21=5553, 09-22=5554, 09-23=5556, 09-24=5557
  daily_basic  : 09-24=5557
```

**09-25 / 09-26 / 09-27 / 09-28 / 09-29 在 `daily_quotes` 里一行都没有。**

### 2. 同步日志：最后一次运行是 09-26，此后 0 条

`sync_records` 共 73 行，聚合后是 **13 次运行**，全部落在 09-22 ~ 09-26：

```
  2026-09-22T16:44  1 步
  2026-09-23T13:49 / 14:56 / 15:43 / 16:21  各 6 步
  2026-09-25T02:20  6 步
  2026-09-26T12:49 / 12:53 / 12:53 / 13:54 / 13:54 / 13:58 / 13:59  各 6 步   ← 到这里为止
```

最新一条 = **id 73，finished_at = 2026-09-26T13:59:09**。
**09-27 / 09-28 / 09-29 没有任何记录。**

注意：**09-24（周三）当天也没有运行记录** —— 运行时刻集中在业务时间段的多个小时内，
是典型的「有人坐下来手动跑」的形态，不是每日定时的形态。

### 3. 文件系统：库文件最后写入时间 = 最后一次同步

```
investbox.db      2026-09-26 21:59:09 +0800
investbox.db-wal  2026-09-27 00:57:59 +0800
```

`21:59:09`（北京）= `13:59:09`（UTC）**精确 +8 小时** —— 与 `sync_state.last_synced_at`
的 `2026-09-26T13:59:09` 逐秒吻合，交叉印证「最后一次真实写入就是那次同步」。

### 4. Tushare 实际响应：09-28 / 09-29 的数据**早就发布了**

只读探针（`probe_tushare.py`，只调 `daily`，**刻意不调 `trade_cal`** 以保住它的配额）：

```
接口=daily（trade_date 单日）

日期          行数   说明
20260925         0   周五 —— 已知节假日（对照组）
20260926         0   周六 —— 周末（对照组）
20260928      5557   周一 —— 待查     首行 000001.SZ close=11.3  pct_chg=0.0
20260929      5559   周二 —— 今天     首行 000001.SZ close=11.35 pct_chg=0.4425
```

- 两个对照组都返回 0 行，说明「0 行 = 那天没有数据」这个读法是成立的；
- **09-28 与 09-29 都返回完整全市场数据**（沪深分别 5210 / 5211 行）。

→ **数据源没问题、没有延迟。缺数据纯粹是「没人去取」。**

### 5. 自动机制：repo / WorkBuddy / Windows 三处都不存在

| 检查项 | 结果 |
| --- | --- |
| 仓库内 `cron` / `apscheduler` / `scheduler` / `schtasks` / 定时同步 | 唯一命中是 npm 的 `scheduler` 包（React 依赖） |
| `docker-compose.yml` | 只有 postgres 占位（注明本机未装 Docker） |
| 根 `package.json` scripts | 只有 build/dev/test/lint/typecheck，**没有任何 sync/schedule 脚本** |
| `app/main.py` 的 lifespan | 只装载股票列表 + 构造 provider，**不触发任何 sync** |
| WorkBuddy automations | `[]`（**0 条**） |
| Windows 计划任务 | 206 条中匹配 `invest/tushare/screening` 的 **0 条** |
| `tasks/sync-data.ps1`（README 提到的脚本） | **`tasks/` 目录根本不存在**；`git log --all -- tasks/` 为空（从未提交过） |

README 第 134~144 行确实写了预期机制，措辞是**建议**：

> ### Windows 任务计划程序（盘后多次同步）
> 建议在交易日 **16:00 / 17:00 / 18:00 / 19:00** 各跑一次
> 在 `tasks/sync-data.ps1` 准备好脚本，然后用「任务计划程序」配置触发器

→ 这一步**从未落地**。

---

## 二、trade_cal 40203 的处理路径（回答"如果跑了会怎样"）

### 调用链

```
cli.py  sync
  └─ orchestrator.incremental_sync()            orchestrator.py
       └─ DailyQuoteSync.sync()                 sync_quotes.py:91
            ├─ local_latest = local MAX(trade_date)          → 2026-09-24
            ├─ start_iso / end_iso = date.today()            → 窗口起点 .. 2026-09-29
            ├─ fetch_window_trade_dates(...)                 date_loop.py:74
            │     └─ fetch_with_retry(max_attempts=SINGLE_ATTEMPT)   ← 撞限频**不重试**
            │           └─ TushareApiError(40203) → raise TradeCalendarUnavailable
            └─ except TradeCalendarUnavailable:              sync_quotes.py:104
                   return _record_outcome(FAILED, 0, ...)     ← **一个 daily 请求都不发**
```

### 关键代码

`app/sync/sync_quotes.py:102-116`

```python
try:
    window_dates = await fetch_window_trade_dates(self._bulk, start=start_iso, end=end_iso)
except TradeCalendarUnavailable as error:
    # 交易日历拿不到 → 本轮**一个 daily 请求都不发**。
    # 早期实现会退化成「自然日 − 周末」，把法定节假日当交易日去请求。
    return await asyncio.to_thread(
        self._record_outcome,
        started_at, SyncStatus.FAILED, 0, local_latest,
        TRADE_CAL_UNAVAILABLE_CODE, str(error),
        f"交易日历不可用，本轮不猜交易日、不请求 daily：{error}",
    )
```

`app/sync/date_loop.py:93-105` —— `max_attempts=SINGLE_ATTEMPT`，
并在 docstring 里写明理由：「按更严的 1 次/小时算，等 60s 再重试必然还是超限」。

### 这是**故意**的保护逻辑

`TradeCalendarUnavailable` 的 docstring 写得很清楚：
**「宁可本轮不同步，也不猜交易日」** —— 早期实现回退到「自然日 − 周末」，
把法定节假日当交易日请求，既白耗配额又制造 `waiting_for_source` 假告警。
所以这是**有意的设计**，不是 bug。它的代价正是本次暴露的：
**trade_cal 一旦不可用，当轮 daily 完全停摆**。

### 但它是**第二层**原因，且在 09-26 那轮属于「假失败」

09-26 那轮窗口是 `09-25 .. 09-26`：09-25 是节假日、09-26 是周六 ——
**窗口内没有任何交易日**。也就是说，即使 trade_cal 成功返回，
`build_plan` 也会得到 `plan.is_up_to_date = True`（`sync_quotes.py:129`），
结果同样是 **0 请求 + success**。09-26 的 FAILED 只影响状态录入，
并没有让任何真实数据丢失。

---

## 三、逐条回答提问

| # | 问题 | 答案 |
| --- | --- | --- |
| 1 | 同步入口 / CLI / 定时机制 | 入口只有手动 CLI `python -m app.sync.cli {bootstrap,sync,status,verify}`（`app/sync/cli.py`）。**没有任何定时/自动机制**（详见证据 5）。服务启动也不触发 sync。 |
| 2 | trade_cal 40203 处理路径 | `date_loop.fetch_window_trade_dates` → `TushareApiError(40203)` → `raise TradeCalendarUnavailable`（`date_loop.py:104`）→ `sync_quotes.py:104` 捕获 → 记 FAILED、`records_synced=0`、直接 return。 |
| 3 | 为什么 trade_cal 失败后不继续检查 daily | **故意的**：拿不到交易日历就无法判断"该请求哪几天"，猜交易日会伪造数据。见 `TradeCalendarUnavailable` docstring。 |
| 4 | 09-28 / 09-29 是否调用过 daily | **完全没有**。`sync_records` 无记录、库文件无写入、`daily_quotes` 无行。 |
| 5 | 调用过的话 Tushare 返回什么 | 不适用（未调用）。但**代跑实测**：09-28 → 5557 行、09-29 → 5559 行，**数据都在**。 |
| 6 | 没调用的话，哪一层阻止的 | **没有任何一层"阻止" —— 是根本没启动过同步进程**。若启动过，次级阻断点是 `sync_quotes.py:104`。 |
| 7 | SQLite 检查 | 见证据 1：最新 09-24（5557 行）；09-28/29 **零行**。`daily_basic` 也只有 09-24。 |
| 8 | 「同步时间 2026-09-26 13:59」的含义 | 见下方专章。 |
| 9 | 是否真的存在自动每日检查 | **不存在**。最近一次实际运行 = 2026-09-26 13:59:09 UTC（北京 21:59）。 |
| 10 | 是否猜测 29 号有数据 | 未猜测：已用 `daily` 实测证明 09-29 Tushare 返回 5559 行。 |

---

## 四、「同步时间 2026-09-26 13:59」的真实含义

**它是「最后一次同步任务的结束时间（哪怕本轮失败）」，不是「最后成功同步时间」。**

取值链：

1. UI 显示 → `apps/web/lib/data-status.ts::formatLastSynced`
   ```ts
   const latest = report.sync_states
     .map((state) => state.last_synced_at)
     .filter(...).sort().at(-1);          // ← 所有类别里**最晚**的那个
   ```
2. 后端 → `sync_state.last_synced_at`
3. 写入 → `sync_quotes.py::_record_outcome`（**失败路径也写**）
   ```python
   finished_at = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")
   ...
   SyncStateRepository(conn).upsert([{
       "last_synced_at": finished_at,     # ← 无条件写入
       "sync_status": state_status_for(status),
   }])
   ```

**⚠️ 附带发现：时区没有换算。** `finished_at` 用的是 `datetime.utcnow()`（UTC），
而 UI 直接截取字符串前 16 位，没有做 UTC→北京换算。所以：

- 库里：`2026-09-26T13:59:09`（UTC）
- 实际：**2026-09-26 21:59 北京时间**
- 库文件 mtime `2026-09-26 21:59:09 +0800` 精确印证

也就是说界面上显示的「13:59」比真实时间**早了 8 小时**。

---

## 五、涉及的文件 / 函数

| 文件 | 角色 |
| --- | --- |
| `services/analysis/app/sync/cli.py` | **唯一入口**，手动 CLI（无 daemon / watch） |
| `services/analysis/app/sync/orchestrator.py` | 编排（`build_rate_limit_policies` 里 trade_cal 策略） |
| `services/analysis/app/sync/sync_quotes.py:91-116` | `DailyQuoteSync.sync` —— **阻断点**（:104 捕获后直接返回） |
| `services/analysis/app/sync/date_loop.py:61-105` | `TradeCalendarUnavailable` + `fetch_window_trade_dates`（不重试、不猜） |
| `services/analysis/app/sync/sync_state.py:69-114` | `build_data_status`：`latest_trade_date` = max(quotes, basic) 的 MAX；`is_ready` |
| `apps/web/lib/data-status.ts:104-114` | `formatLastSynced`（取 max，UTC 未换算） |
| `apps/web/components/data-status-badge.tsx:130-134` | 渲染「数据日期 / 同步时间」 |
| `services/analysis/app/main.py:90-120` | lifespan **不做任何 sync** |
| `README.md:134-144` | 描述的任务计划程序机制 —— **从未落地** |

---

## 六、结论与影响面（不含修复建议的实现）

- **根因**：缺少调度。「自动每日同步」从未被配置 —— `tasks/sync-data.ps1` 不存在、
  任务计划程序无条目、无 WorkBuddy automation、仓库内无调度器。
- **效果**：只有人手动跑 `sync` 才会有新数据；09-26 之后没人跑，所以数据停在 09-24。
- **trade_cal 40203 的真实角色**：它让**09-26 那一次**记成 failed（而那次是假失败），
  并且是**未来手动/自动 sync 的潜在风险** —— 一旦 trade_cal 撞限频，
  当轮 daily 完全停摆，且要等到下一个窗口（≥1 分钟，可能是 1 小时）才可能成功。
- **数据本身完好**：`is_ready=true`、股票池 5222、Tushare 侧 09-28/29 数据齐备，
  只差一次成功的 `sync`。
