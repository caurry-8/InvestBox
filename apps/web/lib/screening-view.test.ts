/**
 * 选股页展示派生逻辑测试（Phase 4.2）。
 *
 * 这一层不碰「什么时候允许发请求」（那在 `screening-flow.test.ts` 里钉死），
 * 只回答两个问题：
 *
 * 1. AI 理解的条件，用户**能不能看懂**（分类、层级、运算符、单位）；
 * 2. 结果表**能不能解释**「为什么这只股票被筛出来」，以及
 *    「一只都没筛出来」时用户看到的是不是一句有用的话。
 *
 * 所以断言的重点是「口径」而不是「有没有渲染」：
 * 缺失值不能变成 0、`insufficient` 与 `unavailable` 不能混为一谈、
 * 「数据全挂」和「条件太严」不能给同一句文案。
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import type {
  ScreeningFieldCategory,
  ScreeningFieldDefinition,
  ScreeningGroupNode,
  ScreeningStockEvaluation,
  ScreeningRunResult,
} from "@investbox/shared";

import { describeRule, formatActual, isGroupNode } from "./screening-flow";
import { replaceLeaf } from "./screening-path";
import {
  assumptionEditorRows,
  buildResultTable,
  CATEGORY_LABELS,
  CATEGORY_ORDER,
  conditionGroups,
  DATA_STATUS_LABELS,
  describeResultState,
  EXAMPLE_PROMPTS,
  formatMetricText,
  hasCompleteCoverage,
  insufficientStocks,
  interpretationRowText,
  interpretationValueText,
  logicHint,
  matchedTable,
  nextSort,
  NO_DATA_TEXT,
  resultNextStep,
  simplifyRule,
  sortableColumnPaths,
  sortResultTable,
  UNCATEGORIZED_LABEL,
  type ResultTable,
} from "./screening-view";

/* ------------------------------------------------------------------ 夹具 */

function field(
  name: string,
  label: string,
  category: ScreeningFieldCategory,
  unit: string,
): ScreeningFieldDefinition {
  return {
    name,
    label,
    category,
    kind: "numeric",
    unit,
    description: "",
    min_value: null,
    max_value: null,
    allowed_values: [],
    executable: true,
    unsupported_reason: "",
    operators: [">=", ">", "<", "<=", "="],
  };
}

const FIELDS: ScreeningFieldDefinition[] = [
  field("roe", "净资产收益率", "financial", "%"),
  field("pe", "市盈率", "valuation", "倍"),
  field("pb", "市净率", "valuation", "倍"),
  field("ma20", "MA20", "technical", "元"),
  field("ma60", "MA60", "technical", "元"),
  field("ma20_trend", "MA20 趋势", "trend", " "),
];

/** 三域混合的扁平 AND 规则 —— 本阶段最典型的一句自然语言。 */
const MIXED_RULE: ScreeningGroupNode = {
  logic: "and",
  conditions: [
    { field: "roe", operator: ">=", value: 15 },
    { field: "pe", operator: "<", value: 30 },
    { field: "ma20", operator: ">", value: { field_ref: "ma60" } },
  ],
};

function stock(
  name: string,
  ts_code: string,
  outcome: {
    /** 该标的整体是否入选（后端结论） */
    passed: boolean;
    actuals: (number | string | null)[];
    /** 逐条叶子条件是否通过；缺省跟随 `passed`。用于构造 OR / NOT 下的不一致情形。 */
    cellPassed?: boolean;
  },
  dataStatus: ScreeningStockEvaluation["data_status"] = "evaluated",
): ScreeningStockEvaluation {
  const fields = ["roe", "pe", "ma20"];
  const labels = ["ROE >= 15%", "PE < 30倍", "MA20 > MA60"];
  const cellPassed = outcome.cellPassed ?? outcome.passed;

  return {
    symbol: ts_code.split(".")[0],
    ts_code,
    name,
    market: "CN",
    exchange: "SSE",
    data_status: dataStatus,
    passed: outcome.passed,
    passed_rules: [],
    failed_rules: [],
    conditions: fields.map((fieldName, index) => ({
      path: `$[${index}]`,
      field: fieldName,
      label: labels[index],
      operator: index === 0 ? ">=" : "<",
      expected: 0,
      actual: outcome.actuals[index] ?? null,
      passed: cellPassed,
    })),
  };
}

function runResult(overrides: Partial<ScreeningRunResult> = {}): ScreeningRunResult {
  return {
    universe: "a_share",
    capabilities: ["financial", "technical", "valuation"],
    universe_size: 56,
    evaluated_count: 56,
    skipped_count: 0,
    data_unavailable_count: 0,
    matched_count: 0,
    returned_count: 0,
    truncated: false,
    matched_stocks: [],
    failed_stocks: [],
    unavailable_stocks: [],
    rule_statistics: [],
    normalized_rule: MIXED_RULE,
    data_source: { kind: "derived", provider: "local-seed", is_live: false, message: "样本数据" },
    ...overrides,
  };
}

/* ============================================================ 输入示例 */

describe("EXAMPLE_PROMPTS", () => {
  it("给出 3 条示例，分别演示单条件 / 两条件 / 三条件", () => {
    assert.equal(EXAMPLE_PROMPTS.length, 3);
    for (const prompt of EXAMPLE_PROMPTS) {
      assert.ok(prompt.length > 0);
    }
    // 至少有一条是带数字的明确问法（另两条按同样口径写的也是数值条件）
    assert.ok(EXAMPLE_PROMPTS.some((prompt) => /\d/.test(prompt)));
  });

  it("**回归**：示例只用当前 a_share 真能执行的条件，不推荐财务字段", () => {
    // 曾经的示例是「找 ROE 高、估值合理的股票」「ROE 大于 15，PE 低于 30」
    // 「找高股息、低负债、现金流健康的公司」—— 全是财务 / 估值。
    //
    // a_share 的能力是 market / technical / valuation，**不含 financial**：
    // 示例里出现 ROE / 净利润 这类财务字段，用户照着打会被能力闸门拒掉。
    // 示例的作用是让人一次成功，不是展示「理论上支持什么」。
    //
    // 这里只守 financial（当前明确不支持的那一类）。估值字段虽然声明了能力，
    // 但本地估值取数是逐只路径、全池一轮 9s 以上，实际跑不通，
    // 所以示例里也不该出现 —— 一并挡掉。
    const UNUSABLE = /ROE|净资产收益率|净利润|营业收入|营收|资产负债率|现金流|市盈率|市净率|股息|市值|PE|PB/;
    for (const prompt of EXAMPLE_PROMPTS) {
      assert.doesNotMatch(prompt, UNUSABLE, `示例不该用当前跑不通的条件：${prompt}`);
    }
  });

  it("示例提到的字段都在当前解析器认得的 market 别名里", () => {
    // mock 解析器的字段别名：涨跌幅 / 涨幅 -> change_pct、换手率 -> turnover_rate、
    // 量比 -> volume_ratio。写别的词（尤其 MA / RSI 这类技术字段）解析不出来。
    const MARKET_WORDS = /涨幅|换手率|量比/;
    for (const prompt of EXAMPLE_PROMPTS) {
      assert.match(prompt, MARKET_WORDS, prompt);
    }
  });
});

/* ============================================================ 规则简化（仅展示） */

