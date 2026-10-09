import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { ScreeningStockEvaluation } from "@investbox/shared";

import { describeRule, formatActual, operatorLabel, runRule } from "./screening-flow";
import {
  MA_FIELDS, buildRule, changeDraftOperator, createIdFactory,
  crossReferenceOptions, draftsFromRule, type DraftCondition,
} from "./screening-rule";
import { buildResultTable } from "./screening-view";

const draft: DraftCondition = {
  id: "c1", field: "ma5", operator: ">", value: "5", value2: "",
};

describe("均线交叉编辑与提交", () => {
  it("四种均线组合均排除自身，切换关系不会把原数值当均线", () => {
    assert.deepEqual(changeDraftOperator({ ...draft, value2: "20" }, "between"), {
      ...draft, operator: "between", value2: "20",
    });
    for (const field of MA_FIELDS) {
      const options = crossReferenceOptions(field);
      assert.equal(options.length, 3);
      assert.ok(!options.includes(field));
      const changed = changeDraftOperator({ ...draft, field }, "crosses_above");
      assert.ok(options.includes(changed.value));
      const downward = changeDraftOperator(changed, "crosses_below");
      assert.equal(downward.value, changed.value);
      assert.equal(changeDraftOperator(downward, ">").value, "");
    }
  });

  it("所有不同周期和方向生成类型化字段引用，并可无损回填", () => {
    assert.deepEqual(buildRule([{ ...draft, operator: "crosses_above", value: "" }]).conditions,
      [{ field: "ma5", operator: "crosses_above" }]);
    for (const field of MA_FIELDS) {
      for (const value of crossReferenceOptions(field)) {
        for (const operator of ["crosses_above", "crosses_below"]) {
          const rule = buildRule([{ ...draft, field, operator, value }]);
          assert.deepEqual(rule.conditions[0], { field, operator, value: { field_ref: value } });
          const restored = draftsFromRule(rule, createIdFactory());
          assert.ok(restored);
          assert.deepEqual(buildRule(restored), rule);
        }
      }
    }
  });

  it("组合原数值、MACD 事件并原样提交现有路由，不调用解析器", async () => {
    const rule = buildRule([
      { ...draft, operator: "crosses_above", value: "ma20" },
      draft,
      { ...draft, field: "macd_signal", operator: "=", value: "golden_cross" },
    ]);
    const requests: unknown[] = [];
    await runRule(async (url, init) => {
      assert.equal(url, "http://test-api/screening/run");
      requests.push(JSON.parse(String(init?.body)));
      return Response.json({ matched_count: 0, matched_stocks: [] });
    }, rule, { baseUrl: "http://test-api", universe: "a_share" });
    assert.deepEqual(requests, [{ universe: "a_share", ...rule }]);
    assert.deepEqual(rule.conditions[1], { field: "ma5", operator: ">", value: 5 });
    assert.deepEqual(rule.conditions[2], {
      field: "macd_signal", operator: "=", value: "golden_cross",
    });
  });

  it("条件和实际事件显示中文，结果保留各股票实际行情日", () => {
    const rule = buildRule([{ ...draft, operator: "crosses_above", value: "ma20" }]);
    assert.equal(operatorLabel("crosses_above"), "上穿");
    assert.equal(operatorLabel("crosses_below"), "下穿");
    assert.equal(formatActual("crosses_above"), "上穿");
    assert.equal(formatActual("crosses_below"), "下穿");
    assert.equal(describeRule(rule, [])?.rows[0].value, "ma20");
    assert.equal(describeRule(rule, [])?.rows[0].operator, "上穿");
    const stock: ScreeningStockEvaluation = {
      symbol: "600519", ts_code: "600519.SH", name: "测试股票", market: "CN",
      exchange: "SSE", trade_date: "2026-10-08", data_status: "evaluated", passed: true,
      passed_rules: ["MA5 上穿 MA20"], failed_rules: [], conditions: [{
        path: "conditions[0]", field: "ma5", label: "MA5 上穿 MA20",
        operator: "crosses_above", expected: { field_ref: "ma20" },
        actual: "crosses_above", passed: true,
      }],
    };
    const row = buildResultTable([stock], []).rows[0];
    assert.equal(row.trade_date, "2026-10-08");
    assert.equal(row.cells[0].text, "上穿");
  });
});
