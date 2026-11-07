/**
 * 选股页的**展示派生**逻辑（Phase 4.2 起）。
 *
 * 与 `screening-flow.ts` 的分工：
 *
 * | 模块 | 管什么 |
 * | --- | --- |
 * | `screening-rule.ts` | 编辑器行 ↔ Screening DSL |
 * | `screening-path.ts` | 规则树的节点定位（path / leafPaths / replaceLeaf） |
 * | `screening-flow.ts` | 工作流状态机 + 请求（「不确认就不执行」的守卫在这里） |
 * | `screening-view.ts` | **展示派生**：条件卡片、结果表、空结果文案、可编辑阈值行 |
 *
 * 单独分出来，是为了让工作流那一层保持冻结 —— 这一层全是「把已有数据换个排法」，
 * 改它不该有任何机会碰到「什么时候允许发请求」。
 *
 * 关键约束：**一切数值都来自后端返回的 `actual`，前端不重算任何指标。**
 * 结果表里的列就是 `run` 返回的逐条条件判定，因此「为什么这只股票被筛出来」
 * 天生可见，不需要前端再拼一遍。
 *
 * Phase 5.1 起这一层还负责判断「哪条 AI 理解出的条件可以就地改阈值」
 * （`assumptionEditorRows`）。**它只产出 view model**，不碰 rule ——
 * 真正的替换由 `screening-path.replaceLeaf` 完成，请求由 `screening-flow` 发。
 */

import type {
  ScreeningConditionOutcome,
  ScreeningDataStatus,
  ScreeningFieldCategory,
  ScreeningFieldDefinition,
  ScreeningGroupNode,
  ScreeningInterpretation,
  ScreeningRunResult,
  ScreeningStockEvaluation,
} from "@investbox/shared";

import {
  displayConditionLabel,
  describeRule,
  formatActual,
  isGroupNode,
  type RuleDescription,
  type RuleRow,
} from "./screening-flow";
import { leafPaths, type LeafEntry } from "./screening-path";

/* ------------------------------------------------------------------ 输入区 */

/**
 * 输入框下方的示例。
 *
 * 三条各自演示一件事，**并且都用默认的 mock 解析器验证过确实能解析出来**：
 * 写一条解析不出结果的示例比不写示例更糟。
 *
 * 1. 单条件——最朴素的问法；
 * 2. 两条件扁平 AND——最常见的「同时满足」问法；
 * 3. 三条件扁平 AND——演示多条件叠加。
 *
 * ⚠️ **只使用当前股票池真正能执行的条件**。`a_share` 的能力是
 * market / technical / valuation，**不含 financial**：
 * 示例里出现 ROE / 净利润这类财务字段，用户照着打会被能力闸门以
 * `UNSUPPORTED_DATA_CAPABILITY` 拒掉 —— 示例的作用是让人一次成功，不是展示「理论上支持什么」。
 *
 * 也因此这里只用 market 字段（涨跌幅 / 换手率 / 量比）：
 * - 财务条件不可执行（无权限）；
 * - 估值条件（市盈率 / 市净率）虽然声明了能力，但本地估值取数是逐只路径，
 *   全池一轮要 9s 以上、超过请求超时，**实际跑不通**，同样不能当示例；
 * - 技术条件（MA / RSI / MACD）当前 mock 解析器不认识，写进去解析不出来。
 *
 * 改这里之前，先用 `/screening/parse` 跑一遍新句子，再用 `/screening/run` 确认能执行完。
 */
export const EXAMPLE_PROMPTS: readonly string[] = [
  "找量比大于 2 的股票",
  "找涨幅大于 3% 且换手率大于 5% 的股票",
  "找涨幅大于 3%、换手率大于 5% 且量比大于 2 的股票",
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
  identity: "市场板块",
  financial: "财务",
  valuation: "估值",
  market: "行情",
  trend: "趋势",
  technical: "技术",
};

