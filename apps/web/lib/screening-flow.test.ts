/**
 * 筛选工作流纯逻辑测试（Phase 3.2）。
 *
 * 这一段最需要被钉死的不是「能不能跑」，而是：
 *
 * > **解析与执行是两个明确步骤。**
 * > 解析成功之后不发出任何 `/screening/run` 请求；
 * > 只有用户点了「确认并执行」，并且规则仍然对应当前输入，才执行。
 *
 * 因此这里不渲染 React，而是用一个记录调用的假 fetch 驱动整条流程，
 * 直接断言「某个时刻到底发了几个请求、发的是哪个」——
 * 这类问题靠肉眼看页面是看不出来的。
 */

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type {
  ScreeningFieldDefinition,
  ScreeningGroupNode,
  ScreeningParseResult,
  ScreeningRunResult,
} from "@investbox/shared";

import { leafAtPath, replaceLeaf } from "./screening-path";
import {
  canRun,
  confirmAndRun,
  DEFAULT_UNIVERSE,
  describeParseError,
  describeRule,
  describeRunError,
  displayConditionLabel,
  flowStatusLabel,
  formatActual,
  initialFlowState,
  isBusy,
  needsConfirmation,
  operatorLabel,
  PARSE_MISS_MESSAGE,
  requestParse,
  resultSummaryLines,
  runRule,
  screeningFlowReducer,
  SELECTABLE_UNIVERSES,
  UNIVERSE_LABELS,
  UNIVERSE_SHORT_LABELS,
  type FetchLike,
  type ScreeningFlowAction,
  type ScreeningFlowState,
} from "./screening-flow";

const BASE_URL = "http://localhost:4000";

/* ------------------------------------------------------------------ 夹具 */

interface FakeResponse {
  status?: number;
  body: unknown;
}

type Handler = (body: Record<string, unknown>) => FakeResponse;

interface RecordedCall {
  path: string;
  body: Record<string, unknown>;
}

/** 假的 Node API：记录每一次调用，并按路径返回预置响应。 */
class FakeApi {
  readonly calls: RecordedCall[] = [];

  constructor(
    private readonly handlers: { parse?: Handler; run?: Handler } = {},
  ) {}

  get fetch(): FetchLike {
    return async (input, init) => {
      const path = new URL(String(input)).pathname;
      const raw = init?.body;
      const body = typeof raw === "string" ? (JSON.parse(raw) as Record<string, unknown>) : {};

      this.calls.push({ path, body });

      const handler =
        path === "/screening/parse"
          ? this.handlers.parse
          : path === "/screening/run"
            ? this.handlers.run
            : undefined;

      if (!handler) {
        throw new Error(`测试没有为 ${path} 准备响应`);
      }

      const { status = 200, body: payload } = handler(body);
      return new Response(JSON.stringify(payload), {
        status,
        headers: { "content-type": "application/json" },
      });
    };
  }

  callsTo(path: string): RecordedCall[] {
    return this.calls.filter((call) => call.path === path);
  }
}

const SAMPLE_RULE: ScreeningGroupNode = {
  logic: "and",
  conditions: [
    { field: "roe", operator: ">=", value: 15 },
    { field: "pe", operator: "<", value: 30 },
  ],
};

function parseOk(rule: ScreeningGroupNode | null = SAMPLE_RULE): ScreeningParseResult {
  return {
    text: "ROE大于15%，PE低于30",
    parser: "llm",
    recognized: rule !== null,
    needs_confirmation: false,
    rule,
    interpretations: [],
    warnings: [],
  };
}

function runResult(): ScreeningRunResult {
  return {
    universe: "a_share",
    capabilities: ["financial", "technical", "valuation"],
    universe_size: 56,
    evaluated_count: 5,
    skipped_count: 0,
    data_unavailable_count: 51,
    matched_count: 2,
    returned_count: 2,
    truncated: false,
    matched_stocks: [],
    failed_stocks: [],
    unavailable_stocks: [],
    rule_statistics: [],
    normalized_rule: SAMPLE_RULE,
    data_source: { kind: "derived", provider: "local-seed", is_live: false, message: "样本数据" },
  };
}

function apply(state: ScreeningFlowState, ...actions: ScreeningFlowAction[]): ScreeningFlowState {
  return actions.reduce(screeningFlowReducer, state);
}

/** 走一遍「改输入 → 点解析」，返回解析结束后的状态。 */
async function driveParse(api: FakeApi, text: string, from = initialFlowState) {
  const typed = apply(from, { type: "text_changed", text });
  const parsing = apply(typed, { type: "parse_started" });
  const outcome = await requestParse(api.fetch, text, { baseUrl: BASE_URL });

  if (outcome.kind === "ok") {
    return {
      outcome,
      state: apply(parsing, {
        type: "parse_succeeded",
        text: outcome.text,
        result: outcome.result,
      }),
    };
  }

  return {
    outcome,
    state: apply(parsing, {
      type: "parse_failed",
      text: outcome.text,
      title: outcome.title,
      detail: outcome.detail,
      code: outcome.code,
    }),
  };
}

/** 走一遍「确认并执行」。 */
async function driveConfirm(api: FakeApi, state: ScreeningFlowState) {
  const outcome = await confirmAndRun(api.fetch, state, {
    baseUrl: BASE_URL,
    universe: DEFAULT_UNIVERSE,
  });

  if (outcome.kind === "ok") {
    return { outcome, state: apply(state, { type: "run_succeeded", result: outcome.result }) };
  }
  if (outcome.kind === "error") {
    return {
      outcome,
      state: apply(state, {
        type: "run_failed",
        title: outcome.title,
        detail: outcome.detail,
        code: outcome.code,
        issues: outcome.issues,
      }),
    };
  }
  return { outcome, state };
}

const FIELDS: ScreeningFieldDefinition[] = [
  field("roe", "净资产收益率", "%", [">=", ">"]),
  field("pe", "市盈率", "倍", ["<"]),
  field("pb", "市净率", "倍", ["<"]),
  field("ma20", "MA20", "元", [">"]),
  field("ma60", "MA60", "元", [">"]),
  field("ma20_trend", "MA20 趋势", "", ["=", "rising"]),
  field("macd_signal", "MACD 交叉事件", "", ["="]),
  field("dividend_yield", "股息率", "%", [">="]),
  field("debt_ratio", "资产负债率", "%", ["<="]),
];

function field(
  name: string,
  label: string,
  unit: string,
  operators: string[],
): ScreeningFieldDefinition {
  return {
    name,
    label,
    category: "financial",
    kind: "numeric",
    unit,
    description: "",
    min_value: null,
    max_value: null,
    allowed_values: [],
    executable: true,
    unsupported_reason: "",
    operators,
  };
}

/* ============================================================ 状态机 */

