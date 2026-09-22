/**
 * 选股页的**展示派生**逻辑（Phase 4.2）。
 *
 * 与 `screening-flow.ts` 的分工：
 *
 * | 模块 | 管什么 |
 * | --- | --- |
 * | `screening-rule.ts` | 编辑器行 ↔ Screening DSL |
 * | `screening-flow.ts` | 工作流状态机 + 请求（「不确认就不执行」的守卫在这里） |
 * | `screening-view.ts` | **只读的展示派生**：条件卡片、结果表、空结果文案 |
 *
 * 单独分出来，是为了让工作流那一层保持冻结 —— 这一层全是「把已有数据换个排法」，
 * 改它不该有任何机会碰到「什么时候允许发请求」。
 *
 * 关键约束：**一切数值都来自后端返回的 `actual`，前端不重算任何指标。**
 * 结果表里的列就是 `run` 返回的逐条条件判定，因此「为什么这只股票被筛出来」
 * 天生可见，不需要前端再拼一遍。
 */

import type {
  ScreeningConditionOutcome,
  ScreeningDataStatus,
  ScreeningFieldCategory,
  ScreeningGroupNode,
  ScreeningRunResult,
  ScreeningStockEvaluation,
} from "@investbox/shared";

import {
  displayConditionLabel,
  formatActual,
  isGroupNode,
  type RuleDescription,
  type RuleRow,
} from "./screening-flow";

/* ------------------------------------------------------------------ 输入区 */

/**
 * 输入框下方的示例。
 *
 * 三条各自演示一件事，**并且都用默认的 mock 解析器验证过确实能解析出来**：
 * 写一条解析不出结果的示例比不写示例更糟。
 *
 * 1. 嵌套 AND/OR + 「默认假设需确认」——点一下就能看到 AI 是怎么理解「高 ROE」的；
 * 2. 字面精确的扁平 AND——展示分类卡片；
 * 3. 跨分类的多条件——展示条件卡片能装下几个不同维度。
 */
export const EXAMPLE_PROMPTS: readonly string[] = [
  "找 ROE 高、估值合理的股票",
  "ROE 大于 15，PE 低于 30",
  "找高股息、低负债、现金流健康的公司",
];

/* ------------------------------------------------------------------ 条件卡片 */

/**
 * 折叠掉「逻辑相同的单层嵌套」，**只用于展示**。
 *
 * 解析器（尤其是 LLM）常常吐出 `AND( AND(x), OR(y,z) )` 这种多包一层的结构，
 * 直接渲染会多出一个只含一条条件的「全部满足」分组，读起来像有额外约束。
 *
 * 两条恒等式保证了简化不改变语义：
 *
 * - 结合律：`AND(a, AND(b, c)) ≡ AND(a, b, c)`，`OR` 同理；
 * - 单元素：`AND(x) ≡ x`，`OR(x) ≡ x`。
 *
 * **刻意不碰 `NOT`**：`NOT(NOT(x))` 等于 `x`，但它**不等于** `NOT(x)` ——
 * 对 NOT 做同样的合并会把条件反过来。所以这里只合并 `and` / `or`。
 *
 * 另外，这个结果**只喂给展示层**：执行时用的始终是 `parseResult.rule` 原文，
 * 前端不会把简化后的规则写回去，避免「看到的」和「跑的」出现两份真相。
 */
export function simplifyRule(rule: ScreeningGroupNode | null): ScreeningGroupNode | null {
  if (!rule) return null;

  const simplify = (group: ScreeningGroupNode): ScreeningGroupNode => {
    const logic = group.logic ?? "and";
    const children = group.conditions.map((node) => (isGroupNode(node) ? simplify(node) : node));

    // NOT 组保持原样：合并会改变语义
    if (logic === "not") return { ...group, conditions: children };

    const flattened = children.flatMap((node) =>
      isGroupNode(node) && (node.logic ?? "and") === logic ? node.conditions : [node],
    );

    return { ...group, conditions: flattened };
  };

  return simplify(rule);
}

/** 字段业务分类的展示名。与后端 `FieldCategory` 一一对应。 */
export const CATEGORY_LABELS: Record<ScreeningFieldCategory, string> = {
  financial: "财务",
  valuation: "估值",
  trend: "趋势",
  technical: "技术",
};

/** 卡片顺序：先看基本面，再看估值，最后看技术。 */
export const CATEGORY_ORDER: readonly ScreeningFieldCategory[] = [
  "financial",
  "valuation",
  "trend",
  "technical",
];

/** 字段未登记（或分类缺失）时用的兜底分组标题。 */
export const UNCATEGORIZED_LABEL = "其他条件";

export interface ConditionGroupView {
  /** 分类键；未登记字段为 null */
  category: ScreeningFieldCategory | null;
  label: string;
  rows: RuleRow[];
}

