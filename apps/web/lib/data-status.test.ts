/**
 * 数据底座徽标的纯函数测试。
 *
 * 这一层回答三个问题：
 *
 * 1. **什么时候说正常、什么时候说异常** —— 依据是真实 data status 的
 *    `is_ready`，而不是「有没有出现过 failed 的历史记录」。曾经
 *    `daily_quote` 因为 `trade_cal` 限频记过一次 `failed`，但行情其实齐全
 *    （`is_ready=true`、`latest_trade_date=2026-09-24`），此时若报
 *    「数据源异常」就是误报。
 * 2. **辅助数据源失败 ≠ 行情异常** —— `financial` 不在当前 `a_share` 的能力
 *    集合里，它的失败不该把可用的行情说成「数据源异常」（但它仍然完整地
 *    出现在 `/data/status` 的 `sync_states` 里，没有被删掉）。
 * 3. **展示的时间必须是真时间** —— 「同步时间」读 `last_successful_sync_at`
 *    （不是失败也写的 `last_synced_at`），并且要把 UTC 换算成用户本地时间
 *    （否则北京时间 21:59 会被显示成 13:59）。
 */

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  describeScope,
  formatLastSuccessfulSync,
  formatUtcToLocal,
  NOT_SYNCED_TEXT,
  pickDataStatusLabel,
  type StatusSignal,
} from "./data-status";
import { SCREENING_SCOPE } from "./screening-scope";

it("日线成功时间不使用更晚的财务同步时间", () => {
  const report = { sync_states: [
    { data_type: "daily_quote", last_successful_sync_at: "2026-10-16T08:00:00Z" },
    { data_type: "financial", last_successful_sync_at: "2026-10-19T08:00:00Z" },
  ] };
  assert.equal(formatLastSuccessfulSync(report, { dataType: "daily_quote", timeZone: "UTC" }), "2026-10-16 08:00");
});

function signal(overrides: Partial<StatusSignal> = {}): StatusSignal {
  return {
    is_ready: true,
    reason: null,
    sync_states: [],
    ...overrides,
  };
}

