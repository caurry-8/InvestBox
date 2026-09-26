/**
 * 数据底座状态徽标的**纯函数**层。
 *
 * 抽出来的目的：状态判定必须可被测试钉住。这里定义的是
 * 「什么时候说正常、什么时候说异常」这条规则，组件只负责渲染。
 *
 * 规则（按优先级）：
 *
 * 1. **底座未就绪**（`is_ready=false`）→ 异常。
 *    - 一条同步记录都还没有，或全部 `pending` → 「等待数据源」（预警色，不是错误）
 *    - 其余情况 → 「数据底座未就绪」（错误色），并把 `reason` 带出来
 * 2. **底座已就绪**（`is_ready=true`）→ 正常。
 *    - 但若仍有 `failed` 的同步类别，**不隐藏**：降为预警色并在后缀点出是哪几类，
 *      例如「已更新（部分数据源异常）」。这样既不会把可用的底座说成坏的，
 *      也不会把异常状态永久藏起来。
 *
 * 之所以要区分 1 和 2：`sync_states` 里的 `failed` 是**历史同步尝试**的记录，
 * 它不等于「现在没有数据」。真实例子 —— 2026-09-26 那轮 `daily_quote` 因为
 * `trade_cal` 1 次/分钟的限频而记了一次 `failed`，但行情其实早就同步齐全
 * （`is_ready=true`、`latest_trade_date=2026-09-24`）。只看 `failed` 就把整个
 * 底座标成「数据源异常」是误报。
 */

import type { DataStatusReport } from "@investbox/shared";

import { SCREENING_SCOPE } from "./screening-scope";

/** 徽标配色档位，由组件映射到具体的 CSS class。 */
export type DataStatusTone = "ready" | "pending" | "error";

export interface DataStatusLabel {
  /** 状态文案。 */
  text: string;
  /** 配色档位。 */
  tone: DataStatusTone;
  /** 需要点名的问题（已就绪但部分类别异常、或未就绪的原因）。健康时为空数组。 */
  issues: string[];
}

/** 徽标判定所需的最小信息（`DataStatusReport` 结构上满足它，便于测试构造）。 */
export interface StatusSignal {
  is_ready: boolean;
  reason: string | null;
  sync_states: ReadonlyArray<{
    data_type: string;
    sync_status: string;
    notes?: string | null;
  }>;
}

/** 同步类别的中文名。未收录的直接用标识，不猜。 */
const DATA_TYPE_LABELS: Record<string, string> = {
  universe: "股票列表",
  daily_quote: "日线行情",
  daily_basic: "每日指标",
  valuation: "估值",
  technical: "技术指标",
  financial: "财务",
};

/** 单条问题摘要的最大长度，避免把整段技术报文塞进徽标。 */
const ISSUE_EXCERPT = 72;

function excerpt(text: string): string {
  const firstLine = text.split(/[。\n]/)[0]?.trim() ?? "";
  if (firstLine.length <= ISSUE_EXCERPT) return firstLine;
  return `${firstLine.slice(0, ISSUE_EXCERPT)}…`;
}

function describeIssue(state: StatusSignal["sync_states"][number]): string {
  const name = DATA_TYPE_LABELS[state.data_type] ?? state.data_type;
  const notes = (state.notes ?? "").trim();
  return notes ? `${name}：${excerpt(notes)}` : name;
}

/**
 * 由真实 data status 决定徽标文案与配色。
 *
 * `is_ready` 是唯一的总开关 —— 它由后端按「有没有可用的
 * 股票列表 + 日线行情 + 每日指标」算出，代表用户**现在能不能正常筛选**。
 */
export function pickDataStatusLabel(report: StatusSignal): DataStatusLabel {
  if (!report.is_ready) {
    const waiting =
      report.sync_states.length === 0 ||
      report.sync_states.every((state) => state.sync_status === "pending");
    const why = (report.reason ?? "").trim();
    return {
      text: waiting ? "等待数据源" : "数据底座未就绪",
      tone: waiting ? "pending" : "error",
      issues: why ? [excerpt(why)] : [],
    };
  }

  const failed = report.sync_states
    .filter((state) => state.sync_status === "failed")
    .map(describeIssue);
  if (failed.length === 0) {
    return { text: "已更新", tone: "ready", issues: [] };
  }
  return { text: "已更新（部分数据源异常）", tone: "pending", issues: failed };
}

/** 最近一次同步时间，`YYYY-MM-DDTHH:MM:SS` → `YYYY-MM-DD HH:MM`。 */
export function formatLastSynced(report: {
  sync_states: ReadonlyArray<{ last_synced_at?: string | null }>;
}): string {
  const latest = report.sync_states
    .map((state) => state.last_synced_at)
    .filter((value): value is string => !!value)
    .sort()
    .at(-1);
  if (!latest) return "尚未同步";
  return `${latest.slice(0, 10)} ${latest.slice(11, 16)}`.trim();
}

export interface ScopeSummary {
  /** 筛选范围短名。 */
  label: string;
  /** 范围口径。 */
  exchanges: string;
  /** 范围内的标的数。 */
  stockCount: string;
  /** 数据库里额外的（不计入筛选的）标的数；无法判断时为 null。 */
  excludedCount: string | null;
}

/**
 * 「筛选范围」一行的展示数据。
 *
 * 股票池只数取 `SCREENING_SCOPE`（沪深两市，不含北交所）；
 * `report.stock_count` 是数据库里的**总数**，两者之差即被排除在筛选之外的只数
 * （当前是 346 只北交所）。差值算不出来（或为负）时不展示，绝不编造。
 */
export function describeScope(report: { stock_count: number }): ScopeSummary {
  const excluded = report.stock_count - SCREENING_SCOPE.stockCount;
  return {
    label: SCREENING_SCOPE.label,
    exchanges: SCREENING_SCOPE.exchangesLabel,
    stockCount: SCREENING_SCOPE.stockCount.toLocaleString("en-US"),
    excludedCount: excluded > 0 ? excluded.toLocaleString("en-US") : null,
  };
}

/** 类型层面确认 `DataStatusReport` 仍然是本模块的合法输入。 */
export type _ReportSatisfiesSignal = DataStatusReport extends StatusSignal ? true : never;
