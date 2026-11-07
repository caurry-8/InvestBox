/**
 * 筛选工作流的纯逻辑（Phase 3.2）：自然语言 → 解析 → 用户确认 → 执行 → 结果。
 *
 * 和 `screening-rule.ts` 一样刻意从组件里抽出来。这一段里最容易出错、也最需要
 * 被钉死的是一件事：
 *
 * > **解析（parse）与执行（run）必须是两个明确步骤。**
 * > 解析成功之后不发任何 `/screening/run` 请求；
 * > 只有用户点了「确认并执行」，并且手里那份规则**仍然对应当前输入**，才执行。
 *
 * 这条约束靠肉眼看页面是看不出问题的（都是「看起来能跑」），
 * 所以做成纯函数 + reducer，用单元测试直接断言「没有发出请求」。
 *
 * 本模块不依赖 React、不直接调用全局 `fetch`（由调用方注入），
 * 因此可以在 node:test 里完整驱动一遍。
 */

import type {
  ScreeningConditionNode,
  ScreeningFieldCategory,
  ScreeningFieldDefinition,
  ScreeningGroupNode,
  ScreeningIssue,
  ScreeningParseResult,
  ScreeningRuleNode,
  ScreeningRunResult,
} from "@investbox/shared";

import { SCREENING_SCOPE_LABEL } from "./screening-scope";
import { childPath } from "./screening-path";

/* ------------------------------------------------------------------ 常量 */

/**
 * 页面默认使用的股票池。
 *
 * 选 `a_share`（技术 + 行情 + 估值三路能力都在）而不是 `mock`：
 * 本页面的主场景是「自然语言 → 条件 → 结果」，而自然语言里经常同时出现
 * 行情条件和技术条件（例如「涨幅大于 3% 且 MA20 高于 MA60」）；
 * `mock` 没有行情，技术条件会被能力闸门拒绝。
 *
 * 注意这是**前端页面**的默认值，与后端 API 的默认值（`mock`）刻意不同：
 * 直接调 `/screening/run` 且不带 `universe` 时仍然是 `mock`。
 */
export const DEFAULT_UNIVERSE = "a_share";

/**
 * 每个股票池的展示名。未收录的股票池直接用它的标识。
 *
 * **文案必须与后端真实能力一致**（后端事实来源：
 * `/screening/fields` 的 `universes[].capabilities`）。当前 `a_share` 的能力是
 * `technical / market / valuation` —— **不含 `financial`**：121 积分账号拿不到
 * `fina_indicator`，财务条件会被能力闸门以 `UNSUPPORTED_DATA_CAPABILITY` 拒绝。
 * 所以这里不再写「+ 财务」。范围口径（只含沪深两市）见 `lib/screening-scope.ts`。
 */
export const UNIVERSE_LABELS: Record<string, string> = {
  mock: "模拟指标（财务 / 估值，无行情）",
  a_share: `${SCREENING_SCOPE_LABEL}（技术 + 行情 + 估值）`,
  a_share_all: "全部 A 股（沪深及北交所）",
};

/**
 * 统计格子里用的**短**展示名。
 *
 * `UNIVERSE_LABELS` 那句话在股票池下拉框里是有意义的（用户在那里挑能力），
 * 但塞进统计格子会折成三行，把整排数字的高低撑得参差不齐。
 * 所以那里只留最必要的部分。
 */
export const UNIVERSE_SHORT_LABELS: Record<string, string> = {
  mock: "模拟指标",
  a_share: "沪深 A 股",
  a_share_all: "全部 A 股",
};

/**
 * **只在开发 / 测试里用**的股票池，不出现在用户的股票池下拉框里。
 *
 * `mock` 读的是随项目附带的本地样本指标（`load_mock_universe`），
 * 界面上会明说「这些指标是人工编造的测试数据」。把它摆在生产用户的
 * 下拉框里有两个坏处：
 *
 * 1. 它是**唯一**还在宣传财务能力的股票池（`financial / valuation`），
 *    而当前账号拿不到 `fina_indicator`、真实财务数据一行都没有 ——
 *    让用户以为能按财务条件筛选，选下去只会得到编造的数据；
 * 2. 它跟「当前真实的股票池是什么」是两回事，混在下拉框里会让人
 *    把样本池的能力误当成真实数据的口径。
 *
 * `/screening/fields` 仍然会列出它（后端接口与测试照旧），
 * 这里只控制**前端给不给用户选**。
 */
const DEVELOPER_ONLY_UNIVERSES: ReadonlySet<string> = new Set(["mock"]);

