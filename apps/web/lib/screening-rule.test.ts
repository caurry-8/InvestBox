/**
 * 筛选器纯逻辑测试。
 *
 * 覆盖「编辑器输入 → Screening DSL」的转换规则：
 * 取值类型判定、between、空值处理、嵌套规则能否无损展开。
 * 这些是前端最容易出错的地方，以前只能靠肉眼看页面。
 */

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { ScreeningGroupNode } from "@investbox/shared";

import {
  buildRule,
  createIdFactory,
  draftsFromRule,
  flattenableLeaves,
  NO_VALUE_OPERATORS,
  toConditionNode,
  toFractional,
  toValue,
  valueToDraftTexts,
  type DraftCondition,
} from "./screening-rule";

function draft(overrides: Partial<DraftCondition> = {}): DraftCondition {
  return { id: "c1", field: "roe", operator: ">=", value: "15", value2: "", ...overrides };
}

describe("toValue", () => {
  it("把数字串转成数字", () => {
    for (const [raw, expected] of [
      ["15", 15],
      ["15.4", 15.4],
      ["-5", -5],
      ["0", 0],
      [" 20 ", 20],
    ] as const) {
      assert.equal(toValue(raw), expected, raw);
    }
  });

  it("非数字串保持字符串（枚举取值）", () => {
    assert.equal(toValue("golden_cross"), "golden_cross");
    assert.equal(toValue(" rising "), "rising");
  });

  it("空输入返回 null 表示未填，不编造 0", () => {
    assert.equal(toValue(""), null);
    assert.equal(toValue("   "), null);
  });
});

describe("toFractional", () => {
  it("数字通过", () => {
    assert.equal(toFractional("15"), 15);
  });

  it("字符串与空值都不合格（between 端点必须是数字）", () => {
    assert.equal(toFractional("abc"), null);
    assert.equal(toFractional(""), null);
  });
});

describe("toConditionNode", () => {
  it("普通数值条件", () => {
    assert.deepEqual(toConditionNode(draft()), {
      field: "roe",
      operator: ">=",
      value: 15,
    });
  });

  it("枚举取值原样下发字符串", () => {
    assert.deepEqual(
      toConditionNode(draft({ field: "macd", operator: "=", value: "golden_cross" })),
      { field: "macd", operator: "=", value: "golden_cross" },
    );
  });

  it("未填值时不下发 value 键，交给后端报 MISSING_VALUE", () => {
    const node = toConditionNode(draft({ value: "" }));
    assert.deepEqual(node, { field: "roe", operator: ">=" });
    assert.equal("value" in node, false);
  });

  it("between 两个端点齐全时下发区间数组", () => {
    assert.deepEqual(
      toConditionNode(draft({ operator: "between", value: "15", value2: "40" })),
      { field: "roe", operator: "between", value: [15, 40] },
    );
  });

  it("between 端点缺失或非数字时不下发 value", () => {
    for (const partial of [
      { value: "15", value2: "" },
      { value: "", value2: "40" },
      { value: "abc", value2: "40" },
      { value: "15", value2: "abc" },
    ]) {
      const node = toConditionNode(draft({ operator: "between", ...partial }));
      assert.deepEqual(node, { field: "roe", operator: "between" }, JSON.stringify(partial));
    }
  });

  it("rising / falling / stable 不带 value", () => {
    for (const operator of NO_VALUE_OPERATORS) {
      const node = toConditionNode(
        draft({ field: "roe_trend", operator, value: "不该被下发" }),
      );
      assert.deepEqual(node, { field: "roe_trend", operator });
    }
  });
});

describe("buildRule", () => {
  it("顶层固定为扁平 AND，并保持行顺序", () => {
    const rule = buildRule([
      draft({ field: "roe", operator: ">=", value: "15" }),
      draft({ id: "c2", field: "pe", operator: "<=", value: "30" }),
    ]);

    assert.equal(rule.logic, "and");
    assert.deepEqual(rule.conditions, [
      { field: "roe", operator: ">=", value: 15 },
      { field: "pe", operator: "<=", value: 30 },
    ]);
  });

  it("空行列表产出空条件数组（后端会报 EMPTY_CONDITIONS）", () => {
    assert.deepEqual(buildRule([]), { logic: "and", conditions: [] });
  });
});

