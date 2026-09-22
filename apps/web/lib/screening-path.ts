/**
 * 规则树的**节点定位**（Phase 5.1）。
 *
 * 为什么需要它：用户要直接改「AI 理解出来的那个阈值」时，前端必须能回答
 * 一个非常具体的问题 —— *用户正在编辑的，是不是后端真正执行的那个叶子条件？*
 *
 * ## path 不是这里发明的
 *
 * 这套 path 写法**早就存在**，由后端 `app/screening/dsl.py` 在解析规则时生成：
 *
 * ```text
 * 根节点        ""
 * 第 i 个子节点  conditions[i]
 * 再往下一层     conditions[i].conditions[j]
 * ```
 *
 * 它的证据链有三条：
 *
 * 1. `Condition.path` / `ConditionGroup.path` 就是按这个规则填的；
 * 2. `RuleIssue.path`（校验错误）用它，`tests/test_screening_dsl.py` 把
 *    `conditions[1].conditions[0]` 钉成了契约；
 * 3. **每次 `/screening/run` 的响应里都带着它** ——
 *    `matched_stocks[].conditions[].path`、`rule_statistics[].path`。
 *
 * 所以这里做的不是「造一套新的 id 体系」，而是**在前端复现后端的既有约定**，
 * 并因此获得一个别处拿不到的能力：本地算出的 path 可以与后端返回的 path
 * 做集合比对（见 `verifyPaths`）。第 3 条是关键 —— 它让「我改的到底是哪个
 * 叶子」这个问题有了**客观真值**，而不是靠约定自我背书。
 *
 * ## 两条硬约束
 *
 * 1. **path 必须在执行树上算**（`parseResult.rule` / `activeRule`），
 *    **绝不能**在 `simplifyRule` 之后算。`simplifyRule` 按结合律折叠了
 *    同逻辑的嵌套层，`AND(AND(x))` 里的 `x` 会从 `conditions[0].conditions[0]`
 *    变成 `conditions[0]` —— 拿展示树的 path 去改执行树，改到的是**别的节点**。
 * 2. **不改原对象**。`replaceLeaf` 是 immutable 的：它重建沿途的分组，
 *    其余节点（包括所有 logic）原样复用。
 */

import type {
  ScreeningConditionNode,
  ScreeningConditionValue,
  ScreeningGroupNode,
  ScreeningLogic,
  ScreeningRuleNode,
} from "@investbox/shared";

/* ------------------------------------------------------------------ 路径 */

/**
 * 子节点路径。
 *
 * 与后端 `dsl.py::_parse_group` 的拼法逐字一致：
 * 根是空串，所以第一层是 `conditions[i]` 而不是 `.conditions[i]`。
 */
export function childPath(parentPath: string, index: number): string {
  return parentPath === "" ? `conditions[${index}]` : `${parentPath}.conditions[${index}]`;
}

/** 一个节点在树里的位置是否可从根直达（用于 `replaceLeaf` 的入参校验）。 */
const SEGMENT = /^conditions\[(\d+)\]$/;

/**
 * 把 path 拆成下标序列。
 *
 * 非法 path 一律返回 null，**不做任何容错猜测** —— 拼错的 path 如果被
 * 「宽容地」当成别的位置，编辑就会静默落到别的叶子上。
 */
export function parsePath(path: string): number[] | null {
  if (path === "") return [];

  const segments = path.split(".");
  const indexes: number[] = [];

  for (const segment of segments) {
    const matched = SEGMENT.exec(segment);
    if (!matched) return null;
    indexes.push(Number(matched[1]));
  }

  return indexes;
}

/* ------------------------------------------------------------------ 遍历 */

export interface LeafEntry {
  /** 后端同一套写法的位置，例如 `conditions[1].conditions[0]` */
  path: string;
  /** 叶子节点本身 */
  node: ScreeningConditionNode;
  /**
   * 从根到该叶子的**分组层数**（根分组算 1 层）。
   *
   * 直接挂在根下的叶子是 1，嵌在一层组里是 2 —— 展示缩进用 `depth - 1`。
   */
  depth: number;
  /**
   * 从根到该叶子**沿途所有分组的 logic**（根在前），缺省值已归一化成 `and`。
   *
   * 用途只有一个：判断「这个叶子是不是待在或 / 非里面」。
   * 或 / 非里改一个阈值，改的就不只是那条条件的意思了，所以那类叶子保持只读。
   */
  ancestorLogics: ScreeningLogic[];
}

