/**
 * 筛选路由测试。
 *
 * 与 stocks.test.ts 同样的做法：起真实 Express 实例，
 * 只把「发往分析服务的请求」替换成桩，覆盖转发、本地校验与降级。
 */

import assert from "node:assert/strict";
import { once } from "node:events";
import type { Server } from "node:http";
import type { AddressInfo } from "node:net";
import { after, before, beforeEach, describe, it } from "node:test";

import { createApp } from "../app.js";
import { config } from "../config.js";

const originalFetch = globalThis.fetch;
const analysisOrigin = new URL(config.analysis.baseUrl).origin;

type FetchInput = Parameters<typeof fetch>[0];
type FetchInit = Parameters<typeof fetch>[1];

let server: Server;
let baseUrl: string;
let lastAnalysisRequest: { url: URL; method: string; body: unknown } | null = null;

function toUrl(input: FetchInput): URL {
  if (input instanceof URL) return input;
  if (typeof input === "string") return new URL(input);
  return new URL((input as { url: string }).url);
}

/** 只拦截发往分析服务的请求，其余（例如测试自身的 HTTP 调用）走真实 fetch。 */
function stubAnalysisFetch(handler: (url: URL) => Response): void {
  globalThis.fetch = (async (input: FetchInput, init?: FetchInit) => {
    const url = toUrl(input);

    if (url.origin === analysisOrigin) {
      const rawBody = init?.body;
      lastAnalysisRequest = {
        url,
        method: init?.method ?? "GET",
        body: typeof rawBody === "string" ? JSON.parse(rawBody) : undefined,
      };
      return handler(url);
    }

    return originalFetch(input, init);
  }) as typeof fetch;
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

async function request(
  path: string,
  init?: RequestInit,
): Promise<{ status: number; body: unknown }> {
  const response = await originalFetch(`${baseUrl}${path}`, {
    headers: { accept: "application/json", "content-type": "application/json" },
    ...init,
  });
  return { status: response.status, body: await response.json() };
}

before(async () => {
  server = createApp().listen(0);
  await once(server, "listening");
  baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

after(async () => {
  globalThis.fetch = originalFetch;
  server.close();
});

beforeEach(() => {
  lastAnalysisRequest = null;
  globalThis.fetch = originalFetch;
});

const SAMPLE_RULE = {
  logic: "and",
  conditions: [{ field: "roe", operator: ">=", value: 15 }],
};

describe("GET /screening/fields", () => {
  it("透传字段注册表", async () => {
    const payload = { fields: [{ name: "roe", executable: true }], operators: [] };
    stubAnalysisFetch(() => jsonResponse(200, payload));

    const { status, body } = await request("/screening/fields");
    assert.equal(status, 200);
    assert.deepEqual(body, payload);
    assert.equal(lastAnalysisRequest?.method, "GET");
  });
});

describe("POST /screening/validate", () => {
  it("以 POST + JSON 体转发", async () => {
    const payload = { valid: true, errors: [], warnings: [] };
    stubAnalysisFetch(() => jsonResponse(200, payload));

    const { status, body } = await request("/screening/validate", {
      method: "POST",
      body: JSON.stringify(SAMPLE_RULE),
    });

    assert.equal(status, 200);
    assert.deepEqual(body, payload);
    assert.equal(lastAnalysisRequest?.method, "POST");
    assert.deepEqual(lastAnalysisRequest?.body, SAMPLE_RULE);
  });

  it("请求体不是对象时返回 400，且不请求分析服务", async () => {
    stubAnalysisFetch(() => {
      throw new Error("不应请求分析服务");
    });

    const { status, body } = await request("/screening/validate", {
      method: "POST",
      body: JSON.stringify([1, 2, 3]),
    });

    assert.equal(status, 400);
    assert.equal((body as { error: string }).error, "VALIDATION_ERROR");
    assert.equal(lastAnalysisRequest, null);
  });
});

describe("POST /screening/run", () => {
  it("原样转发均线关系、数值及 MACD 组合条件", async () => {
    const rule = {
      universe: "a_share", logic: "and", conditions: [
        { field: "ma5", operator: "crosses_above", value: { field_ref: "ma20" } },
        { field: "ma10", operator: "crosses_below", value: { field_ref: "ma60" } },
        { field: "ma20", operator: ">", value: 5 },
        { field: "macd_signal", operator: "=", value: "golden_cross" },
        { field: "macd_signal", operator: "=", value: "death_cross", lookback_days: 5 },
        { field: "close", operator: "crosses_above", value: { field_ref: "ma60" }, lookback_days: 20 },
      ],
    };
    const payload = { matched_count: 0, matched_stocks: [], normalized_rule: rule };
    stubAnalysisFetch(() => jsonResponse(200, payload));
    const { status, body } = await request("/screening/run", {
      method: "POST", body: JSON.stringify(rule),
    });
    assert.equal(status, 200);
    assert.deepEqual(lastAnalysisRequest?.body, rule);
    assert.deepEqual(body, payload);
  });

  it("透传筛选结果", async () => {
    const payload = {
      universe_size: 16,
      matched_count: 1,
      matched_stocks: [{ symbol: "600519", name: "贵州茅台", passed: true }],
      failed_stocks: [],
      rule_statistics: [],
      normalized_rule: SAMPLE_RULE,
      data_source: { kind: "mock", is_live: false, provider: "mock-metrics", message: "模拟数据" },
    };
    stubAnalysisFetch(() => jsonResponse(200, payload));

    const { status, body } = await request("/screening/run", {
      method: "POST",
      body: JSON.stringify(SAMPLE_RULE),
    });

    assert.equal(status, 200);
    assert.deepEqual(body, payload);
  });

  it("不支持的股票池在本地拦截", async () => {
    stubAnalysisFetch(() => {
      throw new Error("不应请求分析服务");
    });

    const { status, body } = await request("/screening/run", {
      method: "POST",
      body: JSON.stringify({ ...SAMPLE_RULE, universe: "tushare" }),
    });

    assert.equal(status, 400);
    assert.equal((body as { error: string }).error, "UNSUPPORTED_UNIVERSE");
    assert.equal(lastAnalysisRequest, null);
  });

  it("上游 400 的 details 会被保留", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(400, {
        error: "INVALID_RULE",
        message: "筛选规则不合法",
        details: {
          errors: [
            { code: "UNKNOWN_FIELD", message: "未知字段", path: "conditions[0]" },
          ],
        },
      }),
    );

    const { status, body } = await request("/screening/run", {
      method: "POST",
      body: JSON.stringify(SAMPLE_RULE),
    });

    assert.equal(status, 400);

    const record = body as { error: string; details?: { errors?: unknown[] } };
    assert.equal(record.error, "INVALID_RULE");
    assert.equal(record.details?.errors?.length, 1);
  });

  it("分析服务不可达时返回 503", async () => {
    stubAnalysisFetch(() => {
      throw new Error("connect ECONNREFUSED 127.0.0.1:8000");
    });

    const { status, body } = await request("/screening/run", {
      method: "POST",
      body: JSON.stringify(SAMPLE_RULE),
    });

    assert.equal(status, 503);
    assert.equal((body as { error: string }).error, "ANALYSIS_SERVICE_UNAVAILABLE");
  });

  it("上游请求取消被分类为 504 超时，返回可读提示", async () => {
    stubAnalysisFetch(() => {
      throw new DOMException("This operation was aborted", "AbortError");
    });
    const { status, body } = await request("/screening/run", {
      method: "POST", body: JSON.stringify(SAMPLE_RULE),
    });
    const error = body as { error: string; message: string };
    assert.equal(status, 504);
    assert.equal(error.error, "ANALYSIS_TIMEOUT");
    assert.match(error.message, /筛选请求超时/);
    assert.doesNotMatch(error.message, /20:|aborted/);
  });
});

describe("POST /screening/parse", () => {
  it("转发前会 trim 文本", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(200, {
        text: "ROE较高",
        parser: "mock",
        recognized: true,
        needs_confirmation: true,
        rule: SAMPLE_RULE,
        interpretations: [],
        warnings: [],
      }),
    );

    await request("/screening/parse", {
      method: "POST",
      body: JSON.stringify({ text: "  ROE较高  " }),
    });

    assert.deepEqual(lastAnalysisRequest?.body, { text: "ROE较高" });
  });

  it("空文本返回 400，且不请求分析服务", async () => {
    stubAnalysisFetch(() => {
      throw new Error("不应请求分析服务");
    });

    for (const payload of [{ text: "" }, { text: "   " }, {}]) {
      const { status, body } = await request("/screening/parse", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      assert.equal(status, 400, JSON.stringify(payload));
      assert.equal((body as { error: string }).error, "VALIDATION_ERROR");
    }

    assert.equal(lastAnalysisRequest, null);
  });

  it("LLM 模式下的解析结果原样透传（含 parser 标识）", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(200, {
        text: "ROE大于15%",
        parser: "llm",
        recognized: true,
        needs_confirmation: false,
        rule: SAMPLE_RULE,
        interpretations: [],
        warnings: [],
      }),
    );

    const { status, body } = await request("/screening/parse", {
      method: "POST",
      body: JSON.stringify({ text: "ROE大于15%" }),
    });

    assert.equal(status, 200);
    assert.equal((body as { parser: string }).parser, "llm");
  });

  it("解析器的 422 错误码与状态码原样透传", async () => {
    // 用户说了模糊表述、模型明确报「无法确定阈值」—— 这是协议内的正常出口，
    // 必须让前端拿到 PARSER_AMBIGUOUS，而不是被压成笼统的 502。
    for (const [status, code] of [
      [422, "PARSER_AMBIGUOUS"],
      [422, "UNSUPPORTED_FIELD"],
      [422, "LLM_INVALID_JSON"],
      [503, "LLM_NOT_CONFIGURED"],
      [503, "LLM_TIMEOUT"],
    ] as const) {
      stubAnalysisFetch(() =>
        jsonResponse(status, { error: code, message: `模拟 ${code}` }),
      );

      const result = await request("/screening/parse", {
        method: "POST",
        body: JSON.stringify({ text: "ROE比较高" }),
      });

      assert.equal(result.status, status, code);
      assert.equal((result.body as { error: string }).error, code);
    }
  });
});

