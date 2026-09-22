/**
 * 数据底座状态路由（Phase Real Data V1）。
 *
 * 转发 `GET /data/status` 到 Python 分析服务。
 * 不缓存、不加工 —— 前端拿到的就是后端原样。
 */

import type { DataStatusReport } from "@investbox/shared";

import { Router } from "express";

import { requestAnalysis } from "../services/analysis-client.js";

export const dataRouter = Router();

/**
 * 数据底座同步状态。
 * 后端返回 `is_ready=false` 时，前端会在首页 / /screening 顶部展示提示，
 * 引导用户先跑 `python -m app.sync.cli bootstrap`。
 */
dataRouter.get("/data/status", async (_req, res) => {
  const report = await requestAnalysis<DataStatusReport>("/data/status");
  res.json(report);
});