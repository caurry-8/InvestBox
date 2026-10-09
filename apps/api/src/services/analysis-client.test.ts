/**
 * 分析服务客户端测试。
 *
 * 重点是**超时可配置**这件事：llm 模式下 `/screening/parse` 要等一次真实模型
 * 调用（`LLM_TIMEOUT` 默认 30 秒），如果沿用统一的 5 秒超时，
 * 所有 LLM 解析都会在代理层被掐断 —— 后端明明还没超时，前端却只看到
 * 一个笼统的「服务不可用」。这类问题只看代码很难发现，必须钉住。
 */

import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { config } from "../config.js";
import { AnalysisServiceError, requestAnalysis } from "./analysis-client.js";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

/** 一个永不返回、只在 signal 中止时 reject 的 fetch。 */
function installHangingFetch(): void {
  globalThis.fetch = ((_input: unknown, init?: RequestInit) =>
    new Promise((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => {
        reject(new DOMException("The operation was aborted.", "AbortError"));
      });
    })) as typeof fetch;
}

describe("requestAnalysis 超时", () => {
  it("超过 timeoutMs 时明确返回 504 超时，而不是服务不可达", async () => {
    installHangingFetch();

    await assert.rejects(
      () =>
        requestAnalysis("/screening/parse", {
          method: "POST",
          body: { text: "ROE大于15" },
          timeoutMs: 10,
        }),
      (error: unknown) => {
        assert.ok(error instanceof AnalysisServiceError, "应当是统一的代理层错误");
        assert.equal(error.status, 504);
        assert.equal(error.body.error, "ANALYSIS_TIMEOUT");
        assert.match(error.body.message, /超时/);
        assert.doesNotMatch(error.body.message, /20:|aborted/);
        return true;
      },
    );
  });

  it("连接拒绝仍返回 503，且日志不包含请求体", async (t) => {
    const log = t.mock.method(console, "info", () => {});
    globalThis.fetch = (async () => { throw new Error("connect ECONNREFUSED"); }) as typeof fetch;
    await assert.rejects(
      requestAnalysis("/screening/run", { body: { secret: "must-not-log" } }),
      (error: unknown) => {
        assert.ok(error instanceof AnalysisServiceError);
        assert.equal(error.status, 503);
        assert.equal(error.body.error, "ANALYSIS_SERVICE_UNAVAILABLE");
        return true;
      },
    );
    assert.equal(log.mock.calls[0].arguments[1].outcome, "unavailable");
    assert.doesNotMatch(JSON.stringify(log.mock.calls[0].arguments), /must-not-log/);
  });

  it("筛选响应体读取超时也返回 504，并记录耗时", async (t) => {
    const log = t.mock.method(console, "info", () => {});
    globalThis.fetch = (async (_input: unknown, init?: RequestInit) => ({
      ok: true,
      status: 200,
      text: () => new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(init.signal?.reason));
      }),
    })) as typeof fetch;
    await assert.rejects(
      requestAnalysis("/screening/run", { timeoutMs: 10 }),
      (error: unknown) => {
        assert.ok(error instanceof AnalysisServiceError);
        assert.equal(error.status, 504);
        assert.equal(error.body.error, "ANALYSIS_TIMEOUT");
        return true;
      },
    );
    const record = log.mock.calls[0].arguments[1];
    assert.equal(record.outcome, "timeout");
    assert.equal(record.timeoutMs, 10);
    assert.ok(record.durationMs >= 0);
  });

  it("完成筛选记录状态与耗时，不记录股票结果", async (t) => {
    const log = t.mock.method(console, "info", () => {});
    globalThis.fetch = (async () => new Response('{"stocks":["private-result"]}')) as typeof fetch;
    assert.deepEqual(await requestAnalysis("/screening/run"), { stocks: ["private-result"] });
    const record = log.mock.calls[0].arguments[1];
    assert.equal(record.outcome, "completed");
    assert.equal(record.status, 200);
    assert.ok(record.durationMs >= 0);
    assert.doesNotMatch(JSON.stringify(log.mock.calls[0].arguments), /private-result/);
  });

  it("解析接口的超时预算必须留够一次模型调用", () => {
    // 解析请求走的是自己的超时；它必须比通用超时更长，
    // 否则 llm 模式在实际使用中会稳定失败。
    assert.ok(
      config.analysis.parseTimeoutMs > config.analysis.timeoutMs,
      "解析超时必须大于通用超时",
    );
    assert.ok(
      config.analysis.parseTimeoutMs >= 30_000,
      "解析超时至少要覆盖默认的 30 秒模型超时",
    );
  });
});