/**
 * 用户在下拉框里能选的股票池。
 *
 * 从 `UNIVERSE_LABELS` 派生而不是另写一份清单：以后新增股票池时
 * 只要登记了展示名就会自动出现，不会因为漏改这里而"消失"。
 */
export const SELECTABLE_UNIVERSES: readonly string[] = Object.keys(UNIVERSE_LABELS).filter(
  (name) => !DEVELOPER_ONLY_UNIVERSES.has(name),
);

/** 注入用的 fetch 签名，测试可以传一个只记录调用的假实现。 */
export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

/* ------------------------------------------------------------------ 状态 */

/** 工作流阶段。错误可以从任意一步进入 `error`，重新输入后回到 `idle`。 */
export type ScreeningFlowStatus =
  | "idle"
  | "parsing"
  | "needs_confirmation"
  | "running"
  | "success"
  | "error";

/**
 * 这次执行用的是哪份规则。
 *
 * - `parse`：用户在 AI 理解区点「确认并筛选」，跑的就是解析出来的那份规则；
 * - `assumption`：用户**直接改了 AI 理解出的阈值**再跑（Phase 5.1）；
 * - `editor`：用户在条件编辑器里改过条件再跑。
 *
 * 三者可以**不一致**（改完阈值再跑是正常操作）。页面必须能说出当前结果
 * 是哪一份规则跑出来的，否则「AI 理解区写着 15%、结果却是按 12% 算的」
 * 会变成一份自相矛盾的页面。
 */
export type RunSource = "parse" | "assumption" | "editor";

export interface ScreeningFlowState {
  status: ScreeningFlowStatus;
  /** 输入框里的当前文本 */
  text: string;
  /** 产生 `parseResult` 的那次输入原文 */
  parsedText: string | null;
  /**
   * AI 最初理解的规则，**永不改写**。
   *
   * 它是「AI 理解成了什么」的原始记录：用户改过阈值之后，这份仍然保留，
   * 页面才能继续显示原值供对照。执行时**不**用它。
   */
  parseResult: ScreeningParseResult | null;
  /**
   * 当前真正准备执行的规则（Phase 5.1）。
   *
   * 解析成功时等于 `parseResult.rule`；用户直接改某个叶子的阈值时，
   * 只有它被替换，`parseResult` 一动不动。执行（`confirmAndRun`）用的是它。
   *
   * 为什么不合并成一个：两者会分叉，而分叉正是本阶段要表达的东西 ——
   * 「AI 一开始理解成 15%，你改成了 12%，这次按 12% 跑」。
   */
  activeRule: ScreeningGroupNode | null;
  /** `activeRule` 是否已经偏离 `parseResult.rule`（用户改过阈值） */
  ruleEdited: boolean;
  result: ScreeningRunResult | null;
  /**
   * 当前 `result` 是哪份规则跑出来的；没有结果、或**输入已经变了**时为 null。
   *
   * 「输入一变就清空」是有意的：结果会被保留（Phase 4.3 的行为），但那时它
   * 已经属于上一句话，再拿它去解释「这次结果用的是改过的条件」就是误导 ——
   * 页面上的「AI 理解」早已换成新的一句话了。
   */
  runSource: RunSource | null;
  /**
   * 产生当前 `result` 的那份规则**对象**（Phase 5.1 的路径自检用）。
   *
   * 只用来回答一个问题：*屏幕上这份结果，是不是就是当前 `activeRule` 跑出来的？*
   * —— 只有是，`/screening/run` 带回来的叶子 path 才能用来校验本地定位。
   *
   * 这不是「靠对象身份定位叶子」（那种做法早被排除）。它只比较
   * 「是不是同一份规则」，而每次替换叶子都会产生新对象，所以
   * 「换过规则」与「同一份规则」被区分得干净利落。
   *
   * 编辑器那条路径发的是 `buildRule(drafts)`，与 `activeRule` 无关，
   * 因此记成 null —— 宁可不校验，也不拿无关的 path 去校验。
   */
  lastRunRule: ScreeningGroupNode | null;
  /** 面向用户的一句话错误，已经过 `describeParseError` / `describeRunError` 处理 */
  error: string | null;
  /** 错误明细（后端 message），可能为空 */
  errorDetail: string | null;
  /** 错误码，仅用于诊断，不直接展示 */
  errorCode: string | null;
  /** 规则校验的逐条问题 */
  issues: ScreeningIssue[];
}