describe("simplifyRule", () => {
  it("折叠「同逻辑的单层嵌套」—— 解析器经常多包一层", () => {
    const simplified = simplifyRule({
      logic: "and",
      conditions: [{ logic: "and", conditions: [{ field: "roe", operator: ">=", value: 15 }] }],
    });

    assert.deepEqual(simplified, {
      logic: "and",
      conditions: [{ field: "roe", operator: ">=", value: 15 }],
    });
  });

  it("AND(AND(x), OR(y,z)) → AND(x, OR(y,z))：只提同逻辑那层", () => {
    const simplified = simplifyRule({
      logic: "and",
      conditions: [
        { logic: "and", conditions: [{ field: "roe", operator: ">=", value: 15 }] },
        {
          logic: "or",
          conditions: [
            { field: "pe", operator: "<=", value: 30 },
            { field: "pb", operator: "<=", value: 4 },
          ],
        },
      ],
    });

    assert.deepEqual(simplified, {
      logic: "and",
      conditions: [
        { field: "roe", operator: ">=", value: 15 },
        {
          logic: "or",
          conditions: [
            { field: "pe", operator: "<=", value: 30 },
            { field: "pb", operator: "<=", value: 4 },
          ],
        },
      ],
    });
  });

  it("结合律：多层同逻辑嵌套被压平", () => {
    const simplified = simplifyRule({
      logic: "and",
      conditions: [
        { field: "a", operator: ">", value: 1 },
        {
          logic: "and",
          conditions: [
            { field: "b", operator: ">", value: 2 },
            { logic: "and", conditions: [{ field: "c", operator: ">", value: 3 }] },
          ],
        },
      ],
    });

    assert.deepEqual(
      simplified?.conditions.map((node) => ("field" in node ? node.field : "group")),
      ["a", "b", "c"],
    );
  });

  it("OR 同样压平，但不会和 AND 混在一起", () => {
    const simplified = simplifyRule({
      logic: "or",
      conditions: [
        { field: "a", operator: ">", value: 1 },
        { logic: "or", conditions: [{ field: "b", operator: ">", value: 2 }] },
      ],
    });

    assert.equal(simplified?.logic, "or");
    assert.deepEqual(
      simplified?.conditions.map((node) => ("field" in node ? node.field : "group")),
      ["a", "b"],
    );
  });

  it("绝不合并 NOT —— NOT(NOT(x)) 等于 x，但不等于 NOT(x)", () => {
    const inner = { logic: "not" as const, conditions: [{ field: "pe", operator: ">", value: 50 }] };
    const simplified = simplifyRule({ logic: "not", conditions: [inner] });

    assert.deepEqual(simplified, { logic: "not", conditions: [inner] });
    // 关键：没有被拍成 NOT(pe > 50) 那种「少一层」的错误结构
    assert.equal(simplified?.conditions.length, 1);
    assert.ok(isGroupNode(simplified!.conditions[0]));
    assert.equal((simplified!.conditions[0] as { logic: string }).logic, "not");
  });

  it("AND 里夹一个 NOT 子分组时，NOT 原样保留", () => {
    const simplified = simplifyRule({
      logic: "and",
      conditions: [
        { field: "roe", operator: ">=", value: 15 },
        { logic: "not", conditions: [{ field: "pe", operator: ">", value: 50 }] },
      ],
    });

    assert.equal(simplified?.conditions.length, 2);
    assert.ok(isGroupNode(simplified!.conditions[1]));
  });

  it("不修改输入对象（纯函数）", () => {
    const original: ScreeningGroupNode = {
      logic: "and",
      conditions: [{ logic: "and", conditions: [{ field: "roe", operator: ">=", value: 15 }] }],
    };
    const copy = JSON.parse(JSON.stringify(original));

    simplifyRule(original);

    assert.deepEqual(original, copy);
  });

  it("null 进 null 出", () => {
    assert.equal(simplifyRule(null), null);
  });

  it("简化后展示变清爽：示例句从「两层嵌套」变成「一层」", () => {
    // 这句就是页面上的第一条示例，mock 解析器实际给出的结构
    const parsed: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        { logic: "and", conditions: [{ field: "roe", operator: ">=", value: 15 }] },
        {
          logic: "or",
          conditions: [
            { field: "pe", operator: "<=", value: 30 },
            { field: "pb", operator: "<=", value: 4 },
          ],
        },
      ],
    };

    const before = describeRule(parsed, FIELDS)!;
    const after = describeRule(simplifyRule(parsed), FIELDS)!;

    // 简化前多出一层只含一条条件的「全部满足」
    assert.equal(before.rows.filter((row) => row.isGroup).length, 2);
    assert.equal(after.rows.filter((row) => row.isGroup).length, 1);
    assert.deepEqual(
      after.rows.map((row) => row.label),
      ["净资产收益率", "任意一条满足", "市盈率", "市净率"],
    );
  });
});

/* ============================================================ 条件卡片 */

describe("conditionGroups", () => {
  it("扁平 AND 规则按字段分类归成卡片，顺序是 财务 → 估值 → 技术", () => {
    const groups = conditionGroups(describeRule(MIXED_RULE, FIELDS));

    assert.ok(groups);
    assert.deepEqual(
      groups.map((group) => group.label),
      ["财务", "估值", "技术"],
    );
  });

  it("同一分类下的多条条件合进同一张卡片", () => {
    const groups = conditionGroups(
      describeRule(
        {
          logic: "and",
          conditions: [
            { field: "pe", operator: "<", value: 30 },
            { field: "pb", operator: "<", value: 3 },
          ],
        },
        FIELDS,
      ),
    );

    assert.ok(groups);
    assert.equal(groups.length, 1);
    assert.equal(groups[0].label, "估值");
    assert.equal(groups[0].rows.length, 2);
  });

  it("卡片顺序固定为 CATEGORY_ORDER，不随规则书写顺序变", () => {
    const groups = conditionGroups(
      describeRule(
        {
          logic: "and",
          conditions: [
            { field: "ma20", operator: ">", value: 10 },
            { field: "roe", operator: ">=", value: 15 },
            { field: "pe", operator: "<", value: 30 },
          ],
        },
        FIELDS,
      ),
    );

    assert.ok(groups);
    assert.deepEqual(
      groups.map((group) => group.category),
      ["financial", "valuation", "technical"],
    );
  });

  it("OR 规则不分类 —— 摊平会把「或」读成「且」，等于篡改条件", () => {
    const groups = conditionGroups(
      describeRule(
        {
          logic: "or",
          conditions: [
            { field: "pe", operator: "<", value: 20 },
            { field: "pb", operator: "<", value: 2 },
          ],
        },
        FIELDS,
      ),
    );

    assert.equal(groups, null);
  });

  it("含嵌套的规则不分类，交给缩进表格", () => {
    const groups = conditionGroups(
      describeRule(
        {
          logic: "and",
          conditions: [
            { field: "roe", operator: ">=", value: 15 },
            {
              logic: "or",
              conditions: [
                { field: "pe", operator: "<", value: 30 },
                { field: "pb", operator: "<", value: 3 },
              ],
            },
          ],
        },
        FIELDS,
      ),
    );

    assert.equal(groups, null);
  });

  it("含 NOT 的规则不分类", () => {
    const groups = conditionGroups(
      describeRule(
        { logic: "and", conditions: [{ logic: "not", conditions: [{ field: "pe", operator: ">", value: 50 }] }] },
        FIELDS,
      ),
    );

    assert.equal(groups, null);
  });

  it("未登记字段归到「其他条件」并排在最后", () => {
    const groups = conditionGroups(
      describeRule(
        {
          logic: "and",
          conditions: [
            { field: "mystery", operator: ">", value: 1 },
            { field: "roe", operator: ">=", value: 15 },
          ],
        },
        FIELDS,
      ),
    );

    assert.ok(groups);
    assert.deepEqual(
      groups.map((group) => group.label),
      ["财务", UNCATEGORIZED_LABEL],
    );
    assert.equal(groups[1].category, null);
  });

  it("described 为 null 时返回 null", () => {
    assert.equal(conditionGroups(null), null);
  });

  it("空规则返回 null", () => {
    assert.equal(conditionGroups(describeRule({ logic: "and", conditions: [] }, FIELDS)), null);
  });

  it("每个分类都有中文名，没有遗漏", () => {
    for (const category of CATEGORY_ORDER) {
      assert.ok(CATEGORY_LABELS[category], category);
    }
    assert.equal(Object.keys(CATEGORY_LABELS).length, CATEGORY_ORDER.length);
  });
});

/* ============================================================ 结果表 */