describe("screeningFlowReducer", () => {
  it("初始状态是 idle，没有任何结果", () => {
    assert.equal(initialFlowState.status, "idle");
    assert.equal(initialFlowState.parseResult, null);
    assert.equal(initialFlowState.result, null);
    assert.equal(canRun(initialFlowState), false);
  });

  it("输入变化只是更新文本", () => {
    const next = apply(initialFlowState, { type: "text_changed", text: "ROE大于15" });

    assert.equal(next.text, "ROE大于15");
    assert.equal(next.status, "idle");
  });

  it("相同文本的变化不产生新对象", () => {
    const state = apply(initialFlowState, { type: "text_changed", text: "A" });
    assert.equal(apply(state, { type: "text_changed", text: "A" }), state);
  });

  it("解析中进入 parsing", () => {
    const state = apply(initialFlowState, { type: "parse_started" });
    assert.equal(state.status, "parsing");
    assert.equal(isBusy(state), true);
  });

  it("解析成功后进入待确认", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "T" },
      { type: "parse_started" },
      { type: "parse_succeeded", text: "T", result: parseOk() },
    );

    assert.equal(state.status, "needs_confirmation");
    assert.equal(state.parseResult?.parser, "llm");
    assert.equal(needsConfirmation(state), true);
    assert.equal(canRun(state), true);
  });

  it("过期的解析成功响应被丢弃", () => {
    // 用户点了「解析」，还没等回复就把输入改成了别的内容
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_started" },
      { type: "text_changed", text: "B" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    assert.equal(state.parseResult, null);
    assert.equal(state.status, "idle");
    assert.equal(canRun(state), false);
  });

  it("过期的解析失败响应被丢弃", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_started" },
      { type: "text_changed", text: "B" },
      { type: "parse_failed", text: "A", title: "解析失败", detail: "", code: null },
    );

    assert.equal(state.status, "idle");
    assert.equal(state.error, null);
  });

  it("解析失败进入 error 并保留错误码", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "T" },
      { type: "parse_started" },
      {
        type: "parse_failed",
        text: "T",
        title: "这句话里有模糊表述，但没有给出具体数值。请补上一个数字再试一次。",
        detail: "「比较高」没有给出具体阈值",
        code: "PARSER_AMBIGUOUS",
      },
    );

    assert.equal(state.status, "error");
    assert.equal(state.errorCode, "PARSER_AMBIGUOUS");
    assert.match(state.error ?? "", /模糊表述/);
    assert.equal(canRun(state), false);
  });

  it("改输入会作废旧的确认状态", () => {
    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_started" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );
    assert.equal(canRun(parsed), true);

    const retyped = apply(parsed, { type: "text_changed", text: "B" });

    assert.equal(retyped.parseResult, null);
    assert.equal(retyped.parsedText, null);
    assert.equal(retyped.status, "idle");
    assert.equal(canRun(retyped), false);
  });

  it("改输入会清掉上一次的错误", () => {
    const failed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_failed", text: "A", title: "解析失败", detail: "", code: null },
    );

    const retyped = apply(failed, { type: "text_changed", text: "B" });

    assert.equal(retyped.error, null);
    assert.equal(retyped.status, "idle");
  });

  it("改输入保留已经跑出来的筛选结果", () => {
    const done = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "run_succeeded", result: runResult() },
    );

    const retyped = apply(done, { type: "text_changed", text: "B" });

    assert.equal(retyped.result?.matched_count, 2);
    assert.equal(retyped.parseResult, null);
  });

  it("执行中保留解析结果，AI 理解区不会闪没", () => {
    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    const running = apply(parsed, { type: "run_started", source: "parse" });

    assert.equal(running.status, "running");
    assert.equal(isBusy(running), true);
    assert.equal(running.parseResult?.rule?.conditions.length, 2);
  });

  it("执行成功进入 success", () => {
    const state = apply(initialFlowState, { type: "run_succeeded", result: runResult() });

    assert.equal(state.status, "success");
    assert.equal(state.result?.matched_count, 2);
    assert.equal(state.error, null);
  });

  it("执行失败清空旧结果并带上问题列表", () => {
    const withResult = apply(initialFlowState, { type: "run_succeeded", result: runResult() });

    const failed = apply(withResult, {
      type: "run_failed",
      title: "筛选条件不合法，请检查后重试。",
      detail: "未知字段",
      code: "INVALID_RULE",
      issues: [{ code: "UNKNOWN_FIELD", message: "未知字段", path: "conditions[0]" }],
    });

    assert.equal(failed.status, "error");
    assert.equal(failed.result, null);
    assert.equal(failed.issues.length, 1);
  });

  it("执行失败后仍可重试（解析结果没有被清掉）", () => {
    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    const failed = apply(parsed, {
      type: "run_failed",
      title: "筛选暂时无法执行，请稍后重试。",
      detail: "",
      code: "SCREENING_DATA_UNAVAILABLE",
      issues: [],
    });

    assert.equal(failed.status, "error");
    // 关键：还能再点一次「确认并执行」
    assert.equal(canRun(failed), true);
  });

  it("dismiss_error 在有解析结果时回到待确认", () => {
    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );
    const failed = apply(parsed, {
      type: "run_failed",
      title: "x",
      detail: "",
      code: null,
      issues: [],
    });

    assert.equal(apply(failed, { type: "dismiss_error" }).status, "needs_confirmation");
  });

  it("dismiss_error 在无解析结果时回到 idle", () => {
    const failed = apply(initialFlowState, {
      type: "parse_failed",
      text: "",
      title: "x",
      detail: "",
      code: null,
    });

    assert.equal(apply(failed, { type: "dismiss_error" }).status, "idle");
  });
});

/* ============================================================ 守卫 */

describe("canRun：没有确认过就不能执行", () => {
  it("没有解析结果时为 false", () => {
    assert.equal(canRun(initialFlowState), false);
  });

  it("解析成功但没有可执行规则时为 false", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk(null) },
    );

    assert.equal(state.status, "needs_confirmation");
    assert.equal(state.parseResult?.recognized, false);
    assert.equal(canRun(state), false);
  });

  it("规则对应的输入与当前输入不一致时为 false", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    const tampered: ScreeningFlowState = { ...state, text: "B" };

    assert.equal(canRun(tampered), false);
  });

  it("解析成功且输入未变时为 true", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    assert.equal(canRun(state), true);
    assert.equal(needsConfirmation(state), true);
  });
});