export const initialFlowState: ScreeningFlowState = {
  status: "idle",
  text: "",
  parsedText: null,
  parseResult: null,
  activeRule: null,
  ruleEdited: false,
  result: null,
  runSource: null,
  lastRunRule: null,
  error: null,
  errorDetail: null,
  errorCode: null,
  issues: [],
};

export type ScreeningFlowAction =
  | { type: "text_changed"; text: string }
  /** `text` 是该次解析所用原文 —— 用于丢弃「用户已经改了输入才回来」的过期响应 */
  | { type: "parse_started" }
  | { type: "parse_succeeded"; text: string; result: ScreeningParseResult }
  | { type: "parse_failed"; text: string; title: string; detail: string; code: string | null }
  /**
   * 用户直接改了「AI 理解出的某个阈值」。
   *
   * 只替换 `activeRule` 里那一个叶子，**不动 `parseResult`**、不触发任何请求 ——
   * 连续改几个条件也只会在用户点「重新筛选」时发一次 run。
   */
  | { type: "rule_replaced"; rule: ScreeningGroupNode }
  | { type: "run_started"; source: RunSource }
  | { type: "run_succeeded"; result: ScreeningRunResult }
  | { type: "run_failed"; title: string; detail: string; code: string | null; issues: ScreeningIssue[] }
  | { type: "dismiss_error" };

/**
 * 工作流 reducer。
 *
 * 两条刻意为之的规则：
 *
 * 1. **改输入就作废旧的解析结果。** 否则用户可能拿着 A 的规则点「确认并执行」，
 *    而输入框里已经是 B —— 执行出来的东西和他以为自己要筛的完全不是一回事。
 * 2. **过期的解析响应被丢弃。** 用户点了解析又立刻改输入时，
 *    晚到的响应不能把已经失效的规则重新装回去。
 *
 * 已经跑出来的 `result` 在改输入时**保留**：它对应的是上一次显式执行，
 * 不会因为用户又打了几个字就凭空消失。
 *
 * 3. **结果带着「它是哪份规则跑出来的」**（`runSource`）。AI 理解区和结果区
 *    同时可见，如果用户改过条件再跑，两处显示的阈值本来就会不同 ——
 *    页面得说得出这个差异，否则就是自相矛盾。
 * 4. **`parseResult` 与 `activeRule` 分开存**（Phase 5.1）。前者是 AI 的原始
 *    理解、只读；后者是要执行的那份，用户直接改阈值时只换它。
 *    `text_changed` / `parse_started` 会把两者**一起**清掉 —— 它们永远属于
 *    同一句话，绝不能出现「输入已经是 B、手里还攥着 A 的改动版规则」。
 */
export function screeningFlowReducer(
  state: ScreeningFlowState,
  action: ScreeningFlowAction,
): ScreeningFlowState {
  switch (action.type) {
    case "text_changed": {
      if (action.text === state.text) return state;

      return {
        ...state,
        text: action.text,
        // 解析结果、待执行的规则与确认状态立刻失效
        status: "idle",
        parsedText: null,
        parseResult: null,
        activeRule: null,
        ruleEdited: false,
        lastRunRule: null,
        // 旧结果仍然留着，但它不再属于「当前这句话」了
        runSource: null,
        error: null,
        errorDetail: null,
        errorCode: null,
        issues: [],
      };
    }

    case "parse_started":
      return {
        ...state,
        status: "parsing",
        parsedText: null,
        parseResult: null,
        activeRule: null,
        ruleEdited: false,
        lastRunRule: null,
        // 旧结果仍然留着，但它不再属于「当前这句话」了
        runSource: null,
        error: null,
        errorDetail: null,
        errorCode: null,
        issues: [],
      };

    case "parse_succeeded":
      // 过期响应：用户已经改过输入了，这份规则不再对应输入框里的内容
      if (action.text !== state.text) return state;
      return {
        ...state,
        status: "needs_confirmation",
        parsedText: action.text,
        parseResult: action.result,
        // 刚解析出来时，要执行的就是 AI 理解的那一份
        activeRule: action.result.rule,
        ruleEdited: false,
        error: null,
        errorDetail: null,
        errorCode: null,
        issues: [],
      };

    case "parse_failed":
      if (action.text !== state.text) return state;
      return {
        ...state,
        status: "error",
        parsedText: null,
        parseResult: null,
        activeRule: null,
        ruleEdited: false,
        error: action.title,
        errorDetail: action.detail,
        errorCode: action.code,
        issues: [],
      };

    case "rule_replaced":
      // 只换待执行的规则。**不发请求、不动 parseResult** ——
      // 用户连着改三个阈值，也只会在点「重新筛选」时跑一次。
      return {
        ...state,
        activeRule: action.rule,
        ruleEdited: true,
      };

    case "run_started":
      // 保留 parseResult：执行过程中「AI 理解」区还要继续显示
      return {
        ...state,
        status: "running",
        runSource: action.source,
        // 记下这份结果将出自哪份规则（编辑器路径与 activeRule 无关，记 null）
        lastRunRule: action.source === "editor" ? null : state.activeRule,
        error: null,
        errorDetail: null,
        errorCode: null,
        issues: [],
      };

    case "run_succeeded":
      return {
        ...state,
        status: "success",
        result: action.result,
        error: null,
        errorDetail: null,
        errorCode: null,
        issues: [],
      };

    case "run_failed":
      return {
        ...state,
        status: "error",
        result: null,
        runSource: null,
        lastRunRule: null,
        error: action.title,
        errorDetail: action.detail,
        errorCode: action.code,
        issues: action.issues,
      };

    case "dismiss_error":
      return state.error === null
        ? state
        : {
            ...state,
            status: state.parseResult ? "needs_confirmation" : "idle",
            error: null,
            errorDetail: null,
            errorCode: null,
            issues: [],
          };
  }
}