describe("buildResultTable", () => {
  it("列就是规则里的叶子条件，顺序即规则书写顺序", () => {
    const table = buildResultTable(
      [stock("贵州茅台", "600519.SH", { passed: true, actuals: [18.2, 24.1, null] })],
      FIELDS,
    );

    // 后端的 `ROE >= 15%` 在这里被统一成 `≥`：
    // 表头必须和上面「AI 理解的筛选条件」用同一套写法
    assert.deepEqual(
      table.columns.map((column) => column.label),
      ["ROE ≥ 15%", "PE < 30倍", "MA20 > MA60"],
    );
    assert.deepEqual(
      table.columns.map((column) => column.field),
      ["roe", "pe", "ma20"],
    );
  });

  it("单元格里是格式化后的实际值 + 是否通过，前端不重算", () => {
    const table = buildResultTable(
      [stock("贵州茅台", "600519.SH", { passed: true, actuals: [18.2, 24.1, null] })],
      FIELDS,
    );

    const [row] = table.rows;
    assert.equal(row.name, "贵州茅台");
    // 2 位小数 + 字段自己的单位（roe → %、pe → 倍、ma20 → 元）
    assert.deepEqual(
      row.cells.map((cell) => [cell.text, cell.passed]),
      [
        ["18.20%", true],
        ["24.10倍", true],
        [NO_DATA_TEXT, true],
      ],
    );
  });

  it("单元格保留后端原始值，供排序使用（不是格式化后的文本）", () => {
    const table = buildResultTable(
      [stock("贵州茅台", "600519.SH", { passed: true, actuals: [18.234, 24.1, null] })],
      FIELDS,
    );

    const [row] = table.rows;
    // 展示被格式化成 2 位，但 value 仍是原始数 —— 否则排序会变成按字符串比
    assert.equal(row.cells[0].text, "18.23%");
    assert.equal(row.cells[0].value, 18.234);
    assert.equal(row.cells[2].value, null);
  });

  it("actual 为 null 时是「无数据」且标记 missing，不是 0", () => {
    const table = buildResultTable(
      [stock("某公司", "000001.SZ", { passed: false, actuals: [null, null, null] })],
      FIELDS,
    );

    for (const cell of table.rows[0].cells) {
      assert.equal(cell.text, NO_DATA_TEXT);
      assert.equal(cell.missing, true);
    }
  });

  it("「无数据」文案与 formatActual(null) 是同一个字符串，不会两处漂移", () => {
    assert.equal(formatActual(null), NO_DATA_TEXT);
  });

  it("passed 直接取自后端，不由前端根据单元格重算", () => {
    // 单元格全通过，但后端说这只没入选
    // （真实场景：规则里带 NOT 或 OR 分支时，叶子全绿也可能整体不成立）
    const table = buildResultTable(
      [stock("某公司", "600001.SH", { passed: false, cellPassed: true, actuals: [20, 10, 5] })],
      FIELDS,
    );

    assert.equal(table.rows[0].passed, false);
    assert.ok(table.rows[0].cells.every((cell) => cell.passed));
  });

  it("多只标的共用同一组列", () => {
    const table = buildResultTable(
      [
        stock("贵州茅台", "600519.SH", { passed: true, actuals: [18.2, 24.1, 10] }),
        stock("五粮液", "000858.SZ", { passed: true, actuals: [16.4, 18.3, 11] }),
      ],
      FIELDS,
    );

    assert.equal(table.columns.length, 3);
    assert.equal(table.rows.length, 2);
    assert.ok(table.rows.every((row) => row.cells.length === 3));
  });

  it("标的的条件路径与列不一致时按「无数据」处理，不假装通过", () => {
    const partial: ScreeningStockEvaluation = {
      ...stock("缺条件", "600002.SH", { passed: true, actuals: [1, 2, 3] }),
      conditions: [
        {
          path: "$[0]",
          field: "roe",
          label: "ROE >= 15%",
          operator: ">=",
          expected: 15,
          actual: 18,
          passed: true,
        },
      ],
    };

    const table = buildResultTable(
      [
        stock("完整", "600519.SH", { passed: true, actuals: [18.2, 24.1, 10] }),
        partial,
      ],
      FIELDS,
    );

    const row = table.rows[1];
    assert.equal(row.cells[0].text, "18.00%");
    assert.equal(row.cells[1].text, NO_DATA_TEXT);
    assert.equal(row.cells[1].passed, false);
    assert.equal(row.cells[1].missing, true);
  });

  it("空列表给出空表而不是崩掉", () => {
    const table = buildResultTable([], FIELDS);
    assert.deepEqual(table.columns, []);
    assert.deepEqual(table.rows, []);
  });

  it("matchedTable 只取命中的标的", () => {
    const table = matchedTable(
      runResult({
        matched_count: 1,
        matched_stocks: [
          stock("贵州茅台", "600519.SH", { passed: true, actuals: [18.2, 24.1, 10] }),
        ],
        failed_stocks: [stock("五粮液", "000858.SZ", { passed: false, actuals: [1, 2, 3] })],
      }),
      FIELDS,
    );

    assert.equal(table.rows.length, 1);
    assert.equal(table.rows[0].name, "贵州茅台");
  });
});

/* ============================================================ 数值展示格式 */

describe("formatMetricText", () => {
  it("百分比字段：保留 2 位小数并带上字段声明的 %", () => {
    assert.equal(formatMetricText(7.6019, "%"), "7.60%");
    assert.equal(formatMetricText(35.0013, "%"), "35.00%");
    assert.equal(formatMetricText(-2.3456, "%"), "-2.35%");
  });

  it("压掉浮点尾巴：13.120500000000002 → 13.12", () => {
    assert.equal(formatMetricText(13.120500000000002, ""), "13.12");
  });

  it("整数与短小数也补齐 2 位，列里数位对齐", () => {
    assert.equal(formatMetricText(2.3, ""), "2.30");
    assert.equal(formatMetricText(2.301, ""), "2.30");
    assert.equal(formatMetricText(3, "%"), "3.00%");
    assert.equal(formatMetricText(0, "%"), "0.00%");
  });

  it("单位只来自字段声明：没有单位就什么都不加，不会硬塞一个 %", () => {
    // 量比没有单位
    assert.equal(formatMetricText(2.301, ""), "2.30");
    // 市盈率是「倍」
    assert.equal(formatMetricText(24.1, "倍"), "24.10倍");
    // MA 是「元」
    assert.equal(formatMetricText(12.345, "元"), "12.35元");
  });

  it("null / undefined / NaN / Infinity 一律落到「无数据」，不泄漏到界面", () => {
    assert.equal(formatMetricText(null, "%"), NO_DATA_TEXT);
    assert.equal(formatMetricText(undefined, "%"), NO_DATA_TEXT);
    assert.equal(formatMetricText(Number.NaN, "%"), NO_DATA_TEXT);
    assert.equal(formatMetricText(Number.POSITIVE_INFINITY, "%"), NO_DATA_TEXT);
    assert.equal(formatMetricText(Number.NEGATIVE_INFINITY, "%"), NO_DATA_TEXT);
  });

  it("字符串取值（趋势 / 交叉事件）沿用既有枚举文案，不追加单位", () => {
    assert.equal(formatMetricText("rising", "%"), formatActual("rising"));
    assert.equal(formatMetricText("none", "元"), formatActual("none"));
    // 未知字符串原样带出，不静默变成「无数据」
    assert.equal(formatMetricText("something_else", "%"), "something_else");
  });

  it("**回归**：展示被四舍五入，但条件判断用的仍是后端原始值", () => {
    // 2.9996 与 3.0004 都显示成 3.00%，但一个是「不满足 > 3」、一个是「满足」——
    // 说明比较走的是原始 numeric value，不是这个格式化后的字符串
    const below = stock("差一点", "600001.SH", {
      passed: false,
      cellPassed: false,
      actuals: [2.9996, 3.0004, 1],
    });
    const above = stock("刚够", "600002.SH", {
      passed: true,
      cellPassed: true,
      actuals: [3.0004, 2.9996, 1],
    });

    const table = buildResultTable([below, above], FIELDS);

    assert.equal(table.rows[0].cells[0].text, "3.00%");
    assert.equal(table.rows[1].cells[0].text, "3.00%");
    assert.equal(table.rows[0].cells[0].passed, false);
    assert.equal(table.rows[1].cells[0].passed, true);
    // 原始值原样留着
    assert.equal(table.rows[0].cells[0].value, 2.9996);
  });
});

