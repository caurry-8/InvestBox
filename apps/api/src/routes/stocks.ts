/**
 * 股票相关接口。
 *
 * 这一层是前端的统一出口：只做参数校验与转发，
 * 实际的股票数据与搜索逻辑在 Python 分析服务里。
 */

import type { StockDetailResult, StockSearchResult } from "@investbox/shared";
import { STOCK_SEARCH_LIMIT_MAX } from "@investbox/shared";
import { Router } from "express";

import { requestAnalysis } from "../services/analysis-client.js";

export const stocksRouter = Router();

const CODE_VALIDATION_ERROR = "VALIDATION_ERROR";

/** 把 limit 查询参数解析成合法的条数上限；缺省时返回 undefined（由分析服务使用默认值）。 */
function parseLimit(raw: unknown): number | undefined | "invalid" {
  if (raw === undefined || raw === "") return undefined;

  const value = Number(raw);
  if (!Number.isInteger(value) || value < 0 || value > STOCK_SEARCH_LIMIT_MAX) {
    return "invalid";
  }

  return value;
}

stocksRouter.get("/stocks/search", async (req, res) => {
  const rawQuery = typeof req.query.q === "string" ? req.query.q : "";
  const query = rawQuery.trim();

  if (!query) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "查询关键词 q 不能为空",
    });
    return;
  }

  const limit = parseLimit(req.query.limit);
  if (limit === "invalid") {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: `limit 必须是 0-${STOCK_SEARCH_LIMIT_MAX} 之间的整数`,
    });
    return;
  }

  const result = await requestAnalysis<StockSearchResult>("/stocks/search", {
    query: { q: query, limit },
  });

  res.json(result);
});

stocksRouter.get("/stocks/:symbol", async (req, res) => {
  const symbol = req.params.symbol.trim();
  if (!symbol) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "股票代码不能为空",
    });
    return;
  }

  const result = await requestAnalysis<StockDetailResult>(
    `/stocks/${encodeURIComponent(symbol)}`,
  );

  res.json(result);
});
