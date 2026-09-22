/**
 * 规则树定位测试（Phase 5.1）。
 *
 * 这一层的全部价值就是回答一句话：
 *
 * > **用户改的那个叶子，到底是不是后端即将执行的那个叶子。**
 *
 * 所以断言的重点不是「函数返回了东西」，而是：
 * path 与后端约定逐字一致、替换不碰别的节点、非法定位宁可返回 null 也不猜。
 */

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { ScreeningConditionNode, ScreeningGroupNode } from "@investbox/shared";

import { simplifyRule } from "./screening-view";
import {
  backendPathsOf,
  childPath,
  leafAtPath,
  leafPaths,
  parsePath,
  pathSet,
  replaceLeaf,
  verifyPaths,
  verifyRunAgainstRule,
} from "./screening-path";

/* ------------------------------------------------------------------ 夹具 */

function leaf(field: string, operator: string, value?: unknown): ScreeningConditionNode {
  const node: ScreeningConditionNode = { field, operator };
  if (value !== undefined) node.value = value as ScreeningConditionNode["value"];
  return node;
}

/** 页面上第一条示例（「找 ROE 高、估值合理的股票」）的真实结构。 */
function nestedRule(): ScreeningGroupNode {
  return {
    logic: "and",
    conditions: [
      { logic: "and", conditions: [leaf("roe", ">=", 15)] },
      {
        logic: "or",
        conditions: [leaf("pe", "<=", 30), leaf("pb", "<=", 4)],
      },
    ],
  };
}

/* ============================================================ path 约定 */

describe("childPath / parsePath（与后端 dsl.py 逐字一致）", () => {
  it("根是空串，第一层是 conditions[i] 而不是 .conditions[i]", () => {
    assert.equal(childPath("", 0), "conditions[0]");
    assert.equal(childPath("", 1), "conditions[1]");
  });

  it("更深一层拼在父路径后面", () => {
    assert.equal(childPath("conditions[1]", 0), "conditions[1].conditions[0]");
    assert.equal(
      childPath("conditions[1].conditions[0]", 2),
      "conditions[1].conditions[0].conditions[2]",
    );
  });

  it("解析合法 path", () => {
    assert.deepEqual(parsePath(""), []);
    assert.deepEqual(parsePath("conditions[0]"), [0]);
    assert.deepEqual(parsePath("conditions[1].conditions[0]"), [1, 0]);
  });

  it("非法 path 一律返回 null —— 拼错的位置绝不能被宽容地当成别的位置", () => {
    for (const bad of [
      "conditions[]",
      "conditions[a]",
      "conditions[0].foo",
      "conditions[0].",
      ".conditions[0]",
      "conditions",
      "conditions[-1]",
      "conditions[0].conditions",
    ]) {
      assert.equal(parsePath(bad), null, bad);
    }
  });
});

/* ============================================================ 遍历 */