function isGroupNode(node: ScreeningRuleNode): node is ScreeningGroupNode {
  return "conditions" in node;
}

/**
 * 深度优先遍历规则树，按后端 `iter_conditions` 的顺序产出全部叶子。
 *
 * 顺序与后端一致是有意的：`/screening/parse` 里 literal 解释就是按这个顺序
 * 产出的，顺序一致才有可能做 1:1 对齐判断。
 */
export function leafPaths(rule: ScreeningRuleNode | null): LeafEntry[] {
  if (!rule) return [];

  const leaves: LeafEntry[] = [];

  const walk = (
    node: ScreeningRuleNode,
    path: string,
    depth: number,
    ancestorLogics: ScreeningLogic[],
  ): void => {
    if (!isGroupNode(node)) {
      leaves.push({ path, node, depth, ancestorLogics });
      return;
    }

    // `logic` 在 DSL 里是可选的，缺省按 and 处理
    const logic: ScreeningLogic = node.logic ?? "and";
    const nextLogics = [...ancestorLogics, logic];
    const nextDepth = depth + 1;

    node.conditions.forEach((child, index) => {
      walk(child, childPath(path, index), nextDepth, nextLogics);
    });
  };

  // 根的 path 是 ""，根自己算第 1 层分组；根直接是叶子属于退化情形，也如实返回
  walk(rule, "", 0, []);

  return leaves;
}

/** 全部叶子 path 的集合。用于与 `/screening/run` 返回的 path 比对。 */
export function pathSet(rule: ScreeningRuleNode | null): Set<string> {
  return new Set(leafPaths(rule).map((leaf) => leaf.path));
}

/** 按 path 取叶子；取不到或路径指向分组时返回 null。 */
export function leafAtPath(
  rule: ScreeningRuleNode | null,
  path: string,
): ScreeningConditionNode | null {
  const indexes = parsePath(path);
  if (!rule || !indexes) return null;

  let node: ScreeningRuleNode = rule;

  for (const index of indexes) {
    if (!isGroupNode(node)) return null;
    const child: ScreeningRuleNode | undefined = node.conditions[index];
    if (child === undefined) return null;
    node = child;
  }

  return isGroupNode(node) ? null : node;
}

/* ------------------------------------------------------------------ 替换 */

/**
 * 替换指定叶子的取值，返回**一棵新树**。
 *
 * 三条保证：
 *
 * - 不改入参（原 `rule` 及其子节点一个都不动）；
 * - 只动目标叶子，其余节点原样复用引用；
 * - 沿途分组的 `logic` 与顺序完全保留 —— 改一个阈值不该改变条件的逻辑结构。
 *
 * path 非法（拼错、指向分组、越界、目标不是叶子）时返回 `null`，
 * 由调用方决定怎么提示。**不返回原对象**：那样调用方分不清
 * 「改成功了但值没变」和「根本没找到」，而这两件事的后果完全不同。
 */
export function replaceLeaf(
  rule: ScreeningRuleNode | null,
  path: string,
  patch: { value: ScreeningConditionValue },
): ScreeningGroupNode | null {
  if (!rule || !isGroupNode(rule)) return null;

  const indexes = parsePath(path);
  // 根路径 "" 指向的是分组本身，不是叶子
  if (!indexes || indexes.length === 0) return null;

  const rebuild = (group: ScreeningGroupNode, remaining: number[]): ScreeningGroupNode | null => {
    const [head, ...rest] = remaining;

    const child: ScreeningRuleNode | undefined = group.conditions[head];
    if (child === undefined) return null;

    if (rest.length === 0) {
      // 目标必须是叶子：path 指到分组上说明定位错了，别改
      if (isGroupNode(child)) return null;

      const replaced: ScreeningConditionNode = { ...child, value: patch.value };
      const conditions = group.conditions.map((item, index) =>
        index === head ? replaced : item,
      );
      return { ...group, conditions };
    }

    if (!isGroupNode(child)) return null;

    const rebuiltChild = rebuild(child, rest);
    if (!rebuiltChild) return null;

    const conditions = group.conditions.map((item, index) =>
      index === head ? rebuiltChild : item,
    );
    return { ...group, conditions };
  };

  return rebuild(rule, indexes);
}

