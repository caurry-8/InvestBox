/**
 * 结果页可读性/交互的**真实浏览器**验证（Chrome CDP，零依赖）。
 *
 * 验三件事：
 *   1. 数值格式化：单元格是 `7.60%` / `35.00%` 这种，不是裸浮点；
 *   2. 条件统计文案讲清了「各条件独立」；
 *   3. 表头排序：高→低 → 低→高 → 恢复默认，且排序**不重新请求**、
 *      不改命中数量、不改任何判断。
 *
 * 用法： node experiments/result_polish_2026-09-29/verify_ui.mjs
 */

import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = "C:/Program Files/Google/Chrome/Application/chrome.exe";
const PORT = 9334;
const TARGET = "http://localhost:3000/screening";
const QUERY = "找涨幅大于 3% 且换手率大于 5% 的股票";

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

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
    const result = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (result.exceptionDetails) {
      throw new Error(
        `页面内异常：${result.exceptionDetails.exception?.description ?? JSON.stringify(result.exceptionDetails)}`,
      );
    }
    return result.result.value;
  }
}

async function waitForEndpoint() {
  for (let i = 0; i < 60; i += 1) {
    try {
      const response = await fetch(`http://127.0.0.1:${PORT}/json/version`);
      if (response.ok) return;
    } catch {
      /* 还没起来 */
    }
    await sleep(250);
  }
  throw new Error("Chrome CDP 端点未就绪");
}

/** 读结果页的可观测状态。 */
const READ_STATE = `
  (() => {
    const out = {};
    const heading = [...document.querySelectorAll('h3')].map((h) => h.innerText);
    out.headings = heading;
    const stats = document.querySelector('[class*="statistics"]');
    out.statistics = stats
      ? [...stats.querySelectorAll('li')].map((li) => li.innerText.split('\\n').join(' '))
      : [];
    const note = document.querySelector('[data-testid="screening-statistics-note"]');
    out.statisticsNote = note ? note.innerText : null;

    const table = document.querySelector('[data-testid="screening-result-table"]');
    if (!table) { out.table = null; return out; }

    out.headers = [...table.querySelectorAll('thead th')].map((th) => ({
      text: th.innerText.split('\\n').join(' ').trim(),
      ariaSort: th.getAttribute('aria-sort'),
      clickable: Boolean(th.querySelector('button')),
    }));

    const rows = [...table.querySelectorAll('tbody tr')];
    out.rowCount = rows.length;
    out.firstRows = rows.slice(0, 3).map((tr) => {
      const cells = [...tr.querySelectorAll('td')];
      return { name: cells[0]?.innerText.split('\\n')[0] ?? '', values: cells.slice(1).map((td) => td.innerText.split('\\n').join(' ').trim()) };
    });
    return out;
  })()
`;

