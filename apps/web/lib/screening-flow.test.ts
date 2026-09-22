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
    assert.match(PARSE_MISS_MESSAGE, /ROE/);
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
    assert.equal(lines[0].value, "A 股");
    assert.equal(lines[1].value, "56");
    assert.equal(lines[5].value, "2");
  });

  it("短展示名与下拉框里的完整展示名是两个映射，不要合并", () => {
    assert.equal(UNIVERSE_LABELS.a_share, "A 股（技术 + 财务 + 估值）");
    assert.equal(UNIVERSE_SHORT_LABELS.a_share, "A 股");
    assert.notEqual(UNIVERSE_LABELS.mock, UNIVERSE_SHORT_LABELS.mock);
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
});
