import { APP_NAME, PHASE } from "@investbox/shared";

import cors from "cors";
import express from "express";
import type { ErrorRequestHandler, RequestHandler } from "express";

import { config, SERVICE_VERSION } from "./config.js";
import { healthRouter } from "./routes/health.js";

/** 未匹配到任何路由时返回 404。 */
const notFoundHandler: RequestHandler = (_req, res) => {
  res.status(404).json({ error: "NOT_FOUND", message: "接口不存在" });
};

/** 统一错误出口，避免异常细节泄漏到响应体。 */
const errorHandler: ErrorRequestHandler = (error, _req, res, _next) => {
  console.error("[api] 未处理的请求错误：", error);
  res.status(500).json({ error: "INTERNAL_ERROR", message: "服务内部错误" });
};

/**
 * 装配 Express 应用。
 * 与进程启动分离，便于后续接入集成测试。
 *
 * Phase 0 只有健康检查与服务信息两类接口，
 * 业务路由（智能选股 / 财务分析 / 技术分析等）属于后续阶段。
 */
export function createApp(): express.Express {
  const app = express();

  app.disable("x-powered-by");
  app.use(cors({ origin: config.corsOrigin }));
  app.use(express.json({ limit: "1mb" }));

  app.use(healthRouter);

  app.get("/", (_req, res) => {
    res.json({
      name: APP_NAME,
      phase: PHASE,
      version: SERVICE_VERSION,
      endpoints: ["/health", "/health/db"],
    });
  });

  app.use(notFoundHandler);
  app.use(errorHandler);

  return app;
}
