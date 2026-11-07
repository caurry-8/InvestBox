/**
 * 用 Chrome DevTools Protocol 真实渲染 /screening 并读回 DOM 文本。
 *
 * 只依赖 Node 22 内置的 fetch + WebSocket，不需要 playwright / jsdom。
 * 全程只访问 localhost。
 *
 * 用法：
 *   node experiments/fix_2026-09-28/render_page.mjs "<查询文本>"
 */

import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME =
  process.env.CHROME_PATH ||
  "C:/Program Files/Google/Chrome/Application/chrome.exe";
const PORT = 9333;
const URL_TARGET = "http://localhost:3000/screening";
const QUERY = process.argv[2] ?? "涨跌幅大于3%，换手率大于5%";
const VIEWPORT_WIDTH = Number(process.argv[3] ?? 0);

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
    if (!page) throw new Error("没有可用的 page target");

    const ws = new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", reject, { once: true });
    });
    const cdp = new Cdp(ws);

    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    if (VIEWPORT_WIDTH > 0) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: VIEWPORT_WIDTH,
        height: 900,
        deviceScaleFactor: 1,
        mobile: false,
      });
    }
    await cdp.send("Page.navigate", { url: URL_TARGET });
    await sleep(4000);

    console.log("### 首屏（未输入任何内容）");
    console.log(
      await cdp.evaluate(`
        (() => {
          const out = [];
          const select = document.querySelector('select[aria-label="股票池"]');
          if (select) {
            out.push('股票池下拉框 value=' + JSON.stringify(select.value)
              + ' 显示文本=' + JSON.stringify(select.options[select.selectedIndex]?.text ?? ''));
            out.push('  全部选项：' + Array.from(select.options).map(o => JSON.stringify(o.text)).join(' | '));
          }
          const area = document.querySelector('textarea');
          out.push('输入框 placeholder=' + JSON.stringify(area?.placeholder ?? null));
          const chips = document.querySelectorAll('[data-testid="screening-examples"] button');
          out.push('示例条数=' + chips.length);
          Array.from(chips).forEach((c, i) => out.push('  示例[' + i + ']=' + JSON.stringify(c.innerText)));
          const miss = document.querySelector('[data-testid="screening-parse-miss"]');
          out.push('解析失败提示：' + (miss ? JSON.stringify(miss.innerText) : '(无)'));
          const result = document.querySelector('[data-testid="screening-result"]');
          out.push('结果区：' + (result ? '存在' : '(无)'));
          const demo = document.querySelector('[data-testid="screening-demo-notice"]');
          out.push('演示数据提示：' + (demo ? JSON.stringify(demo.innerText) : '(无)'));
          const body = document.body.innerText;
          out.push('整页含「ROE」=' + body.includes('ROE')
            + ' 含「市盈率」=' + body.includes('市盈率')
            + ' 含「股息」=' + body.includes('股息')
            + ' 含「现金流」=' + body.includes('现金流'));
          return out.join('\\n');
        })()
      `),
    );

    console.log(`\n### 输入并解析：「${QUERY}」`);
    await cdp.evaluate(`
      (() => {
        const area = document.querySelector('textarea');
        const setter = Object.getOwnPropertyDescriptor(
          window.HTMLTextAreaElement.prototype, 'value').set;
        setter.call(area, ${JSON.stringify(QUERY)});
        area.dispatchEvent(new Event('input', { bubbles: true }));
        return true;
      })()
    `);
    await sleep(300);
    await cdp.evaluate(`
      (() => {
        const button = document.querySelector('[data-testid="screening-parse-submit"]');
        button.click();
        return true;
      })()
    `);
    await sleep(2500);

    console.log(
      await cdp.evaluate(`
        (() => {
          const out = [];
          const status = document.querySelector('[data-testid="screening-flow-status"]');
          out.push('阶段徽标：' + (status ? JSON.stringify(status.innerText) : '(无)'));

          const ai = document.querySelector('[data-testid="screening-ai-conditions"]');
          out.push('AI 理解区：' + (ai ? '存在' : '(无)'));
          if (ai) {
            for (const card of ai.querySelectorAll('[data-testid="screening-condition-group"]')) {
              out.push('  卡片 innerText=' + JSON.stringify(card.innerText));
            }
            const miss = ai.querySelector('[data-testid="screening-parse-miss"]');
            if (miss) out.push('  未识别提示=' + JSON.stringify(miss.innerText));
          }

          const list = document.querySelector('[data-testid="screening-interpretations"]');
          if (list) {
            out.push('「可以直接改数值」区：');
            for (const li of list.querySelectorAll('[data-testid="screening-interpretation"]')) {
              const input = li.querySelector('input');
              out.push('  ---');
              out.push('  innerText = ' + JSON.stringify(li.innerText));
              if (input) {
                out.push('  input.value = ' + JSON.stringify(input.value)
                  + '  placeholder=' + JSON.stringify(input.placeholder)
                  + '  可见宽度=' + JSON.stringify(input.getBoundingClientRect().width));
              }
            }
          } else {
            out.push('「可以直接改数值」区：(无)');
          }

          const select = document.querySelector('select[aria-label="股票池"]');
          if (select) {
            out.push('股票池下拉框 value=' + JSON.stringify(select.value)
              + ' 显示文本=' + JSON.stringify(select.options[select.selectedIndex]?.text ?? ''));
          }
          return out.join('\\n');
        })()
      `),
    );

    // 先把「可以直接改数值」区滚进视野，再截图
    await cdp.evaluate(`
      (() => {
        const target =
          document.querySelector('[data-testid="screening-interpretations"]') ||
          document.querySelector('[data-testid="screening-ai-conditions"]');
        if (target) target.scrollIntoView({ block: 'start' });
        return true;
      })()
    `);
    await sleep(600);

    // ---------------------------------------------------------- 点击编辑
    console.log("\n### 用真实鼠标事件：点击数值 → 输入框 → 改值 → 点别处失焦");
    const tokenRect = await cdp.evaluate(`
      (() => {
        const token = document.querySelector('[data-testid^="screening-assumption-value-"]');
        const r = token.getBoundingClientRect();
        token.scrollIntoView({ block: 'center' });
        const r2 = token.getBoundingClientRect();
        return { x: r2.x + r2.width / 2, y: r2.y + r2.height / 2, text: token.innerText };
      })()
    `);
    console.log(`  默认态文本 = ${JSON.stringify(tokenRect.text.split("\n").join(" "))}`);

    await cdp.send("Input.dispatchMouseEvent", {
      type: "mousePressed",
      x: tokenRect.x,
      y: tokenRect.y,
      button: "left",
      clickCount: 1,
    });
    await cdp.send("Input.dispatchMouseEvent", {
      type: "mouseReleased",
      x: tokenRect.x,
      y: tokenRect.y,
      button: "left",
      clickCount: 1,
    });
    await sleep(400);
    console.log(
      "  " +
        (await cdp.evaluate(`
          (() => {
            const row = document.querySelector('[data-testid="screening-interpretation"]');
            const input = row.querySelector('input');
            return '点击后有输入框？' + Boolean(input)
              + ' 值=' + JSON.stringify(input ? input.value : null)
              + ' 聚焦=' + JSON.stringify(document.activeElement === input);
          })()
        `)),
    );

    // 真实键盘输入「7.5」
    await cdp.send("Input.insertText", { text: "7.5" });
    await sleep(300);
    console.log(
      "  " +
        (await cdp.evaluate(`
          (() => {
            const row = document.querySelector('[data-testid="screening-interpretation"]');
            const input = row.querySelector('input');
            return '输入 7.5 后 input.value=' + JSON.stringify(input ? input.value : null);
          })()
        `)),
    );

    // 点页面空白处失焦
    await cdp.send("Input.dispatchMouseEvent", {
      type: "mousePressed",
      x: 20,
      y: 20,
      button: "left",
      clickCount: 1,
    });
    await cdp.send("Input.dispatchMouseEvent", {
      type: "mouseReleased",
      x: 20,
      y: 20,
      button: "left",
      clickCount: 1,
    });
    await sleep(700);
    console.log(
      "  " +
        (await cdp.evaluate(`
          (() => {
            const row = document.querySelector('[data-testid="screening-interpretation"]');
            return '失焦后：' + JSON.stringify(row.innerText.split('\\n').join(' '))
              + '\\n  还有输入框？' + Boolean(row.querySelector('input'))
              + ' 当前焦点=' + JSON.stringify(document.activeElement?.tagName ?? null);
          })()
        `)),
    );

    // ---------------------------------------------------------- 解析失败态
    console.log("\n### 解析失败：「MA20大于10」（当前 mock 词表识别不了）");
    await cdp.evaluate(`
      (() => {
        const area = document.querySelector('textarea');
        const setter = Object.getOwnPropertyDescriptor(
          window.HTMLTextAreaElement.prototype, 'value').set;
        setter.call(area, 'MA20大于10');
        area.dispatchEvent(new Event('input', { bubbles: true }));
        document.querySelector('[data-testid="screening-parse-submit"]').click();
        return true;
      })()
    `);
    await sleep(2500);
    console.log(
      await cdp.evaluate(`
        (() => {
          const out = [];
          const status = document.querySelector('[data-testid="screening-flow-status"]');
          out.push('阶段徽标：' + (status ? JSON.stringify(status.innerText) : '(无)'));
          const miss = document.querySelector('[data-testid="screening-parse-miss"]');
          out.push('未识别提示：' + (miss ? JSON.stringify(miss.innerText) : '(无)'));
          const select = document.querySelector('select[aria-label="股票池"]');
          out.push('股票池下拉框显示：' + JSON.stringify(select?.options[select.selectedIndex]?.text ?? ''));
          out.push('  全部选项：' + Array.from(select?.options ?? [])
            .map((o) => JSON.stringify(o.text)).join(' | '));
          const page = document.body.innerText;
          out.push('整页是否还出现「模拟指标」：' + page.includes('模拟指标'));
          out.push('整页是否还出现「财务」：' + page.includes('财务'));
          return out.join('\\n');
        })()
      `),
    );

    const shot = await cdp.send("Page.captureScreenshot", {
      format: "png",
      captureBeyondViewport: false,
    });
    const { writeFileSync } = await import("node:fs");
    const shotPath = "experiments/fix_2026-09-28/screening-render.png";
    writeFileSync(shotPath, Buffer.from(shot.data, "base64"));
    console.log(`\n截图已保存：${shotPath}`);

    ws.close();
  } finally {
    chrome.kill();
  }
}

await main();