/* ============================================================ 结果表排序 */

/** 三只标的，第一列数值 3 / 1 / 2（第三只的第一列缺失）。 */
function tableForSort(): ResultTable {
  return buildResultTable(
    [
      stock("甲", "600001.SH", { passed: true, actuals: [3, 1, 9] }),
      stock("乙", "600002.SH", { passed: true, actuals: [1, 3, 8] }),
      stock("丙", "600003.SH", { passed: true, actuals: [2, 2, 7] }),
      stock("丁", "600004.SH", { passed: true, actuals: [null, null, null] }),
    ],
    FIELDS,
  );
}

describe("nextSort", () => {
  it("点同一列：高→低 → 低→高 → 恢复默认", () => {
    const path = "$[0]";

    const first = nextSort(null, path);
    assert.deepEqual(first, { path, direction: "desc" });

    const second = nextSort(first, path);
    assert.deepEqual(second, { path, direction: "asc" });

    assert.equal(nextSort(second, path), null);
    // 再点一次又从头开始
    assert.deepEqual(nextSort(null, path), { path, direction: "desc" });
  });

  it("换一列从「高→低」重新开始，不继承上一列的方向", () => {
    const current = nextSort(nextSort(null, "$[0]"), "$[0]"); // $[0] 升序
    assert.deepEqual(current, { path: "$[0]", direction: "asc" });

    assert.deepEqual(nextSort(current, "$[1]"), { path: "$[1]", direction: "desc" });
  });
});

describe("sortResultTable", () => {
  const column = "$[0]";

  it("第一次是「高→低」，再次是「低→高」", () => {
    const table = tableForSort();

    const desc = sortResultTable(table, { path: column, direction: "desc" });
    assert.deepEqual(
      desc.rows.map((row) => row.name),
      ["甲", "丙", "乙", "丁"],
    );

    const asc = sortResultTable(table, { path: column, direction: "asc" });
    assert.deepEqual(
      asc.rows.map((row) => row.name),
      ["乙", "丙", "甲", "丁"],
    );

    // 取消排序 → 回到后端给的默认顺序
    assert.deepEqual(
      sortResultTable(table, null).rows.map((row) => row.name),
      ["甲", "乙", "丙", "丁"],
    );
  });

  it("缺失值恒定排在最后，与方向无关（它既不是最大也不是最小）", () => {
    const table = tableForSort();

    for (const direction of ["desc", "asc"] as const) {
      const sorted = sortResultTable(table, { path: column, direction });
      assert.equal(sorted.rows.at(-1)?.name, "丁", direction);
    }
  });

  it("相等时保留后端给的相对顺序（稳定排序）", () => {
    const table = buildResultTable(
      [
        stock("甲", "600001.SH", { passed: true, actuals: [2, 1, 1] }),
        stock("乙", "600002.SH", { passed: true, actuals: [2, 2, 2] }),
        stock("丙", "600003.SH", { passed: true, actuals: [2, 3, 3] }),
      ],
      FIELDS,
    );

    const sorted = sortResultTable(table, { path: column, direction: "desc" });
    assert.deepEqual(
      sorted.rows.map((row) => row.name),
      ["甲", "乙", "丙"],
    );
  });

  it("只重排行，不改行数、不改任何判断、不改列", () => {
    const table = tableForSort();
    const before = table.rows.map((row) => [row.ts_code, row.passed, row.cells.map((c) => c.passed)]);

    const sorted = sortResultTable(table, { path: column, direction: "desc" });

    assert.equal(sorted.rows.length, table.rows.length);
    assert.deepEqual(sorted.columns, table.columns);
    const after = sorted.rows
      .map((row) => [row.ts_code, row.passed, row.cells.map((c) => c.passed)])
      .sort((left, right) => String(left[0]).localeCompare(String(right[0])));
    assert.deepEqual(after, [...before].sort((l, r) => String(l[0]).localeCompare(String(r[0]))));
  });

  it("按原始数值排，不是按格式化后的字符串排", () => {
    // 文本是 "9.00%" / "10.00%"：按字符串比会得到 10 < 9，按数值比才对
    const table = buildResultTable(
      [
        stock("小", "600001.SH", { passed: true, actuals: [9, 1, 1] }),
        stock("大", "600002.SH", { passed: true, actuals: [10, 2, 2] }),
      ],
      FIELDS,
    );

    const sorted = sortResultTable(table, { path: column, direction: "desc" });
    assert.deepEqual(
      sorted.rows.map((row) => row.name),
      ["大", "小"],
    );
  });

  it("列已经不在表里时原样返回默认顺序", () => {
    const table = tableForSort();
    const sorted = sortResultTable(table, { path: "$[99]", direction: "desc" });
    assert.deepEqual(
      sorted.rows.map((row) => row.name),
      ["甲", "乙", "丙", "丁"],
    );
  });

  it("不改动传入的表（返回新对象）", () => {
    const table = tableForSort();
    const original = table.rows.map((row) => row.name);

    sortResultTable(table, { path: column, direction: "desc" });

    assert.deepEqual(
      table.rows.map((row) => row.name),
      original,
    );
  });
});

describe("sortableColumnPaths", () => {
  /** 第三列是状态列（趋势，`actual` 是字符串）—— 用来验证它排不了。 */
  function withTrend(
    name: string,
    tsCode: string,
    actuals: (number | string | null)[],
  ): ScreeningStockEvaluation {
    const base = stock(name, tsCode, { passed: true, actuals: [null, null, null] });
    return {
      ...base,
      conditions: [
        { path: "$[0]", field: "roe", label: "ROE >= 15%", operator: ">=", expected: 15, actual: actuals[0], passed: true },
        { path: "$[1]", field: "pe", label: "PE < 30倍", operator: "<", expected: 30, actual: actuals[1], passed: true },
        { path: "$[2]", field: "ma20_trend", label: "MA20 趋势 = 上升", operator: "=", expected: "rising", actual: actuals[2], passed: true },
      ],
    };
  }

  it("拿到过数值的列可排；状态 / 枚举列不可排", () => {
    const table = buildResultTable(
      [withTrend("甲", "600001.SH", [3, 1, "rising"]), withTrend("乙", "600002.SH", [null, null, "none"])],
      FIELDS,
    );

    const sortable = sortableColumnPaths(table);

    assert.ok(sortable.has("$[0]"));
    assert.ok(sortable.has("$[1]"));
    // 第三列只有字符串取值（趋势），排不了
    assert.ok(!sortable.has("$[2]"));
  });

  it("一整列都没有数值时也不可排", () => {
    const table = buildResultTable(
      [stock("甲", "600001.SH", { passed: true, actuals: [null, 1, 9] })],
      FIELDS,
    );

    const sortable = sortableColumnPaths(table);

    assert.ok(!sortable.has("$[0]"));
    assert.ok(sortable.has("$[1]"));
  });

  it("空表的可排集合是空的", () => {
    assert.equal(sortableColumnPaths(buildResultTable([], FIELDS)).size, 0);
  });
});

/* ============================================================ 结果状态 */

