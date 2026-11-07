/**
 * 聚焦补验两件事（Chrome CDP）：
 *
 * 1. 结果表数值单元格的**真实格式**（上一轮：`innerText` 会把值与 ✓ 连在一起，
 *    所以校验前要先剥掉通过标记）；
 * 2. 「无匹配」场景下结果区里每一处提到「数据不足 / 数据不可用」的地方 ——
 *    确认它们只在「数据覆盖情况」里按实际计数出现，不与「无匹配」混淆。
 *
 * 用法： node experiments/acceptance_baseline_v1_2026-09-29/verify_ui_focus.mjs
 */

import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = process.env.CHROME_PATH || "C:/Program Files/Google/Chrome/Application/chrome.exe";
const PORT = 9338;
const SCREENING = "http://localhost:3000/screening";
const QUERY = "找涨幅大于 3% 且换手率大于 5% 的股票";
const NO_MATCH = "找涨幅大于 100% 的股票";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.seq = 0;
    this.pending = new Map();
    ws.addEventListener("message", (e) => {
      const m = JSON.parse(e.data);
      if (m.id && this.pending.has(m.id)) {
        const { resolve, reject } = this.pending.get(m.id);
        this.pending.delete(m.id);
        if (m.error) reject(new Error(JSON.stringify(m.error)));
        else resolve(m.result);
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
    const r = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
    return r.result.value;
  }
}

async function endpoint() {
  for (let i = 0; i < 60; i += 1) {
    try {
      if ((await fetch(`http://127.0.0.1:${PORT}/json/version`)).ok) return;
    } catch {
      /* 未就绪 */
    }
    await sleep(250);
  }
  throw new Error("CDP 未就绪");
}

async function main() {
  const profile = mkdtempSync(join(tmpdir(), "ib-focus-"));
  const chrome = spawn(
    CHROME,
    [
      "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
      "--disable-extensions", "--proxy-server=direct://", "--proxy-bypass-list=*",
      `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`, "about:blank",
    ],
    { stdio: "ignore" },
  );
  try {
    await endpoint();
    const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
    const page = list.find((t) => t.type === "page");
    const ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((res, rej) => {
      ws.addEventListener("open", res, { once: true });
      ws.addEventListener("error", rej, { once: true });
    });
    const cdp = new Cdp(ws);
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1400, height: 1100, deviceScaleFactor: 1, mobile: false });
    await cdp.send("Page.navigate", { url: SCREENING });
    await sleep(5000);

    const parseAndRun = async (text) => {
      await cdp.evaluate(`
        (() => {
          const area = document.querySelector('textarea');
          Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(area, ${JSON.stringify(text)});
          area.dispatchEvent(new Event('input', { bubbles: true }));
          document.querySelector('[data-testid="screening-parse-submit"]').click();
          return true;
        })()`);
      await sleep(2500);
      await cdp.evaluate(`(() => { document.querySelector('[data-testid="screening-confirm-run"]').click(); return true; })()`);
      await sleep(9000);
    };

    // ================= 1) 数值格式 =================
    await parseAndRun(QUERY);
    const fmt = await cdp.evaluate(`
      (() => {
        const table = document.querySelector('[data-testid="screening-result-table"]');
        const rows = [...table.querySelectorAll('tbody tr')];
        const cells = rows.flatMap((tr) => [...tr.querySelectorAll('td')].slice(1, -1)
          .map((td) => td.innerText.split('\\n').join(' ').trim()));
        const strip = (s) => s.replace(/[✓✗—]/g, '').trim();
        const bad = cells.map(strip).filter((v) => v && v !== '无数据' && !/^-?\\d+\\.\\d{2}(%|倍|元)?$/.test(v));
        const units = {};
        for (const c of cells.map(strip)) { const m = c.match(/[^\\d.\\-]+$/); const u = m ? m[0] : '(无单位)'; units[u] = (units[u] ?? 0) + 1; }
        return { total: cells.length, bad: bad.length, badSample: bad.slice(0, 10), units, sample: cells.slice(0, 6) };
      })()
    `);
    console.log("### 1) 结果表数值格式");
    console.log("  单元格总数:", fmt.total, " 格式不符:", fmt.bad, fmt.badSample);
    console.log("  单位分布:", JSON.stringify(fmt.units));
    console.log("  样本:", JSON.stringify(fmt.sample));

    // 「无数据 / 数据不足」怎么显示：换手率条件有 3 只指标算不出来（data_status=insufficient）
    // 注意：mock 解析器**不认任何技术字段别名**，所以不能用「MA20」当输入。
    await parseAndRun("找换手率大于 5 的股票");
    const ma = await cdp.evaluate(`
      (() => {
        const r = document.querySelector('[data-testid="screening-result"]');
        const table = document.querySelector('[data-testid="screening-result-table"]');
        const rows = table ? [...table.querySelectorAll('tbody tr')] : [];
        const cells = rows.flatMap((tr) => [...tr.querySelectorAll('td')].slice(1, -1).map((td) => td.innerText.split('\\n').join(' ').trim()));
        const details = [...document.querySelectorAll('details')].map((d) => d.innerText.split('\\n').map((s) => s.trim()).filter(Boolean).join(' | '));
        const full = r.innerText;
        const legend = document.querySelector('[class*="tableLegend"]')?.innerText ?? null;
        return {
          resultHead: full.split('\\n').map((s)=>s.trim()).filter(Boolean).slice(0, 8),
          rows: rows.length,
          missingCells: cells.filter((c) => c.includes('无数据')).length,
          details,
          legend,
          leaks: ['NaN', 'undefined', 'null', 'Infinity'].filter((w) => full.includes(w)),
        };
      })()
    `);
    console.log("\n### 1b) 换手率 > 5（有 3 只 data_status=insufficient）");
    console.log("  结果头部:", JSON.stringify(ma.resultHead));
    console.log("  行数:", ma.rows, " 含「无数据」单元格:", ma.missingCells);
    console.log("  表尾图例:", JSON.stringify(ma.legend));
    console.log("  泄漏检查 NaN/undefined/null/Infinity:", JSON.stringify(ma.leaks));
    for (const d of ma.details) console.log("  数据覆盖情况:", JSON.stringify(d));

    // ================= 2) 无匹配下的措辞 =================
    await parseAndRun(NO_MATCH);
    const nm = await cdp.evaluate(`
      (() => {
        const r = document.querySelector('[data-testid="screening-result"]');
        const full = r.innerText.split('\\n').map((s) => s.trim()).filter(Boolean);
        const hits = full.filter((l) => /数据不足|数据不可用|数据异常|不符合条件|没有可用数据/.test(l));
        const details = [...document.querySelectorAll('details')].map((d) => d.innerText.split('\\n').map((s)=>s.trim()).filter(Boolean).join(' | '));
        return { full, hits, details, tableExists: Boolean(document.querySelector('[data-testid="screening-result-table"]')) };
      })()
    `);
    console.log("\n### 2) 「无匹配」（涨幅 > 100%）的完整结果区文本");
    for (const line of nm.full) console.log("   ", JSON.stringify(line));
    console.log("  命中关键词的行:", JSON.stringify(nm.hits));
    console.log("  表格存在:", nm.tableExists);
    for (const d of nm.details) console.log("  数据覆盖情况:", JSON.stringify(d));

    const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
    writeFileSync("experiments/acceptance_baseline_v1_2026-09-29/no-match.png", Buffer.from(shot.data, "base64"));
    console.log("\n  截图: experiments/acceptance_baseline_v1_2026-09-29/no-match.png");
    ws.close();
  } finally {
    chrome.kill();
  }
}

await main();
