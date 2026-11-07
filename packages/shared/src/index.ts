/**
 * InvestBox 跨服务共享契约层。
 *
 * 被 apps/web 与 apps/api 同时引用，只放「跨服务通用」的定义。
 * Phase 0 仅包含与业务无关的基础类型与常量，不包含任何股票业务模型。
 * 股票 / 行情 / 财务 / 指标等领域模型属于后续阶段，禁止提前加入本包。
 */

/** 应用名称。前端、API、文档统一引用，避免多处硬编码。 */
export const APP_NAME = "InvestBox";

/** 当前开发阶段标识，便于前端与接口返回中直观看到进度。 */
export const PHASE = "phase-real-data-v1";

/**
 * 市场标识。
 * 当前阶段仅支持 A 股（CN），HK / US 为后续扩展预留。
 */
export type Market = "CN" | "HK" | "US";

/** 各市场的展示名称。 */
export const MARKET_LABELS: Record<Market, string> = {
  CN: "A 股",
  HK: "港股",
  US: "美股",
};

/** 当前已启用的市场。Phase 0 仅启用 A 股。 */
export const ENABLED_MARKETS: readonly Market[] = ["CN"];

/** 服务健康状态。 */
export type HealthState = "ok" | "degraded" | "error";

/** 服务标识。 */
export type ServiceName = "web" | "api" | "analysis";

/** 单项依赖检查结果。 */
export interface HealthCheck {
  state: HealthState;
  message?: string;
}

/**
 * 各服务健康检查接口的统一返回结构。
 * apps/api 的 /health、/health/db 与 services/analysis 的 /health 都遵循该结构。
 */
export interface HealthReport {
  /** 服务自身状态 */
  status: HealthState;
  /** 服务标识 */
  service: ServiceName;
  /** 服务版本 */
  version: string;
  /** 服务器时间（ISO 8601） */
  timestamp: string;
  /** 运行时环境，例如 development / production */
  environment: string;
  /** 附加依赖检查项，例如数据库连通性 */
  checks?: Record<string, HealthCheck>;
}

/* ---------------------------------------------------------------------------
 * 股票数据契约（Phase 1）
 * ---------------------------------------------------------------------------
 * 线上格式统一使用 snake_case，与 Python 分析服务的原生字段保持一致，
 * 避免在 Node 代理层做字段转换时引入不一致。
 */

/**
 * 交易所。
 * 当前 A 股实际使用 SSE / SZSE；BSE 用于兼容真实数据源返回的北交所标的，
 * HKEX / NASDAQ / NYSE 为后续扩展预留。
 */
export type StockExchange = "SSE" | "SZSE" | "BSE" | "HKEX" | "NASDAQ" | "NYSE";

/** 交易所展示名。 */
export const EXCHANGE_LABELS: Record<StockExchange, string> = {
  SSE: "上交所",
  SZSE: "深交所",
  BSE: "北交所",
  HKEX: "港交所",
  NASDAQ: "纳斯达克",
  NYSE: "纽交所",
};

/** 上市状态。 */
export type StockListStatus = "listed" | "delisted" | "paused" | "unknown";

/** 上市状态展示名。 */
export const LIST_STATUS_LABELS: Record<StockListStatus, string> = {
  listed: "上市",
  delisted: "退市",
  paused: "暂停上市",
  unknown: "未知",
};

/**
 * 数据源状态。
 * 用于明确告知前端「当前候选来自真实在线数据」还是「本地样本数据」，
 * 避免把样本数据误当成完整、权威的 A 股列表。
 */
export interface StockDataSourceInfo {
  provider: string;
  is_live: boolean;
  message: string;
}

/** 股票摘要，搜索结果与详情接口共用的最小信息集。 */
export interface StockSummary {
  market: Market;
  exchange: StockExchange;
  /** 不含后缀的 6 位代码，例如 600519 */
  symbol: string;
  /** 带交易所后缀的完整代码，例如 600519.SH */
  ts_code: string;
  /** 股票简称，例如 贵州茅台 */
  name: string;
  /** 公司全称，数据源未提供时为 null */
  full_name: string | null;
  /** 计价货币，例如 CNY */
  currency: string;
  status: StockListStatus;
}