describe("describeResultState", () => {
  it("有命中时报告数量", () => {
    const state = describeResultState(runResult({ matched_count: 2 }));

    assert.equal(state.kind, "ok");
    assert.match(state.title, /2 只/);
    assert.equal(state.partial, false);
    assert.equal(state.partialNote, null);
  });

  it("0 命中且确实判断过 → empty，提示可以放宽条件", () => {
    const state = describeResultState(
      runResult({ universe_size: 56, evaluated_count: 56, matched_count: 0 }),
    );

    assert.equal(state.kind, "empty");
    assert.match(state.title, /没有找到/);
    assert.match(state.hint, /放宽|去掉/);
  });

  it("一只都没进过判断 → degraded，而不是「没有符合条件」", () => {
    // 这是数据问题。此时告诉用户「放宽条件」是误导 —— 放宽也没用。
    const state = describeResultState(
      runResult({
        universe_size: 56,
        evaluated_count: 0,
        skipped_count: 0,
        data_unavailable_count: 56,
        matched_count: 0,
      }),
    );

    assert.equal(state.kind, "degraded");
    assert.notEqual(state.kind, "empty");
    assert.doesNotMatch(state.title, /没有找到/);
    assert.match(state.hint, /稍后|股票池/);
  });

  it("标的都在、但这次条件要的指标全缺 → 仍然是 degraded，且不劝人放宽阈值", () => {
    // 真实场景：`MA60 > 0` 打在 30 根 K 线的股票池上，
    // 5 只标的全部 insufficient、evaluated = 0。
    // 一条条件都没被真正比较过 —— 说起来是「没有结果」，
    // 但原因和「条件太严」正好相反：放宽阈值没用，换条件才有用。
    const state = describeResultState(
      runResult({
        universe_size: 56,
        evaluated_count: 0,
        skipped_count: 5,
        data_unavailable_count: 51,
        matched_count: 0,
      }),
    );

    assert.equal(state.kind, "degraded");
    assert.notEqual(state.kind, "empty");
    assert.doesNotMatch(state.title, /没有找到符合当前条件/);
    assert.doesNotMatch(state.hint, /放宽/);
    assert.match(state.title, /指标数据不完整/);
    assert.doesNotMatch(state.title + state.hint, /未参与比较|没有真正参与比较|没有标的能参与/);
    assert.match(state.hint, /不等于它们不符合条件/);
    // 该改条件，不该劝人重试
    assert.equal(state.nextStep, "edit");
  });

  it("evaluated = 0 的三种成因给出不同的文案与下一步", () => {
    const emptyPool = describeResultState(
      runResult({ universe_size: 0, evaluated_count: 0, data_unavailable_count: 0, matched_count: 0 }),
    );
    const noIndicators = describeResultState(
      runResult({ universe_size: 56, evaluated_count: 0, skipped_count: 5, matched_count: 0 }),
    );
    const noData = describeResultState(
      runResult({ universe_size: 56, evaluated_count: 0, skipped_count: 0, data_unavailable_count: 56, matched_count: 0 }),
    );

    const titles = new Set([emptyPool.title, noIndicators.title, noData.title]);
    assert.equal(titles.size, 3, "三种成因不能共用同一句话");
    assert.equal(emptyPool.nextStep, null);
    assert.equal(noIndicators.nextStep, "edit");
    assert.equal(noData.nextStep, "retry");
  });

  it("数据全挂优先于 0 命中 —— 原因只可能是数据，不是条件太严", () => {
    const degraded = describeResultState(
      runResult({ universe_size: 10, evaluated_count: 0, data_unavailable_count: 10, matched_count: 0 }),
    );
    const empty = describeResultState(
      runResult({ universe_size: 10, evaluated_count: 10, data_unavailable_count: 0, matched_count: 0 }),
    );

    assert.notEqual(degraded.title, empty.title);
    assert.notEqual(degraded.hint, empty.hint);
  });

  it("股票池为空时给出的是数据装载问题，不是数据源问题", () => {
    const state = describeResultState(
      runResult({ universe_size: 0, evaluated_count: 0, data_unavailable_count: 0, matched_count: 0 }),
    );

    assert.equal(state.kind, "degraded");
    assert.match(state.hint, /装载/);
    assert.doesNotMatch(state.hint, /稍后重试/);
    assert.doesNotMatch(state.title, /没有找到/);
  });

  it("有命中但有标的没参与判断 → partial + 明确说明", () => {
    const state = describeResultState(
      runResult({ matched_count: 2, evaluated_count: 5, data_unavailable_count: 51 }),
    );

    assert.equal(state.kind, "ok");
    assert.equal(state.partial, true);
    assert.ok(state.partialNote);
    assert.match(state.partialNote!, /51 只/);
    assert.match(state.partialNote!, /未参与判断/);
  });

  it("「数据不足」与「数据不可用」用不同的措辞，不合并成一句「部分数据缺失」", () => {
    const state = describeResultState(
      runResult({ matched_count: 1, evaluated_count: 4, skipped_count: 2, data_unavailable_count: 50 }),
    );

    assert.ok(state.partialNote);
    assert.match(state.partialNote!, /缺少本次筛选所需的部分指标/);
    assert.match(state.partialNote!, /历史行情不足或数据缺失/);
    assert.match(state.partialNote!, /不代表已确认这些股票不符合条件/);
    assert.match(state.partialNote!, /未参与判断/);
  });

  it("0 命中但只是部分数据缺失时，仍然说「没有符合条件」并附上覆盖范围", () => {
    const state = describeResultState(
      runResult({ evaluated_count: 5, matched_count: 0, data_unavailable_count: 51 }),
    );

    assert.equal(state.kind, "empty");
    assert.equal(state.partial, true);
    assert.ok(state.partialNote);
  });

  it("全部标的都评价过时不出现 partial 提示", () => {
    const state = describeResultState(
      runResult({ universe_size: 10, evaluated_count: 10, matched_count: 3 }),
    );

    assert.equal(state.partial, false);
    assert.equal(state.partialNote, null);
  });

  it("evaluated=0 但 OR/NOT 已产生匹配时展示匹配结果及缺失说明", () => {
    const state = describeResultState(runResult({
      universe_size: 2, evaluated_count: 0, skipped_count: 2,
      matched_count: 1, returned_count: 1,
    }));
    assert.equal(state.kind, "ok");
    assert.match(state.title, /找到 1 只/);
    assert.equal(state.nextStep, null);
    assert.equal(state.partial, true);
    assert.match(state.partialNote!, /有 2 只/);
    assert.doesNotMatch(state.title + state.hint, /没有标的能参与|没有真正参与比较/);
  });

  it("部分条件可比较但无完整指标和匹配时，不推断完全未参与比较", () => {
    const state = describeResultState(runResult({
      universe_size: 1, evaluated_count: 0, skipped_count: 1, matched_count: 0,
    }));
    assert.equal(state.kind, "degraded");
    assert.equal(state.title, "本次筛选指标数据不完整");
    assert.match(state.hint, /各有部分所需指标缺失/);
    assert.doesNotMatch(state.hint, /没有真正参与比较|指标都算不出来/);
  });
});

describe("insufficientStocks / DATA_STATUS_LABELS", () => {
  const insufficient = stock("数据不足公司", "600003.SH", { passed: false, actuals: [1, null, 2] }, "insufficient");
  const ok = stock("正常公司", "600519.SH", { passed: true, actuals: [18, 24, 10] });
  const failedByCondition = stock("不符合条件", "000858.SZ", { passed: false, actuals: [1, 2, 3] });

  it("只挑出 data_status=insufficient 的标的", () => {
    const picked = insufficientStocks(
      runResult({ failed_stocks: [insufficient, failedByCondition, ok] }),
    );

    assert.deepEqual(
      picked.map((item) => item.name),
      ["数据不足公司"],
    );
  });

  it("匹配与未匹配名单中的指标缺失标的均被收集，重复标的不重复计数", () => {
    for (const logic of ["or", "not"] as const) {
      const matched = { ...insufficient, passed: true };
      const picked = insufficientStocks(runResult({
        normalized_rule: { logic, conditions: [MIXED_RULE.conditions[2]] },
        matched_stocks: [matched, matched, ok],
        failed_stocks: [insufficient, failedByCondition],
      }));
      assert.deepEqual(picked, [matched]);
    }
  });

  it("「数据不足」与「数据不可用」文案不同", () => {
    assert.notEqual(DATA_STATUS_LABELS.insufficient, DATA_STATUS_LABELS.unavailable);
    assert.equal(DATA_STATUS_LABELS.insufficient, "数据不足");
    assert.equal(DATA_STATUS_LABELS.unavailable, "数据不可用");
  });
});

