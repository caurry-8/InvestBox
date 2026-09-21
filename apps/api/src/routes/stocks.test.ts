/**
 * 股票路由测试。
 *
 * 用 Node 内置的 `node:test` + 全局 `fetch` 打桩，不引入额外的测试依赖：
 * 起一个真实的 Express 实例，只把「发往分析服务的请求」替换成桩，
 * 以覆盖"分析服务返回异常 / 完全不可用"时的降级行为。
 */

import assert from "node:assert/strict";
import type { Server } from "node:http";
import type { AddressInfo } from "node:net";
import { once } from "node:events";
import { after, before, beforeEach, describe, it } from "node:test";

import { STOCK_QUOTE_DAYS_MAX } from "@investbox/shared";

import { createApp } from "../app.js";
import { config } from "../config.js";

const originalFetch = globalThis.fetch;
const analysisOrigin = new URL(config.analysis.baseUrl).origin;

// 从 fetch 签名推导入参类型，避免依赖 DOM lib 里的 RequestInfo / Request。
type FetchInput = Parameters<typeof fetch>[0];
type FetchInit = Parameters<typeof fetch>[1];

let server: Server;
let baseUrl: string;
let lastAnalysisUrl: URL | null = null;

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
      lastAnalysisUrl = url;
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

async function get(path: string): Promise<{ status: number; body: unknown }> {
  const response = await originalFetch(`${baseUrl}${path}`, {
    headers: { accept: "application/json" },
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
  lastAnalysisUrl = null;
  globalThis.fetch = originalFetch;
});

describe("参数校验（不依赖分析服务）", () => {
  it("查询关键词为空时返回 400，且不请求分析服务", async () => {
    stubAnalysisFetch(() => {
      throw new Error("不应请求分析服务");
    });

    for (const path of ["/stocks/search", "/stocks/search?q=", "/stocks/search?q=%20%20"]) {
      const { status, body } = await get(path);
      assert.equal(status, 400);
      assert.equal((body as { error: string }).error, "VALIDATION_ERROR");
      assert.ok((body as { message: string }).message.length > 0);
    }

    assert.equal(lastAnalysisUrl, null);
  });

  it("limit 非法时返回 400", async () => {
    for (const limit of ["abc", "-1", "51", "1.5"]) {
      const { status, body } = await get(`/stocks/search?q=%E8%8C%85%E5%8F%B0&limit=${limit}`);
      assert.equal(status, 400, limit);
      assert.equal((body as { error: string }).error, "VALIDATION_ERROR", limit);
    }
  });

  it("转发时对 q 做 trim，并透传 limit", async () => {
    stubAnalysisFetch(() => jsonResponse(200, { query: "茅台", count: 0, items: [], data_source: {} }));

    await get("/stocks/search?q=%20%E8%8C%85%E5%8F%B0%20&limit=3");

    assert.ok(lastAnalysisUrl);
    assert.equal(lastAnalysisUrl.searchParams.get("q"), "茅台");
    assert.equal(lastAnalysisUrl.searchParams.get("limit"), "3");
  });

  it("未提供 limit 时不向下游传该参数", async () => {
    stubAnalysisFetch(() => jsonResponse(200, { query: "茅台", count: 0, items: [], data_source: {} }));

    await get("/stocks/search?q=%E8%8C%85%E5%8F%B0");

    assert.ok(lastAnalysisUrl);
    assert.equal(lastAnalysisUrl.searchParams.has("limit"), false);
  });
});

describe("正常透传", () => {
  it("分析服务的成功响应被原样返回", async () => {
    const payload = {
      query: "茅台",
      count: 1,
      items: [{ name: "贵州茅台", symbol: "600519", exchange: "SSE", score: 900 }],
      data_source: { provider: "local-seed", is_live: false, message: "本地样本数据" },
    };
    stubAnalysisFetch(() => jsonResponse(200, payload));

    const { status, body } = await get("/stocks/search?q=%E8%8C%85%E5%8F%B0");
    assert.equal(status, 200);
    assert.deepEqual(body, payload);
  });

  it("详情接口透传", async () => {
    const payload = { item: { name: "贵州茅台", symbol: "600519" }, data_source: {} };
    stubAnalysisFetch(() => jsonResponse(200, payload));

    const { status, body } = await get("/stocks/600519");
    assert.equal(status, 200);
    assert.deepEqual(body, payload);
    assert.ok(lastAnalysisUrl?.pathname.endsWith("/stocks/600519"));
  });
});

describe("分析服务异常时的降级", () => {
  it("上游 404 原样透传", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(404, { error: "NOT_FOUND", message: "未找到股票：999999" }),
    );

    const { status, body } = await get("/stocks/999999");
    assert.equal(status, 404);
    assert.equal((body as { error: string }).error, "NOT_FOUND");
  });

  it("数据源降级的 503 原样透传", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(503, {
        error: "STOCK_DATA_UNAVAILABLE",
        message: "股票数据源当前不可用，搜索暂时无法提供服务。",
      }),
    );

    const { status, body } = await get("/stocks/search?q=%E8%8C%85%E5%8F%B0");
    assert.equal(status, 503);
    assert.equal((body as { error: string }).error, "STOCK_DATA_UNAVAILABLE");
  });

  it("分析服务不可达时返回 503 而不是崩溃", async () => {
    stubAnalysisFetch(() => {
      throw new Error("connect ECONNREFUSED 127.0.0.1:8000");
    });

    const { status, body } = await get("/stocks/search?q=%E8%8C%85%E5%8F%B0");
    assert.equal(status, 503);
    assert.equal((body as { error: string }).error, "ANALYSIS_SERVICE_UNAVAILABLE");
    assert.match((body as { message: string }).message, /ECONNREFUSED/);
  });

  it("AggregateError 的空 message 会被展开成可读信息", async () => {
    stubAnalysisFetch(() => {
      throw new AggregateError([
        new Error("connect ECONNREFUSED ::1:8000"),
        new Error("connect ECONNREFUSED 127.0.0.1:8000"),
      ]);
    });

    const { status, body } = await get("/stocks/search?q=%E8%8C%85%E5%8F%B0");
    assert.equal(status, 503);

    const message = (body as { message: string }).message;
    assert.ok(message.length > 0);
    assert.match(message, /127\.0\.0\.1:8000/);
  });

  it("上游返回非 JSON 时返回 502", async () => {
    stubAnalysisFetch(() => new Response("<html>gateway error</html>", { status: 200 }));

    const { status, body } = await get("/stocks/search?q=%E8%8C%85%E5%8F%B0");
    assert.equal(status, 502);
    assert.equal((body as { error: string }).error, "ANALYSIS_INVALID_RESPONSE");
  });

  it("FastAPI 默认的 detail 结构会被规范化", async () => {
    stubAnalysisFetch(() => jsonResponse(422, { detail: "参数不合法" }));

    const { status, body } = await get("/stocks/search?q=%E8%8C%85%E5%8F%B0");
    assert.equal(status, 422);
    assert.equal((body as { error: string }).error, "UPSTREAM_ERROR");
    assert.equal((body as { message: string }).message, "参数不合法");
  });

  it("分析服务异常不影响健康检查", async () => {
    stubAnalysisFetch(() => {
      throw new Error("boom");
    });

    const { status } = await get("/health");
    assert.equal(status, 200);
  });
});