/** 单条搜索命中，附带评分与匹配原因，便于解释排序结果。 */
export interface StockSearchHit extends StockSummary {
  score: number;
  /** 匹配方式，例如 code_exact / name_contains / pinyin_initials */
  match_type: string;
  /** 实际命中的字段值 */
  matched_on: string;
}

/** 股票搜索结果。 */
export interface StockSearchResult {
  query: string;
  count: number;
  items: StockSearchHit[];
  data_source: StockDataSourceInfo;
}

/**
 * 股票搜索返回条数上限。
 * 与 Python 分析服务 `/stocks/search` 的校验保持一致，
 * 修改时两边必须同步（跨语言常量无法自动共享）。
 */
export const STOCK_SEARCH_LIMIT_MAX = 50;

/** 股票详情。 */
export interface StockDetail extends StockSummary {
  /** 上市日期（YYYY-MM-DD）；数据源未提供时为 null */
  listed_date: string | null;
  pinyin: string | null;
  pinyin_initials: string | null;
  aliases: string[];
}

/** 股票详情接口的返回体。 */
export interface StockDetailResult {
  item: StockDetail;
  data_source: StockDataSourceInfo;
}

/* ---------------------------------------------------------------------------
 * 日线行情契约（Phase 2B-1）
 * ---------------------------------------------------------------------------
 * 只包含数据源给出的原始行情，**不含任何技术指标**（MA / MACD / RSI 等），
 * 也不做复权。指标计算属于后续阶段的独立层。
 *
 * 单位与 Tushare `daily` 接口保持一致，不在代理层做换算：
 * 价格 → 元；volume → 手；amount → 千元。
 */

/** 单条日线行情。 */
export interface StockDailyQuote {
  /** 不含后缀的 6 位代码，例如 600519 */
  symbol: string;
  /** 交易日（YYYY-MM-DD） */
  trade_date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  /** 成交量（手） */
  volume: number;
  /** 成交额（千元）；数据源未提供时为 null，不编造 */
  amount: number | null;
  /** 前收盘价（元）；数据源未提供时为 null，不编造 */
  pre_close: number | null;
}

/**
 * 日线行情接口的返回体。
 *
 * 数据来源与「是否为真实行情」只在 `data_source` 里说明一次
 * （`is_live`），**不会**重复写进每一条行情记录里。
 */
export interface StockDailyQuoteResult {
  symbol: string;
  ts_code: string;
  name: string;
  /** 本次实际返回的行情条数 */
  count: number;
  /** 按交易日升序 */
  items: StockDailyQuote[];
  data_source: StockDataSourceInfo;
}

/**
 * 日线行情的时间窗上限与默认值。
 * 与 Python 分析服务的 `quote_default_days` / `quote_max_days` 保持一致，
 * 修改时两边必须同步（跨语言常量无法自动共享）。
 */
export const STOCK_QUOTE_DAYS_DEFAULT = 120;
export const STOCK_QUOTE_DAYS_MAX = 1000;

/* ---------------------------------------------------------------------------
 * 单股研究契约（Phase 4.1）
 * ---------------------------------------------------------------------------
 * `GET /stocks/:symbol/research` 把某只股票**已有的**数据装配成一页：
 * 基础信息 + 日线行情 + 技术指标 + 财务 + 估值，以及逐域的数据可用性。
 *
 * 两条贯穿全篇的约定：
 *
 * 1. **缺失一律是 `null`，绝不用 0 顶替。** `pe: null` 与 `pe: 0` 是两件完全
 *    不同的事，前者是「没有这个值」，后者是「市盈率真的是 0」。
 * 2. **局部不可用不影响整体。** 某个数据域拿不到数据时，该域在 `data_status`
 *    里标成 `unavailable`，接口本身仍然返回 200。
 */

/** 研究页上的数据域。 */
export type StockResearchDomainKey =
  | "stock"
  | "quote"
  | "technical"
  | "financial"
  | "valuation";

