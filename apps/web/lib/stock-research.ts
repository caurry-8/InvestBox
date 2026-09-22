/**
 * 单股研究页的纯展示逻辑（Phase 4.1）。
 *
 * 和 `screening-rule.ts` / `screening-flow.ts` 一样从组件里抽出来，原因也一样：
 * 这一层里最容易出错的不是布局，而是**「缺数据」到底显示成什么**。
 *
 * 三条贯穿全篇的规则：
 *
 * 1. **缺失值显示「暂无数据」，绝不显示成 0。** 「PE 暂无数据」和「PE = 0」
 *    是两件完全不同的事，后者是在替数据源编一个数字。
 * 2. **数据不足与数据不可用要分开说。** K 线不足 60 根导致 MA60 没有值，
 *    与「行情源整个挂掉」对用户的含义完全不同。
 * 3. **没有的字段不编。** 当前数据源不提供行业，就明说「暂未收录」，
 *    不猜一个行业填进去。
 *
 * 本模块不依赖 React，也不发请求。
 */

import type {
  StockDailyQuote,
  StockFinancialMetrics,
  StockResearchDataStatus,
  StockResearchDomainStatus,
  StockTechnicalMetrics,
  StockValuationMetrics,
} from "@investbox/shared";

/* ------------------------------------------------------------------ 文案 */

/** 单个数据域状态 → 给用户看的说法。 */
export const DOMAIN_STATUS_LABELS: Record<StockResearchDomainStatus, string> = {
  available: "可用",
  partial: "数据不足",
  unavailable: "数据不可用",
};

/** 整体状态 → 给用户看的说法。 */
export const OVERALL_STATUS_LABELS: Record<string, string> = {
  ok: "全部数据可用",
  partial: "部分数据可用",
  unavailable: "暂无可用数据",
};

/** 缺失值的统一说法。**不要**改成 0 或 “—”，前者会变成编数据。 */
export const MISSING_TEXT = "暂无数据";

/** 行业字段当前不存在于任何数据源。宁可明说，也不要编一个。 */
export const INDUSTRY_NOT_AVAILABLE = "暂未收录（当前数据源不提供行业字段）";

const TREND_LABELS: Record<string, string> = {
  rising: "上升",
  falling: "下降",
  stable: "稳定",
};

const MACD_SIGNAL_LABELS: Record<string, string> = {
  golden_cross: "金叉",
  death_cross: "死叉",
  none: "未交叉",
};

/* ------------------------------------------------------------------ 取值 */

export interface DisplayValue {
  /** 直接展示的文本 */
  text: string;
  /** 是否为「没有这个值」 */
  missing: boolean;
}

export const MISSING_VALUE: DisplayValue = { text: MISSING_TEXT, missing: true };

export interface FieldSpec {
  key: string;
  label: string;
  /** 展示用的单位后缀，例如 `%` / `倍` / `亿元` */
  unit?: string;
  /** 小数位，默认 2 */
  digits?: number;
  /** 展示前先乘的系数（例如市值从「元」换成「亿元」就是 1e-8） */
  scale?: number;
}

export interface FieldRow {
  key: string;
  label: string;
  value: DisplayValue;
}

