/**
 * 用**真实的 /screening/parse 响应**驱动前端的展示层，打印出 UI 会渲染的文本。
 *
 * 目的是把「界面显示成什么样」变成可复现的字符串，而不是靠肉眼看页面。
 *
 * 用法：
 *   npx tsx experiments/fix_2026-09-28/dump_render.ts
 */

import { readFileSync } from "node:fs";

import {
  assumptionEditorRows,
  conditionGroups,
} from "../../apps/web/lib/screening-view";
import { describeRule } from "../../apps/web/lib/screening-flow";
import type {
  ScreeningFieldDefinition,
  ScreeningParseResult,
} from "@investbox/shared";

const API = "http://localhost:4000";

interface Case {
  name: string;
  text: string;
}

const CASES: Case[] = [
  { name: "涨跌幅>3% + 换手率>5%", text: "涨跌幅大于3%，换手率大于5%" },
  { name: "涨跌幅>3（无百分号）", text: "涨跌幅大于3" },
  { name: "量比>2", text: "量比大于2" },
  { name: "PE<30", text: "市盈率低于30" },
  { name: "ROE>15%", text: "净资产收益率大于15%" },
  { name: "涨幅 或 换手率", text: "涨幅大于5%或换手率大于10%" },
  { name: "涨跌幅不超过3%", text: "涨跌幅不超过3%" },
  { name: "MA20>10", text: "MA20大于10" },
  { name: "常见口语组合", text: "涨跌幅超过3个点，换手率大于5%，量比大于2" },
  { name: "带最大值", text: "市盈率不超过30倍且市净率低于4倍" },
];

async function fetchJson(path: string, init?: RequestInit): Promise<any> {
  const response = await fetch(`${API}${path}`, init);
  if (!response.ok) throw new Error(`${path} → HTTP ${response.status}`);
  return response.json();
}

async function main(): Promise<void> {
  const fieldsResponse = await fetchJson("/screening/fields");
  const fields: ScreeningFieldDefinition[] = fieldsResponse.fields;

  for (const item of CASES) {
    console.log("=".repeat(72));
    console.log(`输入：${item.name}  「${item.text}」`);

    let parsed: ScreeningParseResult;
    try {
      parsed = await fetchJson("/screening/parse", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ text: item.text }),
      });
    } catch (error) {
      console.log(`  解析失败：${String(error)}`);
      continue;
    }

    console.log(`  recognized = ${parsed.recognized}`);
    console.log("  --- 后端 interpretations ---");
    for (const interp of parsed.interpretations ?? []) {
      console.log(`    phrase     = ${JSON.stringify(interp.phrase)}`);
      console.log(`    applied_as = ${JSON.stringify(interp.applied_as)}`);
    }

    const description = describeRule(parsed.rule, fields);
    console.log("  --- describeRule（AI 理解区 + 表格）---");
    if (!description) {
      console.log("    (null)");
    } else {
      for (const row of description.rows) {
        console.log(
          `    [${row.isGroup ? "组" : "叶"}] 指标=${JSON.stringify(row.label)}` +
            ` 符号=${JSON.stringify(row.operator)} 数值=${JSON.stringify(row.value)}`,
        );
      }
      const groups = conditionGroups(description);
      console.log("  --- 卡片渲染出来的一行（label | op | value）---");
      for (const group of groups ?? []) {
        for (const row of group.rows) {
          console.log(`    ${row.label} | ${row.operator} | "${row.value}"`);
        }
      }
    }

    const rows = assumptionEditorRows({
      interpretations: parsed.interpretations ?? [],
      activeRule: parsed.rule,
      originalRule: parsed.rule,
      fields,
    });
    console.log("  ---「可以直接改数值」区 ---");
    if (rows.length === 0) console.log("    (无)");
    let suspect = 0;
    for (const row of rows) {
      console.log(`    你说的是「${row.phrase}」`);
      console.log(
        `      → ${row.fieldLabel} ${row.operatorText} ` +
          `输入框[${row.valueText}] 单位(${row.unit})` +
          (row.editable ? "  ← 可编辑" : `  ← 只读：${row.reason ?? ""}`),
      );
      console.log(`      徽标：${row.requiresConfirmation ? "默认假设 · 请确认" : "字面理解"}`);
      if (row.editable && row.valueText === "" && row.unit !== "") {
        suspect += 1;
        console.log("      ⚠️⚠️ 可疑：输入框为空但单位非空 —— 会渲染成「> %」");
      }
    }
    if (suspect > 0) console.log(`    >>> 本用例有 ${suspect} 行可疑`);
    console.log("");
  }
}

void main();