/**
 * 单个数据域的可用程度。
 *
 * - `available`：该域所需的全部字段都有值
 * - `partial`：拿到了数据，但有一部分字段没有值（K 线不足导致 MA60 为空、
 *   财务报表未披露某个字段）
 * - `unavailable`：整个域都没有数据
 *
 * `partial` 与 `unavailable` 对用户的含义完全不同 —— 「有数据但缺一项」
 * 不该被说成「没有数据」。
 */
export type StockResearchDomainStatus = "available" | "partial" | "unavailable";

/** 研究页的整体数据状态。由四个数据域汇总，不含「股票基础信息」。 */
export type StockResearchOverallStatus = "ok" | "partial" | "unavailable";

/** 单个数据域的可用性说明。 */
export interface StockResearchDomainReport {
  key: StockResearchDomainKey;
  /** 展示名，例如「财务数据」 */
  label: string;
  status: StockResearchDomainStatus;
  /** 为什么是这个状态，可直接展示给用户 */
  message: string;
  /** 这一域的数据源标识；无数据域时为 null */
  provider: string | null;
  /** 是否为真实在线数据；不适用时为 null */
  is_live: boolean | null;
}

/** 逐域数据状态。 */
export interface StockResearchDataStatus {
  overall: StockResearchOverallStatus;
  domains: StockResearchDomainReport[];
}

/** 一段日线行情 + 最新一根快照。`items` 按交易日升序，供画折线图。 */
export interface StockQuoteSeries {
  count: number;
  /** 最新一根 K 线；没有行情时为 null */
  latest: StockDailyQuote | null;
  items: StockDailyQuote[];
}

/** 技术指标快照（与 Python 侧 `TechnicalMetrics` 一一对应）。 */
export interface StockTechnicalMetrics {
  symbol: string;
  /** 指标对应的交易日 */
  trade_date: string;
  /** 参与计算的有效 K 线数量 */
  bar_count: number;
  /** 价格口径，当前固定 `raw`（未复权） */
  price_basis: string;
  ma20: number | null;
  ma60: number | null;
  /** 新版指标快照增加；旧服务返回时可省略。 */
  ma120?: number | null;
  nxx_decision?: number | null;
  nxx_bull?: number | null;
  bbi?: number | null;
  expma12?: number | null;
  expma50?: number | null;
  ma120_trend?: "rising" | "falling" | "stable" | null;
  ma20_trend: "rising" | "falling" | "stable" | null;
  ma60_trend: "rising" | "falling" | "stable" | null;
  /** MACD 柱 = 2 × (DIF − DEA) */
  macd: number | null;
  macd_dif: number | null;
  macd_dea: number | null;
  /** 当日是否发生交叉（事实，不是买卖信号） */
  macd_signal: "golden_cross" | "death_cross" | "none" | null;
  /** RSI14（Wilder 平滑） */
  rsi: number | null;
  volume: number | null;
  volume_ma20: number | null;
}

/** 财务数据（某个报告期）。所有字段缺失时保持 null。 */
export interface StockFinancialMetrics {
  symbol: string;
  /** 报告期末日（YYYY-MM-DD） */
  report_period: string;
  /** 公告日；数据源未提供时为 null */
  ann_date: string | null;
  /** 营业收入（亿元） */
  revenue: number | null;
  /** 营业收入同比增长率（%） */
  revenue_growth: number | null;
  /** 归母净利润（亿元），可为负 */
  net_profit: number | null;
  /** 归母净利润同比增长率（%），可为负 */
  net_profit_growth: number | null;
  /** 加权平均净资产收益率（%） */
  roe: number | null;
  /** 经营活动现金流净额（亿元），可为负 */
  operating_cash_flow: number | null;
  /** 资产负债率（%） */
  debt_ratio: number | null;
}