describe("leafPaths", () => {
  it("扁平 AND：path 是 conditions[i]，深度 1", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [leaf("roe", ">=", 15), leaf("pe", "<", 30)],
    };

    const leaves = leafPaths(rule);

    assert.deepEqual(
      leaves.map((entry) => entry.path),
      ["conditions[0]", "conditions[1]"],
    );
    assert.deepEqual(
      leaves.map((entry) => entry.depth),
      [1, 1],
    );
    assert.deepEqual(
      leaves.map((entry) => entry.node.field),
      ["roe", "pe"],
    );
  });

  it("嵌套 AND/OR：与 run 响应里后端给的 path 完全一致", () => {
    // 这三个字符串是从真实 `/screening/run` 响应里抄下来的
    const leaves = leafPaths(nestedRule());

    assert.deepEqual(
      leaves.map((entry) => entry.path),
      ["conditions[0].conditions[0]", "conditions[1].conditions[0]", "conditions[1].conditions[1]"],
    );
    assert.deepEqual(
      leaves.map((entry) => entry.node.field),
      ["roe", "pe", "pb"],
    );
    assert.deepEqual(
      leaves.map((entry) => entry.depth),
      [2, 2, 2],
    );
  });

  it("NOT：子条件照样是一个叶子，深度 2", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [leaf("roe", ">=", 15), { logic: "not", conditions: [leaf("pb", ">", 4)] }],
    };

    const leaves = leafPaths(rule);

    assert.deepEqual(
      leaves.map((entry) => entry.path),
      ["conditions[0]", "conditions[1].conditions[0]"],
    );
  });

  it("深层嵌套：三层 path 拼得出来", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        {
          logic: "or",
          conditions: [
            {
              logic: "not",
              conditions: [leaf("pb", ">", 4)],
            },
          ],
        },
      ],
    };

    assert.deepEqual(
      leafPaths(rule).map((entry) => entry.path),
      ["conditions[0].conditions[0].conditions[0]"],
    );
  });

  it("缺省 logic 按 and 记（DSL 里 logic 是可选的）", () => {
    const rule: ScreeningGroupNode = {
      conditions: [{ conditions: [leaf("roe", ">=", 15)] }],
    };

    assert.deepEqual(leafPaths(rule)[0].ancestorLogics, ["and", "and"]);
  });

  it("沿途的 logic 会被记下来（根在前）—— 判断这个叶子是否待在或 / 非里", () => {
    const leaves = leafPaths(nestedRule());

    assert.deepEqual(leaves[0].ancestorLogics, ["and", "and"]);
    assert.deepEqual(leaves[1].ancestorLogics, ["and", "or"]);
  });

  it("各种取值形态都能取到 path（between / 字段引用 / 枚举 / 无 value）", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        leaf("pe", "between", [10, 20]),
        leaf("ma20", ">", { field_ref: "ma60" }),
        leaf("macd_signal", "=", "golden_cross"),
        leaf("roe", ">="),
      ],
    };

    assert.deepEqual(
      leafPaths(rule).map((entry) => entry.path),
      ["conditions[0]", "conditions[1]", "conditions[2]", "conditions[3]"],
    );
  });

  it("空规则与 null 都返回空数组", () => {
    assert.deepEqual(leafPaths(null), []);
    assert.deepEqual(leafPaths({ logic: "and", conditions: [] }), []);
  });

  it("pathSet 就是叶子 path 的集合", () => {
    assert.deepEqual([...pathSet(nestedRule())].sort(), [
      "conditions[0].conditions[0]",
      "conditions[1].conditions[0]",
      "conditions[1].conditions[1]",
    ]);
  });
});

describe("leafAtPath", () => {
  it("按 path 取回那个叶子", () => {
    const node = leafAtPath(nestedRule(), "conditions[1].conditions[1]");

    assert.equal(node?.field, "pb");
    assert.equal(node?.value, 4);
  });

  it("指到分组、越界、非法拼法都返回 null", () => {
    const rule = nestedRule();

    assert.equal(leafAtPath(rule, ""), null); // 根是分组
    assert.equal(leafAtPath(rule, "conditions[0]"), null); // 分组
    assert.equal(leafAtPath(rule, "conditions[9]"), null); // 越界
    assert.equal(leafAtPath(rule, "conditions[0].conditions[0].conditions[0]"), null); // 穿过叶子
    assert.equal(leafAtPath(rule, "nope"), null);
  });
});

/* ============================================================ 替换 */