describe("pickDataStatusLabel", () => {
  it("底座已就绪且没有失败类别 → 本地数据可用", () => {
    const label = pickDataStatusLabel(
      signal({
        sync_states: [
          { data_type: "daily_quote", sync_status: "success", notes: null },
          { data_type: "daily_basic", sync_status: "success", notes: null },
        ],
      }),
    );

    assert.equal(label.text, "本地数据可用");
    assert.equal(label.tone, "ready");
    assert.deepEqual(label.issues, []);
  });

  it("**回归**：底座已就绪时，历史 failed 不再被报成「数据源异常」", () => {
    // 2026-09-26 的真实情形：trade_cal 限频让 daily_quote 记了一次 failed，
    // 但 is_ready=true、行情齐全 —— 这不该是「数据源异常」。
    const label = pickDataStatusLabel(
      signal({
        is_ready: true,
        reason: null,
        sync_states: [
          { data_type: "daily_basic", sync_status: "success", notes: null },
          {
            data_type: "daily_quote",
            sync_status: "failed",
            notes: "交易日历不可用，本轮不猜交易日、不请求 daily：交易日历（trade_cal）不可用",
          },
          { data_type: "technical", sync_status: "success", notes: null },
        ],
      }),
    );

    assert.notEqual(label.text, "数据源异常");
    assert.equal(label.tone, "pending");
    assert.equal(label.text, "本地数据可用（部分数据源异常）");
  });

  it("**本轮修复**：trade_cal 不可用但 daily 回退成功 → 状态就是「本地数据可用」", () => {
    // 同步侧改用 success 收尾（并把 trade_cal + fallback 写进 notes），
    // 徽标因此不再报警 —— 「不要因为一个辅助数据源失败就把行情整体标成异常」。
    const label = pickDataStatusLabel(
      signal({
        sync_states: [
          {
            data_type: "daily_quote",
            sync_status: "success",
            notes: "交易日历不可用（TUSHARE_TRADE_CAL_UNAVAILABLE：…），已回退为「按自然日逐日探测 daily」",
          },
          { data_type: "daily_basic", sync_status: "success", notes: null },
        ],
      }),
    );

    assert.equal(label.text, "本地数据可用");
    assert.equal(label.tone, "ready");
    assert.deepEqual(label.issues, []);
  });

  it("当前能力依赖的数据源失败时，必须点名是哪几类（不能藏起来）", () => {
    const label = pickDataStatusLabel(
      signal({
        sync_states: [
          { data_type: "daily_quote", sync_status: "success", notes: null },
          {
            data_type: "daily_basic",
            sync_status: "failed",
            notes: "Tushare 连接超时",
          },
        ],
      }),
    );

    assert.equal(label.text, "本地数据可用（部分数据源异常）");
    assert.equal(label.tone, "pending");
    assert.equal(label.issues.length, 1);
    assert.match(label.issues[0]!, /^每日指标：/);
    assert.match(label.issues[0]!, /连接超时/);
  });

  it("**本轮修复**：辅助数据源（financial，非当前能力）失败不算行情异常", () => {
    // a_share 的能力是 market / technical / valuation，不含 financial。
    // 为一个本来就不提供的能力把整块行情标成「数据源异常」是误报。
    // 它的完整状态仍然在 /data/status 的 sync_states 里（没有被删掉）。
    const label = pickDataStatusLabel(
      signal({
        sync_states: [
          { data_type: "daily_quote", sync_status: "success", notes: null },
          { data_type: "daily_basic", sync_status: "success", notes: null },
          {
            data_type: "financial",
            sync_status: "failed",
            notes: "Tushare 账号无 fina_indicator 接口权限（121 积分不包含该接口）。",
          },
        ],
      }),
    );

    assert.equal(label.text, "本地数据可用");
    assert.equal(label.tone, "ready");
    assert.deepEqual(label.issues, [], "不影响当前筛选能力的失败不在这里报警");
  });

  it("底座未就绪且全部 pending → 等待数据源（预警色，不是错误）", () => {
    const label = pickDataStatusLabel(
      signal({
        is_ready: false,
        reason: null,
        sync_states: [{ data_type: "daily_quote", sync_status: "pending", notes: null }],
      }),
    );

    assert.equal(label.text, "等待数据源");
    assert.equal(label.tone, "pending");
  });

  it("**回归**：底座未就绪时必须明确报异常（异常状态不得被永久隐藏）", () => {
    const label = pickDataStatusLabel(
      signal({
        is_ready: false,
        reason: "缺少日线行情数据，无法进行技术指标筛选。",
        sync_states: [
          { data_type: "universe", sync_status: "success", notes: null },
          { data_type: "daily_quote", sync_status: "failed", notes: "连接超时" },
        ],
      }),
    );

    assert.equal(label.text, "数据底座未就绪");
    assert.equal(label.tone, "error");
    assert.deepEqual(label.issues, ["缺少日线行情数据，无法进行技术指标筛选"]);
  });

  it("一条同步记录都没有且未就绪 → 等待数据源", () => {
    const label = pickDataStatusLabel(signal({ is_ready: false, sync_states: [] }));

    assert.equal(label.text, "等待数据源");
    assert.equal(label.tone, "pending");
  });
});