/* ------------------------------------------------------------------ 自检 */

export interface PathVerification {
  /** 本地算出的 path 与后端实际执行的 path 是否完全一致 */
  ok: boolean;
  /** 不一致时的面向用户的说明；一致时为 null */
  message: string | null;
  /** 本地有、后端没执行到的 */
  missingInBackend: string[];
  /** 后端执行了、本地却没算出来的 */
  unexpectedInBackend: string[];
}

/**
 * 用后端返回的执行结果校验本地 path。
 *
 * 这是「用户改的叶子 == 后端执行的叶子」这句话唯一的客观证据：
 * `/screening/run` 会把每个叶子条件的 path 原样带回
 * （`matched_stocks[].conditions[].path` 与 `rule_statistics[].path`），
 * 拿它和 `pathSet(activeRule)` 比一次，两边不一致就说明本地定位不可信，
 * 此时**必须关掉编辑能力**，而不是让用户对着一个错的定位改数字。
 *
 * 后端一个 path 都没返回时（例如整个股票池都没有数据、没有任何标的进过判断）
 * 返回 `ok: true` 但不算作「已验证」—— 没有证据既不能证明对、也不能证明错，
 * 此时不该禁止用户编辑。
 */
export function verifyPaths(localPaths: Set<string>, backendPaths: readonly string[]): PathVerification {
  const backend = new Set(backendPaths);

  if (backend.size === 0) {
    return { ok: true, message: null, missingInBackend: [], unexpectedInBackend: [] };
  }

  const missingInBackend = [...localPaths].filter((path) => !backend.has(path)).sort();
  const unexpectedInBackend = [...backend].filter((path) => !localPaths.has(path)).sort();

  if (missingInBackend.length === 0 && unexpectedInBackend.length === 0) {
    return { ok: true, message: null, missingInBackend: [], unexpectedInBackend: [] };
  }

  return {
    ok: false,
    message:
      "这次结果里的条件位置和页面上显示的对不上，为避免改错条件，已暂时关闭直接修改。" +
      "请用「修改条件」，或重新描述一次。",
    missingInBackend,
    unexpectedInBackend,
  };
}

/** 从一次筛选结果里收集后端实际执行的叶子 path。 */
export function backendPathsOf(result: {
  matched_stocks: readonly { conditions: readonly { path: string }[] }[];
  failed_stocks: readonly { conditions: readonly { path: string }[] }[];
  rule_statistics: readonly { path: string }[];
}): string[] {
  const paths = new Set<string>();

  for (const stock of [...result.matched_stocks, ...result.failed_stocks]) {
    for (const outcome of stock.conditions) paths.add(outcome.path);
  }
  for (const stat of result.rule_statistics) paths.add(stat.path);

  return [...paths];
}

/** `verifyRunAgainstRule` 需要的那部分结果结构。 */
export interface RunPathSource {
  matched_stocks: readonly { conditions: readonly { path: string }[] }[];
  failed_stocks: readonly { conditions: readonly { path: string }[] }[];
  rule_statistics: readonly { path: string }[];
}

/**
 * 用「刚跑过一次筛选」的结果校验本地定位。
 *
 * 三道前提缺一不可，任何一条不满足就返回 `null`（= **不校验**，而不是「校验失败」）：
 *
 * 1. 屏幕上确实有一份结果；
 * 2. 记得住这份结果是哪份规则跑出来的（`lastRunRule`）；
 * 3. 那份规则**就是**当前的 `activeRule`（同一个对象）。
 *
 * 第 3 条是关键。改输入之后旧结果会被保留（Phase 4.3 的行为），
 * 拿一份**属于上一句话**的 path 去校验新规则，只会把好端端的编辑能力误关掉。
 * 「校验不上就不校验」—— 它是额外防线，不是编辑的前提。
 */
export function verifyRunAgainstRule(
  activeRule: ScreeningRuleNode | null,
  lastRunRule: ScreeningRuleNode | null,
  result: RunPathSource | null,
): PathVerification | null {
  if (!result || !lastRunRule || lastRunRule !== activeRule) return null;
  return verifyPaths(pathSet(activeRule), backendPathsOf(result));
}
