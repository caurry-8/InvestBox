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
export const PHASE = "phase-0";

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
