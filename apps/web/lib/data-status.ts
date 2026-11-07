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
 *    - 若**当前能力依赖的**数据源里还有 `failed`，**不隐藏**：降为预警色并点名，
 *      例如「本地数据可用（部分数据源异常）」。
 *
 * 两处容易做错的边界，都在这里被钉住：
 *
 * - **历史 `failed` 不等于「现在没有数据」**。2026-09-26 那轮 `daily_quote`
 *   因为 `trade_cal` 限频记过一次 `failed`，但行情其实早就同步齐全
 *   （`is_ready=true`、`latest_trade_date=2026-09-24`）。只看 `failed` 就把
 *   整个底座标成「数据源异常」是误报。
 * - **辅助数据源失败 ≠ 行情异常**。`financial` 不在当前 `a_share` 的能力集合里
 *   （后端 `/screening/fields` 给的是 market / technical / valuation），
 *   它的失败不代表**可用的筛选项**有问题，因此不进徽标 ——
 *   它的完整状态仍然原样出现在 `/data/status` 的 `sync_states` 与
 *   `python -m app.sync.cli status` 输出里，需要时随时可查。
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

/**
 * 徽标会为之报警的同步类别 = **当前能力真正依赖的**那几类。
 *
 * 判定依据是后端 `/screening/fields` 暴露的能力与 `is_ready` 的口径：
 * `universe` + `daily_quote` + `daily_basic` 是底座就绪条件，
 * `valuation` / `technical` 是当前 `a_share` 声明并可执行的能力。
 *
 * `financial` 刻意不在里面：它既不是 `is_ready` 的条件，也不在 `a_share`
 * 的能力集合里 —— 为一个「本来就不提供的能力」把整块行情标成异常，
 * 只会制造误报（这正是本轮要修的）。
 */
const BADGE_RELEVANT_DATA_TYPES: ReadonlySet<string> = new Set([
  "universe",
  "daily_quote",
  "daily_basic",
  "valuation",
  "technical",
]);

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

  const faults = report.sync_states
    .filter(
      (state) =>
        state.sync_status === "failed" && BADGE_RELEVANT_DATA_TYPES.has(state.data_type),
    )
    .map(describeIssue);
  const coverageWarnings = report.sync_states
    .filter((state) => state.data_type === "daily_quote" && state.sync_status === "pending"
      && /待核实|覆盖|未验证/.test(state.notes ?? ""))
    .map(describeIssue);
  if (coverageWarnings.length) {
    return { text: "本地数据可用（行情覆盖待核实）", tone: "pending", issues: [...faults, ...coverageWarnings] };
  }
  if (faults.length === 0) {
    return { text: "本地数据可用", tone: "ready", issues: [] };
  }
  return { text: "本地数据可用（部分数据源异常）", tone: "pending", issues: faults };
}

/** 从未成功同步过时的文案。 */
export const NOT_SYNCED_TEXT = "尚未成功同步";

/** 带时区标记的时间串（`Z` 或 `±HH:MM`）。 */
const HAS_TIMEZONE = /(?:Z|[+-]\d{2}:?\d{2})$/;

/**
 * 把后端存的 **UTC** 时间串转成**用户本地时间**，输出 `YYYY-MM-DD HH:MM`。
 *
 * 为什么必须转换：后端统一用 `datetime.utcnow()`（见 `app.storage` 的约定），
 * 存进库的是 `2026-09-26T13:59:09`（**北京时间其实是 21:59**）。
 * 直接 `slice()` 截字符串会把它显示成 `13:59` —— 比真实时间早 8 小时。
 *
 * 约定：
 *
 * - 不带时区标记的一律**当作 UTC** 解析（后端就是这么写的）；
 * - 已经带 `Z` / `±HH:MM` 的按原样解析，不再叠加偏移；
 * - 解析不出来（空串 / 非法格式）→ `null`，由调用方决定怎么呈现；
 * - `timeZone` 不传 = 用**运行环境（用户机器）的本地时区**；
 *   显式传入则按该时区渲染（测试用，保证结果与 CI 的 TZ 无关）。
 */
export function formatUtcToLocal(
  value: string | null | undefined,
  options: { timeZone?: string } = {},
): string | null {
  if (!value) return null;
  const text = value.trim();
  if (!text) return null;

  const parsed = new Date(HAS_TIMEZONE.test(text) ? text : `${text}Z`);
  if (Number.isNaN(parsed.getTime())) return null;

  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: options.timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(parsed);
  const pick = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((part) => part.type === type)?.value ?? "";

  const year = pick("year");
  const month = pick("month");
  const day = pick("day");
  const hour = pick("hour");
  const minute = pick("minute");
  if (!year || !month || !day || !hour || !minute) return null;
  return `${year}-${month}-${day} ${hour}:${minute}`;
}

/**
 * 「最近成功同步」时间：取全部类别里**真正成功过**的那次，转成本地时间。
 *
 * 读的是 `last_successful_sync_at`，**不是** `last_synced_at` ——
 * 后者连失败的尝试也写，用它会让一次失败的运行看起来像「刚同步过」。
 * 从未成功过 → 「尚未成功同步」。
 */
export function formatLastSuccessfulSync(
  report: {
    sync_states: ReadonlyArray<{ data_type?: string; last_successful_sync_at?: string | null }>;
  },
  options: { timeZone?: string; dataType?: string } = {},
): string {
  // 都是同一格式的 UTC 串，字典序最大值就是时间最大值
  const latest = report.sync_states
    .filter((state) => !options.dataType || state.data_type === options.dataType)
    .map((state) => state.last_successful_sync_at)
    .filter((value): value is string => !!value)
    .sort()
    .at(-1);
  if (!latest) return NOT_SYNCED_TEXT;
  return formatUtcToLocal(latest, options) ?? NOT_SYNCED_TEXT;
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