/**
 * 是否允许执行筛选。
 *
 * 两个条件缺一不可：
 * 1. 手里有一份**要执行的规则**（`activeRule`，它可能是解析出来的原文，
 *    也可能是用户改过阈值的版本；`recognized=false` 时它本来就是 null）；
 * 2. 这份规则对应的输入**就是当前输入**（改过输入就作废）。
 *
 * 这是「不确认就不执行」唯一的技术保证 —— UI 上的按钮禁用只是它的表象。
 *
 * 注意判断的是 `activeRule` 而不是 `parseResult.rule`：用户改了阈值之后，
 * 要执行的是改后的那份。改输入会把两者一起清掉，所以这里仍然能挡住
 * 「拿着 A 的规则去跑 B」。
 *
 * 刻意**不**把 `parsing` / `running` 算进来：那是「忙不忙」，属于 UI 的关注点
 * （见 `isBusy`）。混在一起会让调用顺序变得微妙 —— 组件必须在 dispatch
 * `run_started` **之前**取状态，否则守卫会把自己挡掉。
 */
export function canRun(state: ScreeningFlowState): boolean {
  return state.activeRule != null && state.parsedText !== null && state.parsedText === state.text;
}

/** 是否正在处理（解析中或执行中）。UI 用它禁用按钮，防止重复提交。 */
export function isBusy(state: ScreeningFlowState): boolean {
  return state.status === "parsing" || state.status === "running";
}

/** `needs_confirmation` 的语义化判断：解析成功、用户还没确认。 */
export function needsConfirmation(state: ScreeningFlowState): boolean {
  return state.status === "needs_confirmation" && canRun(state);
}

/**
 * 阶段徽标文案。
 *
 * 刻意不用「解析中 / 待确认」这类实现口径的词 —— 徽标是用户在页面上
 * 唯一一处「现在到哪一步了」的提示，说人话比说准确更重要。
 */
const STATUS_LABELS: Record<ScreeningFlowStatus, string> = {
  idle: "等待输入",
  parsing: "正在理解你的条件",
  needs_confirmation: "需要你确认",
  running: "筛选中",
  success: "已完成",
  error: "出错",
};

/**
 * 徽标上要显示的文字。
 *
 * 特意把「解析完成但什么都没识别出来」单独说清楚：此时 `rule` 为 null，
 * 页面既没有条件可展示、也没有东西可确认。如果只显示「待确认」，
 * 用户会盯着一个空的确认区不知道发生了什么。
 */
export function flowStatusLabel(state: ScreeningFlowState): string {
  if (state.status === "needs_confirmation" && !state.parseResult?.recognized) {
    return "未识别出条件";
  }
  return STATUS_LABELS[state.status];
}

/**
 * 解析完成但没识别出条件时的提示语。
 *
 * 举例**必须用当前股票池真正能执行的条件**（见 `EXAMPLE_PROMPTS` 的说明）：
 * `a_share` 不含 financial，举「ROE 大于 15」这类例子会让用户照着打、
 * 然后被执行前的能力闸门拒掉。
 */
export const PARSE_MISS_MESSAGE =
  "没能从这句话里识别出可以执行的筛选条件。换一种更明确的说法试试，例如「涨幅大于 3% 且换手率大于 5%」。";