describe("flowStatusLabel", () => {
  it("各阶段有中文文案", () => {
    assert.equal(flowStatusLabel(initialFlowState), "等待输入");

    const parsing = apply(initialFlowState, { type: "parse_started" });
    assert.equal(flowStatusLabel(parsing), "正在理解你的条件");
  });

  it("解析成功且识别到条件时是「需要你确认」", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    assert.equal(flowStatusLabel(state), "需要你确认");
  });

  it("解析成功但什么都没识别出来时单独说明", () => {
    // 此时界面上既没有条件可看、也没有东西可确认，
    // 只说「需要你确认」会让用户对着空白区域发愣
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk(null) },
    );

    assert.equal(flowStatusLabel(state), "未识别出条件");
  });

  it("执行中 / 成功 / 出错都有文案", () => {
    assert.equal(
      flowStatusLabel(apply(initialFlowState, { type: "run_started", source: "parse" })),
      "筛选中",
    );
    assert.equal(
      flowStatusLabel(apply(initialFlowState, { type: "run_succeeded", result: runResult() })),
      "已完成",
    );
    assert.equal(
      flowStatusLabel(
        apply(initialFlowState, {
          type: "run_failed",
          title: "x",
          detail: "",
          code: null,
          issues: [],
        }),
      ),
      "出错",
    );
  });
});

describe("PARSE_MISS_MESSAGE", () => {
  it("给的是下一步怎么做，而不是一句「失败」", () => {
    assert.match(PARSE_MISS_MESSAGE, /更明确的说法/);
    // 举例要用当前股票池真能执行的条件：a_share 只有 market / technical / valuation
    assert.match(PARSE_MISS_MESSAGE, /涨幅大于 3%/);
    assert.match(PARSE_MISS_MESSAGE, /换手率大于 5%/);
  });

  it("**回归**：举例不再推荐当前不支持的财务条件", () => {
    // 曾经举的是「ROE 大于 15 且 PE 小于 30」。a_share 的能力里**没有**
    // financial（121 积分拿不到 fina_indicator），用户照着打会在执行前
    // 被能力闸门以 UNSUPPORTED_DATA_CAPABILITY 拒掉 ——
    // 一条把用户直接引向失败的建议，比不给建议更糟。
    assert.doesNotMatch(PARSE_MISS_MESSAGE, /ROE|净资产收益率|净利润|营业收入|营收|资产负债率|现金流/);
  });
});

describe("解析失败后的页面状态", () => {
  /**
   * 解析失败时，「股票池 / 能力」那一块**不能**出现一个跟当前真实股票池无关的状态。
   *
   * 曾经的坏状态：用户输入解析不出来，页面一边说「未识别出条件」，
   * 一边在股票池区域显示「模拟指标（财务 / 估值，无行情）」——
   * 那是随项目附带的人造样本池（界面上会明说"人工编造的测试数据"），
   * 它既不是当前真实的 `a_share` 口径，也是全站唯一还在宣传财务能力的地方。
   */
  it("失败态是「未识别出条件」，手里没有可执行的规则", () => {
    const state = apply(
      initialFlowState,
      { type: "text_changed", text: "今天天气不错" },
      { type: "parse_succeeded", text: "今天天气不错", result: parseOk(null) },
    );

    assert.equal(flowStatusLabel(state), "未识别出条件");
    assert.equal(state.parseResult?.recognized, false);
    // 没有规则 → 既没有东西可确认，也不可能被误执行
    assert.equal(state.activeRule, null);
    assert.equal(canRun(state), false);
    assert.equal(needsConfirmation(state), false);
  });

  it("**回归**：股票池下拉框里只有真实股票池，mock 不再出现", () => {
    // mock 是人造样本池（唯一还在宣传财务能力），不给用户选，
    // 失败态里也就不会再冒出「模拟指标（财务 / 估值，无行情）」。
    assert.equal(SELECTABLE_UNIVERSES.includes("mock"), false);
    assert.deepEqual(SELECTABLE_UNIVERSES, ["a_share"]);
    for (const name of SELECTABLE_UNIVERSES) {
      assert.doesNotMatch(UNIVERSE_LABELS[name] ?? "", /模拟指标/);
    }
  });
});

/* ============================================================ 请求 */

describe("requestParse", () => {
  it("打到 /screening/parse，body 只有 text", async () => {
    const api = new FakeApi({ parse: () => ({ body: parseOk() }) });

    const outcome = await requestParse(api.fetch, "ROE大于15%", { baseUrl: BASE_URL });

    assert.equal(outcome.kind, "ok");
    assert.deepEqual(api.callsTo("/screening/parse")[0].body, { text: "ROE大于15%" });
  });

  it("原样带回本次解析用的文本，供 reducer 判断是否过期", async () => {
    const api = new FakeApi({ parse: () => ({ body: parseOk() }) });

    const outcome = await requestParse(api.fetch, "abc", { baseUrl: BASE_URL });

    assert.equal(outcome.kind === "ok" && outcome.text, "abc");
  });

  it("网络异常时给出可读提示，且不抛异常", async () => {
    const failing: FetchLike = async () => {
      throw new Error("ECONNREFUSED");
    };

    const outcome = await requestParse(failing, "x", { baseUrl: BASE_URL });

    assert.equal(outcome.kind, "error");
    assert.equal(outcome.kind === "error" && outcome.code, null);
    // 面向用户的一句话里不出现「后端 / API」这类实现口径的词
    assert.match(outcome.kind === "error" ? outcome.title : "", /连不上筛选服务/);
    assert.doesNotMatch(outcome.kind === "error" ? outcome.title : "", /API|后端/);
  });

  it("4xx 时把错误码映射成人类可读标题", async () => {
    const api = new FakeApi({
      parse: () => ({
        status: 422,
        body: { error: "PARSER_AMBIGUOUS", message: "「比较高」没有给出具体阈值" },
      }),
    });

    const outcome = await requestParse(api.fetch, "ROE比较高", { baseUrl: BASE_URL });

    assert.equal(outcome.kind, "error");
    if (outcome.kind !== "error") return;
    assert.equal(outcome.code, "PARSER_AMBIGUOUS");
    assert.match(outcome.title, /模糊表述/);
    assert.match(outcome.detail, /比较高/);
  });

  it("503 时也能映射", async () => {
    const api = new FakeApi({
      parse: () => ({ status: 503, body: { error: "LLM_NOT_CONFIGURED", message: "未配置" } }),
    });

    const outcome = await requestParse(api.fetch, "x", { baseUrl: BASE_URL });

    assert.equal(outcome.kind === "error" && outcome.code, "LLM_NOT_CONFIGURED");
  });
});