describe("flattenableLeaves", () => {
  it("扁平 AND 可以展开", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        { field: "roe", operator: ">=", value: 15 },
        { field: "pe", operator: "<=", value: 30 },
      ],
    };
    assert.equal(flattenableLeaves(rule)?.length, 2);
  });

  it("省略 logic 时按 and 处理", () => {
    const rule: ScreeningGroupNode = {
      conditions: [{ field: "roe", operator: ">=", value: 15 }],
    };
    assert.equal(flattenableLeaves(rule)?.length, 1);
  });

  it("出现嵌套组时拒绝展开（拍平会改变语义）", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        { field: "roe", operator: ">=", value: 15 },
        {
          logic: "or",
          conditions: [
            { field: "pe", operator: "<=", value: 30 },
            { field: "pb", operator: "<=", value: 4 },
          ],
        },
      ],
    };
    assert.equal(flattenableLeaves(rule), null);
  });

  it("顶层是 or / not 时拒绝展开", () => {
    for (const logic of ["or", "not"] as const) {
      const rule: ScreeningGroupNode = {
        logic,
        conditions: [{ field: "roe", operator: ">=", value: 15 }],
      };
      assert.equal(flattenableLeaves(rule), null, logic);
    }
  });

  it("空条件与 null 都返回 null", () => {
    assert.equal(flattenableLeaves({ logic: "and", conditions: [] }), null);
    assert.equal(flattenableLeaves(null), null);
  });
});

describe("valueToDraftTexts", () => {
  it("区间还原成两个端点", () => {
    assert.deepEqual(
      valueToDraftTexts({ field: "roe", operator: "between", value: [15, 40] }),
      { value: "15", value2: "40" },
    );
  });

  it("普通值与缺值", () => {
    assert.deepEqual(valueToDraftTexts({ field: "roe", operator: ">=", value: 15 }), {
      value: "15",
      value2: "",
    });
    assert.deepEqual(valueToDraftTexts({ field: "roe", operator: ">=" }), {
      value: "",
      value2: "",
    });
  });

  it("字段引用原样展示，便于用户看到而不会被静默丢弃", () => {
    const texts = valueToDraftTexts({
      field: "ma20",
      operator: ">",
      value: { field_ref: "ma60" },
    });
    assert.equal(texts.value, "ma60");
  });
});

describe("draftsFromRule", () => {
  it("可与 buildRule 往返", () => {
    const makeId = createIdFactory("t");
    const original = buildRule([
      draft({ field: "roe", operator: ">=", value: "15" }),
      draft({ id: "c2", field: "pe", operator: "between", value: "10", value2: "30" }),
    ]);

    const drafts = draftsFromRule(original, makeId);
    assert.ok(drafts);
    assert.deepEqual(buildRule(drafts), original);
  });

  it("嵌套规则返回 null，交由调用方提示用户", () => {
    const rule: ScreeningGroupNode = {
      logic: "and",
      conditions: [
        {
          logic: "or",
          conditions: [{ field: "pe", operator: "<=", value: 30 }],
        },
      ],
    };
    assert.equal(draftsFromRule(rule, createIdFactory()), null);
  });
});

describe("createIdFactory", () => {
  it("生成的 id 唯一且稳定", () => {
    const makeId = createIdFactory("x");
    assert.deepEqual([makeId(), makeId(), makeId()], ["x-1", "x-2", "x-3"]);
  });

  it("两个工厂互不干扰", () => {
    const a = createIdFactory("a");
    const b = createIdFactory("b");
    assert.equal(a(), "a-1");
    assert.equal(b(), "b-1");
    assert.equal(a(), "a-2");
  });
});
