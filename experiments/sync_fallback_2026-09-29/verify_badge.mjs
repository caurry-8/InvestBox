/**
 * 用 CDP 真实渲染首页，读回「数据底座」徽标的文本。
 *
 * 只依赖 Node 22 内置的 fetch + WebSocket，**不需要** playwright / jsdom，
 * 全程只访问 localhost（Chrome 用 `--proxy-server=direct://` 绕开系统代理）。
 *
 * 验证点：
 *  1. 数据日期已推进到 2026-09-29；
 *  2. 「最近成功同步」显示的是**本地时间**（北京时间 = UTC + 8），
 *     而不是库里那个 UTC 字符串；
 *  3. 状态是「已更新」——`financial` 失败（非当前能力）不再把行情标成异常；
 *  4. 页面上不再出现「同步时间：」这个旧标签。
 *
 * 用法：
 *   node experiments/sync_fallback_2026-09-29/verify_badge.mjs
 */

import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME =
  process.env.CHROME_PATH || "C:/Program Files/Google/Chrome/Application/chrome.exe";
const PORT = 9334;
const URL_TARGET = process.argv[2] ?? "http://localhost:3000/";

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
        `页面内异常：${
          result.exceptionDetails.exception?.description ?? JSON.stringify(result.exceptionDetails)
        }`,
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

async function main() {
  const profile = mkdtempSync(join(tmpdir(), "ib-badge-"));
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
    if (!page) throw new Error("没有可用的 page target");

    const ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", reject, { once: true });
    });
    const cdp = new Cdp(ws);
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Page.navigate", { url: URL_TARGET });
    await sleep(5000);

    const dump = await cdp.evaluate(`
      (() => {
        const out = [];
        const badge = document.querySelector('[data-testid="data-status"]');
        out.push('徽标存在: ' + Boolean(badge));
        if (badge) {
          out.push('--- 徽标 innerText ---');
          out.push(badge.innerText);
        }
        const label = document.querySelector('[data-testid="data-status-label"]');
        out.push('状态标签: ' + JSON.stringify(label?.innerText ?? null));
        const issues = document.querySelector('[data-testid="data-status-issues"]');
        out.push('说明行: ' + JSON.stringify(issues?.innerText ?? null));
        const ok = document.querySelector('[data-testid="data-status-last-successful"]');
        out.push('最近成功同步: ' + JSON.stringify(ok?.innerText ?? null));
        out.push('页面仍含旧标签「同步时间：」: ' + document.body.innerText.includes('同步时间：'));
        out.push('页面含「最近成功同步」: ' + document.body.innerText.includes('最近成功同步'));
        out.push('页面含「部分数据源异常」: ' + document.body.innerText.includes('部分数据源异常'));
        return out.join('\\n');
      })()
    `);
    console.log(dump);

    const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
    const { writeFileSync } = await import("node:fs");
    const shotPath = "experiments/sync_fallback_2026-09-29/badge.png";
    writeFileSync(shotPath, Buffer.from(shot.data, "base64"));
    console.log(`\n截图：${shotPath}`);

    ws.close();
  } finally {
    chrome.kill();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
