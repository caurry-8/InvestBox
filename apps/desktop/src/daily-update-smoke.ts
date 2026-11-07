// Explicit live acceptance. Credentials stay in memory/DPAPI; only independent .tmp copies.
import assert from "node:assert/strict";
import { app, BrowserWindow, safeStorage } from "electron";
import { createServer } from "node:net";
import { randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "dotenv";
import { CredentialVault } from "./credential-vault.js";
import { productionEnvironment, inside } from "./portable.js";
import { ServiceManager, probeService, systemTiming, type Service } from "./service-manager.js";
import { UpdateController } from "./update-controller.js";
import { UpdateWindow } from "./update-window.js";
import { runUpdateWorker } from "./update-worker.js";
import { startWindowsJob } from "./windows-process.js";

const desktop = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repo = resolve(desktop, "../..");
const seed = process.argv.find((arg) => arg.startsWith("--seed="))?.slice(7);
if (!seed || !inside(repo, resolve(seed)) || !resolve(seed).slice(repo.length + 1).startsWith(".tmp-")) throw new Error("Independent .tmp seed required");
const folder = join(dirname(seed), `electron-${Date.now()}`);
const user = join(folder, "user"); mkdirSync(user, { recursive: true });
app.setPath("userData", user); app.setName("InvestBox Live Daily Acceptance");
let manager: ServiceManager | undefined, controller: UpdateController | undefined;
let owner: BrowserWindow | undefined, panel: UpdateWindow | undefined;
let exit = 0;

async function run() {
  const token = process.env.TUSHARE_TOKEN || parse(readFileSync(join(repo, "services/analysis/.env"))).TUSHARE_TOKEN;
  assert.ok(token, "TOKEN_NOT_CONFIGURED");
  const vault = new CredentialVault(user, safeStorage); vault.save(token);
  assert.equal(readFileSync(join(user, "credentials/tushare.dpapi")).includes(Buffer.from(token)), false);
  const python = join(repo, ".venv-py313/Scripts/python.exe");
  const cwd = join(repo, "services/analysis");
  const env = productionEnvironment(user, { PYTHONPATH: cwd, PYTHONIOENCODING: "utf-8" });
  let sequence = 0;
  const worker = (operation: string, ticket: string | undefined, signal: AbortSignal, progress?: (value: { completed: number; total: number }) => void) => runUpdateWorker(desktop, {
    executable: python, args: ["-B", join(desktop, "python/update_worker.py"), "--daily-root", user,
      "--import-database", seed!, "--operation", operation, ...(ticket ? ["--ticket", ticket] : []),
      ...(operation === "prepare" ? ["--token-stdin"] : [])],
    cwd, log: join(user, `worker-${++sequence}.jsonl`), env, cleanEnv: true,
    ...(operation === "prepare" ? { stdinData: vault.readForWorker() } : {}),
  }, signal, progress);
  const original = await worker("bootstrap", undefined, new AbortController().signal);
  let database = original.database_path!, paused = false, starts = 0;
  const server = createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address(); assert.ok(address && typeof address !== "string");
  const port = address.port; await new Promise<void>((resolve) => server.close(() => resolve()));
  const url = `http://127.0.0.1:${port}`;
  const service: Service = { name: "Isolated real Analysis", identity: "analysis", port, url: `${url}/health`, timeoutMs: 30000 };
  const control = randomUUID();
  manager = new ServiceManager([service], { ...systemTiming, probe: probeService, report: () => undefined,
    start: async () => startWindowsJob(desktop, { executable: python, args: ["-B", join(desktop, "python/portable_entry.py"),
      "--database", database, "--port", String(port), ...(paused ? ["--desktop-start-paused"] : [])],
      cwd, log: join(user, `analysis-${++starts}.log`), cleanEnv: true, env: { ...env, INVESTBOX_DESKTOP_CONTROL: control } }),
  });
  await manager.start();
  const gate = async (action: string, method = "POST") => {
    const response = await fetch(`${url}/_desktop/update/${action}`, { method, headers: { Authorization: `Bearer ${control}` }, signal: AbortSignal.timeout(22000) });
    assert.equal(response.status, 200); return response.json();
  };
  const checks: object[] = [];
  async function screen(name: string, condition: object) {
    const start = Date.now();
    const response = await fetch(`${url}/screening/run`, { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ universe: "a_share", logic: "AND", conditions: [condition] }), signal: AbortSignal.timeout(15000) });
    const result = await response.json();
    assert.equal(response.status, 200, `${name} HTTP ${response.status}`);
    const elapsed = Date.now() - start; assert.ok(elapsed < 15000);
    assert.equal(result.universe_size, result.evaluated_count + result.skipped_count + result.data_unavailable_count);
    checks.push({ name, http: response.status, elapsed_ms: elapsed, matched: result.matched_count,
      missing: result.skipped_count, unavailable: result.data_unavailable_count, universe: result.universe_size,
      dates: [...new Set((result.matched_stocks || []).map((s: {trade_date: string}) => s.trade_date))] });
  }
  await screen("before MA20 > MA60", { field: "ma20", operator: ">", value: { field_ref: "ma60" } });
  const phases: string[] = [];
  controller = new UpdateController({ simulation: false, live: true, worker,
    inspect: (signal) => worker("inspect", undefined, signal),
    changed: (status) => { phases.push(status.phase); panel?.publish(); },
    pauseQueries: async () => { await gate("pause"); return async () => { await gate("resume"); }; },
    stopAnalysis: () => manager!.stopService("analysis"),
    startAnalysis: async (path) => {
      database = path; paused = true; await manager!.startService("analysis");
      const state = await gate("state", "GET"); assert.equal(state.paused, true);
      assert.equal(state.database_path.toLowerCase(), path.toLowerCase());
    },
  });
  owner = new BrowserWindow({ show: false, webPreferences: { sandbox: true, contextIsolation: true } });
  panel = new UpdateWindow(desktop, owner, controller, vault);
  await new Promise<void>((resolve) => panel!.window.webContents.once("did-finish-load", resolve));
  panel.show();
  await controller.check();
  assert.equal(controller.status.phase, "success", controller.status.message);
  const dom = await panel.window.webContents.executeJavaScript("({text:document.body.innerText,phase:document.getElementById('status').dataset.phase,token:document.getElementById('token').value,node:typeof require})");
  assert.equal(dom.phase, "success"); assert.equal(dom.token, ""); assert.equal(dom.node, "undefined");
  assert.equal(dom.text.includes(token), false); assert.match(dom.text, /每日 A 股行情/);
  const conditions = [
    ["MA20 > MA60", { field: "ma20", operator: ">", value: { field_ref: "ma60" } }],
    ["MA5 crosses MA20", { field: "ma5", operator: "crosses_above", value: { field_ref: "ma20" } }],
    ["MA20 below MA60", { field: "ma20", operator: "crosses_below", value: { field_ref: "ma60" } }],
    ["MACD golden", { field: "macd_signal", operator: "=", value: "golden_cross" }],
    ["MACD death", { field: "macd_signal", operator: "=", value: "death_cross" }],
    ["MA5 crosses MA20 last 5", { field: "ma5", operator: "crosses_above", value: { field_ref: "ma20" }, lookback_days: 5 }],
  ] as const;
  for (const [name, condition] of conditions) await screen(name, condition);
  const active = await worker("inspect", undefined, new AbortController().signal);
  assert.notEqual(active.database_path, original.database_path);
  await manager.stop(); assert.equal(await probeService(service), "absent");
  vault.clear(); assert.equal(vault.configured(), false);
  const report = { live_daily: "passed", folder, from: original.latest_trade_date,
    latest: active.latest_trade_date, phases: [...new Set(phases)], ui: "passed", windows_dpapi: true,
    checks, process_cleanup: true, analysis_starts: starts };
  writeFileSync(join(folder, "acceptance.json"), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report));
}

void app.whenReady().then(run).catch(() => { console.error("Live daily acceptance failed; inspect isolated logs (no credential output)."); exit = 1; }).finally(async () => {
  await controller?.close(); await manager?.stop();
  owner?.destroy(); if (panel && !panel.window.isDestroyed()) panel.window.destroy();
  app.exit(exit);
});
