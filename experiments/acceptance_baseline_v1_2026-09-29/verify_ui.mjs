/**
 * Phase 3 前端真实验收（Chrome CDP，零依赖，全程只访问 localhost）。
 *
 * 走完整真实流程：首页 → /screening → 输入 → 解析 → 确认并筛选 → 结果 → 排序，
 * 并额外验一次「无匹配」对照，确认「无匹配」与「数据异常/数据不足」文案不混淆。
 *
 * 注意：`innerText` **不包含 `<input>` 的 value**（上一轮踩过）——
 * 所以读数值一律看表格单元格文本，不指望 input。
 *
 * 用法： node experiments/acceptance_baseline_v1_2026-09-29/verify_ui.mjs
 */

import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = process.env.CHROME_PATH || "C:/Program Files/Google/Chrome/Application/chrome.exe";
const PORT = 9336;
const HOME = "http://localhost:3000/";
const SCREENING = "http://localhost:3000/screening";
const QUERY = "找涨幅大于 3% 且换手率大于 5% 的股票";
const NO_MATCH_QUERY = "找涨幅大于 100% 的股票";
const EXPECTED_AND = 195;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 收集浏览器侧的 console error / 未捕获异常 / 网络错误。 */
const consoleErrors = [];
const consoleAll = [];

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.seq = 0;
    this.pending = new Map();
    ws.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
        return;
      }
      // ---- 事件：console / 异常 / 日志 ----
      if (msg.method === "Runtime.consoleAPICalled") {
        const text = (msg.params.args ?? [])
          .map((a) => a.value ?? a.description ?? a.type)
          .join(" ");
        consoleAll.push(`[console.${msg.params.type}] ${text}`);
        if (msg.params.type === "error") consoleErrors.push(`console.error: ${text}`);
      }
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params.exceptionDetails;
        const text = d.exception?.description ?? d.text ?? JSON.stringify(d);
        consoleErrors.push(`exception: ${text}`);
      }
      if (msg.method === "Log.entryAdded") {
        const e = msg.params.entry;
        consoleAll.push(`[log.${e.level}] ${e.source}: ${e.text}`);
        if (e.level === "error") consoleErrors.push(`log.error (${e.source}): ${e.text}`);
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.seq;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evaluate(expression) {
    const r = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (r.exceptionDetails) {
      throw new Error(
        `页面内异常：${r.exceptionDetails.exception?.description ?? JSON.stringify(r.exceptionDetails)}`,
      );
    }
    return r.result.value;
  }
}

