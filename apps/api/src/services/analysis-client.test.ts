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
  it("超过 timeoutMs 时按服务不可用返回，而不是让请求挂死", async () => {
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
        assert.equal(error.status, 503);
        assert.equal(error.body.error, "ANALYSIS_SERVICE_UNAVAILABLE");
        return true;
      },
    );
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