describe("日线行情代理", () => {
  it("转发到分析服务的 /stocks/:symbol/daily 并原样返回", async () => {
    const payload = {
      symbol: "600519",
      ts_code: "600519.SH",
      name: "贵州茅台",
      count: 1,
      items: [
        {
          symbol: "600519",
          trade_date: "2026-09-18",
          open: 1559.59,
          high: 1583.12,
          low: 1554.46,
          close: 1578.09,
          volume: 26262,
          amount: 4120021.95,
          pre_close: 1576.3,
        },
      ],
      data_source: { provider: "local-seed-quotes", is_live: false, message: "样本行情" },
    };
    stubAnalysisFetch(() => jsonResponse(200, payload));

    const { status, body } = await get("/stocks/600519/daily");

    assert.equal(status, 200);
    assert.deepEqual(body, payload);
    assert.equal(lastAnalysisUrl?.pathname, "/stocks/600519/daily");
  });

  it("透传 days / start_date / end_date", async () => {
    stubAnalysisFetch(() => jsonResponse(200, { count: 0, items: [], data_source: {} }));

    await get("/stocks/600519/daily?days=30&start_date=2026-01-01&end_date=2026-09-18");

    assert.ok(lastAnalysisUrl);
    assert.equal(lastAnalysisUrl.searchParams.get("days"), "30");
    assert.equal(lastAnalysisUrl.searchParams.get("start_date"), "2026-01-01");
    assert.equal(lastAnalysisUrl.searchParams.get("end_date"), "2026-09-18");
  });

  it("未提供时间窗参数时不向下游传这些键", async () => {
    stubAnalysisFetch(() => jsonResponse(200, { count: 0, items: [], data_source: {} }));

    await get("/stocks/600519/daily");

    assert.ok(lastAnalysisUrl);
    for (const key of ["days", "start_date", "end_date"]) {
      assert.equal(lastAnalysisUrl.searchParams.has(key), false, key);
    }
  });

  it("带后缀 / 前缀的代码原样进入路径", async () => {
    stubAnalysisFetch(() => jsonResponse(200, { count: 0, items: [], data_source: {} }));

    await get("/stocks/600519.SH/daily");
    assert.equal(lastAnalysisUrl?.pathname, "/stocks/600519.SH/daily");

    await get("/stocks/sh600519/daily");
    assert.equal(lastAnalysisUrl?.pathname, "/stocks/sh600519/daily");
  });

  it("days 非法时返回 400，且不请求分析服务", async () => {
    stubAnalysisFetch(() => {
      throw new Error("不应请求分析服务");
    });

    for (const days of ["0", "-1", String(STOCK_QUOTE_DAYS_MAX + 1), "abc", "1.5"]) {
      const { status, body } = await get(`/stocks/600519/daily?days=${days}`);
      assert.equal(status, 400, days);
      assert.equal((body as { error: string }).error, "VALIDATION_ERROR", days);
      assert.match((body as { message: string }).message, /days/);
    }

    assert.equal(lastAnalysisUrl, null);
  });

  it("日期格式非法时返回 400，且不请求分析服务", async () => {
    stubAnalysisFetch(() => {
      throw new Error("不应请求分析服务");
    });

    for (const query of ["start_date=20260101", "end_date=2026/09/18", "start_date=x"]) {
      const { status, body } = await get(`/stocks/600519/daily?${query}`);
      assert.equal(status, 400, query);
      assert.equal((body as { error: string }).error, "VALIDATION_ERROR", query);
    }

    assert.equal(lastAnalysisUrl, null);
  });

  it("上游 404 原样透传", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(404, { error: "NOT_FOUND", message: "未找到股票：999999" }),
    );

    const { status, body } = await get("/stocks/999999/daily");
    assert.equal(status, 404);
    assert.equal((body as { error: string }).error, "NOT_FOUND");
  });

  it("行情源不可用的 503 原样透传", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(503, {
        error: "QUOTE_PROVIDER_REQUEST_FAILED",
        message: "Tushare 请求失败：连接超时",
      }),
    );

    const { status, body } = await get("/stocks/600519/daily");
    assert.equal(status, 503);
    assert.equal((body as { error: string }).error, "QUOTE_PROVIDER_REQUEST_FAILED");
  });

  it("上游 400 的 details 会被保留", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(400, {
        error: "VALIDATION_ERROR",
        message: "start_date 不能晚于 end_date",
        details: { start_date: "2026-09-01", end_date: "2026-08-01" },
      }),
    );

    const { status, body } = await get("/stocks/600519/daily");
    assert.equal(status, 400);
    assert.ok((body as { details?: unknown }).details);
  });

  it("分析服务不可达时返回 503 而不是崩溃", async () => {
    stubAnalysisFetch(() => {
      throw new Error("connect ECONNREFUSED 127.0.0.1:8000");
    });

    const { status, body } = await get("/stocks/600519/daily");
    assert.equal(status, 503);
    assert.equal((body as { error: string }).error, "ANALYSIS_SERVICE_UNAVAILABLE");
  });

  it("行情接口异常不影响详情与搜索", async () => {
    stubAnalysisFetch(() => {
      throw new Error("boom");
    });

    assert.equal((await get("/stocks/600519/daily")).status, 503);
    assert.equal((await get("/health")).status, 200);
    assert.equal((await get("/stocks/600519")).status, 503);
  });

  it("根路由列出了行情接口", async () => {
    const { body } = await get("/");
    const endpoints = (body as { endpoints: string[] }).endpoints;
    assert.ok(endpoints.includes("/stocks/:symbol/daily"));
  });
});