describe("数据覆盖完整性依据汇总计数", () => {
  it("返回名单为空不代表完整：支持 include_failed=false 及 limit 截断", () => {
    const result = runResult({
      universe_size: 3, evaluated_count: 1, skipped_count: 2,
      returned_count: 0, matched_stocks: [], failed_stocks: [],
    });
    assert.deepEqual(insufficientStocks(result), []);
    assert.equal(hasCompleteCoverage(result), false);
    assert.equal(describeResultState(result).partial, true);
    assert.match(describeResultState(result).partialNote!, /有 2 只/);
    assert.equal(hasCompleteCoverage(runResult({
      universe_size: 3, evaluated_count: 2, data_unavailable_count: 1,
      unavailable_stocks: [],
    })), false);
  });

  it("只有汇总计数表明指标齐全时才显示完整，空股票池不声称覆盖完整", () => {
    assert.equal(hasCompleteCoverage(runResult()), true);
    assert.equal(hasCompleteCoverage(runResult({ evaluated_count: 55 })), false);
    assert.equal(hasCompleteCoverage(runResult({ universe_size: 0, evaluated_count: 0 })), false);
  });
});

/* ============================================================ 逻辑说明 */

describe("logicHint", () => {
  it("没有子分组时只说顶层逻辑", () => {
    const flat = describeRule(MIXED_RULE, FIELDS);

    assert.equal(logicHint(flat), "需要同时满足全部条件。");
  });

  it("顶层是「或」时说「满足任意一条」", () => {
    const anyOf = describeRule(
      { logic: "or", conditions: [MIXED_RULE.conditions[0], MIXED_RULE.conditions[1]] },
      FIELDS,
    );

    assert.equal(logicHint(anyOf), "满足任意一条即入选。");
  });

  it("有子分组时不能只说「需要同时满足全部条件」——那会把「A 且（B 或 C）」读成「A 且 B 且 C」", () => {
    // 这就是页面上第一条示例（「找 ROE 高、估值合理的股票」）的真实结构
    const nested = describeRule(
      {
        logic: "and",
        conditions: [
          { field: "roe", operator: ">=", value: 15 },
          {
            logic: "or",
            conditions: [
              { field: "pe", operator: "<=", value: 30 },
              { field: "pb", operator: "<=", value: 4 },
            ],
          },
        ],
      },
      FIELDS,
    );

    const hint = logicHint(nested);
    assert.match(hint, /子分组按组内自己的逻辑判断/);
    assert.match(hint, /缩进/);
    assert.doesNotMatch(hint, /需要同时满足全部条件/);
    // 前面已经有一个加粗的「且」，这里不重复顶层逻辑
    assert.doesNotMatch(hint, /顶层/);
  });

  it("顶级是「或」但里面有分组时，同样交给子分组说明", () => {
    const nested = describeRule(
      {
        logic: "or",
        conditions: [
          { field: "roe", operator: ">=", value: 15 },
          { logic: "and", conditions: [MIXED_RULE.conditions[1], MIXED_RULE.conditions[2]] },
        ],
      },
      FIELDS,
    );

    assert.match(logicHint(nested), /子分组按组内自己的逻辑判断/);
  });

  it("没有条件可讲时返回空串", () => {
    assert.equal(logicHint(null), "");
  });
});

/* ============================================================ 下一步动作 */

describe("resultNextStep", () => {
  it("0 命中但确实比较过 → 改条件（这时重试一百次也是同样的结果）", () => {
    const state = describeResultState(runResult({ evaluated_count: 5, matched_count: 0 }));
    assert.equal(resultNextStep(state), "edit");
  });

  it("数据压根没取到 → 重试 / 换股票池（这时改条件没有用）", () => {
    const state = describeResultState(
      runResult({ universe_size: 56, evaluated_count: 0, data_unavailable_count: 56, matched_count: 0 }),
    );
    assert.equal(resultNextStep(state), "retry");
  });

  it("指标全缺 → 改条件（重试不会让历史数据变长）", () => {
    const state = describeResultState(
      runResult({ universe_size: 56, evaluated_count: 0, skipped_count: 5, matched_count: 0 }),
    );
    assert.equal(resultNextStep(state), "edit");
  });

  it("有命中时不突出任何一个动作", () => {
    assert.equal(resultNextStep(describeResultState(runResult({ matched_count: 2 }))), null);
  });

  it("股票池空时不突出任何一个动作（那是装载问题，用户按哪个都没用）", () => {
    const state = describeResultState(
      runResult({ universe_size: 0, evaluated_count: 0, matched_count: 0 }),
    );
    assert.equal(resultNextStep(state), null);
  });

  it("「该改条件」与「该重试」是相反的，不能靠 kind 混为一谈", () => {
    const empty = describeResultState(runResult({ evaluated_count: 5, matched_count: 0 }));
    const noData = describeResultState(
      runResult({ universe_size: 56, evaluated_count: 0, data_unavailable_count: 56, matched_count: 0 }),
    );

    assert.equal(empty.kind, "empty");
    assert.equal(noData.kind, "degraded");
    assert.notEqual(resultNextStep(empty), resultNextStep(noData));
  });
});

/* ============================================== 可编辑阈值（Phase 5.1） */

/**
 * 「哪条 AI 理解可以就地改阈值」这件事只有两个正确答案：
 *
 * - 能**确定**对应到单个数值叶子 → 开放；
 * - 其余一律只读，并说清原因。
 *
 * 猜错的后果不是「少个功能」，而是「用户改了一个数，跑的却是另一个条件」。
 * 所以这里的每一条断言都在守「宁可不开，也不要开错」。
 */