describe("runRule", () => {
  it("打到 /screening/run，请求体是 DSL 本身加 universe", async () => {
    const api = new FakeApi({ run: () => ({ body: runResult() }) });

    const outcome = await runRule(api.fetch, SAMPLE_RULE, {
      baseUrl: BASE_URL,
      universe: "a_share",
    });

    assert.equal(outcome.kind, "ok");
    assert.deepEqual(api.callsTo("/screening/run")[0].body, {
      universe: "a_share",
      logic: "and",
      conditions: [
        { field: "roe", operator: ">=", value: 15 },
        { field: "pe", operator: "<", value: 30 },
      ],
    });
  });

  it("执行失败时带上逐条问题", async () => {
    const api = new FakeApi({
      run: () => ({
        status: 400,
        body: {
          error: "INVALID_RULE",
          message: "筛选规则不合法",
          details: { errors: [{ code: "UNKNOWN_FIELD", message: "未知字段", path: "conditions[0]" }] },
        },
      }),
    });

    const outcome = await runRule(api.fetch, SAMPLE_RULE, {
      baseUrl: BASE_URL,
      universe: "mock",
    });

    assert.equal(outcome.kind, "error");
    if (outcome.kind !== "error") return;
    assert.equal(outcome.code, "INVALID_RULE");
    assert.equal(outcome.issues.length, 1);
  });

  it("503 时提示稍后重试", async () => {
    const api = new FakeApi({
      run: () => ({ status: 503, body: { error: "SCREENING_DATA_UNAVAILABLE", message: "数据源不可用" } }),
    });

    const outcome = await runRule(api.fetch, SAMPLE_RULE, {
      baseUrl: BASE_URL,
      universe: "a_share",
    });

    assert.equal(outcome.kind, "error");
    assert.match(outcome.kind === "error" ? outcome.title : "", /暂时无法执行|稍后重试/);
  });

  it("网络异常时给出可读提示", async () => {
    const failing: FetchLike = async () => {
      throw new Error("boom");
    };

    const outcome = await runRule(failing, SAMPLE_RULE, { baseUrl: BASE_URL, universe: "mock" });

    assert.equal(outcome.kind, "error");
    assert.match(outcome.kind === "error" ? outcome.title : "", /连不上筛选服务/);
  });
});

/* ============================================================ 确认后执行 */

describe("confirmAndRun", () => {
  const options = { baseUrl: BASE_URL, universe: DEFAULT_UNIVERSE };

  it("没解析过时不发任何请求", async () => {
    const api = new FakeApi({
      run: () => ({ body: runResult() }),
    });

    const outcome = await confirmAndRun(api.fetch, initialFlowState, options);

    assert.equal(outcome.kind, "blocked");
    assert.equal(api.calls.length, 0);
  });

  it("解析结果里没有规则时不发任何请求", async () => {
    const api = new FakeApi({ run: () => ({ body: runResult() }) });

    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk(null) },
    );

    const outcome = await confirmAndRun(api.fetch, parsed, options);

    assert.equal(outcome.kind, "blocked");
    assert.equal(api.calls.length, 0);
  });

  it("用户改过输入之后，旧规则不能再执行", async () => {
    const api = new FakeApi({ run: () => ({ body: runResult() }) });

    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );
    const retyped = apply(parsed, { type: "text_changed", text: "B" });

    const outcome = await confirmAndRun(api.fetch, retyped, options);

    assert.equal(outcome.kind, "blocked");
    assert.equal(api.calls.length, 0);
  });

  it("确认后恰好发出一个 run 请求", async () => {
    const api = new FakeApi({ run: () => ({ body: runResult() }) });

    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    const outcome = await confirmAndRun(api.fetch, parsed, options);

    assert.equal(outcome.kind, "ok");
    assert.equal(api.callsTo("/screening/run").length, 1);
  });

  it("确认执行时不会再去调一次解析", async () => {
    // 同一句话重复过模型可能得到不同规则，那会让「我确认的到底是哪条」无法回答
    const api = new FakeApi({ run: () => ({ body: runResult() }) });

    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk() },
    );

    await confirmAndRun(api.fetch, parsed, options);

    assert.equal(api.callsTo("/screening/parse").length, 0);
    assert.equal(api.callsTo("/screening/run").length, 1);
  });

  it("执行的是解析结果里那份规则，不是重新构造的", async () => {
    const rule: ScreeningGroupNode = {
      logic: "or",
      conditions: [
        { field: "pe", operator: "<", value: 20 },
        { field: "pb", operator: "<", value: 2 },
      ],
    };
    const api = new FakeApi({ run: () => ({ body: runResult() }) });

    const parsed = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "parse_succeeded", text: "A", result: parseOk(rule) },
    );

    await confirmAndRun(api.fetch, parsed, options);

    assert.deepEqual(api.callsTo("/screening/run")[0].body, { universe: DEFAULT_UNIVERSE, ...rule });
  });
});

/* ============================================================ 端到端 */

describe("完整流程", () => {
  it("输入 → 解析 → 未确认不执行 → 确认 → 得到结果", async () => {
    const api = new FakeApi({
      parse: () => ({ body: parseOk() }),
      run: () => ({ body: runResult() }),
    });

    // 1. 输入 + 解析
    const { state: parsed } = await driveParse(api, "ROE大于15%，PE低于30");

    assert.equal(parsed.status, "needs_confirmation");
    assert.equal(api.callsTo("/screening/run").length, 0, "解析之后不应该有任何执行请求");

    // 2. 用户没有点确认 —— 再检查一次，依然没有 run 请求
    assert.equal(api.callsTo("/screening/run").length, 0);

    // 3. 点确认并执行
    const { state: done } = await driveConfirm(api, parsed);

    assert.equal(done.status, "success");
    assert.equal(api.callsTo("/screening/run").length, 1);
    assert.equal(done.result?.matched_count, 2);
    assert.equal(done.result?.universe_size, 56);
  });

  it("解析失败 → 改输入 → 回到 idle，全程没有执行请求", async () => {
    const api = new FakeApi({
      parse: () => ({
        status: 422,
        body: { error: "PARSER_AMBIGUOUS", message: "「比较高」没有给出具体阈值" },
      }),
      run: () => ({ body: runResult() }),
    });

    const { state: failed } = await driveParse(api, "ROE比较高");
    assert.equal(failed.status, "error");
    assert.equal(failed.errorCode, "PARSER_AMBIGUOUS");

    const retyped = apply(failed, { type: "text_changed", text: "ROE大于15" });
    assert.equal(retyped.status, "idle");
    assert.equal(retyped.error, null);

    assert.equal(api.callsTo("/screening/run").length, 0);
  });

  it("执行失败 → 提示可读 → 可以再点一次确认", async () => {
    const api = new FakeApi({
      parse: () => ({ body: parseOk() }),
      run: () => ({ status: 503, body: { error: "SCREENING_DATA_UNAVAILABLE", message: "数据源不可用" } }),
    });

    const { state: parsed } = await driveParse(api, "ROE大于15%");
    const { state: failed } = await driveConfirm(api, parsed);

    assert.equal(failed.status, "error");
    assert.match(failed.error ?? "", /暂时无法执行|稍后重试/);
    assert.equal(canRun(failed), true, "失败之后应该还能重试");

    await driveConfirm(api, failed);
    assert.equal(api.callsTo("/screening/run").length, 2);
  });

  it("解析返回 recognized=false 时明确提示，且不执行", async () => {
    const api = new FakeApi({
      parse: () => ({
        body: { ...parseOk(null), warnings: ["没有从这句话里识别出可用的筛选条件。"] },
      }),
      run: () => ({ body: runResult() }),
    });

    const { state } = await driveParse(api, "帮我找点好公司");

    assert.equal(flowStatusLabel(state), "未识别出条件");
    assert.equal(canRun(state), false);
    assert.equal(api.callsTo("/screening/run").length, 0);
  });

  it("一次确认只发一个请求，且不会再调一次 parse", async () => {
    // 「确认后只执行一次」的另一半：执行不重新解析。
    // 重新解析会带来「同一句话得到不同规则」的风险，也无法回答
    // 「我确认的到底是哪条」。
    const api = new FakeApi({
      parse: () => ({ body: parseOk() }),
      run: () => ({ body: runResult() }),
    });

    const { state: parsed } = await driveParse(api, "ROE大于15%，PE低于30");
    const parseCalls = api.callsTo("/screening/parse").length;

    await driveConfirm(api, parsed);

    assert.equal(api.callsTo("/screening/run").length, 1);
    assert.equal(api.callsTo("/screening/parse").length, parseCalls, "执行阶段不该再调 parse");
  });

  it("解析结果里的嵌套逻辑被完整保留到执行请求", async () => {
    const rule: ScreeningGroupNode = {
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
    };
    const api = new FakeApi({
      parse: () => ({ body: parseOk(rule) }),
      run: () => ({ body: runResult() }),
    });

    const { state: parsed } = await driveParse(api, "ROE大于15且(PE低于30或PB低于3)");
    await driveConfirm(api, parsed);

    assert.deepEqual(api.callsTo("/screening/run")[0].body, { universe: DEFAULT_UNIVERSE, ...rule });
  });
});

