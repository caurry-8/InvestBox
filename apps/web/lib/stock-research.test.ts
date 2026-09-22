/**
 * 单股研究页纯逻辑测试（Phase 4.1）。
 *
 * 重点只有一件事：**缺数据到底显示成什么**。
 *
 * - `null` → 「暂无数据」（不是 0、不是空字符串、不是 “—”）
 * - 真正的 `0` → 照常显示成 0（不能因为 falsy 就被当成缺数据）
 * - 数据不足 → 「数据不足」，数据不可用 → 「数据不可用」，两者不能混
 *
 * 这些断言看着琐碎，但「PE 缺数据」和「PE = 0」对读财报的人来说是两件事，
 * 而它们在代码里只差一个 `?? 0`。
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import type {
  StockDailyQuote,
  StockFinancialMetrics,
  StockResearchDataStatus,
  StockTechnicalMetrics,
  StockValuationMetrics,
} from "@investbox/shared";

import {
  buildPriceChart,
  chartEmptyMessage,
  definedClassNames,
  DOMAIN_STATUS_LABELS,
  domainHasData,
  domainStatusRows,
  financialGroups,
  financialPeriod,
  formatChange,
  formatMacdSignal,
  formatNumber,
  formatTrend,
  INDUSTRY_NOT_AVAILABLE,
  MISSING_TEXT,
  overallStatusLabel,
  referencedClassNames,
  resolveLoadView,
  technicalView,
  valuationAsOf,
  valuationRows,
} from "./stock-research";

/* ------------------------------------------------------------------ 夹具 */

function quote(trade_date: string, close: number): StockDailyQuote {
  return {
    symbol: "600519",
    trade_date,
    open: close,
    high: close,
    low: close,
    close,
    volume: 1000,
    amount: null,
    pre_close: null,
  };
}

function financial(overrides: Partial<StockFinancialMetrics> = {}): StockFinancialMetrics {
  return {
    symbol: "600519",
    report_period: "2026-06-30",
    ann_date: "2026-08-15",
    revenue: 886.0,
    revenue_growth: 15.8,
    net_profit: 447.0,
    net_profit_growth: 15.1,
    roe: 18.6,
    operating_cash_flow: 390.0,
    debt_ratio: 21.3,
    ...overrides,
  };
}

function valuation(overrides: Partial<StockValuationMetrics> = {}): StockValuationMetrics {
  return {
    symbol: "600519",
    as_of_date: "2026-09-19",
    pe: 24.5,
    pb: 8.1,
    dividend_yield: 1.6,
    market_cap: 2.2e11,
    ...overrides,
  };
}

function technical(overrides: Partial<StockTechnicalMetrics> = {}): StockTechnicalMetrics {
  return {
    symbol: "600519",
    trade_date: "2026-09-18",
    bar_count: 120,
    price_basis: "raw",
    ma20: 1530.2,
    ma60: 1500.5,
    ma20_trend: "rising",
    ma60_trend: "rising",
    macd: 3.2,
    macd_dif: 12.5,
    macd_dea: 10.9,
    macd_signal: "golden_cross",
    rsi: 57.13,
    volume: 26262,
    volume_ma20: 32142.2,
    ...overrides,
  };
}

function dataStatus(
  overrides: Partial<Record<string, StockResearchDataStatus["domains"][number]["status"]>> = {},
): StockResearchDataStatus {
  const keys = ["stock", "quote", "technical", "financial", "valuation"] as const;
  const domains = keys.map((key) => ({
    key,
    label: key,
    status: overrides[key] ?? ("available" as const),
    message: `${key} 说明`,
    provider: key === "stock" ? null : "p",
    is_live: key === "stock" ? null : false,
  }));

  const data = domains.filter((d) => d.key !== "stock").map((d) => d.status);
  const overall = data.every((s) => s === "available")
    ? "ok"
    : data.every((s) => s === "unavailable")
      ? "unavailable"
      : "partial";

  return { overall, domains };
}

/* ------------------------------------------------------------------ 数值 */