describe("assumptionEditorRows", () => {
  function interpretation(
    phrase: string,
    appliedAs: string,
    kind: "literal" | "assumption" = "assumption",
  ) {
    return {
      phrase,
      applied_as: appliedAs,
      note: "",
      kind,
      requires_confirmation: kind === "assumption",
    };
  }

  /** 页面上第一条示例「找 ROE 高、估值合理的股票」的真实 rule 与 interpretations。 */
  const NESTED_RULE: ScreeningGroupNode = {
    logic: "and",
    conditions: [
      { logic: "and", conditions: [{ field: "roe", operator: ">=", value: 15 }] },
      {
        logic: "or",
        conditions: [
          { field: "pe", operator: "<=", value: 30 },
          { field: "pb", operator: "<=", value: 4 },
        ],
      },
    ],
  };

  function rows(
    rule: ScreeningGroupNode | null,
    interpretations: ReturnType<typeof interpretation>[],
    options: { activeRule?: ScreeningGroupNode | null; editingEnabled?: boolean } = {},
  ) {
    return assumptionEditorRows({
      interpretations,
      activeRule: options.activeRule ?? rule,
      originalRule: rule,
      fields: FIELDS,
      editingEnabled: options.editingEnabled ?? true,
    });
  }

  const ROE_LEAF = "conditions[0].conditions[0]";

  it("单个数值叶子：可以就地改（并带上字段名、比较符、单位与当前值）", () => {
    const [row] = rows(NESTED_RULE, [interpretation("roe高", "净资产收益率 >= 15%")]);

    assert.equal(row.editable, true);
    assert.equal(row.reason, null);
    assert.equal(row.path, ROE_LEAF);
    assert.equal(row.fieldLabel, "净资产收益率");
    assert.equal(row.operatorText, "≥");
    assert.equal(row.unit, "%");
    assert.equal(row.valueText, "15");
    assert.equal(row.originalValueText, "15");
    assert.equal(row.edited, false);
  });

  it("输入框里显示的是「将要执行的值」，不是 AI 最初的值", () => {
    const edited = replaceLeaf(NESTED_RULE, ROE_LEAF, { value: 12 });
    assert.ok(edited);

    const [row] = rows(NESTED_RULE, [interpretation("roe高", "净资产收益率 >= 15%")], {
      activeRule: edited,
    });

    assert.equal(row.valueText, "12");
    assert.equal(row.originalValueText, "15");
    assert.equal(row.edited, true);
  });

  it("改过之后还能继续改 —— 匹配锚在原始树上，不锚在改后的树上", () => {
    const edited = replaceLeaf(NESTED_RULE, ROE_LEAF, { value: 12 });
    assert.ok(edited);

    const [again] = rows(NESTED_RULE, [interpretation("roe高", "净资产收益率 >= 15%")], {
      activeRule: edited,
    });

    assert.equal(again.editable, true);
    assert.equal(again.path, ROE_LEAF);
  });

  it("含「或」的分组（一条描述对应多个条件）：不开放", () => {
    const [row] = rows(NESTED_RULE, [
      interpretation("估值合理", "(市盈率 <= 30倍 或 市净率 <= 4倍)"),
    ]);

    assert.equal(row.editable, false);
    assert.match(row.reason ?? "", /包含多个筛选条件/);
    assert.equal(row.path, null);
  });

  it("没有对应条件的推断（market = CN）：不开放", () => {
    const [row] = rows(NESTED_RULE, [interpretation("A 股 / 沪深", "market = CN", "literal")]);

    assert.equal(row.editable, false);
    assert.match(row.reason ?? "", /包含多个筛选条件/);
  });

  it("「或」组里的叶子：即使能匹配上也不开放（改一个阈值会改变整组的意思）", () => {
    const leaves = rows(NESTED_RULE, [
      interpretation("roe高", "净资产收益率 >= 15%"),
      interpretation("pe 低于 30", "市盈率 <= 30倍", "literal"),
      interpretation("pb 低于 4", "市净率 <= 4倍", "literal"),
    ]);

    // 顶层都是 and 的那条照常开放
    assert.equal(leaves[0].editable, true);
    assert.equal(leaves[0].path, ROE_LEAF);

    // 位于 or 组里的两条只读
    assert.equal(leaves[1].editable, false);
    assert.match(leaves[1].reason ?? "", /或 \/ 非/);
    assert.equal(leaves[2].editable, false);
    assert.match(leaves[2].reason ?? "", /或 \/ 非/);
  });

  it("「非」组里的叶子：不开放", () => {
    const notRule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        { field: "roe", operator: ">=", value: 15 },
        { logic: "not", conditions: [{ field: "pb", operator: ">", value: 4 }] },
      ],
    };

    const [row] = rows(notRule, [interpretation("排除高市净率", "市净率 > 4倍")]);

    assert.equal(row.editable, false);
    assert.match(row.reason ?? "", /或 \/ 非/);
  });

  it("区间条件（between）：只读", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [{ field: "pe", operator: "between", value: [10, 20] }],
    };

    const [row] = rows(rule, [interpretation("pe 介于 10 到 20", "市盈率 介于 10 与 20 之间")]);

    assert.equal(row.editable, false);
    // 区间在页面上写作「10 ~ 20倍」、后端写作「介于 10 与 20 之间」，
    // 两边文案不同 → 严格相等匹配不上 → 落到通用原因。方向是安全的（只读）。
    assert.ok((row.reason ?? "").length > 0);
    assert.equal(row.path, null);
  });

  it("字段间比较（MA20 > MA60）：只读 —— 没有可以单独修改的数值", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [{ field: "ma20", operator: ">", value: { field_ref: "ma60" } }],
    };

    const [row] = rows(rule, [interpretation("ma20 高于 ma60", "MA20 > MA60")]);

    assert.equal(row.editable, false);
    assert.match(row.reason ?? "", /两个指标之间/);
  });

  it("枚举 / 状态取值：只读", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [{ field: "ma20_trend", operator: "=", value: "rising" }],
    };

    const [row] = rows(rule, [interpretation("趋势向上", "MA20 趋势 = rising")]);

    assert.equal(row.editable, false);
    // 页面上把枚举本地化成了「上升」，后端文案是 `rising` —— 两边不一致，
    // 匹配不上就只读。取值类条件本来也没有「一个数值」可改。
    assert.ok((row.reason ?? "").length > 0);
  });

  it("同一个条件只由一条描述负责（避免两行改同一个叶子）", () => {
    const leaves = rows(NESTED_RULE, [
      interpretation("roe高", "净资产收益率 >= 15%"),
      interpretation("roe 较高", "净资产收益率 >= 15%"),
    ]);

    assert.equal(leaves[0].editable, true);
    assert.equal(leaves[1].editable, false);
    assert.match(leaves[1].reason ?? "", /已经由上面那条/);
  });

  it("路径自检没通过时整体关闭，逐条不再重复给原因（全局已经说明）", () => {
    const leaves = rows(NESTED_RULE, [interpretation("roe高", "净资产收益率 >= 15%")], {
      editingEnabled: false,
    });

    assert.equal(leaves[0].editable, false);
    assert.equal(leaves[0].reason, null);
  });

  it("没有 interpretations 时返回空数组", () => {
    assert.deepEqual(rows(NESTED_RULE, []), []);
  });

  it("字段没登记时只读（不假装能改）", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [{ field: "unknown_field", operator: ">=", value: 10 }],
    };

    const [row] = rows(rule, [interpretation("未知字段", "unknown_field >= 10")]);

    assert.equal(row.editable, false);
    assert.match(row.reason ?? "", /不在当前支持的清单/);
  });

  it("字段当前不可执行时只读", () => {
    const fields = FIELDS.map((item) =>
      item.name === "roe" ? { ...item, executable: false, unsupported_reason: "暂不支持" } : item,
    );

    const [row] = assumptionEditorRows({
      interpretations: [interpretation("roe高", "净资产收益率 >= 15%")],
      activeRule: NESTED_RULE,
      originalRule: NESTED_RULE,
      fields,
    });

    assert.equal(row.editable, false);
    assert.match(row.reason ?? "", /还不能参与筛选/);
  });

  it("展示层不会改 rule —— 输入完全没被写过", () => {
    const snapshot = JSON.stringify(NESTED_RULE);

    rows(NESTED_RULE, [interpretation("roe高", "净资产收益率 >= 15%")]);

    assert.equal(JSON.stringify(NESTED_RULE), snapshot);
  });
});

/* ============================================================ 当日行情指标 */

/**
 * 涨跌幅 / 换手率 / 量比 是**普通数值字段** —— 它们不该有第二套规则：
 * 分组用同一个 `category`，就地改阈值走同一条 `assumptionEditorRows`，
 * 只读原因也来自同一张表。这一组测试就是在钉「没有特殊待遇」。
 */