/* ------------------------------------------------------------------ 错误 */

/** 解析失败的常见错误码 → 面向用户的一句话说明。 */
export const PARSE_ERROR_TITLES: Record<string, string> = {
  PARSER_AMBIGUOUS: "这句话里有模糊表述，但没有给出具体数值。请补上一个数字再试一次。",
  UNSUPPORTED_FIELD: "当前支持的筛选字段里没有这个概念。换个说法，或只使用已支持的指标。",
  UNSUPPORTED_OPERATOR: "这个比较方式不支持。可以试试「大于 / 小于 / 不低于 / 介于」这类说法。",
  UNSUPPORTED_MARKET: "当前只支持 A 股。",
  LLM_NOT_CONFIGURED: "服务端还没有配置模型凭据，暂时无法用 AI 解析。请改用「手动调整条件」。",
  LLM_TIMEOUT: "模型响应超时了，请稍后再试一次。",
  LLM_REQUEST_FAILED: "模型服务暂时不可用，请稍后再试一次。",
  LLM_EMPTY_RESPONSE: "模型没有返回任何内容，请重新描述一次。",
  LLM_INVALID_JSON: "模型返回的内容无法解析，请重新描述一次。",
  LLM_INVALID_SCHEMA: "模型返回的结构不符合要求，请重新描述一次。",
  LLM_UNPARSABLE: "这句话里没有可以执行的筛选条件。试试「量比大于 2」这样的说法。",
  VALIDATOR_ERROR: "解析出的条件没有通过校验，请调整描述里的字段或数值。",
  // 代理层的问题：Node API 连不上分析服务，或分析服务本身出错
  ANALYSIS_SERVICE_UNAVAILABLE: "解析服务暂时不可用，请稍后重试。",
  ANALYSIS_INVALID_RESPONSE: "解析服务返回了无法识别的内容，请稍后重试。",
  UPSTREAM_ERROR: "解析服务返回了错误，请稍后重试。",
};

/** 执行失败的常见错误码 → 面向用户的一句话说明。 */
export const RUN_ERROR_TITLES: Record<string, string> = {
  UNSUPPORTED_DATA_CAPABILITY: "当前股票池不提供这些条件需要的数据。换一个股票池，或去掉相关条件。",
  UNSUPPORTED_UNIVERSE: "股票池名称不被支持。",
  INVALID_RULE: "筛选规则不合法，请检查条件。",
  VALIDATION_ERROR: "请求参数不合法。",
  SCREENING_DATA_UNAVAILABLE: "筛选数据源暂时不可用，请稍后重试。",
  ANALYSIS_SERVICE_UNAVAILABLE: "筛选暂时无法执行，请稍后重试。",
  QUOTE_PROVIDER_NOT_CONFIGURED: "行情数据源尚未配置，无法执行该股票池的筛选。",
  FINANCIAL_PROVIDER_NOT_CONFIGURED: "财务数据源尚未配置，无法执行该筛选。",
  VALUATION_PROVIDER_NOT_CONFIGURED: "估值数据源尚未配置，无法执行该筛选。",
  BAD_REQUEST: "请求不合法，请检查条件。",
};

/** 把解析错误整理成「一句话说明 + 明细」。 */
export function describeParseError(code: string | null, message: string | null): FlowErrorText {
  const detail = (message ?? "").trim();
  const title = code ? PARSE_ERROR_TITLES[code] : undefined;

  if (title) return { title, detail: detail === title ? "" : detail };
  return {
    title: "没能理解这句话",
    detail: detail || "请换一种更明确的说法，例如「涨幅大于 3% 且换手率大于 5%」。",
  };
}

/** 把执行错误整理成「一句话说明 + 明细」。 */
export function describeRunError(
  code: string | null,
  message: string | null,
  status: number,
): FlowErrorText {
  const detail = (message ?? "").trim();
  const title = code ? RUN_ERROR_TITLES[code] : undefined;

  if (title) return { title, detail: detail === title ? "" : detail };
  if (status === 503) return { title: "筛选暂时无法执行，请稍后重试。", detail };
  if (status === 400 || status === 422) {
    return { title: "筛选条件不合法，请检查后重试。", detail };
  }
  if (status === 0) {
    return { title: "暂时连不上筛选服务，请确认服务已启动后再试一次。", detail: "" };
  }
  return { title: "筛选执行失败，请稍后重试。", detail };
}

export interface FlowErrorText {
  title: string;
  detail: string;
}

/* ------------------------------------------------------------------ 请求 */