/**
 * 把「扁平 AND 规则」按字段分类归成卡片。
 *
 * 只有在**能无损归类**时才返回分组：顶层逻辑必须是「且」、且所有行都是叶子。
 * 含 OR / NOT / 嵌套时返回 `null` —— 那种规则的正确表达是有层级的缩进表格，
 * 按分类摊平会把 `A 且（B 或 C）` 读成 `A 且 B 且 C`，等于篡改用户的条件。
 */
export function conditionGroups(described: RuleDescription | null): ConditionGroupView[] | null {
  if (!described) return null;
  if (described.logic !== "且") return null;
  if (described.rows.length === 0) return null;
  if (described.rows.some((row) => row.isGroup)) return null;

  const buckets = new Map<string, ConditionGroupView>();

  for (const row of described.rows) {
    const key = row.category ?? "__other__";
    const label = row.category ? CATEGORY_LABELS[row.category] : UNCATEGORIZED_LABEL;

    const bucket = buckets.get(key) ?? { category: row.category, label, rows: [] };
    bucket.rows.push(row);
    buckets.set(key, bucket);
  }

  // 已登记的分类按 CATEGORY_ORDER 排；未归类的恒排最后
  return [...buckets.values()].sort((left, right) => {
    const leftIndex = left.category ? CATEGORY_ORDER.indexOf(left.category) : CATEGORY_ORDER.length;
    const rightIndex = right.category
      ? CATEGORY_ORDER.indexOf(right.category)
      : CATEGORY_ORDER.length;
    return leftIndex - rightIndex;
  });
}

/**
 * 「逻辑关系」这句话的后半句。
 *
 * 只说顶层逻辑会在含分组时**说错话**：`ROE ≥ 15 且（PE ≤ 30 或 PB ≤ 4）` 的
 * 顶层确实是「且」，但直接写「需要同时满足全部条件」会让人以为 PE 和 PB
 * 也要同时满足 —— 那就把用户的条件读反了。所以有子分组时必须点明
 * 「子分组按自己的逻辑判断」，并告诉用户缩进就是在表达层级。
 *
 * 不重复顶层逻辑本身：那句话前面已经有一个加粗的「且 / 或 / 非」了。
 */
export function logicHint(described: RuleDescription | null): string {
  if (!described) return "";

  if (described.rows.some((row) => row.isGroup)) {
    return "子分组按组内自己的逻辑判断 —— 表格里的缩进表示分组层级。";
  }

  return described.logic === "或" ? "满足任意一条即入选。" : "需要同时满足全部条件。";
}

/* ------------------------------------------------------------------ 结果表 */

/** 缺失数值的统一文案。与 `formatActual(null)` 必须是同一个字符串。 */
export const NO_DATA_TEXT = "无数据";

export interface ResultColumn {
  /** 条件在规则树里的路径，用作 React key */
  path: string;
  /** 条件本身，例如 `ROE ≥ 15%` */
  label: string;
  field: string;
}

export interface ResultCell {
  text: string;
  passed: boolean;
  /** 该标的没有这个值（数据缺失 / 指标因 K 线不足无值） */
  missing: boolean;
}

export interface ResultRow {
  symbol: string;
  ts_code: string;
  name: string;
  data_status: ScreeningDataStatus;
  cells: ResultCell[];
  /** 该标的是否通过全部（叶子）条件 —— 直接来自后端，前端不重算 */
  passed: boolean;
}

export interface ResultTable {
  columns: ResultColumn[];
  rows: ResultRow[];
}

function columnsOf(stocks: ScreeningStockEvaluation[]): ResultColumn[] {
  const seen = new Map<string, ResultColumn>();

  for (const stock of stocks) {
    for (const outcome of stock.conditions) {
      if (seen.has(outcome.path)) continue;
      seen.set(outcome.path, {
        path: outcome.path,
        // 后端标签是 `净资产收益率 >= 15%`，这里统一成 `≥`：
        // 表头必须和上面「AI 理解的筛选条件」用的是同一套写法，
        // 否则同一屏里同一个条件看起来像两个。
        label: displayConditionLabel(outcome.label),
        field: outcome.field,
      });
    }
  }

  return [...seen.values()];
}

function cellsOf(stock: ScreeningStockEvaluation, columns: ResultColumn[]): ResultCell[] {
  const byPath = new Map<string, ScreeningConditionOutcome>();
  for (const outcome of stock.conditions) byPath.set(outcome.path, outcome);

  return columns.map((column) => {
    const outcome = byPath.get(column.path);
    // 列来自本轮所有标的的并集，理论上每只都有；真的缺了就按「无数据」处理，
    // 而不是假装它通过了
    if (!outcome) return { text: NO_DATA_TEXT, passed: false, missing: true };

    return {
      text: formatActual(outcome.actual),
      passed: outcome.passed,
      missing: outcome.actual === null || outcome.actual === undefined,
    };
  });
}