/** 估值数据（某个交易日）。亏损公司 PE 为空是正常情况。 */
export interface StockValuationMetrics {
  symbol: string;
  /** 估值对应的行情交易日；数据源未提供时为 null */
  as_of_date: string | null;
  /** PE（TTM，倍），可为负 */
  pe: number | null;
  /** PB（MRQ，倍） */
  pb: number | null;
  /** 股息率（%） */
  dividend_yield: number | null;
  /** 总市值（元） */
  market_cap: number | null;
}

/** `GET /stocks/:symbol/research` 的返回体。 */
export interface StockResearchResult {
  stock: StockDetail;
  quote: StockQuoteSeries;
  /** 没有行情时为 null（技术指标是行情算出来的） */
  technical: StockTechnicalMetrics | null;
  /** 该股票没有财务数据时为 null */
  financial: StockFinancialMetrics | null;
  /** 该股票没有估值数据时为 null */
  valuation: StockValuationMetrics | null;
  data_status: StockResearchDataStatus;
  data_source: StockDataSourceInfo;
}

/** 单股研究走势图默认取多少个交易日（与 Python 侧 `quote_default_days` 一致）。 */
export const STOCK_RESEARCH_DAYS_DEFAULT = 120;

/** 统一错误响应体，所有服务的错误返回都遵循该结构。 */
export interface ApiErrorBody {
  error: string;
  message: string;
  details?: Record<string, unknown>;
}

/* ---------------------------------------------------------------------------
 * 筛选股票池契约（Phase 2B-3）
 * ---------------------------------------------------------------------------
 * 「字段可执行」与「股票池有数据」是两件事，必须分开表达：
 *
 * - `ScreeningFieldDefinition.executable`：引擎拿到值以后会不会比较（字段级）
 * - `ScreeningUniverseCapability`：这个股票池有没有这组数据（股票池级）
 *
 * 用某个股票池不具备的能力去筛选，会在执行前返回
 * `UNSUPPORTED_DATA_CAPABILITY`，而不是静默返回「0 只符合」。
 */

/** 可用股票池。 */
export type ScreeningUniverseName = "mock" | "a_share" | "a_share_all";

/**
 * 股票池的数据能力。
 *
 * `mock` 只有财务 / 估值模拟指标；`a_share` 有行情算出的技术指标、
 * 真实财务数据与真实估值数据（三路能力）。
 * 用某个股票池不具备的能力筛选，会在执行前返回
 * `UNSUPPORTED_DATA_CAPABILITY`，而不是静默返回「0 只符合」。
 */
export type ScreeningUniverseCapability = "financial" | "valuation" | "technical" | "market" | "identity";

/** 单个股票池的说明。 */
export interface ScreeningUniverseInfo {
  name: ScreeningUniverseName;
  capabilities: ScreeningUniverseCapability[];
}

/**
 * 单只标的在本次筛选中的**数据状态**。
 *
 * - `evaluated`：行情与规则所需指标都齐全，判断结果可信
 * - `insufficient`：有行情，但某些指标因 K 线不足而无值（缺失部分按不满足处理）
 * - `unavailable`：数据源没有提供这只标的的行情，**未参与判断**
 */
export type ScreeningDataStatus = "evaluated" | "insufficient" | "unavailable";

/* ---------------------------------------------------------------------------
 * 筛选引擎契约（Phase 2A）
 * ---------------------------------------------------------------------------
 * 核心原则：AI 负责理解（自然语言 → 结构化规则），程序负责计算（规则 → 候选股票）。
 * 大模型永远不参与「某只股票是否进入结果」的判断。
 */

/** 字段类型。`trend` / `technical` 在 Phase 2A 只建立规则类型，不可执行。 */
export type ScreeningFieldKind = "numeric" | "trend" | "technical" | "enum";

/** 字段业务分类。 */
export type ScreeningFieldCategory = "financial" | "valuation" | "market" | "trend" | "technical" | "identity";

/** 字段定义。 */
export interface ScreeningFieldDefinition {
  name: string;
  label: string;
  category: ScreeningFieldCategory;
  kind: ScreeningFieldKind;
  unit: string;
  description: string;
  min_value: number | null;
  max_value: number | null;
  allowed_values: string[];
  /** 当前阶段能否参与真实筛选计算 */
  executable: boolean;
  /** 不可执行时的原因，可直接展示给用户 */
  unsupported_reason: string;
  operators: string[];
}

