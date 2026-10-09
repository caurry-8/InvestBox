/**
 * 筛选器原型的纯逻辑：把「编辑器里的一行条件」转成 Screening DSL。
 *
 * 刻意从组件里抽出来：这段逻辑（取值类型判定、between、空值处理、
 * 嵌套规则能否无损展开）是前端最容易出错的地方，必须能被独立测试，
 * 而不是只能靠肉眼看页面。
 *
 * 这里不依赖 React，也不发请求，全是纯函数。
 */

import type {
  ScreeningConditionNode,
  ScreeningFieldReference,
  ScreeningGroupNode,
  ScreeningRuleNode,
} from "@investbox/shared";

/** 不需要 value 的 operator */
export const NO_VALUE_OPERATORS: ReadonlySet<string> = new Set([
  "rising",
  "falling",
  "stable",
]);

export const MA_FIELDS = ["ma5", "ma10", "ma20", "ma60"] as const;
export const MAX_LOOKBACK_DAYS = 20;

export function supportsCrossWindow(draft: Pick<DraftCondition, "field" | "operator" | "value">): boolean {
  return isCrossOperator(draft.operator) || (
    draft.field === "macd_signal" && ["=", "==", "eq"].includes(draft.operator)
    && ["golden_cross", "death_cross"].includes(draft.value)
  );
}

export function validateDraftWindows(
  drafts: DraftCondition[], availableMaxDays = MAX_LOOKBACK_DAYS,
): string | null {
  for (const [index, draft] of drafts.entries()) {
    if (!supportsCrossWindow(draft)) continue;
    const raw = draft.lookbackDays ?? "1";
    const days = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isInteger(days) || days < 1 || days > MAX_LOOKBACK_DAYS) {
      return `条件 ${index + 1}：最近 N 日必须是 1-${MAX_LOOKBACK_DAYS} 的整数。`;
    }
    if (days > availableMaxDays) return "当前分析服务尚不支持此交叉窗口，请更新服务后再使用。";
  }
  return null;
}

export function isCrossOperator(operator: string): boolean {
  return operator === "crosses_above" || operator === "crosses_below";
}

export function crossReferenceOptions(field: string): string[] {
  return MA_FIELDS.filter((name) => name !== field);
}

/** 切换到关系条件时清除原数值；切回数值条件时清除字段引用。 */
export function changeDraftOperator(draft: DraftCondition, operator: string): DraftCondition {
  if (isCrossOperator(operator)) {
    const options = crossReferenceOptions(draft.field);
    const value = options.includes(draft.value) ? draft.value : options[0] ?? "";
    return { ...draft, operator, value, value2: "" };
  }
  if (isCrossOperator(draft.operator)) {
    return { ...draft, operator, value: "", value2: "" };
  }
  return { ...draft, operator };
}

/** 编辑器里的一行条件（值都是字符串，因为来自 input） */
export interface DraftCondition {
  id: string;
  field: string;
  operator: string;
  /** between 时为下界 */
  value: string;
  /** 仅 between 使用：上界 */
  value2: string;
  /** 交叉窗口输入；省略时沿用旧的单日 DSL。 */
  lookbackDays?: string;
}

/** 生成自增 id 的工厂；抽出来是为了让测试拿到确定性的 id。 */
export function createIdFactory(prefix = "cond"): () => string {
  let seq = 0;
  return () => {
    seq += 1;
    return `${prefix}-${seq}`;
  };
}

/**
 * 把输入框里的字符串转成 DSL 取值。
 *
 * 空输入返回 null，表示「未填」——此时**不下发** value，
 * 让后端给出 MISSING_VALUE 这种明确错误，而不是前端自己编一个 0。
 */
export function toValue(raw: string): number | string | null {
  const trimmed = raw.trim();
  if (trimmed === "") return null;

  const numeric = Number(trimmed);
  return Number.isFinite(numeric) ? numeric : trimmed;
}

/** between 的端点必须是数字。 */
export function toFractional(raw: string): number | null {
  const value = toValue(raw);
  return typeof value === "number" ? value : null;
}

/** 一行条件 → DSL 叶子节点。 */
export function toConditionNode(draft: DraftCondition): ScreeningConditionNode {
  const node: ScreeningConditionNode = { field: draft.field, operator: draft.operator };
  if (supportsCrossWindow(draft) && draft.lookbackDays !== undefined) {
    const error = validateDraftWindows([draft]);
    if (error) throw new RangeError(error);
    node.lookback_days = Number(draft.lookbackDays);
  }

  if (NO_VALUE_OPERATORS.has(draft.operator)) return node;

  if (isCrossOperator(draft.operator)) {
    // 只生成类型化操作数；非法或空选择交给后端校验，不转成数字或自由文本。
    if (draft.value !== "") node.value = { field_ref: draft.value };
    return node;
  }

  if (draft.operator === "between") {
    const low = toFractional(draft.value);
    const high = toFractional(draft.value2);
    // 端点没填全时不下发 value，交给后端报「between 需要两个数值」
    if (low !== null && high !== null) node.value = [low, high];
    return node;
  }

  const value = toValue(draft.value);
  if (value !== null) node.value = value;
  return node;
}