describe("当日行情指标（涨跌幅 / 换手率 / 量比）", () => {
  const MARKET_FIELDS: ScreeningFieldDefinition[] = [
    ...FIELDS,
    field("change_pct", "涨跌幅", "market", "%"),
    field("turnover_rate", "换手率", "market", "%"),
    field("volume_ratio", "量比", "market", ""),
  ];

  const MARKET_RULE: ScreeningGroupNode = {
    logic: "and",
    conditions: [
      { field: "change_pct", operator: ">", value: 3 },
      { field: "turnover_rate", operator: ">", value: 5 },
      { field: "volume_ratio", operator: ">", value: 1.5 },
    ],
  };

  function interpretation(phrase: string, appliedAs: string) {
    return {
      phrase,
      applied_as: appliedAs,
      note: "",
      kind: "literal" as const,
      requires_confirmation: false,
    };
  }

  it("「行情」这个分组有中文名，并且在估值之后、技术之前", () => {
    assert.equal(CATEGORY_LABELS.market, "行情");

    const order = [...CATEGORY_ORDER];
    assert.ok(order.indexOf("market") > order.indexOf("valuation"));
    assert.ok(order.indexOf("market") < order.indexOf("technical"));
  });

  it("三个行情条件合成一张「行情」卡片", () => {
    const groups = conditionGroups(describeRule(MARKET_RULE, MARKET_FIELDS));

    assert.ok(groups);
    assert.deepEqual(
      groups.map((group) => group.category),
      ["market"],
    );
    assert.equal(groups[0].label, "行情");
    assert.equal(groups[0].rows.length, 3);
  });

  it("行情与财务 / 技术混用时各归各的卡片，顺序仍由 CATEGORY_ORDER 决定", () => {
    const groups = conditionGroups(
      describeRule(
        {
          logic: "and",
          conditions: [
            { field: "ma20", operator: ">", value: 10 },
            { field: "change_pct", operator: ">", value: 3 },
            { field: "roe", operator: ">=", value: 15 },
          ],
        },
        MARKET_FIELDS,
      ),
    );

    assert.ok(groups);
    assert.deepEqual(
      groups.map((group) => group.category),
      ["financial", "market", "technical"],
    );
  });

  it("行情条件可以像 ROE / PE 一样就地改阈值", () => {
    const rows = assumptionEditorRows({
      interpretations: [interpretation("涨跌幅超过 3%", "涨跌幅 > 3%")],
      activeRule: MARKET_RULE,
      originalRule: MARKET_RULE,
      fields: MARKET_FIELDS,
    });

    assert.equal(rows[0].editable, true);
    assert.equal(rows[0].path, "conditions[0]");
    assert.equal(rows[0].fieldName, "change_pct");
    assert.equal(rows[0].fieldLabel, "涨跌幅");
    assert.equal(rows[0].operatorText, ">");
    assert.equal(rows[0].unit, "%");
    assert.equal(rows[0].valueText, "3");
  });

  it("量比没有单位 —— 输入框旁边不该凭空多出一个单位", () => {
    const rows = assumptionEditorRows({
      interpretations: [interpretation("量比大于 1.5", "量比 > 1.5")],
      activeRule: MARKET_RULE,
      originalRule: MARKET_RULE,
      fields: MARKET_FIELDS,
    });

    assert.equal(rows[0].editable, true);
    assert.equal(rows[0].fieldLabel, "量比");
    assert.equal(rows[0].unit, "");
    assert.equal(rows[0].valueText, "1.5");
  });

  it("数值与单位拼成**一个记号**：百分比字段读成 `3%`，不能只剩一个 `%`", () => {
    const rows = assumptionEditorRows({
      interpretations: [interpretation("涨跌幅超过 3%", "涨跌幅 > 3%")],
      activeRule: MARKET_RULE,
      originalRule: MARKET_RULE,
      fields: MARKET_FIELDS,
    });

    assert.equal(interpretationValueText(rows[0]), "3%");
    assert.equal(interpretationRowText(rows[0]), "涨跌幅 > 3%");
  });

  it("**回归**：非百分比字段不会被追加 %（市盈率是 `30倍`、量比没有单位）", () => {
    // 曾经的展示把数字放进 <input>、把单位当兄弟节点单独渲染 ——
    // 页面的文本内容里就只剩一个孤零零的 `%`（输入框的值不算文本），
    // 看上去像是「涨跌幅 > %」。数值与单位必须一起构成文本。
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        { field: "pe", operator: "<", value: 30 },
        { field: "volume_ratio", operator: ">", value: 2 },
      ],
    };
    const rows = assumptionEditorRows({
      interpretations: [
        interpretation("市盈率低于 30 倍", "市盈率 < 30倍"),
        interpretation("量比大于 2", "量比 > 2"),
      ],
      activeRule: rule,
      originalRule: rule,
      fields: MARKET_FIELDS,
    });

    assert.equal(interpretationValueText(rows[0]), "30倍");
    assert.equal(interpretationRowText(rows[0]), "市盈率 < 30倍");
    assert.equal(interpretationValueText(rows[1]), "2");
    assert.equal(interpretationRowText(rows[1]), "量比 > 2");

    // 单位来自字段注册表，不是"所有数值都补一个 %"
    for (const row of rows) {
      assert.doesNotMatch(interpretationValueText(row), /%/);
    }
  });

  it("用户改过数值后，展示出来的文本同步变成新值", () => {
    const next = replaceLeaf(MARKET_RULE, "conditions[0]", { value: 5 });
    assert.ok(next);

    const rows = assumptionEditorRows({
      interpretations: [interpretation("涨跌幅超过 3%", "涨跌幅 > 3%")],
      activeRule: next,
      originalRule: MARKET_RULE,
      fields: MARKET_FIELDS,
    });

    assert.equal(interpretationValueText(rows[0]), "5%");
    assert.equal(interpretationRowText(rows[0]), "涨跌幅 > 5%");
  });

  it("改过之后输入框显示新值，原始值仍然留着做对照", () => {
    const next = replaceLeaf(MARKET_RULE, "conditions[0]", { value: 5 });
    assert.ok(next);

    const rows = assumptionEditorRows({
      interpretations: [interpretation("涨跌幅超过 3%", "涨跌幅 > 3%")],
      activeRule: next,
      originalRule: MARKET_RULE,
      fields: MARKET_FIELDS,
    });

    assert.equal(rows[0].valueText, "5");
    assert.equal(rows[0].originalValueText, "3");
    assert.equal(rows[0].edited, true);
  });

  it("行情条件同样遵守「或 / 非」里的只读规则", () => {
    const orRule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        { field: "change_pct", operator: ">", value: 3 },
        {
          logic: "or",
          conditions: [
            { field: "turnover_rate", operator: ">", value: 5 },
            { field: "volume_ratio", operator: ">", value: 1.5 },
          ],
        },
      ],
    };

    const rows = assumptionEditorRows({
      interpretations: [
        interpretation("涨跌幅超过 3%", "涨跌幅 > 3%"),
        interpretation("换手率超过 5%", "换手率 > 5%"),
      ],
      activeRule: orRule,
      originalRule: orRule,
      fields: MARKET_FIELDS,
    });

    assert.equal(rows[0].editable, true);
    assert.equal(rows[1].editable, false);
    assert.match(rows[1].reason ?? "", /或 \/ 非/);
  });
});

describe("「可以直接改数值」区的渲染结构", () => {
  /**
   * 这一层用**源码结构**做断言，因为这条约束本身是渲染结构而不是数值口径：
   * 「数值 + 单位」必须是页面上的文本，不能只活在 `<input>` 里。
   *
   * 为什么值得钉：`<input>` 的 `value` 不属于页面的文本内容 ——
   * 选中复制、读屏、任何按文本取值的检查都读不到它。曾经把数字放进 84px 的
   * 输入框、把 `%` 当兄弟节点单独渲染，于是「涨跌幅 > 3%」在文本层面变成
   * 「涨跌幅 > %」，一个孤零零的百分号挂在操作符后面。
   *
   * 处理办法是「默认纯文本 + 点击才变输入框」，所以这里断言两件事：
   * 默认渲染走的是文本记号，输入框只在编辑那一行时才出现。
   */
  const webRoot = path.resolve(import.meta.dirname, "..");
  const source = readFileSync(path.join(webRoot, "components/screening-builder.tsx"), "utf8");

  it("数值 + 单位以文本渲染（使用 interpretationValueText）", () => {
    assert.match(source, /interpretationValueText\(row\)/);
    assert.match(source, /styles\.interpretationValueText/);
  });

  it("输入框只在「正在编辑这一行」时才渲染", () => {
    assert.match(source, /editingKey === row\.key/);
    // 默认态是一个按钮（可聚焦、可键盘激活），点它才切换到输入框
    assert.match(source, /styles\.interpretationValue\b/);
    assert.match(source, /data-testid=\{`screening-assumption-value-\$\{row\.path\}`\}/);
  });

  it("编辑态里单位紧贴输入框（同一个记号，不是各自为政）", () => {
    assert.match(source, /styles\.interpretationValueToken/);
  });
});
