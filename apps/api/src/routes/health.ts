import type { HealthReport } from "@investbox/shared";

import { Router } from "express";

import { SERVICE_NAME, SERVICE_VERSION, config } from "../config.js";
import { checkDatabase } from "../db.js";

export const healthRouter = Router();

function baseReport(): HealthReport {
  return {
    status: "ok",
    service: SERVICE_NAME,
    version: SERVICE_VERSION,
    timestamp: new Date().toISOString(),
    environment: config.env,
  };
}

/**
 * 存活检查（liveness）。
 * 只反映进程自身状态，不依赖任何外部组件，用于快速判断服务是否已就绪。
 */
healthRouter.get("/health", (_req, res) => {
  res.json(baseReport());
});

/**
 * 依赖检查。
 * 探测 PostgreSQL 连通性；数据库不可用时返回 503，但服务本身继续运行。
 */
healthRouter.get("/health/db", async (_req, res) => {
  const database = await checkDatabase();

  const report: HealthReport = {
    ...baseReport(),
    status: database.state,
    checks: { database },
  };

  res.status(database.state === "ok" ? 200 : 503).json(report);
});