describe("回归", () => {
  it("只有 run 使用独立超时，其他接口保持各自预算", async (t) => {
    const timers = t.mock.method(globalThis, "setTimeout");
    stubAnalysisFetch(() => jsonResponse(200, {}));
    for (const [path, method, body, budget] of [
      ["/screening/run", "POST", SAMPLE_RULE, config.analysis.runTimeoutMs],
      ["/screening/validate", "POST", SAMPLE_RULE, config.analysis.timeoutMs],
      ["/screening/fields", "GET", undefined, config.analysis.timeoutMs],
      ["/screening/parse", "POST", { text: "MA20大于5" }, config.analysis.parseTimeoutMs],
      ["/stocks/search?q=600519", "GET", undefined, config.analysis.timeoutMs],
    ] as const) {
      const start = timers.mock.calls.length;
      assert.equal((await request(path, { method, body: body ? JSON.stringify(body) : undefined })).status, 200);
      const budgets = timers.mock.calls.slice(start).map((call) => call.arguments[1]);
      assert.ok(budgets.includes(budget), path);
      if (budget !== config.analysis.runTimeoutMs) {
        assert.ok(!budgets.includes(config.analysis.runTimeoutMs), path);
      }
    }
  });
  it("筛选接口异常不影响健康检查与股票搜索", async () => {
    stubAnalysisFetch(() => {
      throw new Error("boom");
    });

    assert.equal((await request("/health")).status, 200);
    assert.equal((await request("/stocks/999999")).status, 503);
  });

  it("根路由列出了筛选接口", async () => {
    const { body } = await request("/");
    const endpoints = (body as { endpoints: string[] }).endpoints;
    assert.ok(endpoints.includes("/screening/run"));
    assert.ok(endpoints.includes("/stocks/search"));
  });
});
