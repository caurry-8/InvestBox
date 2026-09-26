/**
 * 数据底座徽标的纯函数测试。
 *
 * 这一层回答两个问题：
 *
 * 1. **什么时候说正常、什么时候说异常** —— 依据是真实 data status 的
 *    `is_ready`，而不是「有没有出现过 failed 的历史记录」。曾经
 *    `daily_quote` 因为 `trade_cal` 限频记过一次 `failed`，但行情其实齐全
 *    （`is_ready=true`、`latest_trade_date=2026-09-24`），此时若报
 *    「数据源异常」就是误报。
 * 2. **异常不能因此被永久藏起来** —— 已就绪但仍有失败类别时要降级提示并点名，
 *    未就绪时必须明确报异常。
 */

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  describeScope,
  formatLastSynced,
  pickDataStatusLabel,
  type StatusSignal,
} from "./data-status";
import { SCREENING_SCOPE } from "./screening-scope";

function signal(overrides: Partial<StatusSignal> = {}): StatusSignal {
  return {
    is_ready: true,
    reason: null,
    sync_states: [],
    ...overrides,
  };
}

describe("pickDataStatusLabel", () => {
  it("底座已就绪且没有失败类别 → 已更新", () => {
    const label = pickDataStatusLabel(
      signal({
        sync_states: [
          { data_type: "daily_quote", sync_status: "success", notes: null },
          { data_type: "daily_basic", sync_status: "success", notes: null },
        ],
      }),
    );

    assert.equal(label.text, "已更新");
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
    assert.equal(label.text, "已更新（部分数据源异常）");
  });

  it("已就绪但部分类别异常时，必须点名是哪几类（不能藏起来）", () => {
    const label = pickDataStatusLabel(
      signal({
        sync_states: [
          { data_type: "daily_quote", sync_status: "success", notes: null },
          {
            data_type: "financial",
            sync_status: "failed",
            notes: "Tushare 账号无 fina_indicator 接口权限（121 积分不包含该接口）。",
          },
        ],
      }),
    );

    assert.equal(label.issues.length, 1);
    assert.match(label.issues[0]!, /^财务：/);
    assert.match(label.issues[0]!, /无 fina_indicator 接口权限/);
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

describe("formatLastSynced", () => {
  it("取全部类别里最近的那次同步时间", () => {
    assert.equal(
      formatLastSynced({
        sync_states: [
          { last_synced_at: "2026-09-23T16:27:06" },
          { last_synced_at: "2026-09-26T13:59:09" },
          { last_synced_at: null },
        ],
      }),
      "2026-09-26 13:59",
    );
  });

  it("全为空 → 尚未同步", () => {
    assert.equal(formatLastSynced({ sync_states: [{ last_synced_at: null }] }), "尚未同步");
    assert.equal(formatLastSynced({ sync_states: [] }), "尚未同步");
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