async function main() {
  const profile = mkdtempSync(join(tmpdir(), "ib-chrome-"));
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
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1280,
      height: 1000,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await cdp.send("Page.navigate", { url: TARGET });
    await sleep(5000);

    // 统计 /screening/run 的调用次数：排序**不得**让它增长
    await cdp.evaluate(`
      (() => {
        window.__runCalls = 0;
        const original = window.fetch;
        window.fetch = function (...args) {
          const url = String(args[0] ?? '');
          if (url.includes('/screening/run')) window.__runCalls += 1;
          return original.apply(this, args);
        };
        return true;
      })()
    `);

    // 输入 → 解析 → 确认并筛选
    await cdp.evaluate(`
      (() => {
        const area = document.querySelector('textarea');
        const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
        setter.call(area, ${JSON.stringify(QUERY)});
        area.dispatchEvent(new Event('input', { bubbles: true }));
        document.querySelector('[data-testid="screening-parse-submit"]').click();
        return true;
      })()
    `);
    await sleep(2500);
    await cdp.evaluate(`
      (() => { document.querySelector('[data-testid="screening-confirm-run"]').click(); return true; })()
    `);
    await sleep(6000);

    const state = await cdp.evaluate(READ_STATE);
    console.log("### 结果页初始状态");
    console.log("  小标题:", JSON.stringify(state.headings.filter((h) => /条件|股票/.test(h))));
    console.log("  条件统计:");
    for (const line of state.statistics) console.log("    ", JSON.stringify(line));
    console.log("  统计说明:", JSON.stringify(state.statisticsNote));
    console.log("  表头:");
    for (const h of state.headers) {
      console.log(`    ${JSON.stringify(h.text)}  aria-sort=${h.ariaSort} 可点=${h.clickable}`);
    }
    console.log("  行数:", state.rowCount);
    console.log("  前三行:");
    for (const row of state.firstRows) {
      console.log(`    ${row.name}  ${JSON.stringify(row.values)}`);
    }

    const runCallsAfterRun = await cdp.evaluate("window.__runCalls");
    console.log(`  /screening/run 调用数（筛选后）: ${runCallsAfterRun}`);

    // ---------------- 排序 ----------------
    /** 点第一个可排序表头。 */
    const clickSortable = async () => {
      await cdp.evaluate(`
        (() => {
          const table = document.querySelector('[data-testid="screening-result-table"]');
          const button = [...table.querySelectorAll('thead th button')][0];
          button.click();
          return true;
        })()
      `);
      await sleep(500);
      return cdp.evaluate(READ_STATE);
    };

    console.log("\n### 排序：第一次点击（应为 高→低）");
    let s = await clickSortable();
    console.log("  aria-sort:", s.headers.map((h) => h.ariaSort).join(" | "));
    console.log("  表头:", s.headers.map((h) => h.text).join(" | "));
    for (const row of s.firstRows) console.log(`    ${row.name}  ${JSON.stringify(row.values)}`);
    console.log("  行数:", s.rowCount, " /screening/run 调用数:", await cdp.evaluate("window.__runCalls"));

    // 排序态截图：确认 ↓ 与「当前排序列」的表头提亮看得见
    await cdp.evaluate(`
      (() => {
        const t = document.querySelector('[data-testid="screening-result-table"]');
        if (t) t.scrollIntoView({ block: 'start' });
        return true;
      })()
    `);
    await sleep(400);
    const shotSorted = await cdp.send("Page.captureScreenshot", { format: "png" });
    writeFileSync(
      "experiments/result_polish_2026-09-29/result-page-sorted.png",
      Buffer.from(shotSorted.data, "base64"),
    );
    console.log("  排序态截图：experiments/result_polish_2026-09-29/result-page-sorted.png");

    console.log("\n### 排序：第二次点击（应为 低→高）");
    s = await clickSortable();
    console.log("  aria-sort:", s.headers.map((h) => h.ariaSort).join(" | "));
    for (const row of s.firstRows) console.log(`    ${row.name}  ${JSON.stringify(row.values)}`);
    console.log("  行数:", s.rowCount, " /screening/run 调用数:", await cdp.evaluate("window.__runCalls"));

    console.log("\n### 排序：第三次点击（应恢复默认顺序）");
    s = await clickSortable();
    console.log("  aria-sort:", s.headers.map((h) => h.ariaSort).join(" | "));
    for (const row of s.firstRows) console.log(`    ${row.name}  ${JSON.stringify(row.values)}`);
    console.log("  行数:", s.rowCount, " /screening/run 调用数:", await cdp.evaluate("window.__runCalls"));

    // 截图留证
    await cdp.evaluate(`
      (() => {
        const t = document.querySelector('[data-testid="screening-result-table"]');
        if (t) t.scrollIntoView({ block: 'start' });
        return true;
      })()
    `);
    await sleep(500);
    const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
    writeFileSync("experiments/result_polish_2026-09-29/result-page.png", Buffer.from(shot.data, "base64"));
    console.log("\n截图：experiments/result_polish_2026-09-29/result-page.png");

    ws.close();
  } finally {
    chrome.kill();
  }
}

await main();