/* ============================================================ 错误文案 */

describe("describeParseError", () => {
  const cases: [string, RegExp][] = [
    ["PARSER_AMBIGUOUS", /模糊表述/],
    ["UNSUPPORTED_FIELD", /没有这个概念|已支持的指标/],
    ["UNSUPPORTED_OPERATOR", /比较方式/],
    ["LLM_NOT_CONFIGURED", /还没有配置模型凭据/],
    ["LLM_TIMEOUT", /超时/],
    ["LLM_REQUEST_FAILED", /暂时不可用/],
    ["LLM_EMPTY_RESPONSE", /没有返回任何内容/],
    ["LLM_INVALID_JSON", /无法解析/],
    ["LLM_UNPARSABLE", /没有可以执行的筛选条件/],
    ["VALIDATOR_ERROR", /没有通过校验/],
    ["ANALYSIS_SERVICE_UNAVAILABLE", /暂时不可用/],
    ["ANALYSIS_INVALID_RESPONSE", /无法识别/],
  ];

  for (const [code, pattern] of cases) {
    it(`${code} 有专门的提示`, () => {
      const described = describeParseError(code, "后端明细");
      assert.match(described.title, pattern);
      assert.equal(described.detail, "后端明细");
    });
  }

  it("未知错误码回退到通用提示，并保留后端明细", () => {
    const described = describeParseError("SOMETHING_NEW", "后端说明");

    assert.equal(described.title, "没能理解这句话");
    assert.equal(described.detail, "后端说明");
  });

  it("没有明细时也给一句可操作的建议", () => {
    const described = describeParseError(null, null);
    assert.ok(described.detail.length > 0);
  });
});

describe("describeRunError", () => {
  it("UNSUPPORTED_DATA_CAPABILITY 提示换股票池", () => {
    assert.match(
      describeRunError("UNSUPPORTED_DATA_CAPABILITY", null, 400).title,
      /股票池/,
    );
  });

  it("503 统一提示稍后重试", () => {
    assert.match(describeRunError("SERVICE_UNAVAILABLE", null, 503).title, /稍后重试/);
  });

  it("400 / 422 提示条件不合法", () => {
    assert.match(describeRunError("WHATEVER", null, 400).title, /不合法/);
    assert.match(describeRunError("WHATEVER", null, 422).title, /不合法/);
  });

  it("连不上时提示检查服务", () => {
    const title = describeRunError(null, null, 0).title;
    assert.match(title, /连不上筛选服务/);
    assert.doesNotMatch(title, /API|后端/);
  });

  it("未知情况有兜底文案", () => {
    assert.match(describeRunError(null, null, 500).title, /失败/);
  });
});

/* ============================================================ 规则展示 */

describe("describeRule", () => {
  it("扁平 AND 展开成逐行条件", () => {
    const described = describeRule(SAMPLE_RULE, FIELDS);

    assert.ok(described);
    assert.equal(described.logic, "且");
    assert.deepEqual(
      described.rows.map((row) => [row.label, row.operator, row.value]),
      [
        ["净资产收益率", "≥", "15%"],
        ["市盈率", "<", "30倍"],
      ],
    );
  });

  it("OR 的连接词是「或」", () => {
    const described = describeRule(
      {
        logic: "or",
        conditions: [
          { field: "pe", operator: "<", value: 20 },
          { field: "pb", operator: "<", value: 2 },
        ],
      },
      FIELDS,
    );

    assert.ok(described);
    assert.equal(described.logic, "或");
    assert.equal(described.rows[0].connector, "");
    assert.equal(described.rows[1].connector, "或");
  });

  it("NOT 组展示成「不满足以下条件」", () => {
    const described = describeRule(
      {
        logic: "and",
        conditions: [
          { logic: "not", conditions: [{ field: "pe", operator: ">", value: 50 }] },
        ],
      },
      FIELDS,
    );

    assert.ok(described);
    assert.equal(described.rows[0].label, "不满足以下条件");
    assert.equal(described.rows[0].isGroup, true);
    assert.equal(described.rows[1].depth, 1);
    assert.equal(described.rows[1].label, "市盈率");
  });

  it("嵌套 OR 在 AND 里按层级缩进", () => {
    const described = describeRule(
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
    );

    assert.ok(described);
    assert.deepEqual(
      described.rows.map((row) => [row.depth, row.connector, row.label]),
      [
        [0, "", "净资产收益率"],
        [0, "且", "任意一条满足"],
        [1, "", "市盈率"],
        [1, "或", "市净率"],
      ],
    );
  });

  it("字段间比较展示被引用字段的中文名，而不是内部标识", () => {
    const described = describeRule(
      {
        logic: "and",
        conditions: [{ field: "ma20", operator: ">", value: { field_ref: "ma60" } }],
      },
      FIELDS,
    );

    assert.ok(described);
    assert.equal(described.rows[0].label, "MA20");
    assert.equal(described.rows[0].value, "MA60");
  });

  it("between 展示成区间", () => {
    const described = describeRule(
      { logic: "and", conditions: [{ field: "pe", operator: "between", value: [10, 20] }] },
      FIELDS,
    );

    assert.ok(described);
    assert.equal(described.rows[0].operator, "介于");
    assert.equal(described.rows[0].value, "10 ~ 20倍");
  });

  it("趋势类 operator 展示成「处于 上升」", () => {
    const described = describeRule(
      { logic: "and", conditions: [{ field: "ma20_trend", operator: "rising" }] },
      FIELDS,
    );

    assert.ok(described);
    assert.equal(described.rows[0].operator, "处于");
    assert.equal(described.rows[0].value, "上升");
  });

  it("枚举取值本地化", () => {
    const described = describeRule(
      { logic: "and", conditions: [{ field: "macd_signal", operator: "=", value: "golden_cross" }] },
      FIELDS,
    );

    assert.ok(described);
    assert.equal(described.rows[0].value, "金叉");
  });

  it("未登记的字段回退到字段名本身，不会崩", () => {
    const described = describeRule(
      { logic: "and", conditions: [{ field: "mystery", operator: ">", value: 1 }] },
      FIELDS,
    );

    assert.ok(described);
    assert.equal(described.rows[0].label, "mystery");
  });

  it("rule 为 null 时返回 null", () => {
    assert.equal(describeRule(null, FIELDS), null);
  });

  it("没有条件的规则返回 null", () => {
    assert.equal(describeRule({ logic: "and", conditions: [] }, FIELDS), null);
  });
});

