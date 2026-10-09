/**
 * 筛选相关接口。
 *
 * 与股票接口一样，这一层只做参数校验与转发：
 * 规则的解析、校验与执行全部在 Python 分析服务里。
 */

import type {
  ScreeningFieldsResponse,
  ScreeningParseResult,
  ScreeningRunResult,
  ScreeningUniverseName,
  ScreeningValidationReport,
} from "@investbox/shared";
import { SCREENING_UNIVERSES } from "@investbox/shared";
import { Router } from "express";

import { config } from "../config.js";
import { requestAnalysis } from "../services/analysis-client.js";

export const screeningRouter = Router();

const CODE_VALIDATION_ERROR = "VALIDATION_ERROR";

/** 规则相关接口的请求体必须是 JSON 对象。 */
function readObjectBody(payload: unknown): Record<string, unknown> | null {
  if (payload === undefined || payload === null) return {};
  if (typeof payload !== "object" || Array.isArray(payload)) return null;
  return payload as Record<string, unknown>;
}

screeningRouter.get("/screening/fields", async (_req, res) => {
  const result = await requestAnalysis<ScreeningFieldsResponse>("/screening/fields");
  res.json(result);
});

screeningRouter.post("/screening/validate", async (req, res) => {
  const body = readObjectBody(req.body);
  if (body === null) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "请求体必须是 JSON 对象。",
    });
    return;
  }

  const result = await requestAnalysis<ScreeningValidationReport>("/screening/validate", {
    method: "POST",
    body,
  });
  res.json(result);
});

screeningRouter.post("/screening/run", async (req, res) => {
  const body = readObjectBody(req.body);
  if (body === null) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "请求体必须是 JSON 对象。",
    });
    return;
  }

  const universe = body.universe;
  if (
    universe !== undefined &&
    !SCREENING_UNIVERSES.includes(universe as ScreeningUniverseName)
  ) {
    res.status(400).json({
      error: "UNSUPPORTED_UNIVERSE",
      message: `不支持的股票池，当前仅支持：${SCREENING_UNIVERSES.join(", ")}。`,
    });
    return;
  }

  const result = await requestAnalysis<ScreeningRunResult>("/screening/run", {
    method: "POST",
    body,
    timeoutMs: config.analysis.runTimeoutMs,
  });
  res.json(result);
});

screeningRouter.post("/screening/parse", async (req, res) => {
  const body = readObjectBody(req.body);
  if (body === null) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "请求体必须是 JSON 对象。",
    });
    return;
  }

  const rawText = body.text;
  const text = typeof rawText === "string" ? rawText.trim() : "";
  if (!text) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "text 不能为空。",
    });
    return;
  }

  const result = await requestAnalysis<ScreeningParseResult>("/screening/parse", {
    method: "POST",
    body: { ...body, text },
    // llm 模式下这个接口要等一次真实模型调用（默认 LLM_TIMEOUT=30s），
    // 用统一的 5 秒超时会让所有 LLM 解析都在代理层被掐断。
    timeoutMs: config.analysis.parseTimeoutMs,
  });
  res.json(result);
});
