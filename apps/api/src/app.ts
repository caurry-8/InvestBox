import { APP_NAME, PHASE } from "@investbox/shared";

import cors from "cors";
import express from "express";
import type { ErrorRequestHandler, RequestHandler } from "express";

import { config, SERVICE_VERSION } from "./config.js";
import { dataRouter } from "./routes/data.js";
import { healthRouter } from "./routes/health.js";
import { screeningRouter } from "./routes/screening.js";
import { stocksRouter } from "./routes/stocks.js";
import { AnalysisServiceError } from "./services/analysis-client.js";

/** 未匹配到任何路由时返回 404。 */
const notFoundHandler: RequestHandler = (_req, res) => {
  res.status(404).json({ error: "NOT_FOUND", message: "接口不存在" });
};

/** 统一错误出口，避免异常细节泄漏到响应体。 */
const errorHandler: ErrorRequestHandler = (error, _req, res, _next) => {
  // 上游分析服务的问题：透传其状态码与统一错误结构
  if (error instanceof AnalysisServiceError) {
    res.status(error.status).json(error.body);
    return;
  }

  console.error("[api] 未处理的请求错误：", error);
  res.status(500).json({ error: "INTERNAL_ERROR", message: "服务内部错误" });
};

/**
 * 装配 Express 应用。
 * 与进程启动分离，便于后续接入集成测试。
 *
 * 业务能力（股票数据与搜索）由 Python 分析服务提供，本层只做校验与转发。
 */
export function createApp(): express.Express {
  const app = express();

  app.disable("x-powered-by");
  app.use(cors({ origin: [...config.corsOrigins] }));
  app.use(express.json({ limit: "1mb" }));

  app.use(healthRouter);
  app.use(dataRouter);
  app.use(stocksRouter);
  app.use(screeningRouter);

  app.get("/", (_req, res) => {
    res.json({
      name: APP_NAME,
      phase: PHASE,
      version: SERVICE_VERSION,
      endpoints: [
        "/health",
        "/health/db",
        "/stocks/search",
        "/stocks/:symbol",
        "/stocks/:symbol/daily",
        "/stocks/:symbol/research",
        "/screening/fields",
        "/screening/validate",
        "/screening/run",
        "/screening/parse",
      ],
    });
  });

  app.use(notFoundHandler);
  app.use(errorHandler);

  return app;
}