describe("formatActual", () => {
  it("null 展示为「无数据」而不是 0", () => {
    assert.equal(formatActual(null), "无数据");
  });

  it("数值原样展示", () => {
    assert.equal(formatActual(18.6), "18.6");
  });

  it("枚举取值本地化", () => {
    assert.equal(formatActual("golden_cross"), "金叉");
  });

  it("趋势取值也要本地化 —— 结果表里显示 `rising` 等于把内部枚举丢给用户", () => {
    assert.equal(formatActual("rising"), "上升");
    assert.equal(formatActual("falling"), "下降");
    assert.equal(formatActual("stable"), "稳定");
  });

  it("没有对应中文的字符串原样展示（不硬编一个猜测的翻译）", () => {
    assert.equal(formatActual("SOME_NEW_TOKEN"), "SOME_NEW_TOKEN");
  });
});

describe("resultSummaryLines", () => {
  it("六个统计口径都在，且股票池用短展示名", () => {
    const lines = resultSummaryLines(runResult());

    assert.deepEqual(
      lines.map((line) => line.label),
      ["股票池", "股票总数", "参与计算", "数据不足", "数据不可用", "匹配数量"],
    );
    // 统计格子里用短名：完整的能力说明放在股票池下拉框里，
    // 塞进格子会折成三行，把整排数字撑得高低不齐
    assert.equal(lines[0].value, "沪深 A 股");
    assert.equal(lines[1].value, "56");
    assert.equal(lines[5].value, "2");
  });

  it("短展示名与下拉框里的完整展示名是两个映射，不要合并", () => {
    // 文案必须与后端真实能力一致：a_share 只有 technical / market / valuation，
    // **不含 financial**（121 积分拿不到 fina_indicator），所以不写「+ 财务」。
    assert.equal(UNIVERSE_LABELS.a_share, "沪深 A 股（SSE + SZSE）（技术 + 行情 + 估值）");
    assert.equal(UNIVERSE_SHORT_LABELS.a_share, "沪深 A 股");
    assert.notEqual(UNIVERSE_LABELS.mock, UNIVERSE_SHORT_LABELS.mock);
  });

  it("a_share 展示名不再宣传财务能力（后端 a_share 当前不声明 financial）", () => {
    // a_share 是生产股票池，后端 `/screening/fields` 给出的能力是
    // technical / market / valuation，不含 financial —— 121 积分拿不到
    // fina_indicator，写上「+ 财务」就会让用户以为能筛财务条件、实际被闸门拒掉。
    assert.doesNotMatch(UNIVERSE_LABELS.a_share ?? "", /财务/);
  });

  it("mock 依然是「只给开发/测试用」的股票池，不出现在用户的下拉框里", () => {
    // mock 是唯一还在宣传财务能力的股票池（financial / valuation），
    // 但它是随项目附带的**人造样本**（界面上会明说"人工编造的测试数据"）。
    // 摆在生产用户的下拉框里会让人以为能按财务条件筛真实股票 ——
    // 选下去只会拿到编造的数据。文案与能力仍按后端如实登记，
    // 只是不给用户选。
    assert.match(UNIVERSE_LABELS.mock ?? "", /财务/);
    assert.ok(!SELECTABLE_UNIVERSES.includes("mock"), "mock 不该出现在下拉框里");
  });

  it("用户可选的股票池就是生产股票池，且每个都有展示名", () => {
    assert.deepEqual(SELECTABLE_UNIVERSES, ["a_share"]);
    for (const name of SELECTABLE_UNIVERSES) {
      assert.equal(typeof UNIVERSE_LABELS[name], "string", `${name} 缺展示名`);
    }
    // 从 UNIVERSE_LABELS 派生：新增股票池会自动出现，不用记得改两处
    assert.equal(
      SELECTABLE_UNIVERSES.length,
      Object.keys(UNIVERSE_LABELS).filter((name) => name !== "mock").length,
    );
  });

  it("每个已登记的股票池都有短展示名（新增股票池时两个映射都要补）", () => {
    for (const name of Object.keys(UNIVERSE_LABELS)) {
      assert.equal(
        typeof UNIVERSE_SHORT_LABELS[name],
        "string",
        `${name} 缺短展示名`,
      );
    }
  });
});

describe("displayConditionLabel", () => {
  it("把后端的 ASCII 比较符统一成数学符号", () => {
    assert.equal(displayConditionLabel("净资产收益率 >= 15%"), "净资产收益率 ≥ 15%");
    assert.equal(displayConditionLabel("市盈率 <= 30倍"), "市盈率 ≤ 30倍");
  });

  it("已经是符号的不重复替换", () => {
    assert.equal(displayConditionLabel("净资产收益率 ≥ 15%"), "净资产收益率 ≥ 15%");
  });

  it("只动比较符，不改数值与文字", () => {
    assert.equal(displayConditionLabel("MA20 > MA60"), "MA20 > MA60");
    assert.equal(displayConditionLabel("股息率 >= 3%"), "股息率 ≥ 3%");
  });
});