/** 解析结果。`text` 原样带回，供 reducer 判断响应是否已经过期。 */
export type ParseOutcome =
  | { kind: "ok"; text: string; result: ScreeningParseResult }
  | { kind: "error"; text: string; title: string; detail: string; code: string | null };

/** 执行结果。`blocked` 表示「没有确认过」—— **这条路径不会发出任何请求**。 */
export type RunOutcome =
  | { kind: "ok"; result: ScreeningRunResult }
  | { kind: "error"; title: string; detail: string; code: string | null; issues: ScreeningIssue[] }
  | { kind: "blocked"; title: string };

export interface RequestOptions {
  baseUrl: string;
  /** 执行时的股票池 */
  universe: string;
}

interface ErrorBody {
  code: string | null;
  message: string | null;
  issues: ScreeningIssue[];
}

async function readErrorBody(response: Response): Promise<ErrorBody> {
  try {
    const body = (await response.json()) as Record<string, unknown>;
    const code = typeof body.error === "string" ? body.error : null;
    const message = typeof body.message === "string" ? body.message : null;

    const details = body.details as { errors?: unknown } | undefined;
    const rawIssues = details?.errors;
    const issues = Array.isArray(rawIssues) ? (rawIssues as ScreeningIssue[]) : [];

    return { code, message, issues };
  } catch {
    return { code: null, message: null, issues: [] };
  }
}

/**
 * 调用 `/screening/parse`。
 *
 * 这里**不**判断用哪个 parser —— mock 还是 LLM 完全由服务端的
 * `SCREENING_PARSER` 决定，前端只认这一个接口。
 */
export async function requestParse(
  fetchImpl: FetchLike,
  text: string,
  options: { baseUrl: string },
): Promise<ParseOutcome> {
  let response: Response;
  try {
    response = await fetchImpl(`${options.baseUrl}/screening/parse`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text }),
    });
  } catch {
    return {
      kind: "error",
      text,
      title: "暂时连不上筛选服务，请确认服务已启动后再试一次。",
      detail: "",
      code: null,
    };
  }

  if (!response.ok) {
    const { code, message } = await readErrorBody(response);
    const described = describeParseError(code, message);
    return { kind: "error", text, ...described, code };
  }

  const result = (await response.json()) as ScreeningParseResult;
  return { kind: "ok", text, result };
}

/**
 * 调用 `/screening/run`。
 *
 * 请求体就是 DSL 本身，`universe` 叠加在顶层 —— 与后端约定一致，
 * **不要**包一层 `{ rule: ... }`。
 *
 * 手工编辑那条路径直接用这个函数；AI 流程必须走 `confirmAndRun`。
 */
export async function runRule(
  fetchImpl: FetchLike,
  rule: ScreeningGroupNode,
  options: RequestOptions,
): Promise<RunOutcome> {
  let response: Response;
  try {
    response = await fetchImpl(`${options.baseUrl}/screening/run`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ universe: options.universe, ...rule }),
    });
  } catch {
    return {
      kind: "error",
      title: "暂时连不上筛选服务，请确认服务已启动后再试一次。",
      detail: "",
      code: null,
      issues: [],
    };
  }

  if (!response.ok) {
    const { code, message, issues } = await readErrorBody(response);
    const described = describeRunError(code, message, response.status);
    return { kind: "error", ...described, code, issues };
  }

  return { kind: "ok", result: (await response.json()) as ScreeningRunResult };
}

/**
 * 「确认并执行」。
 *
 * 唯一一条从 AI 解析结果走到执行的通路，并且**必须**先过 `canRun`：
 * 没解析、没确认、或者输入已经改过，都直接返回 `blocked` 并且**一个请求都不发**。
 *
 * 执行时用的是 `state.activeRule` —— 它默认就是 `parseResult.rule`，
 * 用户直接改过阈值时是改动后的版本。两种情况都**不会**再调一次解析：
 * 同一句话重复过模型可能得到不同规则，那会让「我确认的到底是哪条」变得无法回答。
 */
export async function confirmAndRun(
  fetchImpl: FetchLike,
  state: ScreeningFlowState,
  options: RequestOptions,
): Promise<RunOutcome> {
  const rule = state.activeRule;
  if (!rule || !canRun(state)) {
    return {
      kind: "blocked",
      title: "请先解析筛选条件，再在解析结果上点击「确认并执行」。",
    };
  }

  return runRule(fetchImpl, rule, options);
}

/* ------------------------------------------------------------------ 展示 */