/** operator 定义。 */
export interface ScreeningOperatorDefinition {
  operator: string;
  label: string;
}

/** `GET /screening/fields` 的返回体。 */
export interface ScreeningFieldsResponse {
  fields: ScreeningFieldDefinition[];
  operators: ScreeningOperatorDefinition[];
  /** 多日交叉能力；旧服务未提供时前端仅开放单日，避免窗口被静默忽略。 */
  crossing_window_max_days?: number;
  executable_kinds: ScreeningFieldKind[];
  /** 可用股票池及各自的数据能力；技术条件要用 a_share，财务条件要用 mock */
  universes: ScreeningUniverseInfo[];
  /** 未显式指定 `universe` 时使用的股票池 */
  default_universe: ScreeningUniverseName;
  /**
   * 默认股票池的数据来源。
   * 放在这里是为了让前端在**用户动手筛选之前**就能提示「这是模拟数据」，
   * 而不是等执行完才告知。
   */
  data_source: ScreeningDataSourceInfo;
  note: string;
}

/** 逻辑连接符。 */
export type ScreeningLogic = "and" | "or" | "not";

/** 字段引用：表示「与另一个字段的值比较」，例如 `MA20 > MA60`。 */
export interface ScreeningFieldReference {
  field_ref: string;
}

/**
 * 条件取值的全部合法形态。
 * `between` 用 `[下界, 上界]`，枚举字段用字符串，字段间比较用字段引用。
 */
export type ScreeningConditionValue =
  | number
  | string
  | number[]
  | ScreeningFieldReference;

/** 叶子条件。 */
export interface ScreeningConditionNode {
  field: string;
  operator: string;
  value?: ScreeningConditionValue;
  /** 交叉事件最近 1-20 个有效交易日；缺省为 1。 */
  lookback_days?: number;
  /** 连续状态末尾 1-20 根有效日线；缺省为 3，与交叉窗口独立。 */
  consecutive_days?: number;
}

/** 逻辑组。顶层 `logic` 可省略（默认 and）。 */
export interface ScreeningGroupNode {
  logic?: ScreeningLogic;
  conditions: ScreeningRuleNode[];
}

/** 规则树节点：条件或逻辑组。 */
export type ScreeningRuleNode = ScreeningConditionNode | ScreeningGroupNode;

/** 一条校验问题（errors 与 warnings 共用）。 */
export interface ScreeningIssue {
  code: string;
  message: string;
  /** 在规则树中的位置，例如 `conditions[0].conditions[1]` */
  path: string;
  field?: string;
  operator?: string;
}

/** `POST /screening/validate` 的返回体。 */
export interface ScreeningValidationReport {
  valid: boolean;
  errors: ScreeningIssue[];
  warnings: ScreeningIssue[];
  /** 仅在 valid 时给出；这是可以直接信任的规范化规则 */
  normalized_rule: ScreeningGroupNode | null;
  referenced_fields: string[];
  condition_count: number;
  max_depth: number;
}

/** 单个条件在某只股票上的判断结果。 */
export interface ScreeningConditionOutcome {
  path: string;
  field: string;
  /** 人类可读的条件描述，例如 `ROE >= 15%` */
  label: string;
  operator: string;
  expected: unknown;
  /**
   * 实际取值；为 null 表示该标的没有这个值（没有数据，或指标因数据不足无值）。
   * 数值字段是 number，状态 / 枚举字段（趋势、MACD 交叉事件）是 string。
   */
  actual: number | string | null;
  passed: boolean;
}

/**
 * 某只股票的筛选判断结果。
 *
 * 注意：`passed_rules` / `failed_rules` 只是逐个叶子条件的结果，用于解释；
 * 在 OR / NOT 结构下出现 failed 的叶子不代表该股票被淘汰，是否入选只看 `passed`。
 */