describe("replaceLeaf", () => {
  it("只改目标叶子：新树里那个值变了", () => {
    const rule = nestedRule();
    const next = replaceLeaf(rule, "conditions[0].conditions[0]", { value: 12 });

    assert.notEqual(next, null);
    assert.equal(leafAtPath(next, "conditions[0].conditions[0]")?.value, 12);
  });

  it("不改原对象（immutable）", () => {
    const rule = nestedRule();
    const snapshot = JSON.stringify(rule);

    replaceLeaf(rule, "conditions[0].conditions[0]", { value: 12 });

    assert.equal(JSON.stringify(rule), snapshot);
    assert.equal(leafAtPath(rule, "conditions[0].conditions[0]")?.value, 15);
  });

  it("其他节点一个都不动（引用复用，不是深拷贝）", () => {
    const rule = nestedRule();
    const next = replaceLeaf(rule, "conditions[0].conditions[0]", { value: 12 });

    assert.ok(next);
    // 未受影响的子树应当仍是同一批对象
    assert.equal(next.conditions[1], rule.conditions[1]);
    assert.equal(leafAtPath(next, "conditions[1].conditions[0]"), leafAtPath(rule, "conditions[1].conditions[0]"));
    assert.equal(leafAtPath(next, "conditions[1].conditions[1]")?.value, 4);
  });

  it("AND / OR / NOT 的 logic 与顺序原样保留", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [leaf("roe", ">=", 15), { logic: "not", conditions: [leaf("pb", ">", 4)] }],
    };

    const next = replaceLeaf(rule, "conditions[1].conditions[0]", { value: 9 });

    assert.ok(next);
    assert.equal(next.logic, "and");
    assert.deepEqual(
      next.conditions.map((node) => ("logic" in node ? node.logic : "leaf")),
      ["leaf", "not"],
    );
    assert.equal((next.conditions[1] as ScreeningGroupNode).logic, "not");
    assert.equal(leafAtPath(next, "conditions[1].conditions[0]")?.value, 9);
  });

  it("顶层是 OR 时也照样能改单个叶子（改值不动逻辑）", () => {
    const rule: ScreeningGroupNode = {
      logic: "or",
      conditions: [leaf("roe", ">=", 15), leaf("pe", "<=", 30)],
    };

    const next = replaceLeaf(rule, "conditions[1]", { value: 40 });

    assert.equal(next?.logic, "or");
    assert.equal(leafAtPath(next, "conditions[1]")?.value, 40);
  });

  it("非法 path 返回 null —— 不返回原对象（否则调用方分不清「没找到」和「改了但值没变」）", () => {
    const rule = nestedRule();

    for (const bad of [
      "", // 指向根分组
      "conditions[0]", // 指向分组
      "conditions[9]", // 越界
      "conditions[0].conditions[9]",
      "nope",
      "conditions[0].conditions[0].conditions[0]", // 穿过叶子
    ]) {
      assert.equal(replaceLeaf(rule, bad, { value: 1 }), null, bad);
    }
  });

  it("null 规则返回 null", () => {
    assert.equal(replaceLeaf(null, "conditions[0]", { value: 1 }), null);
  });

  it("改完的树可以直接喂给后端（结构与后端 normalized_rule 一致）", () => {
    const next = replaceLeaf(nestedRule(), "conditions[0].conditions[0]", { value: 12 });

    assert.deepEqual(next, {
      logic: "and",
      conditions: [
        { logic: "and", conditions: [{ field: "roe", operator: ">=", value: 12 }] },
        {
          logic: "or",
          conditions: [
            { field: "pe", operator: "<=", value: 30 },
            { field: "pb", operator: "<=", value: 4 },
          ],
        },
      ],
    });
  });
});

/* ============================================== 展示树 ≠ 执行树 */

describe("simplifyRule 前后的 path 差异", () => {
  it("叶子集合相同，但 path 会变 —— 所以 path 绝不能在简化树上算", () => {
    const rule = nestedRule();
    const simplified = simplifyRule(rule);

    assert.ok(simplified);

    const before = leafPaths(rule);
    const after = leafPaths(simplified);

    // 叶子还是那三个
    assert.deepEqual(
      before.map((entry) => entry.node.field).sort(),
      after.map((entry) => entry.node.field).sort(),
    );

    // 但 roe 的位置变了：简化把外面那层多余的 and 折叠掉了
    assert.equal(before[0].path, "conditions[0].conditions[0]");
    assert.equal(after.find((entry) => entry.node.field === "roe")?.path, "conditions[0]");

    // 于是拿简化树的 path 去改执行树，会改到分组上（被拒绝），而不是静默改错
    assert.equal(replaceLeaf(rule, after[0].path, { value: 12 }), null);
  });

  it("简化不会碰 NOT 的语义（NOT 不参与折叠）", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [{ logic: "not", conditions: [leaf("pb", ">", 4)] }],
    };

    assert.deepEqual(simplifyRule(rule), rule);
  });
});

/* ============================================== 与后端结果交叉校验 */