describe("formatNumber", () => {
  it("null / undefined / NaN 都是「暂无数据」", () => {
    for (const value of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY]) {
      const formatted = formatNumber(value);
      assert.deepEqual(formatted, { text: MISSING_TEXT, missing: true }, String(value));
    }
  });

  it("真正的 0 照常显示，不因为 falsy 被当成缺数据", () => {
    // 「PE 缺数据」与「PE = 0」是两件事，后者是一个真实（虽然罕见）的取值
    const formatted = formatNumber(0, { digits: 2 });

    assert.equal(formatted.text, "0.00");
    assert.equal(formatted.missing, false);
  });

  it("默认两位小数，可指定", () => {
    assert.equal(formatNumber(18.6).text, "18.60");
    assert.equal(formatNumber(1234.5678, { digits: 0 }).text, "1235");
    assert.equal(formatNumber(12.3456, { digits: 4 }).text, "12.3456");
  });

  it("带单位", () => {
    assert.equal(formatNumber(18.6, { unit: "%" }).text, "18.60%");
    assert.equal(formatNumber(8.1, { unit: "倍" }).text, "8.10倍");
  });

  it("scale 用于单位换算（市值 元 → 亿元）", () => {
    assert.equal(formatNumber(2.2e11, { scale: 1e-8, digits: 2, unit: "亿元" }).text, "2200.00亿元");
  });

  it("负数照常显示", () => {
    assert.equal(formatNumber(-12.5).text, "-12.50");
  });
});

describe("枚举格式化", () => {
  it("趋势中文化", () => {
    assert.equal(formatTrend("rising").text, "上升");
    assert.equal(formatTrend("falling").text, "下降");
    assert.equal(formatTrend("stable").text, "稳定");
  });

  it("趋势缺失时是「暂无数据」而不是空字符串", () => {
    assert.deepEqual(formatTrend(null), { text: MISSING_TEXT, missing: true });
    assert.deepEqual(formatTrend(undefined), { text: MISSING_TEXT, missing: true });
  });

  it("MACD 事件中文化 —— 是事实描述，不是买卖信号", () => {
    assert.equal(formatMacdSignal("golden_cross").text, "金叉");
    assert.equal(formatMacdSignal("death_cross").text, "死叉");
    assert.equal(formatMacdSignal("none").text, "未交叉");
    assert.equal(formatMacdSignal(null).missing, true);
  });
});

/* ------------------------------------------------------------------ 财务 */

describe("financialGroups", () => {
  it("分组顺序是 盈利能力 → 成长能力 → 现金流 → 风险", () => {
    assert.deepEqual(
      financialGroups(financial()).map((group) => group.title),
      ["盈利能力", "成长能力", "现金流", "风险"],
    );
  });

  it("七个字段分到四组里", () => {
    const rows = financialGroups(financial()).flatMap((group) => group.rows);

    assert.deepEqual(
      rows.map((row) => row.key),
      [
        "roe",
        "net_profit",
        "revenue",
        "net_profit_growth",
        "revenue_growth",
        "operating_cash_flow",
        "debt_ratio",
      ],
    );
  });

  it("有值时按单位展示", () => {
    const rows = financialGroups(financial()).flatMap((group) => group.rows);

    assert.equal(rows.find((row) => row.key === "roe")?.value.text, "18.60%");
    assert.equal(rows.find((row) => row.key === "net_profit")?.value.text, "447.00亿元");
  });

  it("单个字段缺失时只有那一行是「暂无数据」", () => {
    // 000333 的 debt_ratio 在样本里刻意留空
    const rows = financialGroups(financial({ debt_ratio: null })).flatMap((g) => g.rows);

    assert.deepEqual(rows.find((row) => row.key === "debt_ratio")?.value, {
      text: MISSING_TEXT,
      missing: true,
    });
    assert.equal(rows.find((row) => row.key === "roe")?.value.missing, false);
  });

  it("完全没有财务数据时每一行都是「暂无数据」，且不编造 0", () => {
    const rows = financialGroups(null).flatMap((group) => group.rows);

    assert.equal(rows.length, 7);
    for (const row of rows) {
      assert.deepEqual(row.value, { text: MISSING_TEXT, missing: true }, row.key);
    }
    assert.ok(!rows.some((row) => row.value.text.includes("0.00")));
  });
});

describe("financialPeriod", () => {
  it("有报告期就展示", () => {
    assert.deepEqual(financialPeriod(financial()), { text: "2026-06-30", missing: false });
  });

  it("没有财务数据时不编造日期", () => {
    assert.equal(financialPeriod(null).missing, true);
    assert.equal(financialPeriod(null).text, MISSING_TEXT);
  });
});