async function waitForEndpoint() {
  for (let i = 0; i < 60; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${PORT}/json/version`);
      if (res.ok) return;
    } catch {
      /* 还没起来 */
    }
    await sleep(250);
  }
  throw new Error("Chrome CDP 端点未就绪");
}

/** 读「数据底座」徽标。 */
const READ_BADGE = `
  (() => {
    const badge = document.querySelector('[data-testid="data-status"]');
    if (!badge) return { present: false };
    const lines = badge.innerText.split('\\n').map((s) => s.trim()).filter(Boolean);
    const pick = (label) => {
      const i = lines.indexOf(label);
      return i >= 0 ? lines.slice(i + 1, i + 2).join('') : null;
    };
    return {
      present: true,
      lines,
      dataDate: pick('数据日期：'),
      status: document.querySelector('[data-testid="data-status-label"]')?.innerText ?? null,
      lastSuccessful: document.querySelector('[data-testid="data-status-last-successful"]')?.innerText ?? null,
      issues: document.querySelector('[data-testid="data-status-issues"]')?.innerText ?? null,
      text: badge.innerText,
    };
  })()
`;

/** 读结果区状态。 */
const READ_RESULT = `
  (() => {
    const out = {};
    out.resultText = document.querySelector('[data-testid="screening-result"]')?.innerText ?? null;
    const table = document.querySelector('[data-testid="screening-result-table"]');
    if (table) {
      out.headers = [...table.querySelectorAll('thead th')].map((th) => ({
        text: th.innerText.split('\\n').join(' ').trim(),
        ariaSort: th.getAttribute('aria-sort'),
        clickable: Boolean(th.querySelector('button')),
      }));
      const rows = [...table.querySelectorAll('tbody tr')];
      out.rowCount = rows.length;
      out.firstRows = rows.slice(0, 3).map((tr) => {
        const cells = [...tr.querySelectorAll('td')];
        return {
          name: cells[0]?.innerText.split('\\n')[0] ?? '',
          values: cells.slice(1).map((td) => td.innerText.split('\\n').join(' ').trim()),
        };
      });
      out.lastRow = (() => {
        const tr = rows.at(-1);
        if (!tr) return null;
        const cells = [...tr.querySelectorAll('td')];
        return { name: cells[0]?.innerText.split('\\n')[0] ?? '', values: cells.slice(1).map((td) => td.innerText.split('\\n').join(' ').trim()) };
      })();
      // 所有数值单元格的文本，用于校验格式化
      out.allValues = rows.flatMap((tr) =>
        [...tr.querySelectorAll('td')].slice(1, -1).map((td) => td.innerText.split('\\n').join(' ').trim()),
      );
      out.missingCells = out.allValues.filter((v) => v.includes('无数据')).length;
    } else {
      out.rowCount = 0;
    }
    return out;
  })()
`;

async function main() {
  const profile = mkdtempSync(join(tmpdir(), "ib-accept-"));
  const chrome = spawn(
    CHROME,
    [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-extensions",
      "--proxy-server=direct://",
      "--proxy-bypass-list=*",
      `--remote-debugging-port=${PORT}`,
      `--user-data-dir=${profile}`,
      "about:blank",
    ],
    { stdio: "ignore" },
  );

  const shot = async (name) => {
    const s = await cdpPage.send("Page.captureScreenshot", { format: "png" });
    const path = `experiments/acceptance_baseline_v1_2026-09-29/${name}`;
    writeFileSync(path, Buffer.from(s.data, "base64"));
    return path;
  };
  let cdpPage = null;

  try {
    await waitForEndpoint();
    const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
    const page = list.find((t) => t.type === "page");
    const ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", reject, { once: true });
    });
    const cdp = new Cdp(ws);
    cdpPage = cdp;
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Log.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1400,
      height: 1100,
      deviceScaleFactor: 1,
      mobile: false,
    });

    // ============================================================ 首页
    await cdp.send("Page.navigate", { url: HOME });
    await sleep(5000);
    const homeBadge = await cdp.evaluate(READ_BADGE);
    console.log("### 八.1~4 首页「数据底座」徽标");
    console.log("  存在:", homeBadge.present);
    for (const line of homeBadge.lines ?? []) console.log("   ", JSON.stringify(line));
    console.log("  截图:", await shot("home.png"));

    // ============================================================ 筛选页
    await cdp.send("Page.navigate", { url: SCREENING });
    await sleep(5000);
    const pageBadge = await cdp.evaluate(READ_BADGE);
    const placeholder = await cdp.evaluate(
      `document.querySelector('textarea')?.placeholder ?? null`,
    );
    console.log("\n### 八  筛选页初始");
    console.log("  数据日期:", JSON.stringify(pageBadge.dataDate));
    console.log("  状态:", JSON.stringify(pageBadge.status));
    console.log("  最近成功同步:", JSON.stringify(pageBadge.lastSuccessful));
    console.log("  placeholder:", JSON.stringify(placeholder));

    // 统计 /screening/run 调用次数（排序不得让它增长）
    await cdp.evaluate(`
      (() => {
        window.__runCalls = 0;
        const original = window.fetch;
        window.fetch = function (...args) {
          if (String(args[0] ?? '').includes('/screening/run')) window.__runCalls += 1;
          return original.apply(this, args);
        };
        return true;
      })()
    `);

    const parseAndRun = async (text) => {
      await cdp.evaluate(`
        (() => {
          const area = document.querySelector('textarea');
          const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
          setter.call(area, ${JSON.stringify(text)});
          area.dispatchEvent(new Event('input', { bubbles: true }));
          document.querySelector('[data-testid="screening-parse-submit"]').click();
          return true;
        })()
      `);
      await sleep(2500);
      await cdp.evaluate(`
        (() => { document.querySelector('[data-testid="screening-confirm-run"]').click(); return true; })()
      `);
      await sleep(9000);
    };

    // ---- 主场景：涨幅>3% 且 换手率>5%
    await parseAndRun(QUERY);
    const r1 = await cdp.evaluate(READ_RESULT);
    console.log("\n### 八.5~6 主场景（涨幅>3% 且 换手率>5%）");
    console.log("  结果标题/说明文本（前 6 行）:");
    for (const line of (r1.resultText ?? "").split("\n").slice(0, 6)) {
      console.log("   ", JSON.stringify(line));
    }
    console.log("  表头:");
    for (const h of r1.headers ?? []) {
      console.log(`    ${JSON.stringify(h.text)}  aria-sort=${h.ariaSort} 可点=${h.clickable}`);
    }
    console.log("  行数:", r1.rowCount, "（API matched =", EXPECTED_AND, "）");
    console.log("  前三行:");
    for (const row of r1.firstRows ?? []) console.log(`    ${row.name}  ${JSON.stringify(row.values)}`);
    console.log("  末行:", JSON.stringify(r1.lastRow));
    const badFormat = (r1.allValues ?? []).filter(
      (v) => v && !/^无数据$/.test(v) && !/^—$/.test(v) && !/^[✓✗—]$/.test(v) && !/^-?\d+(\.\d+)?(\.\d{2})?%?$/.test(v),
    );
    console.log("  数值格式异常的单元格:", badFormat.length, badFormat.slice(0, 5));
    console.log("  含「无数据」的单元格数:", r1.missingCells);
    console.log("  筛选后 /screening/run 调用数:", await cdp.evaluate("window.__runCalls"));
    console.log("  截图:", await shot("result-and.png"));

    // ---- 排序 ×3
    const clickSort = async () => {
      await cdp.evaluate(`
        (() => {
          const t = document.querySelector('[data-testid="screening-result-table"]');
          [...t.querySelectorAll('thead th button')][0].click();
          return true;
        })()
      `);
      await sleep(600);
      return cdp.evaluate(READ_RESULT);
    };

    console.log("\n### 七 排序验收（点第 1 个可排序表头）");
    for (const [label, expect] of [
      ["第 1 次点击 → 高→低", "descending"],
      ["第 2 次点击 → 低→高", "ascending"],
      ["第 3 次点击 → 恢复默认", "none"],
    ]) {
      const s = await clickSort();
      const sortCol = (s.headers ?? []).find((h) => h.ariaSort === expect) ?? (s.headers ?? [])[0];
      console.log(`  ${label}`);
      console.log(`    表头 aria-sort: ${(s.headers ?? []).map((h) => `${h.text.replace(/\s+/g, " ")}${h.ariaSort && h.ariaSort !== "none" ? `[${h.ariaSort}]` : ""}`).join(" | ")}`);
      console.log(`    前三行: ${(s.firstRows ?? []).map((r) => `${r.name}=${r.values[0]}`).join("  ")}`);
      console.log(`    行数: ${s.rowCount}   /screening/run 调用数: ${await cdp.evaluate("window.__runCalls")}`);
      void sortCol;
    }
    console.log("  排序态截图:", await shot("result-sorted.png"));

    // ---- 无匹配对照
    await parseAndRun(NO_MATCH_QUERY);
    const r2 = await cdp.evaluate(READ_RESULT);
    const r2text = r2.resultText ?? "";
    console.log("\n### 八.8 「无匹配」对照（涨幅 > 100%）");
    for (const line of r2text.split("\n").slice(0, 8)) console.log("   ", JSON.stringify(line));
    console.log("  表格存在:", r2.rowCount > 0 ? "是（不应有行）" : "否/空");
    console.log("  含「没有找到符合当前条件的股票」:", r2text.includes("没有找到符合当前条件的股票"));
    console.log("  含「数据不足」:", r2text.includes("数据不足"));
    console.log("  含「数据不可用」:", r2text.includes("数据不可用"));
    console.log("  含「数据异常」:", r2text.includes("数据异常"));

    // ============================================================ console
    console.log("\n### 八.10 浏览器 console");
    console.log(`  捕获到 console 事件 ${consoleAll.length} 条，其中 error 级 ${consoleErrors.length} 条`);
    for (const line of consoleErrors.slice(0, 15)) console.log("    ❌", line);
    const noisy = consoleAll.filter((l) => !l.includes("[log.verbose]") && !l.includes("[log.info]"));
    for (const line of noisy.slice(0, 10)) console.log("    ·", line);

    ws.close();
  } finally {
    chrome.kill();
  }
}

await main();