describe("verifyPaths / backendPathsOf", () => {
  const stock = (paths: string[]) => ({
    conditions: paths.map((path) => ({ path })),
  });

  it("从 run 结果里收集后端实际执行的 path（匹配 + 未匹配 + 逐条统计）", () => {
    const paths = backendPathsOf({
      matched_stocks: [stock(["conditions[0]", "conditions[1]"])],
      failed_stocks: [stock(["conditions[0]", "conditions[1]"])],
      rule_statistics: [{ path: "conditions[0]" }, { path: "conditions[1]" }],
    });

    assert.deepEqual(paths.sort(), ["conditions[0]", "conditions[1]"]);
  });

  it("两边一致 → ok", () => {
    const result = verifyPaths(new Set(["conditions[0]", "conditions[1]"]), [
      "conditions[0]",
      "conditions[1]",
    ]);

    assert.equal(result.ok, true);
    assert.equal(result.message, null);
  });

  it("本地多算了一个 → 不 ok，并指出是哪一个", () => {
    const result = verifyPaths(new Set(["conditions[0]", "conditions[2]"]), ["conditions[0]"]);

    assert.equal(result.ok, false);
    assert.deepEqual(result.missingInBackend, ["conditions[2]"]);
    assert.deepEqual(result.unexpectedInBackend, []);
    assert.match(result.message ?? "", /关闭直接修改/);
  });

  it("后端执行了本地没算出来的 → 同样不 ok", () => {
    const result = verifyPaths(new Set(["conditions[0]"]), ["conditions[0]", "conditions[1]"]);

    assert.equal(result.ok, false);
    assert.deepEqual(result.unexpectedInBackend, ["conditions[1]"]);
  });

  it("后端一个 path 都没返回时不作判断（没有证据既不能证明对也不能证明错）", () => {
    const result = verifyPaths(new Set(["conditions[0]"]), []);

    assert.equal(result.ok, true);
    assert.equal(result.message, null);
  });

  it("本地与后端都为空也算通过", () => {
    assert.equal(verifyPaths(new Set(), []).ok, true);
  });
});

/* ============================================== 「这份结果是谁跑出来的」 */

describe("verifyRunAgainstRule", () => {
  const stock = (paths: string[]) => ({ conditions: paths.map((path) => ({ path })) });

  function resultWith(paths: string[]) {
    return {
      matched_stocks: [stock(paths)],
      failed_stocks: [],
      rule_statistics: paths.map((path) => ({ path })),
    };
  }

  const rule: ScreeningGroupNode = {
    logic: "and",
    conditions: [leaf("roe", ">=", 15), leaf("pe", "<", 30)],
  };

  it("结果确实出自当前规则 → 给出校验结论", () => {
    const check = verifyRunAgainstRule(rule, rule, resultWith(["conditions[0]", "conditions[1]"]));

    assert.equal(check?.ok, true);
    assert.equal(check?.message, null);
  });

  it("对不上 → 明确说不通过（这时必须关掉编辑）", () => {
    // 后端只执行了嵌套里那一条，本地却算出了两条顶层叶子 —— 两边对不上
    const check = verifyRunAgainstRule(rule, rule, resultWith(["conditions[0].conditions[0]"]));

    assert.equal(check?.ok, false);
    assert.deepEqual(check?.missingInBackend, ["conditions[0]", "conditions[1]"]);
    assert.deepEqual(check?.unexpectedInBackend, ["conditions[0].conditions[0]"]);
    assert.match(check?.message ?? "", /关闭直接修改/);
  });

  it("结果出自**另一份**规则（改过输入、或换了一句话）→ 不校验，而不是判失败", () => {
    const other: ScreeningGroupNode = {
      logic: "and",
      conditions: [leaf("roe", ">=", 12), leaf("pe", "<", 30)],
    };

    // lastRunRule 是旧对象，activeRule 是新对象
    const check = verifyRunAgainstRule(rule, other, resultWith(["conditions[0]", "conditions[1]"]));

    assert.equal(check, null, "拿上一句话的 path 去校验新规则只会误关编辑能力");
  });

  it("没有结果 / 不知道结果出自哪份规则 → 不校验", () => {
    assert.equal(verifyRunAgainstRule(rule, rule, null), null);
    assert.equal(verifyRunAgainstRule(rule, null, resultWith([])), null);
    assert.equal(verifyRunAgainstRule(null, null, resultWith([])), null);
  });
});
