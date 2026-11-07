import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { ScreeningFieldDefinition, ScreeningRuleNode } from "@investbox/shared";
import {
  MARKET_BOARDS, buildManualRule, createManualDraft, manualFields, manualOperators,
  toggleBoard, validateBoards, validateManualFields, type DraftCondition,
} from "./screening-rule";
import { runRule } from "./screening-flow";

const operators = ["<", "<=", "=", ">", ">=", "above", "below", "between", "crosses_above", "crosses_below", "rising", "falling", "stable"];
function field(name: string, executable = true): ScreeningFieldDefinition {
  return { name, executable, label: name, category: "technical", kind: "technical", operators,
    unit: "", description: "", allowed_values: [], min_value: null, max_value: null, unsupported_reason: "" };
}
const ma: DraftCondition = { id: "1", field: "ma20", operator: ">", value: "ma60", valueKind: "field", value2: "" };
function evaluate(node: ScreeningRuleNode, board: string, maPass: boolean): boolean {
  if ("conditions" in node) return node.logic === "or"
    ? node.conditions.some((child) => evaluate(child, board, maPass))
    : node.conditions.every((child) => evaluate(child, board, maPass));
  return node.field === "board" ? node.value === board : maPass;
}

describe("市场板块多选使用原有分组协议", () => {
  it("四个按钮可独立选择、取消；全选和清空有明确语义", () => {
    let selected = [...MARKET_BOARDS];
    for (const board of MARKET_BOARDS) selected = toggleBoard(selected, board);
    assert.deepEqual(selected, []);
    assert.match(validateBoards(selected)!, /至少一个/);
    assert.throws(() => buildManualRule([ma], selected), RangeError);
    for (const board of MARKET_BOARDS) selected = toggleBoard(selected, board);
    assert.deepEqual(selected, MARKET_BOARDS);
    assert.equal(validateBoards(selected), null);
    assert.deepEqual(buildManualRule([ma], selected), { logic: "and", conditions: [{ field: "ma20", operator: ">", value: { field_ref: "ma60" } }] });
  });

  it("任意非空组合内部为 OR，板块整体 AND 技术组，技术 OR 不被拍平", () => {
    for (let mask = 1; mask < 16; mask++) {
      const boards = MARKET_BOARDS.filter((_, index) => mask & (1 << index));
      for (const logic of ["and", "or"] as const) {
        const rule = buildManualRule([ma], boards, logic);
        for (const board of MARKET_BOARDS) {
          assert.equal(evaluate(rule, board, true), boards.includes(board));
          assert.equal(evaluate(rule, board, false), false);
        }
      }
    }
    const rule = buildManualRule([ma, { ...ma, field: "ma120" }], ["star", "chinext"], "or");
    assert.deepEqual(rule.conditions.map((n) => "logic" in n ? n.logic : null), ["or", "or"]);
    assert.ok(evaluate(buildManualRule([], [...MARKET_BOARDS]), "beijing", false));
  });

  it("按钮选择与逐条件 N=7 真正进入提交请求，结果协议保持原样", async () => {
    const rule = buildManualRule([{ ...ma, field: "ma5", operator: "crosses_above", value: "ma120", lookbackDays: "7" }], ["main", "star"]);
    await runRule(async (_url, init) => {
      const body = JSON.parse(String(init?.body));
      assert.deepEqual(body.conditions[0], { logic: "or", conditions: [
        { field: "board", operator: "=", value: "main" }, { field: "board", operator: "=", value: "star" },
      ] });
      assert.equal(body.conditions[1].lookback_days, 7);
      assert.deepEqual(body.conditions[1].value, { field_ref: "ma120" });
      return Response.json({ matched_count: 0, matched_stocks: [] });
    }, rule, { baseUrl: "http://test-api", universe: "a_share_all" });
  });
});

describe("普通手动入口仅展示接通的字段和操作符", () => {
  const retained = ["ma5", "ma10", "ma20", "ma60", "ma120", "close", "ma20_trend", "ma60_trend", "ma120_trend", "macd_dif", "macd_dea", "macd", "macd_signal", "rsi", "volume", "volume_ma20", "nxx_decision", "expma12"];
  const hidden = ["revenue", "revenue_growth", "net_profit", "net_profit_growth", "roe", "operating_cash_flow", "debt_ratio", "pe", "pb", "dividend_yield", "market_cap", "change_pct", "turnover_rate", "volume_ratio", "revenue_trend", "net_profit_trend", "roe_trend", "support", "resistance", "board", "nxx_bull", "bbi", "expma50"];
  it("完整清单覆盖全部 41 个注册字段，隐藏不会删除后端能力", () => {
    const fields = [...retained, ...hidden].map((name) => field(name));
    assert.equal(fields.length, 41);
    assert.deepEqual(manualFields(fields).map((f) => f.name), retained);
    assert.deepEqual(manualFields(fields.map((f) => ({ ...f, executable: false }))), []);
    assert.equal(createManualDraft([field("roe"), field("board"), field("support")], "1"), null);
  });
  it("固定关系不泄漏额外操作；数值和趋势去重，不改变 DSL 取值", () => {
    assert.deepEqual(manualOperators(field("nxx_decision")), ["crosses_above", "crosses_below"]);
    assert.deepEqual(manualOperators(field("expma12")), ["crosses_above"]);
    assert.deepEqual(manualOperators(field("macd_signal")), ["="]);
    for (const name of ["ma20_trend", "ma60_trend", "ma120_trend"]) assert.deepEqual(manualOperators(field(name)), ["rising", "falling", "stable"]);
    for (const name of ["ma5", "ma10", "ma20", "ma60", "ma120", "close"]) assert.deepEqual(manualOperators(field(name)), [">", ">=", "<", "<=", "=", "between", "crosses_above", "crosses_below"]);
    for (const name of ["macd_dif", "macd_dea", "macd", "rsi", "volume", "volume_ma20"]) assert.deepEqual(manualOperators(field(name)), [">", ">=", "<", "<=", "=", "between"]);
    assert.deepEqual(manualOperators({ ...field("ma20"), operators: [">"] }), [">"]);
  });
  it("旧 AI 导入的隐藏条件明确阻止手动提交，不静默抛弃或改写", () => {
    const old = [{ ...ma, field: "roe" }];
    assert.match(validateManualFields(old, [field("roe")])!, /原有 AI 规则不会被改写/);
    assert.equal(old[0].field, "roe");
    assert.equal(validateManualFields([ma], [field("ma20")]), null);
    assert.ok(validateManualFields([{ ...ma, operator: "above" }], [field("ma20")]));
  });
});
