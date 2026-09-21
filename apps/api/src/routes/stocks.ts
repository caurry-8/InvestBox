/**
 * 股票相关接口。
 *
 * 这一层是前端的统一出口：只做参数校验与转发，
 * 实际的股票数据、搜索与行情逻辑在 Python 分析服务里。
 */

import type {
  StockDailyQuoteResult,
  StockDetailResult,
  StockResearchResult,
  StockSearchResult,
} from "@investbox/shared";
import { STOCK_QUOTE_DAYS_MAX, STOCK_SEARCH_LIMIT_MAX } from "@investbox/shared";
import { Router } from "express";

import { requestAnalysis } from "../services/analysis-client.js";

export const stocksRouter = Router();

const CODE_VALIDATION_ERROR = "VALIDATION_ERROR";

/** 分析服务接受的日期格式（YYYY-MM-DD）。 */
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

/** 把 limit 查询参数解析成合法的条数上限；缺省时返回 undefined（由分析服务使用默认值）。 */
function parseLimit(raw: unknown): number | undefined | "invalid" {
  if (raw === undefined || raw === "") return undefined;

  const value = Number(raw);
  if (!Number.isInteger(value) || value < 0 || value > STOCK_SEARCH_LIMIT_MAX) {
    return "invalid";
  }

  return value;
}

/** 把 days 解析成合法的时间窗长度；缺省时返回 undefined（由分析服务使用默认值）。 */
function parseDays(raw: unknown): number | undefined | "invalid" {
  if (raw === undefined || raw === "") return undefined;

  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1 || value > STOCK_QUOTE_DAYS_MAX) {
    return "invalid";
  }

  return value;
}

/**
 * 校正 start_date / end_date。
 *
 * 格式在本地先拦一道，给出可读的中文提示；
 * 「起止先后顺序」交给分析服务判断，避免两处各写一套规则。
 */
function parseDate(raw: unknown): string | undefined | "invalid" {
  if (raw === undefined || raw === "") return undefined;

  const text = typeof raw === "string" ? raw.trim() : "";
  return DATE_PATTERN.test(text) ? text : "invalid";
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

/**
 * 日线行情。
 *
 * 只代理，不做任何计算：行情数值、时间窗语义与数据来源标注
 * 全部由分析服务负责，避免同一套规则在这里再实现一遍。
 */
stocksRouter.get("/stocks/:symbol/daily", async (req, res) => {
  const symbol = req.params.symbol.trim();
  if (!symbol) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "股票代码不能为空",
    });
    return;
  }

  const days = parseDays(req.query.days);
  if (days === "invalid") {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: `days 必须是 1-${STOCK_QUOTE_DAYS_MAX} 之间的整数`,
    });
    return;
  }

  const startDate = parseDate(req.query.start_date);
  const endDate = parseDate(req.query.end_date);
  if (startDate === "invalid" || endDate === "invalid") {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "start_date / end_date 必须是 YYYY-MM-DD 格式的日期",
    });
    return;
  }

  const result = await requestAnalysis<StockDailyQuoteResult>(
    `/stocks/${encodeURIComponent(symbol)}/daily`,
    { query: { days, start_date: startDate, end_date: endDate } },
  );

  res.json(result);
});

/**
 * 单股研究。
 *
 * 同样只代理：技术指标由分析服务的 `app.indicators` 算出，
 * 财务 / 估值由各自的 Provider 提供，这一层不做任何计算与兜底。
 *
 * 注意「局部不可用」是**正常响应**（200 + `data_status`），不是错误 ——
 * 所以这里不需要为它写任何降级分支。
 */
stocksRouter.get("/stocks/:symbol/research", async (req, res) => {
  const symbol = req.params.symbol.trim();
  if (!symbol) {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: "股票代码不能为空",
    });
    return;
  }

  const days = parseDays(req.query.days);
  if (days === "invalid") {
    res.status(400).json({
      error: CODE_VALIDATION_ERROR,
      message: `days 必须是 1-${STOCK_QUOTE_DAYS_MAX} 之间的整数`,
    });
    return;
  }

  const result = await requestAnalysis<StockResearchResult>(
    `/stocks/${encodeURIComponent(symbol)}/research`,
    { query: { days } },
  );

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