/** 多行条件 → 顶层的扁平 AND 规则。 */
export function buildRule(drafts: DraftCondition[]): ScreeningGroupNode {
  return { logic: "and", conditions: drafts.map(toConditionNode) };
}

/**
 * 判断解析结果能否**无损**展开成扁平 AND 编辑形态。
 *
 * 只要出现嵌套组或非 and 逻辑，展开就会改变语义（例如把
 * `A AND (B OR C)` 拍平会变成 `A AND B AND C`），因此返回 null 让调用方
 * 明确告知用户，而不是悄悄改掉人家的条件。
 */
export function flattenableLeaves(rule: ScreeningGroupNode | null): ScreeningConditionNode[] | null {
  if (!rule) return null;
  if ((rule.logic ?? "and") !== "and") return null;

  const leaves: ScreeningConditionNode[] = [];
  for (const node of rule.conditions) {
    if ("conditions" in node) return null;
    leaves.push(node);
  }
  return leaves.length > 0 ? leaves : null;
}

function isRange(value: unknown): value is number[] {
  return Array.isArray(value);
}

function isFieldReference(value: unknown): value is ScreeningFieldReference {
  return typeof value === "object" && value !== null && "field_ref" in value;
}

/** 把 DSL 叶子节点的取值还原成输入框里的字符串。 */
export function valueToDraftTexts(
  node: ScreeningConditionNode,
): { value: string; value2: string } {
  const raw = node.value;

  if (raw === undefined || raw === null) return { value: "", value2: "" };

  if (isRange(raw)) {
    return { value: String(raw[0] ?? ""), value2: String(raw[1] ?? "") };
  }

  if (isFieldReference(raw)) {
    // 交叉条件还原为均线下拉选择；其他字段引用沿用原有展示。
    return { value: String(raw.field_ref), value2: "" };
  }

  return { value: String(raw), value2: "" };
}

/**
 * 把解析出来的规则转成编辑器行。
 * 无法**无损**展开时返回 null。
 */
export function draftsFromRule(
  rule: ScreeningGroupNode | null,
  makeId: () => string,
): DraftCondition[] | null {
  const leaves = flattenableLeaves(rule);
  if (!leaves) return null;

  return leaves.map((leaf) => {
    const texts = valueToDraftTexts(leaf);
    return {
      id: makeId(),
      field: leaf.field,
      operator: leaf.operator,
      value: texts.value,
      value2: texts.value2,
      ...(leaf.lookback_days !== undefined ? { lookbackDays: String(leaf.lookback_days) } : {}),
    };
  });
}

/** `partialDraftsFromRule` 的结果。`droppedGroups` 是没能表达出来的分组数。 */
export interface PartialDrafts {
  drafts: DraftCondition[];
  droppedGroups: number;
}

/**
 * 退而求其次：只填**顶层就能表达**的叶子条件，跳过嵌套分组。
 *
 * 什么时候用：解析结果里有「或」/「非」，`draftsFromRule` 会拒绝（那是对的 ——
 * 悄悄拍平会改语义）。但直接把编辑器留在一个跟解析结果毫无关系的默认条件上，
 * 用户点「修改条件」会一脸茫然。
 *
 * 所以这里填**能填的那部分**，并把跳过了几个分组**如实报出来**，
 * 由调用方明确告诉用户「剩下的需要手工添加」。
 * 仍然不做任何静默的语义改写：跳过就是跳过，不假装填全了。
 *
 * 顶层逻辑不是 `and` 时返回 null —— 那种规则一条都不该往扁平 AND 编辑器里塞。
 */
export function partialDraftsFromRule(
  rule: ScreeningGroupNode | null,
  makeId: () => string,
): PartialDrafts | null {
  if (!rule) return null;
  if ((rule.logic ?? "and") !== "and") return null;

  const drafts: DraftCondition[] = [];
  let droppedGroups = 0;

  for (const node of rule.conditions) {
    if ("conditions" in node) {
      droppedGroups += 1;
      continue;
    }
    const texts = valueToDraftTexts(node);
    drafts.push({
      id: makeId(),
      field: node.field,
      operator: node.operator,
      value: texts.value,
      value2: texts.value2,
      ...(node.lookback_days !== undefined ? { lookbackDays: String(node.lookback_days) } : {}),
    });
  }

  if (drafts.length === 0) return null;

  return { drafts, droppedGroups };
}

/** 供调用方做类型收窄用（与 DSL 的节点联合类型保持一致）。 */
export type Node = ScreeningRuleNode;
