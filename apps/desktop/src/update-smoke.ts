// Explicit synthetic acceptance harness. Never imports the normal desktop startup or .env.
import assert from "node:assert/strict";
import { app, BrowserWindow, safeStorage } from "electron";
import { execFileSync } from "node:child_process";
import { createServer } from "node:net";
import { createHash, randomUUID } from "node:crypto";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { CredentialVault } from "./credential-vault.js";
import { productionEnvironment } from "./portable.js";
import { ServiceManager, probeService, systemTiming, type Service } from "./service-manager.js";
import { UpdateController } from "./update-controller.js";
import { UpdateWindow } from "./update-window.js";
import { runUpdateWorker } from "./update-worker.js";
import { startWindowsJob } from "./windows-process.js";

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const root = resolve(desktopRoot, "../..");
const sandbox = mkdtempSync(join(tmpdir(), "InvestBox-update-acceptance-"));
const userDir = join(sandbox, "user");
mkdirSync(userDir);
app.setPath("userData", userDir);
app.setName("InvestBox Synthetic Update Acceptance");
let manager: ServiceManager | undefined, controller: UpdateController | undefined, panel: UpdateWindow | undefined, owner: BrowserWindow | undefined;
let exitCode = 0;
const deadline = setTimeout(() => {
  console.error("Synthetic acceptance timed out");
  void (async () => { await controller?.close(); await manager?.stop(); app.exit(1); })();
}, 120000);

