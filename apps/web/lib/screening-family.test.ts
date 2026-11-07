import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  BOARD_OPTIONS, buildManualRule, buildRule, changeDraftOperator, crossReferenceOptions,
  draftsFromRule, createIdFactory, validateDraftWindows, type DraftCondition,
} from "./screening-rule";
import { describeRule, displayConditionLabel, formatActual, runRule } from "./screening-flow";

const draft: DraftCondition = {
  id: "1", field: "nxx_decision", operator: "crosses_above", value: "nxx_bull", value2: "",
};

describe("新增固定关系及逐条件数字窗口", () => {
  it("仅提供本轮允许的比较对象和方向", () => {
    assert.deepEqual(crossReferenceOptions("nxx_decision"), ["nxx_bull"]);
    assert.deepEqual(crossReferenceOptions("nxx_decision", "crosses_below"), ["nxx_bull"]);
    assert.deepEqual(crossReferenceOptions("expma12"), ["expma50"]);
    assert.deepEqual(crossReferenceOptions("expma12", "crosses_below"), []);
    assert.ok(crossReferenceOptions("close").includes("bbi"));
    assert.ok(!crossReferenceOptions("close", "crosses_below").includes("bbi"));
    assert.equal(changeDraftOperator({ ...draft, value: "1" }, "crosses_above").value, "nxx_bull");
  });

  it("每条条件独立输入 1、5、7、20；沿用原 DSL，支持无损还原", () => {
    for (const days of ["1", "5", "7", "20"]) {
      const drafts = [
        { ...draft, lookbackDays: days },
        { ...draft, field: "close", value: "bbi", lookbackDays: "3" },
        { ...draft, field: "expma12", value: "expma50", lookbackDays: "11" },
        { ...draft, field: "ma5", value: "ma120", lookbackDays: "5" },
      ];
      assert.equal(validateDraftWindows(drafts), null);
      const rule = buildRule(drafts);
      assert.deepEqual(rule.conditions.map(node => "field" in node ? node.lookback_days : null), [Number(days), 3, 11, 5]);
      assert.deepEqual(buildRule(draftsFromRule(rule, createIdFactory())!), rule);
    }
  });

  it("空值、非整数、文本及越界窗口全部阻止提交", () => {
    for (const value of ["0", "-1", "1.5", "abc", "", "21", "1e1", "NaN"]) {
      const drafts = [{ ...draft, lookbackDays: value }];
      assert.match(validateDraftWindows(drafts)!, /1-20/);
      assert.throws(() => buildRule(drafts), RangeError);
    }
  });

  it("手动输入 7 进入实际 runRule 请求体，不被固定选项替换", async () => {
    const rule = buildManualRule([{ ...draft, lookbackDays: "7" }], "star");
    await runRule(async (_url, init) => {
      const body = JSON.parse(String(init?.body));
      assert.equal(body.universe, "a_share_all");
      assert.equal(body.conditions[1].lookback_days, 7);
      assert.deepEqual(body.conditions[1].value, { field_ref: "nxx_bull" });
      return Response.json({ matched_count: 0, matched_stocks: [] });
    }, rule, { baseUrl: "http://test-api", universe: "a_share_all" });
  });
});

describe("板块与技术条件组合及中文展示", () => {
  it("全部市场不额外加条件，具体板块为原有等值条件；板块可以单独执行", () => {
    assert.deepEqual(buildManualRule([draft], "all"), buildRule([draft]));
    assert.deepEqual(buildManualRule([], "star"), {
      logic: "and", conditions: [{ field: "board", operator: "=", value: "star" }],
    });
    for (const board of ["main", "star", "chinext", "beijing"] as const) {
      assert.equal(formatActual(board), BOARD_OPTIONS[board]);
      const rule = buildManualRule([draft], board, "or");
      assert.deepEqual(rule.conditions[0], { field: "board", operator: "=", value: board });
      assert.ok("conditions" in rule.conditions[1]);
      assert.equal(rule.conditions[1].logic, "or");
    }
  });

  it("已有数字条件、MA120、MACD 和新关系可以共存", () => {
    const rule = buildManualRule([
      draft,
      { ...draft, field: "ma20", operator: ">", value: "ma60", valueKind: "field" },
      { ...draft, field: "macd_signal", operator: "=", value: "golden_cross", lookbackDays: "5" },
    ], "main");
    assert.equal(rule.conditions.length, 4);
    assert.deepEqual(rule.conditions[2], { field: "ma20", operator: ">", value: { field_ref: "ma60" } });
    assert.match(describeRule(rule, [])!.rows[0].value, /主板/);
    assert.equal(displayConditionLabel("市场板块：科创板"), "市场板块：科创板");
    assert.equal(formatActual("crosses_above"), "上穿");
    assert.equal(formatActual("golden_cross"), "金叉");
  });
});