describe("operatorLabel", () => {
  it("编辑器下拉框里的比较符与页面其余部分保持同一套写法", () => {
    assert.equal(operatorLabel(">="), "≥");
    assert.equal(operatorLabel("<="), "≤");
    assert.equal(operatorLabel(">"), ">");
    assert.equal(operatorLabel("="), "=");
  });

  it("rising / between 这类 operator 原样保留 —— 都映射成中文就分不清选项了", () => {
    assert.equal(operatorLabel("rising"), "rising");
    assert.equal(operatorLabel("falling"), "falling");
    assert.equal(operatorLabel("stable"), "stable");
    assert.equal(operatorLabel("between"), "between");
  });

  it("三个趋势 operator 的展示形式互不相同", () => {
    const labels = ["rising", "falling", "stable"].map(operatorLabel);
    assert.equal(new Set(labels).size, 3);
  });
});

describe("runSource（结果用的是哪份规则）", () => {
  it("初始没有结果，也就没有来源", () => {
    assert.equal(initialFlowState.runSource, null);
  });

  it("确认并筛选 → parse", () => {
    const state = apply(initialFlowState, { type: "run_started", source: "parse" });
    assert.equal(state.runSource, "parse");
  });

  it("编辑器里重新筛选 → editor", () => {
    const state = apply(initialFlowState, { type: "run_started", source: "editor" });
    assert.equal(state.runSource, "editor");
  });

  it("成功之后来源还在（页面靠它判断要不要提示「结果用的是改过的条件」）", () => {
    const state = apply(
      initialFlowState,
      { type: "run_started", source: "editor" },
      { type: "run_succeeded", result: runResult() },
    );
    assert.equal(state.runSource, "editor");
  });

  it("执行失败时来源被清掉（结果都没了，来源无从谈起）", () => {
    const state = apply(
      initialFlowState,
      { type: "run_started", source: "editor" },
      {
        type: "run_failed",
        title: "x",
        detail: "",
        code: null,
        issues: [],
      },
    );
    assert.equal(state.runSource, null);
  });

  it("改输入时来源被清掉 —— 旧结果还在，但它不再属于当前这句话", () => {
    const done = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "run_started", source: "assumption" },
      { type: "run_succeeded", result: runResult() },
    );

    const retyped = apply(done, { type: "text_changed", text: "B" });

    assert.equal(retyped.runSource, null);
    assert.notEqual(retyped.result, null, "结果本身仍然保留");
  });

  it("重新解析时来源被清掉", () => {
    const done = apply(
      initialFlowState,
      { type: "text_changed", text: "A" },
      { type: "run_started", source: "assumption" },
      { type: "run_succeeded", result: runResult() },
    );

    const reparsing = apply(done, { type: "parse_started" });

    assert.equal(reparsing.runSource, null);
  });
});

/* ============================================== 直接改阈值（Phase 5.1） */

/**
 * 这一组测试守的是本阶段最容易悄悄坏掉的两件事：
 *
 * 1. **改阈值不能变成自动执行。** 用户连改三个条件，`/screening/run` 的
 *    调用次数必须仍然是 0 —— 这条只能靠数请求来断言，看按钮灰不灰没有意义。
 * 2. **AI 的原始理解不能被改写。** `parseResult` 是「AI 读到了什么」的原始记录，
 *    改的是 `activeRule`。两者一旦混在一起，页面就再也说不清「原值是多少」。
 */
describe("直接改 AI 理解出的阈值", () => {
  /**
   * 夹具用的嵌套规则（AND 套 OR）。
   *
   * 刻意保留这个形状：它同时带着「单层嵌套」与「或分组」两件事 ——
   * 前者用来验展示会折叠、后者用来验「或 / 非 里的阈值不给就地改」。
   * 与输入框下方的示例**没有关系**（解析器在这里是桩，句子本身不参与解析）。
   */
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

  function apiWith(rule: ScreeningGroupNode = NESTED_RULE): FakeApi {
    return new FakeApi({
      parse: () => ({ body: parseOk(rule) }),
      run: () => ({ body: runResult() }),
    });
  }

  it("解析成功：activeRule 就是 AI 理解的那份规则", async () => {
    const api = apiWith();
    const { state } = await driveParse(api, "找 ROE 高、估值合理的股票");

    assert.equal(state.activeRule, state.parseResult?.rule);
    assert.equal(state.ruleEdited, false);
    assert.equal(canRun(state), true);
  });

  it("解析成功不会顺手执行一次筛选", async () => {
    const api = apiWith();
    await driveParse(api, "找 ROE 高、估值合理的股票");

    assert.equal(api.callsTo("/screening/run").length, 0);
    assert.equal(api.callsTo("/screening/parse").length, 1);
  });

  it("改一个叶子：只换 activeRule，parseResult 保持不变，也不发请求", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 12 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });

    assert.equal(edited.ruleEdited, true);
    // 原始理解一个字节都没动
    assert.equal(edited.parseResult, parsed.state.parseResult);
    assert.equal(leafAtPath(edited.parseResult?.rule ?? null, "conditions[0].conditions[0]")?.value, 15);
    // 要执行的那份已经变成 12
    assert.equal(leafAtPath(edited.activeRule, "conditions[0].conditions[0]")?.value, 12);
    // 一个请求都没发
    assert.equal(api.callsTo("/screening/run").length, 0);
    assert.equal(api.calls.length, 1);
  });

  it("连着改两个条件，过程中依然一次请求都不发", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const first = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 12 });
    assert.ok(first);
    const afterFirst = apply(parsed.state, { type: "rule_replaced", rule: first });

    const second = replaceLeaf(afterFirst.activeRule, "conditions[1].conditions[1]", { value: 9 });
    assert.ok(second);
    const afterSecond = apply(afterFirst, { type: "rule_replaced", rule: second });

    assert.equal(api.callsTo("/screening/run").length, 0);
    assert.equal(afterSecond.ruleEdited, true);
    assert.equal(leafAtPath(afterSecond.activeRule, "conditions[1].conditions[1]")?.value, 9);
    // OR 分组还在，没被改成一串 AND
    assert.equal((afterSecond.activeRule?.conditions[1] as ScreeningGroupNode).logic, "or");
  });

  it("点「重新筛选」：发且只发一次 run，带上的是改后的规则", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 12 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });

    const { outcome } = await driveConfirm(api, edited);

    assert.equal(outcome.kind, "ok");
    const runs = api.callsTo("/screening/run");
    assert.equal(runs.length, 1);
    // 发出去的就是改后的那棵树（嵌套结构原样保留）
    assert.deepEqual(runs[0].body.conditions, [
      { logic: "and", conditions: [{ field: "roe", operator: ">=", value: 12 }] },
      {
        logic: "or",
        conditions: [
          { field: "pe", operator: "<=", value: 30 },
          { field: "pb", operator: "<=", value: 4 },
        ],
      },
    ]);
    // 也**没有**再解析一次
    assert.equal(api.callsTo("/screening/parse").length, 1);
  });

  it("执行的是 activeRule，不是 parseResult.rule", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[1].conditions[0]", { value: 40 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });

    await driveConfirm(api, edited);

    const body = api.callsTo("/screening/run")[0].body;
    const sent = JSON.stringify(body);
    assert.match(sent, /"value":40/);
    assert.doesNotMatch(sent, /"value":30/);
  });

  it("改成 0 这种「假值」也是有效修改（0 不是「没填」）", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 0 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });

    assert.equal(leafAtPath(edited.activeRule, "conditions[0].conditions[0]")?.value, 0);
    assert.equal(edited.ruleEdited, true);
  });

  it("改输入：parseResult 与 activeRule 一起清空", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 12 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });
    const retyped = apply(edited, { type: "text_changed", text: "换一句话" });

    assert.equal(retyped.parseResult, null);
    assert.equal(retyped.activeRule, null);
    assert.equal(retyped.parsedText, null);
    assert.equal(retyped.ruleEdited, false);
    assert.equal(canRun(retyped), false);
  });

  it("改输入之后，改过的旧规则再也执行不了（一个请求都不发）", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 12 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });
    const retyped = apply(edited, { type: "text_changed", text: "换一句话" });

    const { outcome } = await driveConfirm(api, retyped);

    assert.equal(outcome.kind, "blocked");
    assert.equal(api.callsTo("/screening/run").length, 0);
  });

  it("重新解析会把「已修改」状态归零，activeRule 换回新规则的原文", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 12 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });

    const reparsed = await driveParse(api, "找 ROE 高、估值合理的股票", edited);

    assert.equal(reparsed.state.ruleEdited, false);
    assert.equal(reparsed.state.activeRule, reparsed.state.parseResult?.rule);
    assert.equal(
      leafAtPath(reparsed.state.activeRule, "conditions[0].conditions[0]")?.value,
      15,
      "重新理解之后应当回到 AI 这次给的值",
    );
  });

  it("没有识别出条件时 activeRule 为 null，不能执行", async () => {
    const api = new FakeApi({ parse: () => ({ body: parseOk(null) }) });
    const { state } = await driveParse(api, "帮我找只好股票");

    assert.equal(state.activeRule, null);
    assert.equal(canRun(state), false);

    const { outcome } = await driveConfirm(api, state);
    assert.equal(outcome.kind, "blocked");
    assert.equal(api.callsTo("/screening/run").length, 0);
  });

  it("运行来源标记为 assumption —— 结果区才能说出「跑的是改后的条件」", async () => {
    const api = apiWith();
    const parsed = await driveParse(api, "找 ROE 高、估值合理的股票");

    const next = replaceLeaf(parsed.state.activeRule, "conditions[0].conditions[0]", { value: 12 });
    assert.ok(next);

    const edited = apply(parsed.state, { type: "rule_replaced", rule: next });
    const running = apply(edited, { type: "run_started", source: "assumption" });

    assert.equal(running.runSource, "assumption");
  });
});