/** 比较符的展示形式。`above` / `below` 与 `>` / `<` 同义，这里统一成符号。 */
const OPERATOR_LABELS: Record<string, string> = {
  consecutive_above: "均高于",
  consecutive_below: "均低于",
  crosses_above: "上穿",
  crosses_below: "下穿",
  ">": ">",
  ">=": "≥",
  "<": "<",
  "<=": "≤",
  "=": "=",
  between: "介于",
  above: ">",
  below: "<",
  rising: "处于",
  falling: "处于",
  stable: "处于",
};

const STATE_VALUE_LABELS: Record<string, string> = {
  rising: "上升",
  falling: "下降",
  stable: "横盘",
};

export const TECHNICAL_LABELS: Readonly<Record<string, string>> = {
  main: "主板", star: "科创板", chinext: "创业板", beijing: "北交所",
  consecutive_above: "均高于",
  consecutive_below: "均低于",
  crosses_above: "上穿",
  crosses_below: "下穿",
  golden_cross: "金叉",
  death_cross: "死叉",
  none: "未交叉",
  not_satisfied: "未满足",
  // 趋势字段的取值。结果表里出现的是后端算出的 `actual`，
  // 直接展示 `rising` 等于把内部枚举丢给用户看。
  ...STATE_VALUE_LABELS,
  flat: "横盘",
  unknown: "无法判断",
};

/**
 * 比较符的展示形式。
 *
 * 内部枚举保持不变，下拉框和结果使用统一的中文标签。
 */
const COMPARISON_LABELS: Record<string, string> = {
  ...TECHNICAL_LABELS,
  consecutive_above: "均高于",
  consecutive_below: "均低于",
  crosses_above: "上穿",
  crosses_below: "下穿",
  ">=": "≥",
  "<=": "≤",
  between: "介于",
  above: ">",
  below: "<",
};

export function operatorLabel(operator: string): string {
  return COMPARISON_LABELS[operator] ?? operator;
}

const LOGIC_LABELS: Record<string, string> = {
  and: "且",
  or: "或",
  not: "非",
};

const GROUP_LABELS: Record<string, string> = {
  and: "全部满足",
  or: "任意一条满足",
  not: "不满足以下条件",
};

export interface RuleRow {
  /** 缩进层级，0 为顶层 */
  depth: number;
  /** 该行前面的连接词（每组首行为空） */
  connector: string;
  /** 字段中文名；分组行为逻辑说明 */
  label: string;
  operator: string;
  value: string;
  /** 该行是否为逻辑分组标题 */
  isGroup: boolean;
  /** 叶子条件对应的字段标识；分组行为 null。`screening-view` 靠它归类和分组。 */
  fieldName: string | null;
  /** 叶子条件所属的业务分类；字段未登记或分组行为 null。 */
  category: ScreeningFieldCategory | null;
  /**
   * 该行在规则树里的位置（后端同一套写法，见 `screening-path.ts`）。
   *
   * 叶子行是叶子的 path；分组行是分组自己的 path。**它由同一次遍历产出**，
   * 所以「展示出来的是哪一行」与「要改的是哪个节点」永远指向同一个地方 ——
   * 不会出现「另一套遍历算出来的 path 与展示行对不上」。
   */
  path: string;
  /** 未经本地化的原始比较符（`>=` 而不是 `≥`）。用于拼出后端那一版条件文案。 */
  rawOperator: string;
}

export interface RuleDescription {
  /** 顶层逻辑：且 / 或 / 非 */
  logic: string;
  rows: RuleRow[];
}

export function isGroupNode(node: ScreeningRuleNode): node is ScreeningGroupNode {
  return "conditions" in node;
}

function logicOf(rule: ScreeningGroupNode | null): string {
  return rule?.logic ?? "and";
}

function fieldLabel(name: string, fields: readonly ScreeningFieldDefinition[]): string {
  return fields.find((field) => field.name === name)?.label ?? name;
}

/** 字段的业务分类；未登记的字段返回 null（不猜）。 */
function fieldCategory(
  name: string,
  fields: readonly ScreeningFieldDefinition[],
): ScreeningFieldCategory | null {
  return fields.find((field) => field.name === name)?.category ?? null;
}