/** 卡片顺序：基本面 → 估值 → 当日行情 → 趋势 → 技术。 */
export const CATEGORY_ORDER: readonly ScreeningFieldCategory[] = [
  "identity",
  "financial",
  "valuation",
  "market",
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

/**
 * 指标展示统一保留的小数位。
 *
 * 2 位是「够用且不吵」的折中：压掉 `13.120500000000002` 这种浮点尾巴，
 * 又不会像整数那样把 7.6019 和 7.3998 显示成同一个数。
 */
export const METRIC_DECIMALS = 2;

/**
 * 把指标取值渲染成给用户看的文本：**固定小数位 + 字段声明的单位**。
 *
 * ⚠️ 这里**只**影响展示。条件是否满足用的始终是后端算出的 `passed`
 * 与原始 `actual`，前端不重算、也不拿这个字符串去做任何比较 ——
 * 所以不存在「显示 3.00 但实际是 2.9996 就被判通过」这种事。
 *
 * 单位只从字段注册表来（`unit`），不在这里猜：涨跌幅 / 换手率声明了 `%`，
 * 量比没有单位就什么都不加，市盈率是 `倍` —— 于是不会出现
 * 「给所有数值都补一个 %」那种错。
 *
 * 边界：`null` / `undefined` / `NaN` / `Infinity` 一律落到「无数据」。
 * 绝不让 `NaN` 或 `Infinity` 泄漏到界面上 —— 它既不是数字、也不该被读成 0。
 *
 * 字符串取值（趋势、MACD 交叉事件这类枚举）沿用既有口径，**不追加单位**。
 */
export function formatMetricText(
  value: number | string | null | undefined,
  unit = "",
): string {
  if (typeof value === "number") {
    return Number.isFinite(value) ? `${value.toFixed(METRIC_DECIMALS)}${unit}` : NO_DATA_TEXT;
  }
  return formatActual(value ?? null);
}

export interface ResultColumn {
  /** 条件在规则树里的路径，用作 React key */
  path: string;
  /** 条件本身，例如 `ROE ≥ 15%` */
  label: string;
  field: string;
}

export interface ResultCell {
  text: string;
  /**
   * 后端算出的**原始**取值，原样留着。
   *
   * 展示层排序按它比较 —— 绝不能用 `text`（那是格式化后、带单位的字符串），
   * 否则「按数值大小排」会变成「按字典序排」。
   */
  value: number | string | null;
  passed: boolean;
  /** 该标的没有这个值（数据缺失 / 指标因 K 线不足无值） */
  missing: boolean;
}

export interface ResultRow {
  symbol: string;
  ts_code: string;
  name: string;
  data_status: ScreeningDataStatus;
  trade_date?: string;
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

function cellsOf(
  stock: ScreeningStockEvaluation,
  columns: ResultColumn[],
  unitOf: (field: string) => string,
): ResultCell[] {
  const byPath = new Map<string, ScreeningConditionOutcome>();
  for (const outcome of stock.conditions) byPath.set(outcome.path, outcome);

  return columns.map((column) => {
    const outcome = byPath.get(column.path);
    // 列来自本轮所有标的的并集，理论上每只都有；真的缺了就按「无数据」处理，
    // 而不是假装它通过了
    if (!outcome) return { text: NO_DATA_TEXT, value: null, passed: false, missing: true };

    return {
      // 展示成 `7.60%` 这样 —— 单位取自字段注册表，不是所有数值都补 `%`
      text: formatMetricText(outcome.actual, unitOf(column.field)),
      // 原始值原样保留：排序按它比较，格式化只发生在展示层
      value: outcome.actual,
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
 *
 * `fields` 是字段注册表（`/screening/fields` 的 `fields`）—— 展示指标值需要它
 * 提供**单位**（`%` / `倍` / `元` …）。**必填**：拿不到注册表就该由调用方显式传空数组，
 * 而不是让「忘了传」静默退化成「所有数值都没有单位」—— 那正是上一轮把
 * `涨跌幅 > 3%` 显示成 `涨跌幅 > %` 的同一类错误。
 */
export function buildResultTable(
  stocks: ScreeningStockEvaluation[],
  fields: readonly ScreeningFieldDefinition[],
): ResultTable {
  const columns = columnsOf(stocks);
  const units = new Map(fields.map((field) => [field.name, field.unit]));

  const rows = stocks.map((stock) => ({
    symbol: stock.symbol,
    ts_code: stock.ts_code,
    name: stock.name,
    data_status: stock.data_status,
    ...(stock.trade_date ? { trade_date: stock.trade_date } : {}),
    cells: cellsOf(stock, columns, (field) => units.get(field) ?? ""),
    passed: stock.passed,
  }));

  return { columns, rows };
}

/** 命中的股票表。 */
export function matchedTable(
  result: ScreeningRunResult,
  fields: readonly ScreeningFieldDefinition[],
): ResultTable {
  return buildResultTable(result.matched_stocks, fields);
}

/* ------------------------------------------------------------------ 结果表排序 */

/** 排序方向。`desc` = 从高到低。 */
export type ResultSortDirection = "desc" | "asc";

/** 当前排序状态。`null` 表示「后端返回的默认顺序」。 */
export interface ResultSort {
  path: string;
  direction: ResultSortDirection;
}

/**
 * 点一次表头之后的排序状态：**高→低 → 低→高 → 恢复默认**。
 *
 * 点别的列一律从「高→低」重新开始（不从上一列的方向接着来），
 * 否则「我点了换手率，怎么是升序」会很难解释。
 *
 * 放在这里而不是组件里：这是可测试的**规则**，
 * 「第三次点击回到默认顺序」这种约定最容易在重构里被悄悄改掉。
 */
export function nextSort(current: ResultSort | null, path: string): ResultSort | null {
  if (current === null || current.path !== path) return { path, direction: "desc" };
  if (current.direction === "desc") return { path, direction: "asc" };
  return null;
}

function isNumeric(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * 结果表里**可以排序**的列：至少有一行拿到了有限数值。
 *
 * 状态 / 枚举列（趋势、MACD 交叉事件）的 `actual` 是字符串，一律排不了 ——
 * 让它们可点只会给出一个说不出规则的顺序。
 */
export function sortableColumnPaths(table: ResultTable): Set<string> {
  const sortable = new Set<string>();
  table.rows.forEach((row) =>
    row.cells.forEach((cell, index) => {
      if (isNumeric(cell.value)) sortable.add(table.columns[index].path);
    }),
  );
  return sortable;
}

/**
 * 按当前排序返回一份「行序被调整过」的表。**纯展示**：
 * 不改任何判断、不改行数、不重新请求 —— 排的只是已经拿到手的那批命中结果。
 *
 * 两点刻意的取舍：
 *
 * - **缺失值恒定排在最后**，与方向无关。跟着方向翻到最前面会被读成
 *   「它最小」，而它的真实含义是「没有这个值」；
 * - 比较用 `cell.value`（后端原始数值），**不是** `cell.text` ——
 *   拿格式化后的 `"7.60%"` 去比会变成字典序。
 *
 * `sort` 为 `null`、或该列已经不在表里（换了一次筛选结果）时原样返回默认顺序。
 */
export function sortResultTable(table: ResultTable, sort: ResultSort | null): ResultTable {
  if (sort === null) return table;

  const index = table.columns.findIndex((column) => column.path === sort.path);
  if (index < 0) return table;

  const factor = sort.direction === "desc" ? -1 : 1;
  const hasValue = (row: ResultRow): boolean => isNumeric(row.cells[index]?.value);

  const ordered = table.rows
    .filter(hasValue)
    // Array.prototype.sort 是稳定排序：相等时保留后端给的原始相对顺序
    .sort((left, right) => {
      const a = left.cells[index].value as number;
      const b = right.cells[index].value as number;
      return (a - b) * factor;
    });

  const missing = table.rows.filter((row) => !hasValue(row));

  return { columns: table.columns, rows: [...ordered, ...missing] };
}

/* ------------------------------------------------------------------ 结果状态 */

export type ResultStateKind = "ok" | "empty" | "degraded";

/** 0 结果时，结果区该突出哪个动作。 */
export type ResultNextStep = "edit" | "retry";

export interface ResultStateView {
  kind: ResultStateKind;
  title: string;
  hint: string;
  /** 有标的因数据原因没参与判断或指标不全 —— 结果只覆盖了股票池的一部分 */
  partial: boolean;
  /** 数据覆盖情况的说明；没有缺口时为 null */
  partialNote: string | null;
  /**
   * 0 结果时该突出哪个按钮；有命中时为 null（两个都是次要动作）。
   *
   * 之所以由这里给出而不是由 `kind` 推断：同样是「没有结果」，
   * **该改条件还是该重试是由原因决定的，不是由结果数量决定的**。
   * 详见 `resultNextStep`。
   */
  nextStep: ResultNextStep | null;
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
 * evaluated_count 表示所有所需取值都齐全的标的数，不代表参与过比较的标的数。
 * OR / NOT 可在指标不全时产生匹配，已有匹配优先展示并附上数据覆盖说明。
 * 无匹配且没有取值完整的标的时使用中性的数据不完整状态，不推断所有条件都未比较。
 */
export function describeResultState(result: ScreeningRunResult): ResultStateView {
  const evaluated = result.evaluated_count;
  const skipped = result.skipped_count;
  const unavailable = result.data_unavailable_count;
  const considered = evaluated + skipped;

  const notes: string[] = [];
  if (skipped > 0) {
    notes.push(`有 ${skipped} 只标的缺少本次筛选所需的部分指标，可能因历史行情不足或数据缺失。缺失条件按未通过处理，不代表已确认这些股票不符合条件`);
  }
  if (unavailable > 0) {
    notes.push(`${unavailable} 只标的没有可用数据，完全未参与判断`);
  }
  const partialNote = notes.length > 0 ? `${notes.join("；")}。` : null;

  /** 没有取值完整的标的且无匹配；已有匹配沿用下方 ok 状态。 */
  if (evaluated === 0 && result.matched_count === 0) {
    if (result.universe_size === 0) {
      return {
        kind: "degraded",
        title: "股票池里一只标的都没有",
        hint: "这通常是数据装载的问题，请确认数据源已正确装载。",
        partial: false,
        partialNote,
        nextStep: null,
      };
    }

    // 仅凭汇总计数不能推断哪些条件未比较，保持中性说明。
    if (considered > 0) {
      return {
        kind: "degraded",
        title: "本次筛选指标数据不完整",
        hint:
          `${considered} 只标的各有部分所需指标缺失，当前规则未产生匹配结果。` +
          "这不等于它们不符合条件。可以检查数据覆盖情况，或调整依赖缺失指标的条件。",
        partial: true,
        partialNote,
        nextStep: "edit",
      };
    }

    // 连数据都没取到 —— 多半是数据源的问题，重试有意义
    return {
      kind: "degraded",
      title: "本次筛选没有可用的数据",
      hint: "股票池里的标的都没能取到所需数据。请稍后重试，或换一个股票池。",
      partial: unavailable > 0,
      partialNote,
      nextStep: "retry",
    };
  }

  if (result.matched_count === 0) {
    return {
      kind: "empty",
      title: "没有找到符合当前条件的股票",
      hint: "可以放宽某个阈值，或去掉一个条件再试一次 —— 修改后重新筛选即可。",
      partial: notes.length > 0,
      partialNote,
      nextStep: "edit",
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
    nextStep: null,
  };
}

/** 数据不足（有行情但指标不全）的标的。它们进过判断，但结论不完全可信。 */
export function insufficientStocks(result: ScreeningRunResult): ScreeningStockEvaluation[] {
  const stocks = new Map<string, ScreeningStockEvaluation>();
  for (const stock of [...result.matched_stocks, ...result.failed_stocks]) {
    if (stock.data_status === "insufficient" && !stocks.has(stock.ts_code)) {
      stocks.set(stock.ts_code, stock);
    }
  }
  return [...stocks.values()];
}

/** 返回名单可被 limit/include_failed 截断，完整性只能依据后端汇总计数。 */
export function hasCompleteCoverage(result: ScreeningRunResult): boolean {
  return result.universe_size > 0
    && result.evaluated_count === result.universe_size
    && result.skipped_count === 0
    && result.data_unavailable_count === 0;
}

/**
 * 回读状态的下一步动作。
 *
 * 早期版本按 `kind` 推断（`empty` → 改条件、`degraded` → 重试），
 * 但那在「标的都在、指标全缺」这一种 `degraded` 上是错的：
 * 那次一条条件都没被比较过，重试一百次指标也还是算不出来，**改条件才有用**。
 * 所以决定权交回 `describeResultState` —— 只有它知道原因。
 */
export function resultNextStep(state: ResultStateView): ResultNextStep | null {
  return state.nextStep;
}

/* ================================================================== 可编辑阈值 */
/*
 * Phase 5.1：让用户直接改「AI 理解出来的那个数值」。
 *
 * 整件事只有一个难点，而且是个诚实性问题：
 *
 * > **这句话理解出来的那条解释，到底对应规则树里的哪一个叶子？**
 *
 * 后端**没有**给这个关联。`interpretations` 与 `rule` 是两条独立的信息：
 *
 * - `applied_as` 是自由文本（可能是 `净资产收益率 >= 15%`，也可能是
 *   `(市盈率 <= 30倍 或 市净率 <= 4倍)`，甚至 `market = CN`）；
 * - 一条解释可能对应 0 个、1 个、或 N 个叶子。
 *
 * 所以这里**只在能确定的时候开放**，确定不了就只读并说明原因。允许的锚点只有一个：
 *
 * > `applied_as` 与**执行树上某个叶子的条件文案逐字相等**，且**只与一个**叶子相等。
 *
 * 这不是「解析字符串」：不做正则、不做中文分词、不猜数组位置、不看对象身份 ——
 * 就是一次严格相等比较。它的成立有依据：两个解析器在「一条解释恰好对应一个条件」
 * 时，写入 `applied_as` 的都是同一套 `format_condition_label` 结果
 * （mock 的明确条件与单条件词表映射、llm 的 literal 解释都是这么来的）。
 * 一旦两边对不上（比如一条解释展开成了 OR 分组、或者是 `market = CN` 这种
 * 根本没有叶子的推断），相等就不成立，于是**自动落到只读** —— 失败方向是安全的。
 *
 * 这条「宁可不开」还有一层体现：页面上把区间写作 `10 ~ 20倍`、把状态取值
 * 本地化成「上升」，而后端那版文案是 `介于 10 与 20 之间` / `rising`。
 * 两边文案不一样 → 匹配不上 → 这两类条件自然停在只读。
 * 它们本来也没有「一个数值」可改，正好一致。
 *
 * 最后还有一道客观防线：`screening-path.verifyPaths` 会拿 `/screening/run`
 * 返回的 path 与本地算出的 path 比对，对不上就整体关闭编辑（见组件）。
 */

/** 可以直接改数值的比较符。`above` / `below` 是 `>` / `<` 的别名。 */
const NUMERIC_OPERATORS: ReadonlySet<string> = new Set([
  ">",
  ">=",
  "<",
  "<=",
  "=",
  "above",
  "below",
]);

/** 状态类 operator：没有「一个数值」可以改。 */
const STATE_OPERATORS: ReadonlySet<string> = new Set(["rising", "falling", "stable"]);

const REASON_NO_UNIQUE_MATCH =
  "这条描述包含多个筛选条件，或者没有对应到某一条数值条件，暂时无法单独调整。";
const REASON_MULTIPLE_MATCH = "这条描述与多个条件完全一样，无法确定要改哪一个，暂时无法单独调整。";
const REASON_ALREADY_CLAIMED = "同一个条件已经由上面那条描述负责修改，这里不再重复开放。";
const REASON_IN_LOGIC_GROUP =
  "这条条件位于「或 / 非」组合里，单独改它的阈值会改变整组的意思，请用「修改条件」。";
const REASON_UNKNOWN_FIELD = "这个指标不在当前支持的清单里。";
const REASON_NOT_EXECUTABLE = "这个指标在当前阶段还不能参与筛选。";
const REASON_BETWEEN = "区间条件（介于）请用「修改条件」调整。";
const REASON_STATE = "状态类条件（趋势 / 交叉事件）没有单独的数值，请用「修改条件」调整。";
const REASON_FIELD_REF = "这是两个指标之间的比较，没有可以单独修改的数值。";
const REASON_NOT_NUMERIC = "这条条件不是「一个数值」，请用「修改条件」调整。";
const REASON_MISSING_VALUE = "这条条件还没有填数值，请用「修改条件」补上。";

export interface AssumptionEditorRow {
  /** React key，也是组件里「正在输入的值」的键 */
  key: string;
  phrase: string;
  kind: "literal" | "assumption";
  requiresConfirmation: boolean;
  note: string;
  /** 后端给出的解释文案（符号已本地化），只读行直接显示它 */
  appliedAsText: string;
  /** 能否在这里直接改数值 */
  editable: boolean;
  /** 不可编辑时的原因；可编辑或全局被禁用时为 null */
  reason: string | null;
  /** 目标叶子在执行树里的位置；不可编辑时为 null */
  path: string | null;
  fieldName: string | null;
  fieldLabel: string | null;
  /** 展示用的比较符（`≥` 而不是 `>=`） */
  operatorText: string;
  rawOperator: string | null;
  /** 输入框里当前应显示的值（改过就是改后的值） */
  valueText: string;
  /** AI 最初理解出来的原值，用于「已修改 · 原 15」这类对照 */
  originalValueText: string;
  unit: string;
  /** 这条条件是否已经被改过 */
  edited: boolean;
}

export interface AssumptionEditorOptions {
  interpretations: readonly ScreeningInterpretation[];
  /** 要执行的那份规则（可能已经被改过） */
  activeRule: ScreeningGroupNode | null;
  /** AI 最初理解的那份规则，**匹配必须用它** */
  originalRule: ScreeningGroupNode | null;
  fields: readonly ScreeningFieldDefinition[];
  /** 路径自检未通过时整体关闭编辑（见 `screening-path.verifyPaths`） */
  editingEnabled?: boolean;
}

/** 后端那一版条件文案，例如 `净资产收益率 >= 15%`。 */
function backendLabel(row: RuleRow): string {
  return `${row.label} ${row.rawOperator} ${row.value}`.trim();
}

function numberOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * 把「解析出的解释」变成可编辑的行。
 *
 * 匹配锚在 **`originalRule`（执行树）** 上：`applied_as` 是解析那一刻写下的，
 * 而用户改过阈值之后 `activeRule` 里那条条件的文案已经变了，拿改后的树去匹配会
 * 匹配不上 —— 那样用户改完一次，第二次就改不动了。展示的值则反过来取
 * `activeRule`，保证输入框里永远是「将要执行的那个数」。
 */
export function assumptionEditorRows(options: AssumptionEditorOptions): AssumptionEditorRow[] {
  const { interpretations, activeRule, originalRule, fields, editingEnabled = true } = options;

  const originalLeaves = leafPaths(originalRule);
  const rowsByPath = new Map(
    (describeRule(originalRule, fields)?.rows ?? []).map((row) => [row.path, row]),
  );
  const activeByPath = new Map(leafPaths(activeRule).map((leaf) => [leaf.path, leaf.node]));

  /** 一个叶子只能由一条解释负责 —— 避免两行同时改同一个条件 */
  const claimed = new Set<string>();

  return interpretations.map((item, index) => {
    const base: AssumptionEditorRow = {
      key: `interp-${index}`,
      phrase: item.phrase,
      kind: item.kind,
      requiresConfirmation: item.requires_confirmation,
      note: item.note,
      appliedAsText: displayConditionLabel(item.applied_as),
      editable: false,
      reason: null,
      path: null,
      fieldName: null,
      fieldLabel: null,
      operatorText: "",
      rawOperator: null,
      valueText: "",
      originalValueText: "",
      unit: "",
      edited: false,
    };

    if (!editingEnabled) {
      // 全局已经给了原因，这里不再逐条重复
      return base;
    }

    // 唯一的锚点：`applied_as` 与某个叶子的条件文案**逐字相等**
    const matched = originalLeaves.filter((leaf) => {
      const row = rowsByPath.get(leaf.path);
      return row !== undefined && backendLabel(row) === item.applied_as;
    });

    if (matched.length === 0) return { ...base, reason: REASON_NO_UNIQUE_MATCH };
    if (matched.length > 1) return { ...base, reason: REASON_MULTIPLE_MATCH };

    const leaf: LeafEntry = matched[0];
    const row = rowsByPath.get(leaf.path);
    const definition = fields.find((field) => field.name === leaf.node.field) ?? null;

    const originalNumber = numberOrNull(leaf.node.value);
    const activeNumber = numberOrNull(activeByPath.get(leaf.path)?.value) ?? originalNumber;

    const view: AssumptionEditorRow = {
      ...base,
      key: leaf.path,
      path: leaf.path,
      fieldName: leaf.node.field,
      fieldLabel: definition?.label ?? leaf.node.field,
      operatorText: row?.operator ?? leaf.node.operator,
      rawOperator: leaf.node.operator,
      unit: definition?.unit ?? "",
      valueText: activeNumber === null ? "" : String(activeNumber),
      originalValueText: originalNumber === null ? "" : String(originalNumber),
      edited: originalNumber !== null && activeNumber !== null && activeNumber !== originalNumber,
    };

    const reason = readOnlyReason(leaf, definition, claimed.has(leaf.path));
    if (reason) return { ...view, editable: false, reason };

    claimed.add(leaf.path);
    return { ...view, editable: true, reason: null };
  });
}

/**
 * 一条解读行里「数值 + 单位」的展示文本。
 *
 * 数值和单位必须拼成**一个记号**：`3` 与 `%` 分开渲染时，页面上会出现
 * 一个 84px 宽的输入框和一个孤零零的 `%`，文本层面更是只剩 `%`
 * （输入框的值不属于页面的文本内容）。拼在一起之后
 * 「涨跌幅 > 3%」在视觉、选中复制、读屏三种读法下都是完整的。
 *
 * 单位**只来自字段注册表**（`unit`），所以百分比字段带 `%`、
 * 市盈率的 `倍` 原样带出、量比这种没有单位的就什么都不加 ——
 * 不会出现「给所有数值都补一个 %」那种错。
 */
export function interpretationValueText(row: AssumptionEditorRow): string {
  return `${row.valueText}${row.unit}`;
}

/** 一条解读行在默认（非编辑）状态下应当读成的整句话，例如 `涨跌幅 > 3%`。 */
export function interpretationRowText(row: AssumptionEditorRow): string {
  return `${row.fieldLabel} ${row.operatorText} ${interpretationValueText(row)}`.trim();
}

/** 唯一匹配上了，还要看这条条件本身适不适合「就地改一个数」。 */
function readOnlyReason(
  leaf: LeafEntry,
  definition: ScreeningFieldDefinition | null,
  alreadyClaimed: boolean,
): string | null {
  if (alreadyClaimed) return REASON_ALREADY_CLAIMED;

  // 「或 / 非」里改一个阈值，改的是整组的意思 —— 交给「修改条件」
  if (leaf.ancestorLogics.some((logic) => logic !== "and")) return REASON_IN_LOGIC_GROUP;

  if (!definition) return REASON_UNKNOWN_FIELD;
  if (!definition.executable) return REASON_NOT_EXECUTABLE;

  if (leaf.node.operator === "between") return REASON_BETWEEN;
  if (STATE_OPERATORS.has(leaf.node.operator)) return REASON_STATE;
  if (!NUMERIC_OPERATORS.has(leaf.node.operator)) return REASON_STATE;

  const raw = leaf.node.value;
  if (raw === undefined || raw === null) return REASON_MISSING_VALUE;
  if (typeof raw === "string") return REASON_NOT_NUMERIC;
  if (typeof raw !== "number" || !Number.isFinite(raw)) return REASON_FIELD_REF;

  return null;
}
