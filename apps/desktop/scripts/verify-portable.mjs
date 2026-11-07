import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { parse } from "dotenv";

// A separate verification tool, never shipped in the portable application.
const desktop = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const latest = JSON.parse(readFileSync(join(desktop, "release/latest.json"), "utf8"));
const database = process.argv[2];
const live = process.argv.includes("--live-daily");
if (!database || !existsSync(database)) throw new Error("Pass the existing database path explicitly (read-only)");
if (live && !resolve(database).startsWith(resolve(desktop, "../..") + "\\.tmp-")) throw new Error("Live acceptance requires independent project .tmp backup");
for (const port of [3000, 4000, 8000, 9337]) {
  try { await fetch(`http://localhost:${port}/health`, { signal: AbortSignal.timeout(1000) }); throw new Error(`Port ${port} already in use`); }
  catch (error) { if (!error.cause || error.cause.code !== "ECONNREFUSED") throw error; }
}
const isolation = mkdtempSync(join(tmpdir(), "InvestBox-portable-verify-"));
const release = join(isolation, "program");
const userDir = join(isolation, "user");
mkdirSync(userDir);
cpSync(latest.release, release, { recursive: true, dereference: true });
writeFileSync(join(userDir, "settings.json"), JSON.stringify({ databasePath: resolve(database) }));
const windows = process.env.SystemRoot || "C:\\Windows";
const env = {
  SystemRoot: windows, WINDIR: windows, ComSpec: join(windows, "System32/cmd.exe"),
  PATH: `${windows}\\System32;${windows}`, USERPROFILE: process.env.USERPROFILE,
  APPDATA: process.env.APPDATA, LOCALAPPDATA: process.env.LOCALAPPDATA,
  TEMP: userDir, TMP: userDir, NUMBER_OF_PROCESSORS: "2", PROCESSOR_ARCHITECTURE: "AMD64",
  // Poison development resolution deliberately. The production manager must discard these.
  NODE_PATH: "C:\\missing-node-modules", PYTHONPATH: "C:\\missing-python", PYTHONHOME: "C:\\missing-python",
  npm_node_execpath: "C:\\missing-node.exe",
};
const digest = (file) => createHash("sha256").update(readFileSync(file)).digest("hex");
const beforeDatabase = digest(database);
const manifest = JSON.parse(readFileSync(join(release, "manifest.json"), "utf8"));
const listing = (dir) => readdirSync(dir, {withFileTypes:true}).flatMap((entry) => entry.isDirectory() ? listing(join(dir,entry.name)) : [join(dir,entry.name)]).sort();
const originalListing = listing(release);
const verifyResources = () => { for (const file of manifest.files) assert.equal(digest(join(release, file.path)), file.sha256, `Resource changed: ${file.path}`); };
verifyResources();
const exe = join(release, "InvestBox.exe");
const nodeInfo = JSON.parse(execFileSync(exe, ["-e", "console.log(JSON.stringify({executable:process.execPath,node:process.version}))"], { env: { ...env, ELECTRON_RUN_AS_NODE: "1" }, encoding: "utf8", windowsHide: true, timeout: 15000 }));
assert.equal(nodeInfo.executable.toLowerCase(), exe.toLowerCase());
const pythonInfo = JSON.parse(execFileSync(join(release, "resources/runtime/analysis/InvestBox.Analysis.exe"), ["--runtime-info"], { env, encoding: "utf8", windowsHide: true, timeout: 15000 }));
assert.equal(pythonInfo.frozen, true);
assert.ok(pythonInfo.module_paths.every((path) => path.toLowerCase().startsWith(release.toLowerCase())));