function formatValue(node: ScreeningConditionNode, fields: readonly ScreeningFieldDefinition[]): string {
  const definition = fields.find((field) => field.name === node.field);
  const unit = definition?.unit ?? "";

  const state = STATE_VALUE_LABELS[node.operator];
  if (state) return state;

  const raw = node.value;
  if (raw === undefined || raw === null) return "";

  if (Array.isArray(raw)) {
    return `${raw[0]} ~ ${raw[1]}${unit}`;
  }

  if (typeof raw === "object" && "field_ref" in raw) {
    // 字段间比较（MA20 > MA60）：展示被引用字段的中文名，而不是它的内部标识
    return fieldLabel(raw.field_ref, fields);
  }

  if (typeof raw === "string") {
    return TECHNICAL_LABELS[raw] ?? raw;
  }

  return `${raw}${unit}`;
}

/**
 * 把 DSL 递归展开成「用户能读懂」的表格行。
 *
 * 刻意**不**把 DSL JSON 原样丢给用户：`{"field":"ma20","value":{"field_ref":"ma60"}}`
 * 对非技术用户没有任何意义，而「MA20 > MA60」他一眼就懂。
 */
export function describeRule(
  rule: ScreeningGroupNode | null,
  fields: readonly ScreeningFieldDefinition[],
): RuleDescription | null {
  if (!rule) return null;

  const rows: RuleRow[] = [];

  const walk = (
    node: ScreeningRuleNode,
    depth: number,
    connector: string,
    path: string,
  ): void => {
    if (isGroupNode(node)) {
      // DSL 里 `logic` 是可选的（缺省为 and），统一走 logicOf 归一化
      const logic = logicOf(node);

      rows.push({
        depth,
        connector,
        label: GROUP_LABELS[logic] ?? "组合条件",
        operator: "",
        value: "",
        isGroup: true,
        fieldName: null,
        category: null,
        path,
        rawOperator: "",
      });

      const inner = LOGIC_LABELS[logic] ?? "且";
      node.conditions.forEach((child, index) => {
        walk(child, depth + 1, index === 0 ? "" : inner, childPath(path, index));
      });
      return;
    }

    rows.push({
      depth,
      connector,
      label: (["consecutive_above", "consecutive_below"].includes(node.operator)
        ? `连续 ${node.consecutive_days ?? 3} 个有效交易日：`
        : node.lookback_days && node.lookback_days > 1
          ? `最近 ${node.lookback_days} 个有效交易日内：` : "") + fieldLabel(node.field, fields),
      operator: OPERATOR_LABELS[node.operator] ?? node.operator,
      value: formatValue(node, fields),
      isGroup: false,
      fieldName: node.field,
      category: fieldCategory(node.field, fields),
      path,
      rawOperator: node.operator,
    });
  };

  const rootLogic = logicOf(rule);
  const rootConnector = LOGIC_LABELS[rootLogic] ?? "且";
  rule.conditions.forEach((child, index) => {
    walk(child, 0, index === 0 ? "" : rootConnector, childPath("", index));
  });

  if (rows.length === 0) return null;

  return { logic: LOGIC_LABELS[rootLogic] ?? "且", rows };
}

/** 逐标的的取值展示：`actual` 为 null 表示「没有这个值」，不要显示成 0。 */
export function formatActual(actual: number | string | null): string {
  if (actual === null || actual === undefined) return "无数据";
  if (typeof actual === "string") return TECHNICAL_LABELS[actual] ?? actual;
  return String(actual);
}

/**
 * 把后端给的条件标签里的比较符统一成数学符号。
 *
 * 后端 `format_condition_label` 产出的是 `净资产收益率 >= 15%`，
 * 而页面上别处（AI 理解区）用的是 `≥`。同一屏出现两种写法读起来像两个条件，
 * 所以这里只做**展示层**的符号统一，不改 `label` 本身携带的信息。
 */
export function displayConditionLabel(label: string): string {
  return label.replace(/>=/g, "≥").replace(/<=/g, "≤")
    .replace(/\b(consecutive_above|consecutive_below|crosses_above|crosses_below|golden_cross|death_cross|rising|falling|stable|flat|unknown|not_satisfied|none)\b/g,
      (value) => TECHNICAL_LABELS[value] ?? value);
}

/** 结果区顶部的统计口径。刻意把「没数据」与「不符合条件」分开。 */
export function resultSummaryLines(result: ScreeningRunResult): { label: string; value: string }[] {
  return [
    { label: "股票池", value: UNIVERSE_SHORT_LABELS[result.universe] ?? result.universe },
    { label: "股票总数", value: String(result.universe_size) },
    { label: "参与计算", value: String(result.evaluated_count) },
    { label: "数据不足", value: String(result.skipped_count) },
    { label: "数据不可用", value: String(result.data_unavailable_count) },
    { label: "匹配数量", value: String(result.matched_count) },
  ];
}