/* ------------------------------------------------------------------ 估值 */

describe("valuationRows", () => {
  it("四个字段都在，空值时是「暂无数据」", () => {
    const rows = valuationRows(valuation({ pe: null }));

    assert.deepEqual(
      rows.map((row) => row.key),
      ["pe", "pb", "dividend_yield", "market_cap"],
    );
    assert.equal(rows.find((row) => row.key === "pe")?.value.missing, true);
    assert.equal(rows.find((row) => row.key === "pb")?.value.text, "8.10倍");
  });

  it("市值从「元」换算成「亿元」展示", () => {
    const rows = valuationRows(valuation());

    assert.equal(rows.find((row) => row.key === "market_cap")?.value.text, "2200.00亿元");
  });

  it("完全没有估值数据时不展示任何数值", () => {
    const rows = valuationRows(null);

    assert.ok(rows.every((row) => row.value.missing));
  });
});

describe("valuationAsOf", () => {
  it("有时点就展示", () => {
    assert.equal(valuationAsOf(valuation()).text, "2026-09-19");
  });

  it("数据源没给时点就明说，不猜一个日期", () => {
    const asOf = valuationAsOf(valuation({ as_of_date: null }));

    assert.equal(asOf.missing, true);
    assert.match(asOf.text, /未提供/);
  });
});

/* ------------------------------------------------------------------ 技术 */

describe("technicalView", () => {
  it("数值字段分三组", () => {
    assert.deepEqual(
      technicalView(technical()).groups.map((group) => group.title),
      ["均线", "MACD", "RSI 与成交量"],
    );
  });

  it("趋势与交叉事件单独列出，不进数值表", () => {
    const view = technicalView(technical());

    assert.deepEqual(
      view.states.map((row) => [row.key, row.value.text]),
      [
        ["ma20_trend", "上升"],
        ["ma60_trend", "上升"],
        ["macd_signal", "金叉"],
      ],
    );
    const numericKeys = view.groups.flatMap((g) => g.rows.map((r) => r.key));
    assert.ok(!numericKeys.includes("ma20_trend"));
    assert.ok(!numericKeys.includes("macd_signal"));
  });

  it("展示计算依据（交易日 / K 线数 / 价格口径）", () => {
    assert.equal(technicalView(technical()).basis.text, "2026-09-18 · 120 根 K 线 · raw");
  });

  it("K 线不足导致的空值是「暂无数据」，不是 0", () => {
    const view = technicalView(technical({ ma60: null, macd: null, macd_signal: null }));
    const rows = view.groups.flatMap((group) => group.rows);

    assert.deepEqual(rows.find((row) => row.key === "ma60")?.value, {
      text: MISSING_TEXT,
      missing: true,
    });
    assert.equal(rows.find((row) => row.key === "ma20")?.value.missing, false);
    assert.equal(view.states.find((row) => row.key === "macd_signal")?.value.missing, true);
  });

  it("没有技术指标时全部为空，依据也是空", () => {
    const view = technicalView(null);

    assert.ok(view.groups.flatMap((g) => g.rows).every((row) => row.value.missing));
    assert.ok(view.states.every((row) => row.value.missing));
    assert.equal(view.basis.missing, true);
  });

  it("成交量按整数展示（手）", () => {
    const rows = technicalView(technical()).groups.flatMap((group) => group.rows);

    assert.equal(rows.find((row) => row.key === "volume")?.value.text, "26262手");
    assert.equal(rows.find((row) => row.key === "volume_ma20")?.value.text, "32142手");
  });
});

/* ------------------------------------------------------------------ 走势图 */

