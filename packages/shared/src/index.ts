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
export const PHASE = "phase-1";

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
  pinyin: string | null;
  pinyin_initials: string | null;
  aliases: string[];
}

/** 股票详情接口的返回体。 */
export interface StockDetailResult {
  item: StockDetail;
  data_source: StockDataSourceInfo;
}

/** 统一错误响应体，所有服务的错误返回都遵循该结构。 */
export interface ApiErrorBody {
  error: string;
  message: string;
  details?: Record<string, unknown>;
}