describe("单股研究代理", () => {
  const RESEARCH_PAYLOAD = {
    stock: { symbol: "600519", ts_code: "600519.SH", name: "贵州茅台", market: "CN" },
    quote: { count: 30, latest: { trade_date: "2026-09-18", close: 1578.09 }, items: [] },
    technical: { ma20: 1530.2, ma60: null, macd: null, rsi: 57.1 },
    financial: { report_period: "2026-06-30", roe: 18.6, debt_ratio: null },
    valuation: { as_of_date: "2026-09-19", pe: 24.5, pb: 8.1 },
    data_status: {
      overall: "partial",
      domains: [
        { key: "quote", label: "日线行情", status: "available", message: "", provider: "x", is_live: false },
        { key: "financial", label: "财务数据", status: "unavailable", message: "不可用", provider: null, is_live: null },
      ],
    },
    data_source: { provider: "local-seed", is_live: false, message: "样本数据" },
  };

  it("转发到分析服务的 /stocks/:symbol/research 并原样返回", async () => {
    stubAnalysisFetch(() => jsonResponse(200, RESEARCH_PAYLOAD));

    const { status, body } = await get("/stocks/600519/research");

    assert.equal(status, 200);
    assert.deepEqual(body, RESEARCH_PAYLOAD);
    assert.equal(lastAnalysisUrl?.pathname, "/stocks/600519/research");
  });

  it("透传 days，未提供时不向下游传该键", async () => {
    stubAnalysisFetch(() => jsonResponse(200, {}));

    await get("/stocks/600519/research?days=60");
    assert.equal(lastAnalysisUrl?.searchParams.get("days"), "60");

    await get("/stocks/600519/research");
    assert.equal(lastAnalysisUrl?.searchParams.has("days"), false);
  });

  it("带后缀 / 前缀的代码原样进入路径", async () => {
    stubAnalysisFetch(() => jsonResponse(200, {}));

    await get("/stocks/600519.SH/research");
    assert.equal(lastAnalysisUrl?.pathname, "/stocks/600519.SH/research");

    await get("/stocks/sh600519/research");
    assert.equal(lastAnalysisUrl?.pathname, "/stocks/sh600519/research");
  });

  it("days 非法时返回 400，且不请求分析服务", async () => {
    stubAnalysisFetch(() => {
      throw new Error("不应请求分析服务");
    });

    for (const days of ["0", "-1", String(STOCK_QUOTE_DAYS_MAX + 1), "abc", "1.5"]) {
      const { status, body } = await get(`/stocks/600519/research?days=${days}`);
      assert.equal(status, 400, days);
      assert.equal((body as { error: string }).error, "VALIDATION_ERROR", days);
    }

    assert.equal(lastAnalysisUrl, null);
  });

  it("未知代码的 404 原样透传", async () => {
    stubAnalysisFetch(() =>
      jsonResponse(404, { error: "NOT_FOUND", message: "未找到股票：999999" }),
    );

    const { status, body } = await get("/stocks/999999/research");

    assert.equal(status, 404);
    assert.equal((body as { error: string }).error, "NOT_FOUND");
  });

  it("「局部数据不可用」是 200 而不是错误", async () => {
    // 财务域不可用时分析服务依然返回 200 + data_status，
    // 代理层必须原样透出，不能自己把它当成失败
    stubAnalysisFetch(() => jsonResponse(200, RESEARCH_PAYLOAD));

    const { status, body } = await get("/stocks/600519/research");

    assert.equal(status, 200);
    const record = body as { data_status: { overall: string; domains: { status: string }[] } };
    assert.equal(record.data_status.overall, "partial");
    assert.ok(record.data_status.domains.some((item) => item.status === "unavailable"));
  });

  it("研究接口异常不影响搜索与详情", async () => {
    stubAnalysisFetch(() => {
      throw new Error("boom");
    });

    assert.equal((await get("/stocks/600519/research")).status, 503);
    assert.equal((await get("/health")).status, 200);
    assert.equal((await get("/stocks/600519")).status, 503);
    assert.equal((await get("/stocks/600519/daily")).status, 503);
  });

  it("根路由列出了研究接口", async () => {
    const { body } = await get("/");
    const endpoints = (body as { endpoints: string[] }).endpoints;
    assert.ok(endpoints.includes("/stocks/:symbol/research"));
  });
});