export interface FieldGroup {
  title: string;
  rows: FieldRow[];
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * 把一个可能为空的数值格式化成展示文本。
 *
 * `null` / `undefined` / `NaN` 一律是「暂无数据」—— 它们都表示「没有这个值」，
 * 而不是「值是 0」。
 */
export function formatNumber(
  value: number | null | undefined,
  options: { digits?: number; unit?: string; scale?: number } = {},
): DisplayValue {
  if (!isFiniteNumber(value)) return MISSING_VALUE;

  const digits = options.digits ?? 2;
  const scaled = options.scale ? value * options.scale : value;
  const text = scaled.toFixed(digits);
  return {
    text: options.unit ? `${text}${options.unit}` : text,
    missing: false,
  };
}

/** 枚举取值（趋势 / MACD 事件）的展示。 */
export function formatEnum(
  value: string | null | undefined,
  labels: Record<string, string>,
): DisplayValue {
  if (value === null || value === undefined || value === "") return MISSING_VALUE;
  return { text: labels[value] ?? value, missing: false };
}

export const formatTrend = (value: string | null | undefined): DisplayValue =>
  formatEnum(value, TREND_LABELS);

export const formatMacdSignal = (value: string | null | undefined): DisplayValue =>
  formatEnum(value, MACD_SIGNAL_LABELS);

function buildRows(
  source: Record<string, unknown> | null,
  specs: readonly FieldSpec[],
): FieldRow[] {
  return specs.map((spec) => ({
    key: spec.key,
    label: spec.label,
    value: source
      ? formatNumber(source[spec.key] as number | null, {
          digits: spec.digits,
          unit: spec.unit,
          scale: spec.scale,
        })
      : MISSING_VALUE,
  }));
}

/* ------------------------------------------------------------------ 财务 */

/**
 * 财务概览的分组顺序：**盈利能力 → 成长能力 → 现金流 → 风险**。
 *
 * 这个顺序是刻意的，不是随手排的：先看赚不赚钱，再看增长，
 * 然后看钱有没有真的收回来（现金流），最后看杠杆风险。
 * 换顺序会让阅读财务的过程失去叙事。
 */
export const FINANCIAL_GROUPS: readonly { title: string; specs: readonly FieldSpec[] }[] = [
  {
    title: "盈利能力",
    specs: [
      { key: "roe", label: "净资产收益率", unit: "%" },
      { key: "net_profit", label: "净利润", unit: "亿元" },
      { key: "revenue", label: "营业收入", unit: "亿元" },
    ],
  },
  {
    title: "成长能力",
    specs: [
      { key: "net_profit_growth", label: "净利润增长率", unit: "%" },
      { key: "revenue_growth", label: "营业收入增长率", unit: "%" },
    ],
  },
  {
    title: "现金流",
    specs: [{ key: "operating_cash_flow", label: "经营活动现金流", unit: "亿元" }],
  },
  {
    title: "风险",
    specs: [{ key: "debt_ratio", label: "资产负债率", unit: "%" }],
  },
];

export function financialGroups(
  financial: StockFinancialMetrics | null,
): FieldGroup[] {
  return FINANCIAL_GROUPS.map((group) => ({
    title: group.title,
    rows: buildRows(
      financial as unknown as Record<string, unknown> | null,
      group.specs,
    ),
  }));
}

/** 报告期说明；没有财务数据时不编一个日期。 */
export function financialPeriod(financial: StockFinancialMetrics | null): DisplayValue {
  if (!financial) return MISSING_VALUE;
  return { text: financial.report_period, missing: false };
}

/* ------------------------------------------------------------------ 估值 */

export const VALUATION_SPECS: readonly FieldSpec[] = [
  { key: "pe", label: "市盈率", unit: "倍" },
  { key: "pb", label: "市净率", unit: "倍" },
  { key: "dividend_yield", label: "股息率", unit: "%" },
  // 后端统一用「元」，展示层换算成「亿元」—— 单位换算只在展示层做一次
  { key: "market_cap", label: "总市值", unit: "亿元", scale: 1e-8 },
];

export function valuationRows(valuation: StockValuationMetrics | null): FieldRow[] {
  return buildRows(valuation as unknown as Record<string, unknown> | null, VALUATION_SPECS);
}

/** 估值时点；数据源没给就说没给，不猜一个交易日。 */
export function valuationAsOf(valuation: StockValuationMetrics | null): DisplayValue {
  if (!valuation) return MISSING_VALUE;
  if (!valuation.as_of_date) {
    return { text: "数据源未提供估值对应的交易日", missing: true };
  }
  return { text: valuation.as_of_date, missing: false };
}

/* ------------------------------------------------------------------ 技术 */

export const TECHNICAL_GROUPS: readonly { title: string; specs: readonly FieldSpec[] }[] = [
  {
    title: "均线",
    specs: [
      { key: "ma20", label: "MA20", unit: "元" },
      { key: "ma60", label: "MA60", unit: "元" },
    ],
  },
  {
    title: "MACD",
    specs: [
      { key: "macd_dif", label: "DIF", digits: 4 },
      { key: "macd_dea", label: "DEA", digits: 4 },
      { key: "macd", label: "MACD 柱", digits: 4 },
    ],
  },
  {
    title: "RSI 与成交量",
    specs: [
      { key: "rsi", label: "RSI14", digits: 2 },
      { key: "volume", label: "最新成交量", unit: "手", digits: 0 },
      { key: "volume_ma20", label: "20 日成交量均值", unit: "手", digits: 0 },
    ],
  },
];

export interface TechnicalView {
  groups: FieldGroup[];
  /** 趋势 / 事件类字段单独列出：它们不是数值，用同一张表展示会很别扭 */
  states: FieldRow[];
  /** 计算所依据的交易日与 K 线数量 */
  basis: DisplayValue;
}

export function technicalView(technical: StockTechnicalMetrics | null): TechnicalView {
  const groups = TECHNICAL_GROUPS.map((group) => ({
    title: group.title,
    rows: buildRows(technical as unknown as Record<string, unknown> | null, group.specs),
  }));

  const states: FieldRow[] = [
    {
      key: "ma20_trend",
      label: "MA20 趋势",
      value: technical ? formatTrend(technical.ma20_trend) : MISSING_VALUE,
    },
    {
      key: "ma60_trend",
      label: "MA60 趋势",
      value: technical ? formatTrend(technical.ma60_trend) : MISSING_VALUE,
    },
    {
      key: "macd_signal",
      label: "MACD 交叉",
      value: technical ? formatMacdSignal(technical.macd_signal) : MISSING_VALUE,
    },
  ];

  return {
    groups,
    states,
    basis: technical
      ? {
          text: `${technical.trade_date} · ${technical.bar_count} 根 K 线 · ${technical.price_basis}`,
          missing: false,
        }
      : MISSING_VALUE,
  };
}

/* ------------------------------------------------------------------ 走势图 */

export interface PriceChart {
  width: number;
  height: number;
  /** 折线：SVG polyline 的 points */
  points: string;
  /** 折线以下的填充区域路径 */
  area: string;
  min: number;
  max: number;
  first: { date: string; close: number };
  last: { date: string; close: number };
  /** 区间涨跌（%）。区间起点收盘价为 0 时无法计算，返回 null。 */
  changePercent: number | null;
  /**
   * 涨跌方向。**中国市场口径：涨红跌绿** —— 与欧美相反，
   * 这里不用它只会让颜色说反话。
   */
  direction: "up" | "down" | "flat";
}

export interface ChartOptions {
  width?: number;
  height?: number;
  /** 上下留白，避免折线贴边 */
  padding?: number;
  /** 最多取最近多少个点（第一版不需要缩放，点多就截断） */
  limit?: number;
}

const DEFAULT_CHART: Required<ChartOptions> = {
  width: 720,
  height: 220,
  padding: 12,
  limit: 120,
};

/**
 * 用收盘价序列构造一条折线。
 *
 * 第一版刻意只做「日期 + 收盘价」：不做 K 线、不做复权、不做缩放、
 * 不叠加任何指标。点位不足 2 个时返回 null（画不出线）。
 */
export function buildPriceChart(
  items: readonly StockDailyQuote[],
  options: ChartOptions = {},
): PriceChart | null {
  const config = { ...DEFAULT_CHART, ...options };

  const usable = items
    .filter((item) => Number.isFinite(item.close))
    .slice(-config.limit);

  if (usable.length < 2) return null;

  const closes = usable.map((item) => item.close);
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const span = max - min;

  const innerWidth = config.width - config.padding * 2;
  const innerHeight = config.height - config.padding * 2;

  // 全平序列（span = 0）画在中间那一条：除以 0 会得到 NaN，让整条折线消失
  const toY = (close: number): number =>
    span === 0
      ? config.padding + innerHeight / 2
      : config.padding + innerHeight * (1 - (close - min) / span);

  const coords = usable.map((item, index) => {
    const x = config.padding + (innerWidth * index) / (usable.length - 1);
    return { x, y: toY(item.close) };
  });

  const points = coords.map(({ x, y }) => `${x.toFixed(2)},${y.toFixed(2)}`).join(" ");

  const firstPoint = coords[0];
  const lastPoint = coords[coords.length - 1];
  const baseline = config.height - config.padding;
  const area = [
    `M ${firstPoint.x.toFixed(2)} ${baseline.toFixed(2)}`,
    ...coords.map(({ x, y }) => `L ${x.toFixed(2)} ${y.toFixed(2)}`),
    `L ${lastPoint.x.toFixed(2)} ${baseline.toFixed(2)}`,
    "Z",
  ].join(" ");

  const firstClose = usable[0].close;
  const lastClose = usable[usable.length - 1].close;
  const changePercent =
    firstClose === 0 ? null : ((lastClose - firstClose) / Math.abs(firstClose)) * 100;

  let direction: PriceChart["direction"] = "flat";
  if (lastClose > firstClose) direction = "up";
  else if (lastClose < firstClose) direction = "down";

  return {
    width: config.width,
    height: config.height,
    points,
    area,
    min,
    max,
    first: { date: usable[0].trade_date, close: firstClose },
    last: { date: usable[usable.length - 1].trade_date, close: lastClose },
    changePercent,
    direction,
  };
}

/** 区间涨跌的展示文本。 */
export function formatChange(chart: PriceChart | null): DisplayValue {
  if (!chart || chart.changePercent === null) return MISSING_VALUE;
  const sign = chart.changePercent > 0 ? "+" : "";
  return { text: `${sign}${chart.changePercent.toFixed(2)}%`, missing: false };
}

/* ------------------------------------------------------------------ 状态 */

export interface DomainStatusRow {
  key: string;
  label: string;
  status: StockResearchDomainStatus;
  statusLabel: string;
  message: string;
  provider: string | null;
  isLive: boolean | null;
}

export function domainStatusRows(dataStatus: StockResearchDataStatus): DomainStatusRow[] {
  return dataStatus.domains.map((domain) => ({
    key: domain.key,
    label: domain.label,
    status: domain.status,
    statusLabel: DOMAIN_STATUS_LABELS[domain.status],
    message: domain.message,
    provider: domain.provider,
    isLive: domain.is_live,
  }));
}

/** 整体状态文案。 */
export function overallStatusLabel(dataStatus: StockResearchDataStatus): string {
  return OVERALL_STATUS_LABELS[dataStatus.overall] ?? dataStatus.overall;
}

/** 数据域是否拿到了数据（用于决定整块是展示数值还是展示空状态）。 */
export function domainHasData(
  dataStatus: StockResearchDataStatus,
  key: string,
): boolean {
  const domain = dataStatus.domains.find((item) => item.key === key);
  return domain ? domain.status !== "unavailable" : false;
}

/* ------------------------------------------------------------------ 加载状态 */

export type StockResearchLoadState =
  | { kind: "loading" }
  | { kind: "ready"; symbol: string; data: unknown }
  | { kind: "error"; symbol: string; message: string };

/**
 * 决定当前该渲染哪一个视图。
 *
 * 除了直白的三种状态，还处理一个容易漏掉的情况：**已经取到数据、但用户切到了
 * 另一只股票**。此时 `state` 里那份 `data` 属于上一个 `symbol`，
 * 直接渲染会把 A 的财务数据挂在 B 的名字下面 —— 这比显示「加载中」危险得多。
 */
export function resolveLoadView(
  state: StockResearchLoadState,
  symbol: string,
): StockResearchLoadState {
  if (state.kind !== "loading" && state.symbol !== symbol) {
    return { kind: "loading" };
  }
  return state;
}

/** 走势图画不出来时的说明。行情整个没有 vs 点太少，是两件事。 */
export function chartEmptyMessage(hasQuote: boolean): string {
  return hasQuote
    ? "行情点数不足，暂时画不出走势图。"
    : `暂无行情数据（${MISSING_TEXT}）。`;
}

/* ------------------------------------------------------------------ 样式完整性 */

/**
 * 从组件源码里抽出它引用到的 CSS Module 类名。
 *
 * 这不是「测试样式好不好看」，而是守住一件容易被忽略的事：
 * **`styles.xxx` 写错了只会静默失效** —— React 会把 `undefined` 当作
 * 没有 className，页面照常渲染，只是变丑。没有这一步，类名拼错要到
 * 有人肉眼看到「这块没框」才会被发现。
 */
export function referencedClassNames(source: string): string[] {
  const matches = source.matchAll(/styles\.([A-Za-z_][A-Za-z0-9_]*)/g);
  return [...new Set([...matches].map((match) => match[1]))].sort();
}

/**
 * 从 CSS Module 源码里抽出它定义的类名。
 *
 * 匹配的是「`.` + 标识符」，只要后面**不再接标识符字符**就算一个类名。
 * 早先的写法要求类名紧跟 `,` `{` `:`，于是所有后代选择器都抽不到 ——
 * `.groupRow td`（空格后接元素）与 `.cellPass .cellMark`（空格后接类）
 * 都会被漏掉，误报成「组件引用了不存在的类名」。
 * 这里放宽成「后面不是标识符字符」，那两种写法就都能识别。
 */
export function definedClassNames(css: string): Set<string> {
  const matches = css.matchAll(/\.([A-Za-z_][A-Za-z0-9_-]*)/g);
  return new Set([...matches].map((match) => match[1]));
}
