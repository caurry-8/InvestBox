/**
 * 分析服务客户端。
 *
 * Node API 是前端访问后端能力的统一出口：股票数据与搜索由 Python 分析服务提供，
 * 这里负责转发并把它的问题翻译成统一的错误结构。
 *
 * 刻意使用 Node 内置的 `fetch`，不额外引入 HTTP 依赖。
 */

import type { ApiErrorBody } from "@investbox/shared";

import { config } from "../config.js";
import { describeError } from "../utils/errors.js";

/** 上游（分析服务）问题的统一封装，交由 API 的全局错误处理转换成响应。 */
export class AnalysisServiceError extends Error {
  readonly status: number;
  readonly body: ApiErrorBody;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.name = "AnalysisServiceError";
    this.status = status;
    this.body = body;
  }
}

export interface AnalysisQuery {
  [key: string]: string | number | undefined;
}

export interface AnalysisRequestOptions {
  query?: AnalysisQuery;
  /** HTTP 方法，默认 GET */
  method?: "GET" | "POST";
  /** POST 时的 JSON 请求体 */
  body?: unknown;
  /**
   * 本次请求的超时（毫秒）。缺省用 `config.analysis.timeoutMs`。
   *
   * `/screening/parse` 会显式传一个更长的值：llm 模式下它要等一次真实模型调用，
   * 用默认的 5 秒会让所有 LLM 解析都在代理层被掐断。
   */
  timeoutMs?: number;
}

const CODE_SERVICE_UNAVAILABLE = "ANALYSIS_SERVICE_UNAVAILABLE";
const CODE_TIMEOUT = "ANALYSIS_TIMEOUT";
const CODE_INVALID_RESPONSE = "ANALYSIS_INVALID_RESPONSE";
const CODE_UPSTREAM_ERROR = "UPSTREAM_ERROR";
const STATUS_BAD_GATEWAY = 502;
const STATUS_UNAVAILABLE = 503;

function buildUrl(path: string, query: AnalysisQuery | undefined): URL {
  const url = new URL(path, config.analysis.baseUrl);

  for (const [key, value] of Object.entries(query ?? {})) {
    if (value === undefined || value === null || `${value}` === "") continue;
    url.searchParams.set(key, String(value));
  }

  return url;
}

/** 把上游返回体规范化成统一错误结构。 */
function normalizeErrorBody(payload: unknown, status: number): ApiErrorBody {
  if (payload !== null && typeof payload === "object") {
    const record = payload as Record<string, unknown>;
    const code = typeof record.error === "string" ? record.error : undefined;
    const message = typeof record.message === "string" ? record.message : undefined;

    if (code && message) {
      // details 里带着逐条问题（例如筛选规则的具体错误），必须原样保留
      const details =
        record.details !== null && typeof record.details === "object"
          ? (record.details as Record<string, unknown>)
          : undefined;

      return details ? { error: code, message, details } : { error: code, message };
    }

    // 兼容 FastAPI 默认的 {detail: ...} 结构
    if (typeof record.detail === "string") {
      return { error: CODE_UPSTREAM_ERROR, message: record.detail };
    }
  }

  return {
    error: CODE_UPSTREAM_ERROR,
    message: `分析服务返回了 ${status} 状态码。`,
  };
}

function parseJson(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

/**
 * 请求分析服务。
 *
 * - 上游返回非 2xx：原样透传状态码与错误结构（含 `details` 里的逐条问题）。
 * - 上游不可达返回 503；请求超时返回 504 `ANALYSIS_TIMEOUT`。
 */
export async function requestAnalysis<T>(
  path: string,
  options: AnalysisRequestOptions = {},
): Promise<T> {
  const url = buildUrl(path, options.query);
  const method = options.method ?? "GET";
  const timeoutMs = options.timeoutMs ?? config.analysis.timeoutMs;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const isScreeningRun = path === "/screening/run";
  const startedAt = performance.now();
  let outcome = "error";
  let status: number | undefined;

  const headers: Record<string, string> = { accept: "application/json" };
  if (options.body !== undefined) {
    headers["content-type"] = "application/json";
  }

  try {
    const response = await fetch(url, {
      method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: controller.signal,
    });
    // 其他接口保留原有的响应头超时策略；筛选预算覆盖完整响应读取。
    if (!isScreeningRun) clearTimeout(timer);
    const payload = parseJson(await response.text());
    status = response.status;

    if (!response.ok) {
      throw new AnalysisServiceError(response.status, normalizeErrorBody(payload, response.status));
    }
    if (payload === null) {
      throw new AnalysisServiceError(STATUS_BAD_GATEWAY, {
        error: CODE_INVALID_RESPONSE,
        message: "分析服务返回内容无法解析为 JSON。",
      });
    }
    outcome = "completed";
    return payload as T;
  } catch (error) {
    if (error instanceof AnalysisServiceError) {
      status = error.status;
      throw error;
    }
    if (controller.signal.aborted || (error instanceof Error && error.name === "AbortError")) {
      outcome = "timeout";
      status = 504;
      throw new AnalysisServiceError(504, {
        error: CODE_TIMEOUT,
        message: isScreeningRun
          ? `筛选请求超时（等待超过 ${timeoutMs} 毫秒），请稍后重试。`
          : `分析服务请求超时（等待超过 ${timeoutMs} 毫秒），请稍后重试。`,
      });
    }
    outcome = "unavailable";
    status = STATUS_UNAVAILABLE;
    throw new AnalysisServiceError(STATUS_UNAVAILABLE, {
      error: CODE_SERVICE_UNAVAILABLE,
      message: `分析服务暂时不可用（${config.analysis.baseUrl}）：${describeError(error)}`,
    });
  } finally {
    clearTimeout(timer);
    if (isScreeningRun) {
      console.info("[api] screening/run", {
        outcome,
        status,
        durationMs: Math.round(performance.now() - startedAt),
        timeoutMs,
      });
    }
  }
}