/**
 * `lastRunRule` 是路径自检的「这份结果出自哪份规则」凭据。
 *
 * 它存在的唯一原因是踩过一次真坑：改输入之后旧结果会被保留，
 * 如果自检不去分辨「这份结果是谁跑出来的」，就会拿上一句话的 path
 * 去校验新规则 —— 结果是把**本该可用**的编辑能力误关掉。
 */
describe("lastRunRule：结果出自哪份规则", () => {
  const RULE: ScreeningGroupNode = {
    logic: "and",
    conditions: [{ field: "roe", operator: ">=", value: 15 }],
  };

  function parsedState(): ScreeningFlowState {
    return apply(
      initialFlowState,
      { type: "text_changed", text: "ROE 大于 15" },
      { type: "parse_succeeded", text: "ROE 大于 15", result: parseOk(RULE) },
    );
  }

  it("解析之后还没有结果，也就没有「出自哪份规则」", () => {
    assert.equal(parsedState().lastRunRule, null);
  });

  it("确认执行 → 记下要跑的那份规则（就是 activeRule）", () => {
    const state = apply(parsedState(), { type: "run_started", source: "parse" });

    assert.equal(state.lastRunRule, state.activeRule);
  });

  it("改过阈值再跑 → 记下的是改动后的那份", () => {
    const parsed = parsedState();
    const next = replaceLeaf(parsed.activeRule, "conditions[0]", { value: 12 });
    assert.ok(next);

    const edited = apply(parsed, { type: "rule_replaced", rule: next });
    const running = apply(edited, { type: "run_started", source: "assumption" });

    assert.equal(running.lastRunRule, next);
    assert.notEqual(running.lastRunRule, parsed.parseResult?.rule);
  });

  it("编辑器那条路径与 activeRule 无关 → 记 null（宁可不校验也不乱校验）", () => {
    const state = apply(parsedState(), { type: "run_started", source: "editor" });

    assert.equal(state.lastRunRule, null);
  });

  it("改输入 → 凭据清空（旧结果还留着，但不能再拿来校验新规则）", () => {
    const done = apply(
      parsedState(),
      { type: "run_started", source: "parse" },
      { type: "run_succeeded", result: runResult() },
    );

    const retyped = apply(done, { type: "text_changed", text: "换一句话" });

    assert.equal(retyped.lastRunRule, null);
    assert.notEqual(retyped.result, null, "旧结果本身仍然保留");
  });

  it("重新解析：新 activeRule 与旧凭据不是同一个对象 —— 这正是自检要分辨的", () => {
    const first = apply(
      parsedState(),
      { type: "run_started", source: "parse" },
      { type: "run_succeeded", result: runResult() },
    );

    // 真实链路上每次 parse 都会拿到一份全新的规则对象（JSON 反序列化）
    const reparsed = apply(
      first,
      { type: "text_changed", text: "ROE 大于 15" },
      { type: "parse_started" },
      {
        type: "parse_succeeded",
        text: "ROE 大于 15",
        result: parseOk({ logic: "and", conditions: [{ field: "roe", operator: ">=", value: 15 }] }),
      },
    );

    assert.equal(reparsed.lastRunRule, null);
    assert.notEqual(reparsed.activeRule, first.activeRule);
  });

  it("执行失败 → 结果没了，凭据也清空", () => {
    const state = apply(
      parsedState(),
      { type: "run_started", source: "parse" },
      { type: "run_failed", title: "x", detail: "", code: null, issues: [] },
    );

    assert.equal(state.lastRunRule, null);
  });
});