describe("formatUtcToLocal", () => {
  it("库里存的 UTC 串按本地时区换算（北京时间 +8）", () => {
    // 真实数据：库文件 mtime 是 2026-09-26 21:59:09 +0800，
    // 而库里的字符串是 2026-09-26T13:59:09（UTC）—— 正好差 8 小时。
    assert.equal(
      formatUtcToLocal("2026-09-26T13:59:09", { timeZone: "Asia/Shanghai" }),
      "2026-09-26 21:59",
    );
  });

  it("跨日边界（UTC 16:00 = 北京时间次日 00:00）", () => {
    assert.equal(
      formatUtcToLocal("2026-09-26T16:00:00", { timeZone: "Asia/Shanghai" }),
      "2026-09-27 00:00",
    );
  });

  it("不同时区得到不同结果（同一时刻）", () => {
    assert.equal(
      formatUtcToLocal("2026-09-26T13:59:09", { timeZone: "UTC" }),
      "2026-09-26 13:59",
    );
    assert.equal(
      formatUtcToLocal("2026-09-26T13:59:09", { timeZone: "America/New_York" }),
      "2026-09-26 09:59",
    );
  });

  it("已经带时区标记的按原样解析，不再叠加偏移", () => {
    assert.equal(
      formatUtcToLocal("2026-09-26T21:59:09+08:00", { timeZone: "Asia/Shanghai" }),
      "2026-09-26 21:59",
    );
    assert.equal(
      formatUtcToLocal("2026-09-26T13:59:09Z", { timeZone: "Asia/Shanghai" }),
      "2026-09-26 21:59",
    );
  });

  it("不传 timeZone 时用运行环境的本地时区（不抛错、格式正确）", () => {
    const text = formatUtcToLocal("2026-09-26T13:59:09");
    assert.match(text ?? "", /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  });

  it("空值 / 非法值 → null（不把 NaN 或 undefined 泄漏到 UI）", () => {
    assert.equal(formatUtcToLocal(null), null);
    assert.equal(formatUtcToLocal(undefined), null);
    assert.equal(formatUtcToLocal(""), null);
    assert.equal(formatUtcToLocal("   "), null);
    assert.equal(formatUtcToLocal("not-a-date"), null);
  });
});

describe("formatLastSuccessfulSync", () => {
  it("取全部类别里最近的**成功**同步时间，并换算成本地时间", () => {
    assert.equal(
      formatLastSuccessfulSync(
        {
          sync_states: [
            { last_successful_sync_at: "2026-09-23T16:27:06" },
            { last_successful_sync_at: "2026-09-26T13:59:09" },
            { last_successful_sync_at: null },
          ],
        },
        { timeZone: "Asia/Shanghai" },
      ),
      "2026-09-26 21:59",
    );
  });

  it("全部为空 → 尚未成功同步", () => {
    assert.equal(
      formatLastSuccessfulSync({ sync_states: [{ last_successful_sync_at: null }] }),
      NOT_SYNCED_TEXT,
    );
    assert.equal(formatLastSuccessfulSync({ sync_states: [] }), NOT_SYNCED_TEXT);
    assert.equal(NOT_SYNCED_TEXT, "尚未成功同步");
  });

  it("失败的时间戳不会出现在这一栏（结构上就取不到）", () => {
    // 类型层面 `last_successful_sync_at` 与 `last_synced_at` 是两个字段，
    // 只有失败的类别 → 仍然显示「尚未成功同步」。
    const report = {
      sync_states: [
        { last_successful_sync_at: null, last_synced_at: "2026-09-28T01:00:00" },
      ],
    };
    assert.equal(formatLastSuccessfulSync(report), NOT_SYNCED_TEXT);
  });
});

describe("describeScope", () => {
  it("筛选范围只算沪深两市，并把北交所排除在外", () => {
    const scope = describeScope({ stock_count: 5568 });

    assert.equal(scope.label, "沪深 A 股");
    assert.equal(scope.exchanges, "SSE + SZSE");
    assert.equal(scope.stockCount, "5,222");
    assert.equal(scope.excludedCount, "346");
  });

  it("口径与后端 a_share 的筛选范围一致（改后端范围要同步改这里）", () => {
    assert.equal(SCREENING_SCOPE.universe, "a_share");
    assert.equal(SCREENING_SCOPE.stockCount, 5222);
    assert.deepEqual(SCREENING_SCOPE.exchangesLabel.split(" + "), ["SSE", "SZSE"]);
  });

  it("库内总数不比筛选范围大时不展示被排除的数量（不编造负数）", () => {
    assert.equal(describeScope({ stock_count: 5222 }).excludedCount, null);
    assert.equal(describeScope({ stock_count: 5000 }).excludedCount, null);
  });
});

it("available local data keeps pending coverage warning without claiming sync success", () => {
  const result = pickDataStatusLabel({ is_ready: true, reason: null, sync_states: [{ data_type: "daily_quote", sync_status: "pending", notes: "存在待核实日期或市场，本地可用不代表完整更新" }] });
  assert.equal(result.tone, "pending");
  assert.match(result.text, /本地数据可用.*覆盖待核实/);
  assert.match(result.issues.join(""), /待核实/);
});