const child = spawn(exe, [`--user-data-dir=${userDir}`, "--remote-debugging-port=9337"], { cwd: isolation, env, windowsHide: false, stdio: ["ignore", "pipe", "pipe"] });
let stderr = "";
child.stderr.on("data", (data) => { stderr = (stderr + data.toString()).slice(-4000); });
child.stdout.resume();
let exitCode;
const exit = new Promise((resolve) => child.once("exit", (code) => { exitCode = code; resolve(code); }));
const deadline = setTimeout(() => child.kill(), 300000);
let socket;
try {
  let target;
  for (let i = 0; i < 750; i++) {
    if (exitCode !== undefined) throw new Error(`Portable exited: ${stderr}`);
    try {
      const targets = await (await fetch("http://127.0.0.1:9337/json/list", { signal: AbortSignal.timeout(500) })).json();
      target = targets.find((entry) => entry.type === "page" && entry.url === "http://localhost:3000/screening");
      if (target) break;
    } catch { /* Wait for the owned application's local diagnostic endpoint. */ }
    const logRoot = join(userDir, "logs");
    if (existsSync(logRoot)) {
      for (const dir of readdirSync(logRoot)) {
        const logFile = join(logRoot, dir, "desktop.log");
        if (existsSync(logFile)) {
          const log = readFileSync(logFile,"utf8");
          if (/启动进程已退出|启动超时|检查未通过|启动失败/.test(log)) throw new Error(`Portable startup failed; inspect ${logFile}`);
        }
      }
    }
    await delay(200);
  }
  assert.ok(target, `Portable screen did not start. User logs: ${userDir}. ${stderr}`);
  let updateReport;
  if (live) {
    const token = process.env.TUSHARE_TOKEN || parse(readFileSync(join(desktop, "../../services/analysis/.env"))).TUSHARE_TOKEN;
    assert.ok(token, "TOKEN_NOT_CONFIGURED");
    let panel;
    for (let n = 0; n < 100 && !panel; n++) {
      const targets = await (await fetch("http://127.0.0.1:9337/json/list")).json();
      panel = targets.find((entry) => entry.type === "page" && entry.url.endsWith("/updates.html"));
      if (!panel) await delay(100);
    }
    assert.ok(panel, "Data status window unavailable");
    const panelSocket = new WebSocket(panel.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { panelSocket.addEventListener("open", resolve, {once:true}); panelSocket.addEventListener("error", reject, {once:true}); });
    let id = 0;
    const evaluate = (expression) => new Promise((resolve, reject) => {
      const current = ++id;
      const timeout = setTimeout(() => reject(new Error("Status panel timeout")), 20000);
      const listener = (event) => {
        const value = JSON.parse(event.data); if (value.id !== current) return;
        clearTimeout(timeout); panelSocket.removeEventListener("message", listener);
        if (value.error || value.result?.exceptionDetails) reject(new Error("Status panel evaluation failed"));
        else resolve(value.result.result.value);
      };
      panelSocket.addEventListener("message", listener);
      panelSocket.send(JSON.stringify({id:current,method:"Runtime.evaluate",params:{expression,awaitPromise:true,returnByValue:true}}));
    });
    try {
      // Runtime-only local IPC: never put this expression or the token into diagnostic output.
      await evaluate(`(async()=>{const r=await window.investboxUpdates.saveToken(${JSON.stringify(token)});return Boolean(r)})()`);
      let snapshot;
      for (let n = 0; n < 600; n++) {
        snapshot = await evaluate("window.investboxUpdates.status()");
        if (snapshot.status.phase === "success") break;
        if (snapshot.status.phase === "rollback_failed") throw new Error("Portable update recovery failed");
        await delay(250);
      }
      assert.equal(snapshot.status.phase, "success", snapshot.status.message);
      assert.equal(snapshot.tokenConfigured, true);
      const credential = readFileSync(join(userDir, "credentials/tushare.dpapi"));
      assert.equal(credential.includes(Buffer.from(token)), false);
      assert.equal((await evaluate("document.body.innerText")).includes(token), false);
      updateReport = { phase: snapshot.status.phase, latest: snapshot.status.latestDate, tokenEncrypted: true };
      await evaluate("window.investboxUpdates.clearToken()");
    } finally { panelSocket.close(); }
  }
  const healthChecks = await Promise.all(["http://localhost:8000/health", "http://localhost:4000/health", "http://localhost:3000/screening"].map(async (url) => ({url,status:(await fetch(url,{signal:AbortSignal.timeout(5000)})).status})));
  assert.ok(healthChecks.every((check)=>check.status===200));
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.addEventListener("open", resolve, { once: true }); socket.addEventListener("error", reject, { once: true }); });
  let sequence = 0;
  const pending = new Map();
  socket.addEventListener("message", (event) => { const value = JSON.parse(event.data); if (pending.has(value.id)) { pending.get(value.id)(value); pending.delete(value.id); } });
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++sequence;
    const timeout = setTimeout(() => { pending.delete(id); reject(new Error(`CDP timeout: ${method}`)); }, 40000);
    pending.set(id, (value) => { clearTimeout(timeout); if (value.error) reject(new Error(JSON.stringify(value.error))); else resolve(value.result); });
    socket.send(JSON.stringify({ id, method, params }));
  });
  const expression = `(async () => {
    for(let n=0;n<100;n++) {
      const toggle=[...document.querySelectorAll('button')].find(b=>b.textContent.includes('手动调整条件'));
      toggle?.click();
      if(document.querySelector('[aria-label="条件 1 字段"]')) break;
      await new Promise(r=>setTimeout(r,100));
    }
    const change=(label,value)=>{const e=document.querySelector('[aria-label="'+label+'"]');
      Object.getOwnPropertyDescriptor(e.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype,'value').set.call(e,value);
      e.dispatchEvent(new Event(e.tagName==='SELECT'?'change':'input',{bubbles:true}));};
    change('条件 1 字段','ma20'); await new Promise(r=>setTimeout(r,100));
    change('条件 1 比较符','>'); await new Promise(r=>setTimeout(r,100));
    change('条件 1 数值','5'); await new Promise(r=>setTimeout(r,100));
    let done; const finished=new Promise(r=>done=r); const original=window.fetch.bind(window);
    window.fetch=async(...args)=>{const start=performance.now();const res=await original(...args);
      if(String(args[0]).includes('/screening/run')) { const p=await res.clone().json();
        done({http:res.status,elapsed_ms:Math.round(performance.now()-start),universe_size:p.universe_size,
          matched_count:p.matched_count,skipped_count:p.skipped_count,evaluated_count:p.evaluated_count,
          unavailable_count:p.data_unavailable_count,returned_count:p.returned_count,
          dates:[...new Set((p.matched_stocks||[]).map(s=>s.trade_date))]}); } return res; };
    document.querySelector('[data-testid="screening-run-drafts"]').click();
    const result=await Promise.race([finished,new Promise((_,reject)=>setTimeout(()=>reject(new Error('screening timeout')),20000))]);
    await new Promise(r=>setTimeout(r,300)); result.displayed=document.body.innerText.includes('筛选结果');
    result.title=document.title; result.nodeAvailable=typeof require!=='undefined'; return result;
  })()`;
  const evaluated = await call("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  assert.equal(evaluated.exceptionDetails, undefined, JSON.stringify(evaluated.exceptionDetails));
  const result = evaluated.result.value;
  console.log(JSON.stringify({ isolation, portable_screening: result, nodeInfo, pythonInfo }));
  assert.equal(result.http, 200); assert.ok(result.elapsed_ms < 15000); assert.equal(result.displayed, true);
  assert.equal(result.nodeAvailable, false); assert.ok(result.matched_count > 0);
  const coreChecks = [];
  if (live && !process.argv.includes("--skip-core")) {
    for (const condition of [
      {field:"ma20",operator:">",value:{field_ref:"ma60"}},
      {field:"ma5",operator:"crosses_above",value:{field_ref:"ma20"}},
      {field:"ma20",operator:"crosses_below",value:{field_ref:"ma60"}},
      {field:"macd_signal",operator:"=",value:"golden_cross"},
      {field:"macd_signal",operator:"=",value:"death_cross"},
      {field:"ma5",operator:"crosses_above",value:{field_ref:"ma20"},lookback_days:5},
    ]) {
      const started = Date.now();
      const response = await fetch("http://localhost:4000/screening/run", {method:"POST",headers:{"content-type":"application/json"},
        body:JSON.stringify({universe:"a_share",logic:"AND",conditions:[condition]}),signal:AbortSignal.timeout(15000)});
      const payload = await response.json();
      assert.equal(response.status,200); assert.ok(Date.now()-started<15000);
      assert.equal(payload.evaluated_count+payload.skipped_count+payload.data_unavailable_count,payload.universe_size);
      if(condition.lookback_days) assert.equal(payload.normalized_rule.conditions[0].lookback_days,5);
      coreChecks.push({condition,http:response.status,elapsed_ms:Date.now()-started,matched:payload.matched_count,missing:payload.skipped_count,
        dates:[...new Set(payload.matched_stocks.map((s)=>s.trade_date))]});
    }
  }
  await call("Browser.close").catch(() => undefined);
  await Promise.race([exit, delay(10000).then(() => { throw new Error("Window close did not exit application"); })]);
  assert.equal(exitCode, 0);
  for (const port of [3000,4000,8000]) {
    await assert.rejects(fetch(`http://localhost:${port}/health`, {signal:AbortSignal.timeout(1000)}));
  }
  verifyResources();
  assert.deepEqual(listing(release), originalListing);
  assert.equal(digest(database), beforeDatabase);
  const report = { verified: true, isolation, userDir, buildId: latest.buildId, result, updateReport, coreChecks, healthChecks, resourceHashesUnchanged: true, importDatabaseHashUnchanged: true, externalMachineAcceptance: "pending" };
  writeFileSync(join(isolation, "verification.json"), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report));
} finally {
  clearTimeout(deadline);
  socket?.close();
  if (exitCode === undefined) child.kill();
}
