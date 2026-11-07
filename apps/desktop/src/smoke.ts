// Optional real-environment smoke check; no synchronization, migrations, or automatic screening.
// Run only after the configured SQLite passes the normal startup preflight.
import "./main.js";
import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { app, BrowserWindow } from "electron";

void (async () => {
  await app.whenReady();
  for (let i = 0; i < 1500; i++) {
    const win = BrowserWindow.getAllWindows()[0];
    if (win?.webContents.getURL() === "http://localhost:3000/screening" && !win.webContents.isLoading()) {
      const result = await win.webContents.executeJavaScript(`(async () => {
        const api = 'http://localhost:4000';
        const health = await fetch(api + '/health');
        const fields = await fetch(api + '/screening/fields');
        const validation = await fetch(api + '/screening/validate', {
          method: 'POST', headers: {'Content-Type':'application/json'},
          body: JSON.stringify({logic:'AND',conditions:[{field:'ma5',operator:'crosses_above',value:{field_ref:'ma20'},lookback_days:5}]})
        });
        let editorOpen = false;
        for (let n = 0; n < 60; n++) {
          const button = [...document.querySelectorAll('button')].find(b => b.textContent.includes('手动调整条件'));
          button?.click();
          if ([...document.querySelectorAll('button')].some(b => b.textContent.includes('收起条件编辑器'))) { editorOpen = true; break; }
          await new Promise(resolve => setTimeout(resolve, 250));
        }
        return {url:location.href, title:document.title, text:document.body.innerText.slice(0,2000),
          apiHealth:health.status, fields:fields.status, validation:validation.status,
          validationResult:await validation.json(), editorOpen, nodeAvailable:typeof require !== 'undefined'};
      })()`);
      assert.equal(result.apiHealth, 200); assert.equal(result.fields, 200); assert.equal(result.validation, 200);
      assert.equal(result.nodeAvailable, false);
      assert.match(result.title, /InvestBox/);
      assert.match(result.text, /智能选股/);
      assert.equal(result.editorOpen, true);
      if (process.argv.includes("--screening")) {
        const screening = await win.webContents.executeJavaScript(`(async () => {
          const change = (label, value) => {
            const node = document.querySelector('[aria-label="' + label + '"]');
            const prototype = node.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
            Object.getOwnPropertyDescriptor(prototype, 'value').set.call(node, value);
            node.dispatchEvent(new Event(node.tagName === 'SELECT' ? 'change' : 'input', {bubbles:true}));
          };
          change('条件 1 字段','ma20'); await new Promise(r=>setTimeout(r,100));
          change('条件 1 比较符','>'); await new Promise(r=>setTimeout(r,100));
          change('条件 1 数值','5'); await new Promise(r=>setTimeout(r,100));
          const original = window.fetch.bind(window);
          let finish;
          const request = new Promise(resolve=>finish=resolve);
          window.fetch = async (...args) => {
            const begin = performance.now();
            const response = await original(...args);
            if (String(args[0]).includes('/screening/run')) {
              const payload = await response.clone().json();
              finish({http:response.status,elapsed_ms:Math.round(performance.now()-begin),
                summary:{universe_size:payload.universe_size,evaluated_count:payload.evaluated_count,
                  skipped_count:payload.skipped_count,data_unavailable_count:payload.data_unavailable_count,
                  matched_count:payload.matched_count,returned_count:payload.returned_count},
                dates:[...new Set((payload.matched_stocks||[]).map(s=>s.trade_date))],
                request:JSON.parse(args[1].body), resultCount:(payload.matched_stocks||[]).length});
            }
            return response;
          };
          document.querySelector('[data-testid="screening-run-drafts"]').click();
          const output = await Promise.race([request,new Promise((_,reject)=>setTimeout(()=>reject(new Error('Screening acceptance timed out')),20000))]);
          await new Promise(r=>setTimeout(r,300));
          output.resultDisplayed = document.body.innerText.includes('筛选结果');
          return output;
        })()`);
        console.log(JSON.stringify({ real_screening: screening }));
        assert.equal(screening.http, 200);
        assert.ok(screening.elapsed_ms < 15000);
        assert.ok(screening.resultCount > 0);
        assert.ok(screening.dates.every((date: unknown) => typeof date === "string"));
        assert.equal(screening.resultDisplayed, true);
      }
      const screenshot = join(app.getPath("temp"), "investbox-desktop-smoke.png");
      try { writeFileSync(screenshot, (await win.webContents.capturePage()).toPNG()); }
      catch { console.warn("Optional screenshot capture unavailable; DOM/network assertions already passed."); }
      console.log(JSON.stringify({ smoke: "passed", url: result.url, title: result.title, apiHealth: result.apiHealth, fields: result.fields, validation: result.validation, validationResult: result.validationResult, editorOpen: result.editorOpen, nodeAvailable: result.nodeAvailable, screenshot }));
      win.close();
      return;
    }
    await delay(100);
  }
  throw new Error("Desktop screening window did not become ready within 150 seconds");
})().catch((error) => { console.error("Desktop smoke failed:", error instanceof Error ? error.message : "unknown"); process.exitCode = 1; app.quit(); });