export interface ScreeningStockEvaluation {
  symbol: string;
  ts_code: string;
  name: string;
  market: Market;
  exchange: StockExchange;
  /** 各股票最新有效行情日；交叉比较该日及前一有效行情日，不要求全市场同日。 */
  trade_date?: string;
  /** 该标的的数据状态：`unavailable` 的标的不会出现在 matched / failed 里 */
  data_status: ScreeningDataStatus;
  passed: boolean;
  passed_rules: string[];
  failed_rules: string[];
  conditions: ScreeningConditionOutcome[];
}

/** 某条条件在整个股票池上的通过情况。 */
export interface ScreeningRuleStatistic {
  path: string;
  label: string;
  passed_count: number;
  failed_count: number;
}

/** 筛选数据来源。`kind === "mock"` 表示模拟数据，必须原样展示给用户。 */
export interface ScreeningDataSourceInfo {
  kind: string;
  provider: string;
  is_live: boolean;
  message: string;
}

/** 没有行情、未参与判断的标的（只有摘要信息）。 */
export interface ScreeningUnavailableStock {
  symbol: string;
  ts_code: string;
  name: string;
  market: Market;
  exchange: StockExchange;
}

/** `POST /screening/run` 的返回体。 */
export interface ScreeningRunResult {
  universe: ScreeningUniverseName;
  capabilities: ScreeningUniverseCapability[];
  /** 本轮考虑的标的总数（含没有行情的） */
  universe_size: number;
  /** 行情与规则所需指标都齐全、判断结果可信的标的数 */
  evaluated_count: number;
  /**
   * 有行情但指标不全（`insufficient`）的标的数。
   * 缺失的那部分指标按「不满足」处理，因此它们仍可能因为规则的 OR 分支入选。
   */
  skipped_count: number;
  /** 数据源没有提供行情、**未参与判断**的标的数 */
  data_unavailable_count: number;
  /** 符合条件的总数。注意：不受 limit 影响 */
  matched_count: number;
  /** 本次实际返回的条数 */
  returned_count: number;
  /** 是否因为 limit 被截断 */
  truncated: boolean;
  matched_stocks: ScreeningStockEvaluation[];
  failed_stocks: ScreeningStockEvaluation[];
  /** 没有行情、未参与判断的标的 */
  unavailable_stocks: ScreeningUnavailableStock[];
  rule_statistics: ScreeningRuleStatistic[];
  normalized_rule: ScreeningGroupNode;
  data_source: ScreeningDataSourceInfo;
}

/** 一条自然语言片段的解释。`kind === "assumption"` 表示这是默认假设，需要用户确认。 */
export interface ScreeningInterpretation {
  phrase: string;
  applied_as: string;
  note: string;
  kind: "literal" | "assumption";
  requires_confirmation: boolean;
}

/** `POST /screening/parse` 的返回体。 */
export interface ScreeningParseResult {
  text: string;
  /**
   * 解析器标识：`mock`（确定性词表）或 `llm`（OpenAI 兼容模型服务）。
   * 由服务端配置 `SCREENING_PARSER` 决定，前端不需要关心，只做展示。
   */
  parser: string;
  recognized: boolean;
  needs_confirmation: boolean;
  rule: ScreeningGroupNode | null;
  interpretations: ScreeningInterpretation[];
  warnings: string[];
}

/**
 * `POST /screening/parse` 解析失败时的错误码。
 *
 * - 503：解析器本身不可用（未配置 Key / 请求失败 / 超时）——过一会儿重试可能就好了
 * - 422：输出不可用（空响应 / 非法 JSON / 结构不对 / 字段或 operator 不支持 /
 *   表述模糊）——重试同样的输入不会变好，需要用户改说法
 *
 * 其中 `PARSER_AMBIGUOUS` 是刻意设计的出口：用户说了「ROE 比较高」却没给数字时，
 * 系统宁可明确报告「需要你补一个阈值」，也不自行编造一个用户没说的数值。
 */
