import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { ScreeningFieldDefinition } from "@investbox/shared";

import { describeRule, displayConditionLabel, formatActual, operatorLabel } from "./screening-flow";
import {
  MA_FIELDS, buildRule, changeDraftOperator, createIdFactory,
  createManualDraft, draftsFromRule, partialDraftsFromRule, preferredOperator,
  supportsFieldComparison, type DraftCondition,
} from "./screening-rule";
import { formatMetricText } from "./screening-view";

function field(name: string, kind: "technical" | "trend" = "technical"): ScreeningFieldDefinition {
  return {
    name, label: name.toUpperCase().replace("_TREND", " 趋势"), kind,
    category: "technical", operators: kind === "trend" ? ["=", "rising", "falling", "stable"] : [">", "<"],
    unit: "", description: "", allowed_values: [],
    executable: true, unsupported_reason: "",
    min_value: null, max_value: null,
  };
}

const draft: DraftCondition = { id: "1", field: "ma120", operator: ">", value: "ma60", value2: "", valueKind: "field" };

describe("手动技术筛选主入口", () => {
  it("默认使用可执行 MA20，旧服务缺少该字段时保留可用入口", () => {
    const fields = [field("ma5"), field("ma20"), field("ma120")];
    assert.deepEqual(createManualDraft(fields, "initial"), {
      id: "initial", field: "ma20", operator: ">", value: "5", value2: "",
    });
    assert.equal(createManualDraft([field("ma5")], "initial")?.field, "ma5");
    assert.equal(createManualDraft([], "initial"), null);
    assert.equal(preferredOperator(field("ma120_trend", "trend")), "rising");
  });

  it("MA120 及所有均线可互相数值比较，类型化引用可无损编辑", () => {
    assert.ok(MA_FIELDS.includes("ma120"));
    for (const left of MA_FIELDS) for (const right of MA_FIELDS) {
      for (const operator of [">", "<"]) {
        const current = { ...draft, field: left, value: right, operator };
        assert.equal(supportsFieldComparison(current), true);
        const rule = buildRule([current]);
        assert.deepEqual(rule.conditions[0], { field: left, operator, value: { field_ref: right } });
        assert.deepEqual(buildRule(draftsFromRule(rule, createIdFactory())!), rule);
        assert.deepEqual(buildRule(partialDraftsFromRule(rule, createIdFactory())!.drafts), rule);
      }
    }
    assert.deepEqual(buildRule([{ ...draft, valueKind: undefined, value: "5" }]).conditions[0], {
      field: "ma120", operator: ">", value: 5,
    });
    assert.equal(supportsFieldComparison({ ...draft, operator: "between" }), false);
    const range = changeDraftOperator(draft, "between");
    assert.equal(range.valueKind, undefined);
    assert.equal(range.value, "");
  });

  it("MA120、既有交叉和有效交易日窗口按原 DSL 提交", () => {
    for (const days of [1, 5, 7, 20]) {
      const current = { ...draft, field: "ma5", operator: "crosses_above", value: "ma120", lookbackDays: String(days) };
      const rule = buildRule([current]);
      assert.deepEqual(rule.conditions[0], {
        field: "ma5", operator: "crosses_above", value: { field_ref: "ma120" }, lookback_days: days,
      });
      assert.deepEqual(buildRule(draftsFromRule(rule, createIdFactory())!), rule);
    }
    const rule = buildRule([{ ...draft, field: "ma120_trend", operator: "rising" }]);
    assert.deepEqual(rule.conditions[0], { field: "ma120_trend", operator: "rising" });
    const row = describeRule(rule, [field("ma120_trend", "trend")])!.rows[0];
    assert.equal(row.label, "MA120 趋势");
    assert.equal(row.value, "上升");
  });
});

describe("技术条件与结果统一中文展示", () => {
  const labels = {
    rising: "上升", falling: "下降", stable: "横盘", flat: "横盘", unknown: "无法判断",
    crosses_above: "上穿", crosses_below: "下穿", golden_cross: "金叉", death_cross: "死叉",
  };
  for (const [value, label] of Object.entries(labels)) {
    it(`${value} 在条件、枚举及结果中显示为${label}，不修改原始值`, () => {
      assert.equal(formatActual(value), label);
      assert.equal(formatMetricText(value), label);
      assert.equal(operatorLabel(value), label);
      assert.equal(displayConditionLabel(`MA120 ${value}`), `MA120 ${label}`);
    });
  }
  it("MACD 和交叉窗口说明保留日期语义，缺失值不伪装成横盘", () => {
    assert.equal(formatActual(null), "无数据");
    const rule = buildRule([{ ...draft, operator: "crosses_below", lookbackDays: "5" }]);
    const description = describeRule(rule, [field("ma120"), field("ma60")])!.rows[0];
    assert.match(description.label, /最近 5 个有效交易日/);
    assert.equal(description.operator, "下穿");
    assert.equal(description.value, "MA60");
    assert.equal(displayConditionLabel("MACD 交叉事件 = golden_cross"), "MACD 交叉事件 = 金叉");
    assert.equal(displayConditionLabel("MACD 交叉事件 = death_cross"), "MACD 交叉事件 = 死叉");
  });
});