/**
 * 把一次执行的标的列表转成表格。
 *
 * 列 = 规则里的叶子条件（按首次出现的顺序，即规则书写顺序），
 * 单元格 = 后端算出来的实际值 + 是否通过。
 * 于是「某只股票为什么被筛出来」直接就是它那一行。
 */
export function buildResultTable(stocks: ScreeningStockEvaluation[]): ResultTable {
  const columns = columnsOf(stocks);
  const rows = stocks.map((stock) => ({
    symbol: stock.symbol,
    ts_code: stock.ts_code,
    name: stock.name,
    data_status: stock.data_status,
    cells: cellsOf(stock, columns),
    passed: stock.passed,
  }));

  return { columns, rows };
}

/** 命中的股票表。 */
export function matchedTable(result: ScreeningRunResult): ResultTable {
  return buildResultTable(result.matched_stocks);
}

/* ------------------------------------------------------------------ 结果状态 */

export type ResultStateKind = "ok" | "empty" | "degraded";

export interface ResultStateView {
  kind: ResultStateKind;
  title: string;
  hint: string;
  /** 有标的因数据原因没参与判断或指标不全 —— 结果只覆盖了股票池的一部分 */
  partial: boolean;
  /** 数据覆盖情况的说明；没有缺口时为 null */
  partialNote: string | null;
}

/** 数据状态的中文说明。`insufficient` 与 `unavailable` 是两件事，不能合并。 */
export const DATA_STATUS_LABELS: Record<ScreeningDataStatus, string> = {
  evaluated: "已评估",
  insufficient: "数据不足",
  unavailable: "数据不可用",
};

/**
 * 判断这次筛选落在哪个状态。
 *
 * 三种情况对用户的意义完全不同，所以文案也不同：
 *
 * - `degraded`：**一只都没进过判断** —— 这是数据问题，不是条件太严。
 *   此时如果说「没有符合条件」（`empty`），用户会去放宽条件，但放宽也没用。
 * - `empty`：确实判断过，只是都不满足 —— 这才是「放宽条件」的场景。
 * - `ok`：有命中。
 *
 * `degraded` 优先于 `empty`：数据全挂时「0 结果」的原因不可能是条件太严。
 */
export function describeResultState(result: ScreeningRunResult): ResultStateView {
  const considered = result.evaluated_count + result.skipped_count;
  const skipped = result.skipped_count;
  const unavailable = result.data_unavailable_count;

  const notes: string[] = [];
  if (skipped > 0) {
    notes.push(`${skipped} 只标的的指标不全（历史数据不足），缺失部分按「不满足」处理`);
  }
  if (unavailable > 0) {
    notes.push(`${unavailable} 只标的没有可用数据，完全未参与判断`);
  }
  const partialNote = notes.length > 0 ? `${notes.join("；")}。` : null;

  if (considered === 0) {
    return {
      kind: "degraded",
      title: "本次筛选没有可用的数据",
      hint:
        result.universe_size === 0
          ? "股票池里一只标的都没有。请确认数据源已正确装载。"
          : "股票池里的标的都没能取到所需数据。请稍后重试，或换一个股票池。",
      partial: unavailable > 0,
      partialNote,
    };
  }

  if (result.matched_count === 0) {
    return {
      kind: "empty",
      title: "没有找到符合当前条件的股票",
      hint: "可以放宽某个阈值，或去掉一个条件再试一次 —— 修改后重新筛选即可。",
      partial: notes.length > 0,
      partialNote,
    };
  }

  return {
    kind: "ok",
    title: `找到 ${result.matched_count} 只符合条件的股票`,
    hint:
      unavailable > 0
        ? "结果只覆盖了拿到数据的那部分标的，缩小股票池范围不会改变这一点。"
        : "",
    partial: notes.length > 0,
    partialNote,
  };
}

/** 数据不足（有行情但指标不全）的标的。它们进过判断，但结论不完全可信。 */
export function insufficientStocks(result: ScreeningRunResult): ScreeningStockEvaluation[] {
  return result.failed_stocks.filter((stock) => stock.data_status === "insufficient");
}

/** 结果区里那个「下一步该干什么」的动作。 */
export type ResultNextStep = "edit" | "retry";

/**
 * 0 结果时，下一步该突出哪个按钮。
 *
 * 两种「没有结果」的正确下一步是相反的：
 *
 * - `empty`（确实判断过，只是都不满足）→ **改条件**才是出路，重试一百次也一样；
 * - `degraded`（数据根本没拿到）→ 改条件没有用，**重试 / 换股票池**才对。
 *
 * 两者用同样的按钮权重，用户很容易点错方向。有命中（`ok`）时不突出任何一个。
 */
export function resultNextStep(kind: ResultStateKind): ResultNextStep | null {
  if (kind === "empty") return "edit";
  if (kind === "degraded") return "retry";
  return null;
}