async function run() {
  const python = join(root, ".venv-py313/Scripts/python.exe");
  const analysisCwd = join(root, "services/analysis");
  const env = productionEnvironment(userDir, { PYTHONPATH: `${analysisCwd};${join(desktopRoot, "python")}`, PYTHONIOENCODING: "utf-8" });
  execFileSync(python, ["-B", join(desktopRoot, "python/test_update_worker.py"), sandbox], { env, cwd: root, windowsHide: true, timeout: 15000 });
  const seedHash = createHash("sha256").update(readFileSync(join(sandbox, "seed.db"))).digest("hex");
  let sequence = 0;
  const worker = (operation: string, ticket: string | undefined, signal: AbortSignal, progress?: (value: { completed: number; total: number }) => void) => runUpdateWorker(desktopRoot, {
    executable: python, args: ["-B", join(desktopRoot, "python/update_worker.py"), "--simulation-root", sandbox, "--operation", operation, ...(ticket ? ["--ticket", ticket] : [])],
    cwd: analysisCwd, log: join(userDir, `worker-${++sequence}.jsonl`), cleanEnv: true, env,
  }, signal, progress);
  const original = await worker("bootstrap", undefined, new AbortController().signal);
  let database = original.database_path!;
  const server = createServer();
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address(); assert.ok(address && typeof address !== "string");
  const port = address.port;
  await new Promise<void>((resolve) => server.close(() => resolve()));
  const url = `http://127.0.0.1:${port}`;
  const service: Service = { name: "Synthetic Analysis", identity: "analysis", port, url: `${url}/health`, timeoutMs: 20000 };
  const control = randomUUID();
  let paused = false, starts = 0;
  manager = new ServiceManager([service], { ...systemTiming, probe: probeService, report: () => undefined,
    start: async () => startWindowsJob(desktopRoot, { executable: python,
      args: ["-B", join(desktopRoot, "python/portable_entry.py"), "--database", database, "--port", String(port), ...(paused ? ["--desktop-start-paused"] : [])],
      cwd: analysisCwd, log: join(userDir, `analysis-${++starts}.log`), cleanEnv: true,
      env: { ...env, INVESTBOX_DESKTOP_CONTROL: control },
    }),
  });
  await manager.start();
  const gate = async (action: string, method = "POST") => {
    const response = await fetch(`${url}/_desktop/update/${action}`, { method, headers: { Authorization: `Bearer ${control}` }, signal: AbortSignal.timeout(5000) });
    assert.equal(response.status, 200); return response.json();
  };
  let failCandidate = false;
  const phases: string[] = [];
  controller = new UpdateController({ simulation: true, worker,
    inspect: (signal) => worker("inspect", undefined, signal),
    changed: (status) => { phases.push(status.phase); panel?.publish(); },
    pauseQueries: async () => { await gate("pause"); return async () => { await gate("resume"); }; },
    stopAnalysis: () => manager!.stopService("analysis"),
    startAnalysis: async (path) => {
      database = path; paused = true; await manager!.startService("analysis");
      const state = await gate("state", "GET");
      assert.equal(state.database_path.toLowerCase(), path.toLowerCase());
      assert.equal(state.paused, true);
      if (failCandidate && path !== original.database_path) { failCandidate = false; throw new Error("SYNTHETIC_HEALTH_FAILURE"); }
    },
  });
  owner = new BrowserWindow({ show: false, webPreferences: { nodeIntegration: false, sandbox: true, contextIsolation: true } });
  const vault = new CredentialVault(userDir, safeStorage);
  panel = new UpdateWindow(desktopRoot, owner, controller, vault);
  await new Promise<void>((resolve) => panel!.window.webContents.once("did-finish-load", resolve));
  panel.show();
  await controller.check(); // Same automatic startup trigger used by the desktop entry point.
  assert.equal(controller.status.phase, "success");
  const dom = await panel.window.webContents.executeJavaScript(`({phase:document.getElementById('status').dataset.phase,text:document.body.innerText,password:document.getElementById('token').type,node:typeof require})`);
  assert.equal(dom.phase, "success"); assert.match(dom.text, /仅模拟/); assert.equal(dom.password, "password"); assert.equal(dom.node, "undefined");
  assert.ok(phases.includes("checking") && phases.includes("updating") && phases.includes("switching"));
  await panel.window.webContents.executeJavaScript(`document.getElementById('token').value='SyntheticTokenAcceptanceOnly1234';document.getElementById('save').click()`);
  for (let n = 0; n < 50 && !vault.configured(); n++) await delay(50);
  assert.equal(vault.configured(), true);
  const encrypted = readFileSync(join(userDir, "credentials/tushare.dpapi"));
  assert.equal(encrypted.includes(Buffer.from("SyntheticTokenAcceptanceOnly1234")), false);
  assert.equal(safeStorage.decryptString(encrypted), "SyntheticTokenAcceptanceOnly1234");
  assert.equal(await panel.window.webContents.executeJavaScript(`document.getElementById('token').value`), "");
  vault.clear();
  const fixturePath = join(sandbox, "fixture.json");
  const fixture = JSON.parse(readFileSync(fixturePath, "utf8"));
  writeFileSync(fixturePath, JSON.stringify({ ...fixture, error: "NO_PERMISSION" }));
  await panel.window.webContents.executeJavaScript(`document.getElementById('check').click()`);
  await delay(150);
  for (let n = 0; n < 200 && String(controller.status.phase) !== "failed"; n++) await delay(50);
  assert.equal(controller.status.phase, "failed");
  assert.match(await panel.window.webContents.executeJavaScript(`document.getElementById('status').textContent`), /权限不足/);
  writeFileSync(fixturePath, JSON.stringify(fixture));
  const journal = JSON.parse(readFileSync(join(userDir, "update-data/switch.json"), "utf8"));
  // Return the harness to its initial version, then inject a post-start health failure.
  await gate("pause"); await manager.stopService("analysis");
  const rolledBack = await worker("rollback", journal.ticket, new AbortController().signal);
  database = rolledBack.database_path!; paused = false; await manager.startService("analysis");
  failCandidate = true;
  await controller.check();
  assert.equal(controller.status.phase, "failed"); assert.match(controller.status.message, /已回退/);
  const active = await worker("inspect", undefined, new AbortController().signal);
  assert.equal(active.database_path, original.database_path);
  const screening = await fetch(`${url}/screening/run`, { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ universe: "a_share", logic: "AND", conditions: [{ field: "close", operator: ">", value: 5 }] }), signal: AbortSignal.timeout(15000) });
  assert.equal(screening.status, 200);
  const result = await screening.json(); assert.equal(result.matched_count, 2);
  assert.equal(createHash("sha256").update(readFileSync(join(sandbox, "seed.db"))).digest("hex"), seedHash);
  assert.equal(existsSync(join(userDir, "credentials/tushare.dpapi")), false);
  await manager.stop(); assert.equal(await probeService(service), "absent");
  console.log(JSON.stringify({ synthetic_update_acceptance: "passed", sandbox, automatic: "success", manual: "permission_error_displayed", windows_dpapi: true, rollback: "old_version_queryable", screening_http: screening.status, matched_count: result.matched_count, owned_analysis_starts: starts, process_cleanup: "passed", real_provider_accessed: false }));
}

void app.whenReady().then(run).catch((error) => { console.error(error instanceof Error ? error.message : "Acceptance failed"); exitCode = 1; }).finally(async () => {
  clearTimeout(deadline);
  await controller?.close(); await manager?.stop();
  owner?.destroy();
  if (panel && !panel.window.isDestroyed()) { panel.window.destroy(); exitCode = 1; }
  app.exit(exitCode);
});
