import { app, BrowserWindow, dialog, session, Menu, safeStorage } from "electron";
import { randomUUID } from "node:crypto";
import { execFile } from "node:child_process";
import { existsSync, mkdirSync, appendFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { API_URL, ANALYSIS_URL, WEB_URL, allowNavigation, allowClipboardWrite, checkConnections } from "./config.js";
import { ServiceManager, RuntimeHealthMonitor, probeServiceHealth, probeService, systemTiming, type Service } from "./service-manager.js";
import { startWindowsJob } from "./windows-process.js";
import { inside, prepareWeb, productionEnvironment, saveDatabaseSelection } from "./portable.js";
import { SetupFlow, needsWelcome, markSetupComplete } from "./setup-flow.js";
import { UpdateController } from "./update-controller.js";
import { CredentialVault } from "./credential-vault.js";
import { singleDateOptions } from "./single-date-update.js";
import { preflightCredential } from "./credential-preflight.js";
import { UpdateWindow } from "./update-window.js";
import { runUpdateWorker } from "./update-worker.js";
import { assertPrivateDatabase, checkPrivateSettings, desktopScreeningTimeout, privateTestDirectory } from "./private-test.js";

declare const __INVESTBOX_PRIVATE_TEST_BUILD__: boolean;
declare const __INVESTBOX_BUILD_ID__: string;
const privateTest = typeof __INVESTBOX_PRIVATE_TEST_BUILD__ !== "undefined" && __INVESTBOX_PRIVATE_TEST_BUILD__;

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const root = resolve(desktopRoot, "../..");
app.setName(privateTest ? "InvestBox Private Offline Test" : app.isPackaged ? "InvestBox" : "InvestBox Desktop Prototype");
const overrideDir = process.argv.find((arg) => arg.startsWith("--user-data-dir="))?.slice("--user-data-dir=".length);
const simulationRoot = process.argv.find((arg) => arg.startsWith("--update-simulation="))?.slice("--update-simulation=".length);
const singleDateRequested = process.argv.some(a => ["--single-date-update", "--update-data-root", "--trade-date", "--request-budget", "--credential-root", "--single-date"].some(k => a === k || a.startsWith(k + "=")));
const credentialOnly = process.argv.includes("--credential-preflight") || singleDateRequested;
if (credentialOnly) {
  app.disableHardwareAcceleration();
  app.commandLine.appendSwitch("disable-gpu-shader-disk-cache");
}
const privateDirectory = privateTest ? privateTestDirectory(process.execPath, __INVESTBOX_BUILD_ID__, join(process.env.LOCALAPPDATA || app.getPath("appData"), "InvestBox")) : undefined;
if (privateDirectory && simulationRoot) throw new Error("离线测试版不能使用其他运行模式。");
if (privateDirectory && !credentialOnly) checkPrivateSettings(privateDirectory);
const userDir = privateDirectory ?? (overrideDir ? resolve(overrideDir) : simulationRoot ? join(resolve(simulationRoot), "user") : app.isPackaged
  ? join(process.env.LOCALAPPDATA || app.getPath("appData"), "InvestBox")
  : join(app.getPath("appData"), "InvestBox-Desktop-Prototype"));
if (app.isPackaged && inside(dirname(process.resourcesPath), userDir)) throw new Error("用户数据目录不能位于程序目录中。");
if (simulationRoot && resolve(userDir).toLowerCase() !== resolve(simulationRoot, "user").toLowerCase()) throw new Error("模拟验收必须使用隔离目录下的 user 用户目录。");
if (!credentialOnly) {
  mkdirSync(join(userDir, "temp"), { recursive: true });
  mkdirSync(join(userDir, "crashes"), { recursive: true });
}
app.setPath("userData", userDir);
app.setPath("crashDumps", join(userDir, "crashes"));
if (app.isPackaged && !credentialOnly) process.env.TEMP = process.env.TMP = join(userDir, "temp");
const ownsLock = !credentialOnly && app.requestSingleInstanceLock();
let window: BrowserWindow | undefined;
let manager: ServiceManager | undefined;
let closing = false;
let ready = false;
let monitor: ReturnType<typeof setInterval> | undefined;
let updates: UpdateController | undefined;
let updateWindow: UpdateWindow | undefined;
let setup: SetupFlow | undefined;

const services: Service[] = [
  { name: "Analysis", identity: "analysis", port: 8000, url: `${ANALYSIS_URL}/health`, timeoutMs: 45000 },
  { name: "API", identity: "api", port: 4000, url: `${API_URL}/health`, timeoutMs: 30000 },
  { name: "Web", identity: "web", port: 3000, url: `${WEB_URL}/screening`, timeoutMs: 90000 },
];

if (credentialOnly) {
  // Explicit internal operation: never call start(), bootstrap, Settings or an updater.
  // For a real credential check the user must authorize this invocation separately.
  void app.whenReady().then(async () => {
    if (privateTest || simulationRoot) return { state: "CREDENTIAL_WORKER_FAILED" };
    if (singleDateRequested) {
      if (!app.isPackaged || privateTest || overrideDir) throw new Error("INVALID_SINGLE_DATE");
      const options = singleDateOptions(process.argv, userDir)!;
      if (inside(dirname(process.resourcesPath), options.dataRoot)) throw new Error("UNSAFE_PATH");
      // No bootstrap, settings, services or history upgrade. Require an existing test store.
      mkdirSync(join(options.dataRoot, "temp"), { recursive: true });
      const result = await runUpdateWorker(join(process.resourcesPath, "runtime"), {
        executable: join(process.resourcesPath, "runtime/analysis/InvestBox.Analysis.exe"),
        args: ["--update-worker", ...options.args], cwd: options.dataRoot,
        log: join(options.dataRoot, `single-date-${randomUUID()}.jsonl`), cleanEnv: true,
        env: productionEnvironment(options.dataRoot, { PYTHONIOENCODING: "utf-8" }),
        stdinData: new CredentialVault(userDir, safeStorage).readForWorker(),
      }, AbortSignal.timeout(180000));
      console.log(JSON.stringify(result));
      return { state: "SINGLE_DATE_PREPARE_FINISHED" };
    }
    const work = mkdtempSync(join(tmpdir(), "InvestBox-credential-preflight-"));
    mkdirSync(join(work, "temp"));
    const python = app.isPackaged ? join(process.resourcesPath, "runtime/analysis/InvestBox.Analysis.exe") : join(root, ".venv-py313/Scripts/python.exe");
    return preflightCredential(new CredentialVault(userDir, safeStorage), (stdinData) =>
      runUpdateWorker(app.isPackaged ? join(process.resourcesPath, "runtime") : desktopRoot, {
        executable: python,
        args: app.isPackaged ? ["--credential-preflight"] : ["-I", "-B", join(desktopRoot, "python/credential_preflight.py")],
        cwd: work, log: join(work, "result.jsonl"), cleanEnv: true,
        env: productionEnvironment(work, { PYTHONIOENCODING: "utf-8" }), stdinData,
      }, AbortSignal.timeout(10000)));
  }).catch((error) => {
    if (!singleDateRequested) return { state: "CREDENTIAL_WORKER_FAILED" };
    const allowed = new Set(["INVALID_SINGLE_DATE", "UNSAFE_PATH", "CONFIG_NOT_FOUND", "DPAPI_DECRYPT_FAILED", "CREDENTIAL_FORMAT_INVALID", "CREDENTIAL_READ_FAILED", "REQUEST_BUDGET_EXHAUSTED", "SINGLE_DATE_MISMATCH", "NETWORK_TIMEOUT", "NO_PERMISSION", "AUTH_FAILED", "RATE_LIMITED", "INVALID_SOURCE_DATA", "INCOMPLETE_COVERAGE"]);
    const code = error instanceof Error ? error.message : "";
    return { state: allowed.has(code) ? code : "SINGLE_DATE_UPDATE_FAILED" };
  }).then((result) => {
    console.log(JSON.stringify(result));
    app.exit(["CREDENTIAL_OK", "SINGLE_DATE_PREPARE_FINISHED"].includes(result.state) ? 0 : 1);
  });
} else if (!ownsLock) {
  app.quit();
} else {
  app.on("second-instance", () => { window?.restore(); window?.show(); window?.focus(); });
  app.on("before-quit", (event) => {
    if (closing) { event.preventDefault(); return; }
    event.preventDefault();
    closing = true;
    if (monitor) clearInterval(monitor);
    if (updateWindow && !updateWindow.window.isDestroyed()) updateWindow.window.destroy();
    void (async () => { await updates?.close(); await manager?.stop(); })().finally(() => app.exit(typeof process.exitCode === "number" ? process.exitCode : 0));
  });
  app.on("window-all-closed", () => app.quit());
  void app.whenReady().then(start).catch(() => { dialog.showErrorBox("InvestBox 启动失败", "程序无法打开，请重新完整解压后重试。"); app.quit(); });
}

async function start(): Promise<void> {
  const logDir = join(app.getPath("userData"), "logs", new Date().toISOString().replace(/[:.]/g, "-"));
  mkdirSync(logDir, { recursive: true });
  const report = (message: string) => {
    appendFileSync(join(logDir, "desktop.log"), `${new Date().toISOString()} ${message}\n`);
    if (!ready && !setup && !window?.isDestroyed()) {
      void window?.webContents.executeJavaScript(`document.getElementById('status').textContent = ${JSON.stringify(message)}`).catch(() => undefined);
    }
  };
  if (privateTest) {
    session.defaultSession.webRequest.onBeforeRequest({ urls: ["http://*/*", "https://*/*", "ws://*/*", "wss://*/*"] }, (details, callback) => {
      const host = new URL(details.url).hostname;
      callback({ cancel: !["localhost", "127.0.0.1", "[::1]"].includes(host) });
    });
  }
  session.defaultSession.setPermissionRequestHandler((contents, permission, callback, details) => {
    callback(allowClipboardWrite(permission, !!window && !window.isDestroyed() && contents === window.webContents,
      details.isMainFrame, details.requestingUrl));
  });
  session.defaultSession.setPermissionCheckHandler((contents, permission, _origin, details) =>
    allowClipboardWrite(permission, !!window && !window.isDestroyed() && contents === window.webContents,
      details.isMainFrame, details.requestingUrl ?? ""));
  const family = app.isPackaged && !simulationRoot;
  const firstSetup = Boolean(family && (needsWelcome(userDir) || (existsSync(join(userDir, "update-data/seed-origin.json")) && !existsSync(join(userDir, "setup-complete.json")))));
  const vault = new CredentialVault(userDir, safeStorage);
  window = new BrowserWindow({
    width: 1360, height: 900, minWidth: 1024, minHeight: 680, title: privateTest ? "InvestBox · 私人离线测试" : "InvestBox", autoHideMenuBar: true,
    webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true, webSecurity: true, spellcheck: false,
      ...(family ? { preload: join(desktopRoot, "dist/setup-preload.cjs") } : {}) },
  });
  window.removeMenu();
  window.once("closed", () => { if (!closing) app.quit(); });
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.webContents.on("will-navigate", (event, url) => { if (!allowNavigation(url)) event.preventDefault(); });
  window.webContents.on("will-redirect", (event, url) => { if (!allowNavigation(url)) event.preventDefault(); });
  window.webContents.on("render-process-gone", () => { if (!closing) { report("页面进程异常退出"); dialog.showErrorBox("InvestBox 页面已退出", "请关闭后重新启动，已有数据已保留。"); app.quit(); } });
  if (family) setup = new SetupFlow(window, desktopRoot, vault, privateTest);
  await window.loadFile(join(desktopRoot, family ? "setup.html" : "startup.html"));
  try {
    if (setup && needsWelcome(userDir)) await setup.welcome();
    setup?.update({ step: "preparing", message: "正在准备数据…", completed: 0, total: 4 });
    if (process.platform !== "win32") throw new Error("本原型仅支持 Windows 10/11。");
    if (!app.isPackaged) checkConnections(root);
    const states = await Promise.all(services.map(probeService));
    const live = !simulationRoot && states[0] === "absent";
    if (app.isPackaged || simulationRoot) {
      if (states.some((state) => state !== "absent")) throw new Error("3000/4000/8000 端口已占用。为确保组件版本和数据库只读，便携版不复用外部服务；已保留原进程，请先自行关闭冲突程序后重试。");
    }
    const node = app.isPackaged ? process.execPath : process.env.npm_node_execpath;
    if (!node || !existsSync(node)) throw new Error("请从项目根目录使用 npm run desktop 启动，并确认本机 Node.js 可用。");
    const python = app.isPackaged ? join(process.resourcesPath, "runtime/analysis/InvestBox.Analysis.exe") : join(root, ".venv-py313/Scripts/python.exe");
    if (!existsSync(python)) throw new Error(app.isPackaged ? "发行版缺少 Analysis 运行组件，请重新完整解压程序目录。" : "未找到项目虚拟环境 .venv-py313，请先完成开发环境安装。");
    report("正在只读核查 SQLite schema 与回填状态…");
    const analysisCwd = app.isPackaged ? join(userDir, "analysis") : join(root, "services/analysis");
    if (app.isPackaged) mkdirSync(analysisCwd, { recursive: true });
    const nativeRoot = app.isPackaged ? join(process.resourcesPath, "runtime") : desktopRoot;
    const control = randomUUID(); // Local drain capability, unrelated to any data-provider credential.
    let workerSequence = 0;
    // Optional offline resource only. No development DB fallback or automatic packaging.
    const historyDirectory = app.isPackaged ? join(process.resourcesPath, "history-upgrade") : undefined;
    let databasePath: string | undefined;
    const worker = (operation: string, ticket: string | undefined, signal: AbortSignal, progress?: (value: { completed: number; total: number }) => void) => {
      if (privateTest && ["prepare", "test-token"].includes(operation)) return Promise.reject(new Error("REAL_UPDATES_DISABLED"));
      const args = family && operation === "bootstrap" ? ["--daily-root", userDir, "--operation", "bootstrap", "--family-seed-directory", join(process.resourcesPath, "seed")] : simulationRoot ? ["--simulation-root", resolve(simulationRoot), "--operation", operation, ...(ticket ? ["--ticket", ticket] : [])] : live
        ? ["--daily-root", userDir, "--operation", operation, ...(databasePath ? ["--import-database", databasePath] : []), ...(ticket ? ["--ticket", ticket] : []), ...(operation === "prepare-history" && historyDirectory ? ["--history-directory", historyDirectory] : []), ...(["prepare", "test-token"].includes(operation) ? ["--token-stdin"] : [])]
        : ["--inspect-database", databasePath!];
      return runUpdateWorker(nativeRoot, { executable: python,
        args: app.isPackaged ? ["--update-worker", ...args] : ["-B", join(desktopRoot, "python/update_worker.py"), ...args],
        cwd: analysisCwd, log: join(logDir, `update-${++workerSequence}.jsonl`), cleanEnv: true,
        env: productionEnvironment(userDir, { PYTHONIOENCODING: "utf-8", ...(!app.isPackaged ? { PYTHONPATH: analysisCwd } : {}) }),
        ...(live && ["prepare", "test-token"].includes(operation) ? { stdinData: vault.readForWorker() } : {}),
      }, signal, progress).then((result) => {
        if (privateTest && result.database_path) assertPrivateDatabase(userDir, result.database_path);
        return result;
      });
    };
    if (simulationRoot || family) databasePath = (await worker("bootstrap", undefined, new AbortController().signal)).database_path;
    setup?.update({ completed: 1 });
    let preflight;
    try {
      const args = app.isPackaged ? ["--database", databasePath!, "--check"] : simulationRoot
        ? ["-B", join(desktopRoot, "python/portable_entry.py"), "--database", databasePath!, "--check"] : ["-B", join(desktopRoot, "python/preflight.py")];
      const result = await promisify(execFile)(python, args, {
        cwd: analysisCwd, env: app.isPackaged || simulationRoot ? productionEnvironment(userDir, app.isPackaged ? {} : { PYTHONPATH: analysisCwd }) : { ...process.env, PYTHONPATH: analysisCwd }, windowsHide: true, timeout: 15000, maxBuffer: 65536,
      });
      preflight = JSON.parse(result.stdout);
    } catch (error) {
      let detail = "权限、配置或 Python 依赖异常";
      try {
        const output = JSON.parse(String((error as { stdout?: string }).stdout));
        if (typeof output.error === "string") detail = output.error;
      } catch { /* Never expose raw Python/Settings tracebacks. */ }
      throw new Error(`SQLite 只读检查未通过（${detail}）。未启动任何服务，也不会自动修复。`);
    }
    if (preflight.provider !== "sqlite" || preflight.pending_migrations !== false || preflight.pending_backfills !== false) {
      throw new Error("数据库检查结果异常，已停止启动。");
    }
    report(`SQLite schema v${preflight.schema_version}：无待迁移或回填。`);
    databasePath = preflight.database_path;
    if (live && !family) {
      report("正在导入独立用户数据库副本；原文件保持只读…");
      databasePath = (await worker("bootstrap", undefined, new AbortController().signal)).database_path;
      preflight.database_path = databasePath;
    }
    if (app.isPackaged && !simulationRoot) saveDatabaseSelection(userDir, databasePath!);
    setup?.update({ completed: 2 });
    const webEntry = app.isPackaged ? prepareWeb(process.resourcesPath, userDir) : undefined;
    const apiCwd = app.isPackaged ? join(userDir, "api") : join(root, "apps/api");
    if (app.isPackaged) mkdirSync(apiCwd, { recursive: true });
    const entry = (relative: string) => {
      const path = join(root, relative);
      if (!existsSync(path)) throw new Error("本机 Node 依赖不完整，请按项目说明安装后再启动。");
      return path;
    };
    let analysisPaused = false;
    let analysisSequence = 0;
    manager = new ServiceManager(services, {
      ...systemTiming, probe: probeService, report,
      start: async (service) => {
        // Recheck immediately before creation; never stop unknown/externally owned listeners.
        if (await probeService(service) !== "absent") throw new Error(`${service.name} 端口状态在启动期间变化，已停止。`);
        const log = join(logDir, `${service.identity}${service.identity === "analysis" ? `-${++analysisSequence}` : ""}.log`);
        if (app.isPackaged) {
          const cleanEnv = true;
          if (service.identity === "analysis") return startWindowsJob(nativeRoot, { executable: python, args: ["--database", databasePath!, ...(analysisPaused ? ["--desktop-start-paused"] : [])], cwd: analysisCwd, log, cleanEnv, env: productionEnvironment(userDir, { INVESTBOX_DESKTOP_CONTROL: control }) });
          const env = productionEnvironment(userDir, { ELECTRON_RUN_AS_NODE: "1", ANALYSIS_BASE_URL: ANALYSIS_URL, API_PORT: "4000", API_CORS_ORIGIN: `${WEB_URL},http://127.0.0.1:3000`, ANALYSIS_RUN_TIMEOUT_MS: desktopScreeningTimeout(privateTest), PORT: "3000", HOSTNAME: "127.0.0.1" });
          return startWindowsJob(nativeRoot, { executable: node, args: [service.identity === "api" ? join(process.resourcesPath, "runtime/api/dist/index.mjs") : webEntry!], cwd: service.identity === "api" ? apiCwd : dirname(webEntry!), log, cleanEnv, env });
        }
        if (service.identity === "analysis") {
          if (simulationRoot || live) return startWindowsJob(desktopRoot, { executable: python, args: ["-B", join(desktopRoot, "python/portable_entry.py"), "--database", databasePath!, ...(analysisPaused ? ["--desktop-start-paused"] : [])], cwd: analysisCwd, log, cleanEnv: true, env: productionEnvironment(userDir, { PYTHONPATH: analysisCwd, INVESTBOX_DESKTOP_CONTROL: control }) });
          return startWindowsJob(desktopRoot, { executable: python, args: ["-B", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"], cwd: analysisCwd, log, env: { SQLITE_READ_ONLY: "true" } });
        }
        if (service.identity === "api") {
          return startWindowsJob(desktopRoot, { executable: node, args: ["--import", pathToFileURL(entry("node_modules/tsx/dist/loader.mjs")).href, "src/index.ts"], cwd: join(root, "apps/api"), log,
            ...(simulationRoot ? { cleanEnv: true, env: productionEnvironment(userDir, { NODE_ENV: "development", ANALYSIS_BASE_URL: ANALYSIS_URL, API_PORT: "4000", API_CORS_ORIGIN: `${WEB_URL},http://127.0.0.1:3000`, ANALYSIS_RUN_TIMEOUT_MS: "15000" }) } : {}) });
        }
        return startWindowsJob(desktopRoot, { executable: node, args: [entry("node_modules/next/dist/bin/next"), "dev", "--hostname", "127.0.0.1", "--port", "3000"], cwd: join(root, "apps/web"), log,
          ...(simulationRoot ? { cleanEnv: true, env: productionEnvironment(userDir, { NODE_ENV: "development", NEXT_PUBLIC_API_BASE_URL: API_URL }) } : {}) });
      },
    });
    await manager.start();
    setup?.update({ completed: 3 });
    if (closing) return;
    // Verify API -> Analysis and the active data source without running a screening job.
    const status = await fetch(`${API_URL}/data/status`, { signal: AbortSignal.timeout(7000), redirect: "error" });
    const data = await status.json();
    if (!status.ok || !data.is_ready) throw new Error("API → Analysis 数据状态检查未通过，现有 SQLite 数据尚未就绪。");
    if (typeof data.database_path !== "string" || resolve(data.database_path).toLowerCase() !== resolve(preflight.database_path).toLowerCase()) {
      throw new Error("已有 Analysis 与桌面预检的 SQLite 数据库路径不一致，已停止；不会修改配置或数据库。");
    }
    const fields = await fetch(`${API_URL}/screening/fields`, { signal: AbortSignal.timeout(7000), redirect: "error" });
    if (!fields.ok) throw new Error("API → Analysis 筛选字段接口不可用。");
    setup?.update({ completed: 4 });
    if (!family) { ready = true; await window.loadURL(`${WEB_URL}/screening`); }
    const gate = async (operation: string, method = "POST") => {
      const response = await fetch(`${ANALYSIS_URL}/_desktop/update/${operation}`, { method,
        headers: { Authorization: `Bearer ${control}` }, signal: AbortSignal.timeout(22000), redirect: "error" });
      if (!response.ok) throw new Error("QUERIES_BUSY");
      return response.json();
    };
    updates = new UpdateController({
      simulation: Boolean(simulationRoot),
      live,
      offline: privateTest,
      inspect: (signal) => worker("inspect", undefined, signal), worker,
      changed: (status) => {
        updateWindow?.publish();
        if (!ready) setup?.progress(status);
        if (window && !window.isDestroyed()) window.setMenu(Menu.buildFromTemplate([{ label: `行情数据 · ${status.latestDate || "读取中"}${status.busy ? " · 处理中" : status.simulation ? " · 模拟" : live ? "" : " · 外部服务"}`, click: () => updateWindow?.show() }]));
        if (status.phase === "failed" || status.phase === "partial") updateWindow?.show();
      },
      pauseQueries: async () => {
        if ((!simulationRoot && !live) || !manager?.owns("analysis")) throw new Error("REAL_UPDATES_DISABLED");
        try { await gate("pause"); }
        catch { await gate("resume").catch(() => undefined); throw new Error("QUERIES_BUSY"); }
        return async () => { await gate("resume"); };
      },
      stopAnalysis: async () => { await manager!.stopService("analysis"); },
      startAnalysis: async (path) => {
        if (closing) throw new Error("CANCELLED");
        databasePath = path; analysisPaused = true;
        await manager!.startService("analysis");
        const state = await gate("state", "GET");
        if (resolve(state.database_path).toLowerCase() !== resolve(path).toLowerCase() || state.paused !== true) throw new Error("INVALID_ANALYSIS_DATABASE");
      },
    });
    let historyFailed = false;
    if (historyDirectory && existsSync(historyDirectory) && live && manager.owns("analysis")) {
      await updates.upgradeHistory();
      if (updates.status.phase === "rollback_failed") throw new Error("DATA_RECOVERY_FAILED");
      // Do not conceal a failed offline upgrade with a subsequent daily update status.
      historyFailed = updates.status.phase === "failed";
    }
    let testingToken: Promise<boolean> | undefined;
    const testToken = (): Promise<boolean> => {
      if (privateTest) return Promise.resolve(false);
      if (updates?.status.busy) return Promise.resolve(false);
      return testingToken ??= (async () => {
        try { return (await worker("test-token", undefined, new AbortController().signal)).state === "token_valid"; }
        catch { return false; }
      })().finally(() => { testingToken = undefined; });
    };
    if (setup) {
      let action = "initial";
      while (action !== "finish") {
        if (historyFailed && action === "retry") {
          await updates.upgradeHistory();
          historyFailed = updates.status.phase === "failed";
        }
        if (!privateTest && (!vault.configured() || action === "change")) await setup.token(testToken);
        if (!historyFailed) await updates.check();
        if (updates.status.phase === "rollback_failed") throw new Error("DATA_RECOVERY_FAILED");
        action = firstSetup || updates.status.phase === "failed" ? await setup.finish(updates.status) : "finish";
      }
      markSetupComplete(userDir);
      ready = true;
      await window.loadURL(`${WEB_URL}/screening`);
      setup.dispose(); setup = undefined;
    }
    updateWindow = new UpdateWindow(desktopRoot, window, updates, vault, testToken, privateTest);
    window.setAutoHideMenuBar(false);
    if (!family && !historyFailed) void updates.check();
    if (historyFailed || updates.status.phase === "partial") updateWindow.show();
    report(privateTest ? "私人离线测试已就绪：仅使用独立测试数据，Token 和行情请求已禁用；筛选诊断等待预算为 120 秒，正式版仍为 15 秒。" : simulationRoot ? "桌面已就绪：显式隔离模拟更新模式，未访问真实数据源。" : live ? "桌面已就绪：使用独立用户副本，自动检查 Tushare 日线更新。" : "桌面已就绪：保留外部服务，真实更新未启用。");
    const healthMonitor = new RuntimeHealthMonitor(services, {
      probe: probeServiceHealth, alive: (identity) => manager?.processAlive(identity), now: Date.now, report,
    });
    let checking = false;
    monitor = setInterval(() => {
      if (updates?.status.busy) { healthMonitor.reset(); return; }
      if (checking || closing) return;
      checking = true;
      void healthMonitor.check().then((fatal) => {
        if (updates?.status.busy) { healthMonitor.reset(); return; }
        if (fatal && !closing) {
          report("本地服务健康检查未通过");
          dialog.showErrorBox("InvestBox 暂时不可用", "请关闭后重新启动，已有数据已保留。");
          app.quit();
        }
      }).finally(() => { checking = false; });
    }, 15000);
  } catch (error) {
    await manager?.stop();
    if (!closing) {
      const message = error instanceof Error ? error.message : "本地服务启动失败";
      report(message);
      if (setup) {
        setup.update({ step: "error", message: /SEED/.test(message) ? "初始数据缺失或损坏，请重新完整解压程序。已有数据不会被覆盖。" : /占用/.test(message) ? "启动所需的本地连接被其他程序占用，请关闭冲突程序后重试。" : "本地数据或程序无法读取。原有数据已保留，请关闭后重试或联系维护者。" });
      } else {
        dialog.showErrorBox("InvestBox 启动失败", `${message}\n\n本次日志：${logDir}`);
        app.quit();
      }
    }
  }
}