export type ScreeningParseErrorCode =
  | "LLM_NOT_CONFIGURED"
  | "LLM_REQUEST_FAILED"
  | "LLM_TIMEOUT"
  | "LLM_EMPTY_RESPONSE"
  | "LLM_INVALID_JSON"
  | "LLM_INVALID_SCHEMA"
  | "LLM_UNPARSABLE"
  | "UNSUPPORTED_FIELD"
  | "UNSUPPORTED_OPERATOR"
  | "PARSER_AMBIGUOUS"
  | "VALIDATOR_ERROR";

/**
 * 可用的筛选股票池。
 * 顺序即展示顺序。
 *
 * 注意：**顺序不代表默认值**。后端 API 在不带 `universe` 时用 `mock`；
 * 而 `apps/web` 的智能选股页为了支持「ROE 大于 15 且 MA20 高于 MA60」
 * 这类混合条件，默认选中 `a_share`（见 `apps/web/lib/screening-flow.ts`）。
 * 修改时必须与 Python 侧 `app/screening/universes` 的注册表同步
 * （跨语言常量无法自动共享）。
 */
export const SCREENING_UNIVERSES = ["mock", "a_share", "a_share_all"] as const;

/** 单次筛选最多返回多少只入选股票（与 Python 侧校验保持一致）。 */
export const SCREENING_RUN_LIMIT_MAX = 200;

/* ---------------------------------------------------------------------------
 * 数据底座状态契约（Phase Real Data V1）
 * ---------------------------------------------------------------------------
 * 描述本地 SQLite 的同步状态，由 services/analysis 的 `GET /data/status` 返回。
 * 前端用它在首页 / /screening 顶部展示「现在这份数据是什么状态」。
 */

/** sync_state 表里 sync_status 的合法取值。 */
export type DataSyncStatus =
  | "pending"
  | "running"
  | "success"
  | "failed"
  | "waiting_for_source";

/** 单类数据的同步状态条目。 */
export interface DataSyncState {
  /** 数据类型：universe / daily_quote / daily_basic / financial / valuation / technical */
  data_type: string;
  /** 该数据源的最新交易日（YYYY-MM-DD），可能为 null */
  latest_trade_date: string | null;
  /**
   * 最近一次同步**尝试**时间（UTC，ISO 8601），失败也会写 —— 历史遗留名。
   *
   * 展示「同步时间」**不要**用它（会把一次失败的尝试说成「刚同步过」），
   * 用 `last_successful_sync_at`。保留这个字段只为兼容旧读取方。
   */
  last_synced_at: string | null;
  /** 最近一次同步**尝试**时间（UTC，ISO 8601），失败也写。 */
  last_attempted_at: string | null;
  /** 最近一次**真正成功**的同步时间（UTC，ISO 8601）；从未成功过则为 null。 */
  last_successful_sync_at: string | null;
  sync_status: DataSyncStatus;
  records_synced: number;
  notes: string | null;
}

/** 同步记录审计日志条目。 */
export interface DataSyncRecord {
  id: number;
  sync_type: string;
  trade_date: string | null;
  started_at: string;
  finished_at: string | null;
  status: "running" | "success" | "failed" | "partial";
  records_count: number;
  error_code: string | null;
  error_message: string | null;
  source: string | null;
}

/** `GET /data/status` 响应。 */
export interface DataStatusReport {
  /** 数据库文件绝对路径 */
  database_path: string;
  /** 底座是否已经同步到至少一笔 universe + daily_quotes + daily_basic */
  is_ready: boolean;
  /** 当 `is_ready=false` 时给出原因；成功时为 null */
  reason: string | null;
  /** 股票池中的标的数 */
  stock_count: number;
  /** 数据库里所有行情表里最新的那个交易日 */
  latest_trade_date: string | null;
  /** 各表的当前记录数 */
  counts: Record<string, number>;
  /** 每类数据源的同步状态 */
  sync_states: DataSyncState[];
  /** 最近 10 条同步记录（审计日志） */
  recent_sync_records: DataSyncRecord[];
  /** 前端直接拿来展示的提示语 */
  hint: string;
}