describe("buildPriceChart", () => {
  it("少于两个点时画不出线", () => {
    assert.equal(buildPriceChart([]), null);
    assert.equal(buildPriceChart([quote("2026-09-18", 100)]), null);
  });

  it("点数量与输入一致", () => {
    const items = [
      quote("2026-09-16", 100),
      quote("2026-09-17", 110),
      quote("2026-09-18", 105),
    ];

    const chart = buildPriceChart(items);

    assert.ok(chart);
    assert.equal(chart.points.split(" ").length, 3);
  });

  it("min / max / 首末点正确", () => {
    const items = [
      quote("2026-09-16", 100),
      quote("2026-09-17", 130),
      quote("2026-09-18", 90),
    ];

    const chart = buildPriceChart(items);

    assert.ok(chart);
    assert.equal(chart.min, 90);
    assert.equal(chart.max, 130);
    assert.deepEqual(chart.first, { date: "2026-09-16", close: 100 });
    assert.deepEqual(chart.last, { date: "2026-09-18", close: 90 });
  });

  it("上涨是 up、下跌是 down、持平是 flat", () => {
    const rise = buildPriceChart([quote("d1", 100), quote("d2", 120)]);
    const fall = buildPriceChart([quote("d1", 100), quote("d2", 80)]);
    const flat = buildPriceChart([quote("d1", 100), quote("d2", 100)]);

    assert.equal(rise?.direction, "up");
    assert.equal(fall?.direction, "down");
    assert.equal(flat?.direction, "flat");
  });

  it("区间涨跌幅按首末收盘价算", () => {
    const chart = buildPriceChart([quote("d1", 100), quote("d2", 110)]);

    assert.equal(chart?.changePercent, 10);
    assert.equal(formatChange(chart).text, "+10.00%");
  });

  it("起点为 0 时不给涨跌幅（除以 0 没有意义）", () => {
    const chart = buildPriceChart([quote("d1", 0), quote("d2", 10)]);

    assert.equal(chart?.changePercent, null);
    assert.equal(formatChange(chart).missing, true);
  });

  it("全平序列不会因为除以 0 变成 NaN", () => {
    const items = [quote("d1", 100), quote("d2", 100), quote("d3", 100)];

    const chart = buildPriceChart(items);

    assert.ok(chart);
    assert.ok(!chart.points.includes("NaN"), chart.points);
    // 三个点应当落在同一条水平线上
    const ys = chart.points.split(" ").map((point) => point.split(",")[1]);
    assert.equal(new Set(ys).size, 1);
  });

  it("非有限收盘价被剔除", () => {
    const items = [
      quote("d1", 100),
      { ...quote("d2", 100), close: Number.NaN },
      quote("d3", 120),
    ];

    const chart = buildPriceChart(items);

    assert.ok(chart);
    assert.equal(chart.points.split(" ").length, 2);
  });

  it("limit 只取最近 N 个点", () => {
    const items = Array.from({ length: 10 }, (_, index) =>
      quote(`2026-09-${String(index + 1).padStart(2, "0")}`, 100 + index),
    );

    const chart = buildPriceChart(items, { limit: 3 });

    assert.ok(chart);
    assert.equal(chart.points.split(" ").length, 3);
    assert.equal(chart.first.close, 107);
    assert.equal(chart.last.close, 109);
  });

  it("填充区域是一段闭合路径", () => {
    const chart = buildPriceChart([quote("d1", 100), quote("d2", 120)]);

    assert.ok(chart);
    assert.ok(chart.area.startsWith("M "));
    assert.ok(chart.area.endsWith("Z"));
  });

  it("所有点都落在画布内", () => {
    const items = [quote("d1", 100), quote("d2", 500), quote("d3", 50)];
    const chart = buildPriceChart(items, { width: 400, height: 200, padding: 10 });

    assert.ok(chart);
    for (const point of chart.points.split(" ")) {
      const [x, y] = point.split(",").map(Number);
      assert.ok(x >= 10 && x <= 390, `x=${x}`);
      assert.ok(y >= 10 && y <= 190, `y=${y}`);
    }
  });
});

/* ------------------------------------------------------------------ 状态 */

describe("数据状态", () => {
  it("三种状态的文案不同", () => {
    assert.equal(DOMAIN_STATUS_LABELS.available, "可用");
    assert.equal(DOMAIN_STATUS_LABELS.partial, "数据不足");
    assert.equal(DOMAIN_STATUS_LABELS.unavailable, "数据不可用");
  });

  it("逐域展开，保留原因与来源", () => {
    const rows = domainStatusRows(dataStatus({ financial: "unavailable" }));

    assert.equal(rows.length, 5);
    const financialRow = rows.find((row) => row.key === "financial");

    assert.equal(financialRow?.status, "unavailable");
    assert.equal(financialRow?.statusLabel, "数据不可用");
    assert.equal(financialRow?.message, "financial 说明");
  });

  it("整体状态文案", () => {
    assert.equal(overallStatusLabel(dataStatus()), "全部数据可用");
    assert.equal(overallStatusLabel(dataStatus({ quote: "unavailable" })), "部分数据可用");
    assert.equal(
      overallStatusLabel(
        dataStatus({ quote: "unavailable", technical: "unavailable", financial: "unavailable", valuation: "unavailable" }),
      ),
      "暂无可用数据",
    );
  });

  it("domainHasData 区分「有数据」与「没有数据」", () => {
    const status = dataStatus({ technical: "partial", financial: "unavailable" });

    // 数据不足也算「有数据」—— 部分字段能看，不该整块藏起来
    assert.equal(domainHasData(status, "technical"), true);
    assert.equal(domainHasData(status, "financial"), false);
    assert.equal(domainHasData(status, "quote"), true);
  });

  it("未知数据域按「没有数据」处理，不误报可用", () => {
    assert.equal(domainHasData(dataStatus(), "unknown"), false);
  });
});

