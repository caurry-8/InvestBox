import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { ScreeningConditionNode, ScreeningFieldDefinition } from "@investbox/shared";
import {
  buildManualRule, buildRule, changeDraftOperator, createIdFactory, crossReferenceOptions,
  draftsFromRule, manualOperators, partialDraftsFromRule, supportsCrossWindow,
  toConditionNode, validateDraftWindows, type DraftCondition,
} from "./screening-rule";
import { describeRule, displayConditionLabel, formatActual, operatorLabel, runRule } from "./screening-flow";

const cross: DraftCondition = { id: "cross", field: "nxx_decision", operator: "crosses_above",
  value: "nxx_bull", value2: "", lookbackDays: "10" };
const state: DraftCondition = { ...cross, id: "state", operator: "consecutive_above" };
const pairs = [["nxx_decision", "nxx_bull"], ["expma12", "expma50"], ["close", "bbi"]];

describe("连续状态是独立于交叉窗口的条件", () => {
  it("默认3且范围1、3、20逐条件独立，窗口参数不会混入另一种条件", () => {
    for (const [field, value] of pairs) for (const operator of ["consecutive_above", "consecutive_below"]) {
      assert.deepEqual(crossReferenceOptions(field, operator), [value]);
      for (const days of ["1", "3", "20"]) {
        const draft = { ...state, field, value, operator, consecutiveDays: days };
        assert.equal(validateDraftWindows([draft]), null);
        assert.deepEqual(toConditionNode(draft), { field, operator, value: { field_ref: value }, consecutive_days: Number(days) });
        assert.equal(supportsCrossWindow(draft), false);
      }
    }
    assert.equal(toConditionNode(state).consecutive_days, 3);
    assert.equal(toConditionNode(cross).lookback_days, 10);
    assert.equal(toConditionNode({ ...cross, consecutiveDays: "7" }).consecutive_days, undefined);
  });

  it("切换关系保留彼此独立的输入；新连续条件默认3", () => {
    const first = changeDraftOperator(cross, "consecutive_above");
    assert.equal(first.consecutiveDays, "3");assert.equal(first.lookbackDays, "10");
    const back = changeDraftOperator({ ...first, consecutiveDays: "7" }, "crosses_above");
    assert.equal(back.lookbackDays, "10");assert.equal(back.consecutiveDays, "7");
    assert.equal(changeDraftOperator(back, "consecutive_below").consecutiveDays, "7");
  });

  it("空、文本、小数和越界输入均阻止构造请求", () => {
    for (const days of ["", "0", "-1", "1.5", "abc", "21", "1e1", "NaN", " 3 "]) {
      const draft = { ...state, consecutiveDays: days };
      assert.match(validateDraftWindows([draft])!, /连续天数.*1-20/);
      assert.throws(() => buildRule([draft]), RangeError);
    }
  });

  it("连续状态仅向指定指标开放；旧服务无此操作符时不展示", () => {
    const field = (name: string, operators: string[]): ScreeningFieldDefinition => ({
      name, operators, executable: true, label: name, category: "technical", kind: "technical", unit: "",
      allowed_values: [], min_value: null, max_value: null, description: "", unsupported_reason: "",
    });
    const operators = ["crosses_above", "crosses_below", "consecutive_above", "consecutive_below"];
    for (const [name] of pairs) assert.ok(manualOperators(field(name, operators)).includes("consecutive_below"));
    assert.ok(!manualOperators(field("ma20", operators)).includes("consecutive_above"));
    assert.deepEqual(manualOperators(field("nxx_decision", ["crosses_above"])), ["crosses_above"]);
    assert.deepEqual(crossReferenceOptions("close", "consecutive_above"), ["bbi"]);
  });

  it("连续和近期交叉通过AND提交，支持逐条件参数及板块原有OR", async () => {
    const rule = buildManualRule([cross, { ...state, consecutiveDays: "3" }], ["main", "star"], "and");
    assert.deepEqual(rule.conditions[0], { logic: "or", conditions: [
      { field: "board", operator: "=", value: "main" }, { field: "board", operator: "=", value: "star" },
    ] });
    await runRule(async (_url, init) => {
      const request = JSON.parse(String(init?.body));
      assert.equal(request.universe, "a_share_all");assert.equal(request.logic, "and");
      assert.equal(request.conditions[1].lookback_days, 10);
      assert.equal(request.conditions[1].consecutive_days, undefined);
      assert.equal(request.conditions[2].consecutive_days, 3);
      assert.equal(request.conditions[2].lookback_days, undefined);
      return Response.json({ matched_count: 0, matched_stocks: [] });
    }, rule, { universe: "a_share_all", baseUrl: "http://test" });
    assert.equal(buildManualRule([cross, state], "all", "or").logic, "or");
  });

  it("独立参数可无损还原，不把比较对象误当数字", () => {
    const rule = buildRule([cross, { ...state, consecutiveDays: "20" }]);
    assert.deepEqual(buildRule(draftsFromRule(rule, createIdFactory())!), rule);
    const partial = partialDraftsFromRule(rule, createIdFactory())!;
    assert.equal(partial.drafts[1].consecutiveDays, "20");
    assert.equal(partial.drafts[1].valueKind, undefined);
  });

  it("条件描述、结果及不满足状态均中文，不混淆交叉事件", () => {
    const rows = describeRule(buildRule([cross, state]), [])!.rows;
    assert.match(rows[0].label, /最近 10 个有效交易日内/);
    assert.match(rows[1].label, /连续 3 个有效交易日/);
    assert.equal(rows[1].operator, "均高于");
    assert.equal(operatorLabel("consecutive_below"), "均低于");
    assert.equal(formatActual("consecutive_above"), "均高于");
    assert.equal(formatActual("not_satisfied"), "未满足");
    assert.equal(formatActual("none"), "未交叉");
    assert.equal(displayConditionLabel("连续 3 个有效交易日：NXX 决策线 consecutive_below 牛熊线"),
      "连续 3 个有效交易日：NXX 决策线 均低于 牛熊线");
    const below: ScreeningConditionNode = { field: "close", operator: "consecutive_below", value: { field_ref: "bbi" } };
    assert.match(describeRule({ conditions: [below] }, [])!.rows[0].label, /连续 3/);
  });
});
