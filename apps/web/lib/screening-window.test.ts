import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { describeRule, runRule } from "./screening-flow";
import {
  MA_FIELDS, MAX_LOOKBACK_DAYS, buildRule, createIdFactory, crossReferenceOptions,
  draftsFromRule, partialDraftsFromRule, supportsCrossWindow, validateDraftWindows,
  type DraftCondition,
} from "./screening-rule";

const cross: DraftCondition = {
  id: "c1", field: "ma5", operator: "crosses_above", value: "ma20", value2: "",
};

describe("交叉事件窗口", () => {
  it("旧规则省略参数，显式 N=1 与多日参数可无损还原", () => {
    const old = buildRule([cross]).conditions[0];
    assert.ok("field" in old);
    assert.equal(old.lookback_days, undefined);
    for (const days of ["1", "2", String(MAX_LOOKBACK_DAYS)]) {
      for (const draft of [
        cross, { ...cross, field: "close" },
        { ...cross, field: "macd_signal", operator: "=", value: "golden_cross" },
        { ...cross, field: "macd_signal", operator: "=", value: "death_cross" },
      ]) {
        const rule = buildRule([{ ...draft, lookbackDays: days }]);
        const leaf = rule.conditions[0];
        assert.ok("field" in leaf);
        assert.equal(leaf.lookback_days, Number(days));
        assert.deepEqual(buildRule(draftsFromRule(rule, createIdFactory())!), rule);
        assert.deepEqual(buildRule(partialDraftsFromRule(rule, createIdFactory())!.drafts), rule);
      }
    }
  });

  it("前端拒绝空值、非整数及超限窗口，不静默钳制", () => {
    for (const days of ["", "0", "-1", "21", "1.5", "abc", "Infinity"]) {
      const drafts = [{ ...cross, lookbackDays: days }];
      assert.match(validateDraftWindows(drafts)!, /1-20 的整数/);
      assert.throws(() => buildRule(drafts), RangeError);
    }
    assert.equal(validateDraftWindows([cross]), null);
    assert.match(validateDraftWindows([{ ...cross, lookbackDays: "5" }], 1)!, /尚不支持此交叉窗口/);
    assert.equal(validateDraftWindows([{ ...cross, lookbackDays: "1" }], 1), null);
    assert.equal(supportsCrossWindow({ ...cross, field: "macd_signal", operator: "=", value: "none" }), false);
    assert.equal(supportsCrossWindow({ ...cross, operator: ">", value: "5" }), false);
  });

  it("收盘价只能引用五条均线，保留普通数值比较", () => {
    assert.deepEqual(crossReferenceOptions("close"), [...MA_FIELDS, "bbi"]);
    assert.deepEqual(crossReferenceOptions("close", "crosses_below"), [...MA_FIELDS]);
    const rule = buildRule([
      { ...cross, field: "close", value: "ma60", lookbackDays: "5" },
      { ...cross, field: "close", operator: ">", value: "5", lookbackDays: "5" },
    ]);
    assert.deepEqual(rule.conditions[0], {
      field: "close", operator: "crosses_above", value: { field_ref: "ma60" }, lookback_days: 5,
    });
    assert.deepEqual(rule.conditions[1], { field: "close", operator: ">", value: 5 });
  });

  it("说明包含窗口，AND/OR 与现有事件和数值条件原样提交", async () => {
    const base = buildRule([
      { ...cross, lookbackDays: "5" },
      { ...cross, field: "macd_signal", operator: "=", value: "death_cross", lookbackDays: "3" },
      { ...cross, operator: ">", value: "5" },
    ]);
    assert.match(describeRule(base, [])!.rows[0].label, /最近 5 个有效交易日内/);
    assert.match(describeRule(base, [])!.rows[1].label, /最近 3 个有效交易日内/);
    for (const logic of ["and", "or"] as const) {
      const rule = { ...base, logic };
      await runRule(async (_url, init) => {
        assert.deepEqual(JSON.parse(String(init?.body)), { universe: "a_share", ...rule });
        return Response.json({ matched_count: 0, matched_stocks: [] });
      }, rule, { baseUrl: "http://test-api", universe: "a_share" });
    }
  });
});