describe("行业字段", () => {
  it("当前数据源不提供行业，文案明说是「暂未收录」", () => {
    assert.match(INDUSTRY_NOT_AVAILABLE, /暂未收录/);
    // 不能是空字符串或 undefined —— 那会让页面显示一片空白，用户以为坏了
    assert.ok(INDUSTRY_NOT_AVAILABLE.length > 0);
  });
});

/* ------------------------------------------------------------------ 加载状态 */

describe("resolveLoadView", () => {
  it("加载中就是加载中", () => {
    assert.deepEqual(resolveLoadView({ kind: "loading" }, "600519"), { kind: "loading" });
  });

  it("数据属于当前股票时正常展示", () => {
    const state = { kind: "ready" as const, symbol: "600519", data: {} };

    assert.equal(resolveLoadView(state, "600519"), state);
  });

  it("切到另一只股票时不展示上一只的数据", () => {
    // 把 A 的财务挂在 B 的名字下面，比显示「加载中」危险得多
    const state = { kind: "ready" as const, symbol: "600519", data: {} };

    assert.deepEqual(resolveLoadView(state, "000858"), { kind: "loading" });
  });

  it("错误信息同理：换股票后旧的报错要收起来", () => {
    const state = { kind: "error" as const, symbol: "600519", message: "未找到股票" };

    assert.deepEqual(resolveLoadView(state, "000858"), { kind: "loading" });
  });
});

describe("chartEmptyMessage", () => {
  it("有行情但点太少", () => {
    assert.match(chartEmptyMessage(true), /点数不足/);
  });

  it("完全没有行情", () => {
    const message = chartEmptyMessage(false);

    assert.match(message, /暂无行情数据/);
    assert.ok(message.includes(MISSING_TEXT));
  });
});

/* ------------------------------------------------------------------ 样式完整性 */

describe("CSS Module 类名完整性", () => {
  /**
   * `styles.xxx` 写错只会静默失效：React 把 undefined 当「没有 className」，
   * 页面照常渲染，只是变丑 —— 这类问题肉眼很难发现。这里把它变成可断言的。
   */
  const webRoot = path.resolve(import.meta.dirname, "..");
  const pairs: [string, string][] = [
    ["components/stock-research.tsx", "components/stock-research.module.css"],
    ["components/stock-search.tsx", "components/stock-search.module.css"],
    // 选股页是产品主页面，类名同样不能写错
    ["components/screening-builder.tsx", "components/screening-builder.module.css"],
  ];

  for (const [componentPath, cssPath] of pairs) {
    it(`${path.basename(componentPath)} 引用的类名都在样式表里`, () => {
      const source = readFileSync(path.join(webRoot, componentPath), "utf8");
      const css = readFileSync(path.join(webRoot, cssPath), "utf8");

      const referenced = referencedClassNames(source);
      const defined = definedClassNames(css);

      assert.ok(referenced.length > 0, "应当至少引用了一个类名");
      const missing = referenced.filter((name) => !defined.has(name));

      assert.deepEqual(missing, [], `这些类名在 ${cssPath} 里不存在`);
    });
  }

  it("样式表里没有明显拼错的类名提取", () => {
    const css = readFileSync(
      path.join(webRoot, "components/stock-research.module.css"),
      "utf8",
    );

    // 抽查几个关键类名确实被识别出来了
    const defined = definedClassNames(css);
    for (const name of ["container", "missing", "lineUp", "lineDown", "statusUnavailable"]) {
      assert.ok(defined.has(name), name);
    }
  });
});
