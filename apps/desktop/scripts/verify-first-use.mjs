// Explicit acceptance tool, never packaged. Mutations are confined to its fresh external temp root.
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, readdirSync, existsSync, renameSync, copyFileSync, unlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve, dirname, relative, isAbsolute } from "node:path";
import { fileURLToPath } from "node:url";
import { randomUUID, createHash } from "node:crypto";
import { setTimeout as delay } from "node:timers/promises";
import { parse } from "dotenv";

const desktop = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repo = resolve(desktop, "../..");
const latest = JSON.parse(readFileSync(join(desktop, "release/latest.json"), "utf8"));
const resume = process.argv.find((arg)=>arg.startsWith("--resume="))?.slice(9);
const isolation = resume ? resolve(resume) : mkdtempSync(join(tmpdir(), "InvestBox-first-use-"));
if(resume) { assert.ok(dirname(isolation).toLowerCase()===resolve(tmpdir()).toLowerCase()); assert.ok(isolation.split(/[\\/]/).at(-1).startsWith("InvestBox-first-use-")); }
assert.ok(!isolation.toLowerCase().startsWith(repo.toLowerCase()));
const assertOwned = (file) => { const rel = relative(isolation, resolve(file)); assert.ok(rel && !rel.startsWith("..") && !isAbsolute(rel)); return file; };
const ps = join(process.env.SystemRoot, "System32/WindowsPowerShell/v1.0/powershell.exe");
const quote = (value) => "'" + value.replaceAll("'", "''") + "'";
if(!resume) execFileSync(ps, ["-NoProfile", "-NonInteractive", "-Command", `Expand-Archive -LiteralPath ${quote(latest.zip)} -DestinationPath ${quote(isolation)}`], { windowsHide:true, timeout:120000 });
const program = join(isolation, "InvestBox-win32-x64");
const exe = join(program, "InvestBox.exe");
const seed = join(program, "resources/seed/investbox-seed.db");
const token = process.env.TUSHARE_TOKEN || parse(readFileSync(join(repo, "services/analysis/.env"))).TUSHARE_TOKEN;
assert.ok(token, "TOKEN_NOT_CONFIGURED");
const hash = (file) => createHash("sha256").update(readFileSync(file)).digest("hex");
const files = (dir) => readdirSync(dir, {withFileTypes:true}).flatMap((entry) => entry.isDirectory() ? files(join(dir,entry.name)) : [join(dir,entry.name)]);
const seedHash = hash(seed);
const manifest = JSON.parse(readFileSync(join(program, "manifest.json"), "utf8"));
const verifyProgram = () => { for (const file of manifest.files) assert.equal(hash(join(program,file.path)),file.sha256,file.path); };
verifyProgram();
for (const file of files(program)) {
  const name = relative(program,file).replaceAll("\\","/");
  assert.ok(!/(^|\/)\.env([./]|$)|\.(ts|tsx|py|pyc)$|(^|\/)(\.venv|experiments|\.git)(\/|$)/i.test(name));
  if (/\.(db|sqlite|sqlite3)$/i.test(name)) assert.equal(name,"resources/seed/investbox-seed.db");
  const bytes = readFileSync(file); assert.equal(bytes.includes(Buffer.from(token)),false);
  for (const spelling of [repo,repo.replaceAll("\\","/"),repo.replaceAll("\\","\\\\")]) assert.equal(bytes.includes(Buffer.from(spelling)),false,name);
}
const report = resume ? JSON.parse(readFileSync(join(isolation,"progress.json"),"utf8")) : {buildId:latest.buildId,isolation,steps:[],screening:[]};
const checkpoint = (step) => { report.steps.push(step); writeFileSync(join(isolation,"progress.json"),JSON.stringify(report,null,2)); console.log(JSON.stringify({step})); };
const port = 9339;
for (const p of [3000,4000,8000,port]) {
  try { await fetch(`http://localhost:${p}/health`,{signal:AbortSignal.timeout(500)}); throw new Error(`Port ${p} occupied`); }
  catch(error) { if(error.cause?.code !== "ECONNREFUSED") throw error; }
}
const baseEnv = {SystemRoot:process.env.SystemRoot,WINDIR:process.env.WINDIR,
  USERPROFILE:process.env.USERPROFILE,USERNAME:process.env.USERNAME,ComSpec:process.env.ComSpec,
  PATH:`${process.env.SystemRoot}\\System32;${process.env.SystemRoot}`,PROCESSOR_ARCHITECTURE:"AMD64",NUMBER_OF_PROCESSORS:"2",
  NODE_PATH:"Z:\\missing-node",PYTHONPATH:"Z:\\missing-python",PYTHONHOME:"Z:\\missing-python",npm_node_execpath:"Z:\\missing-node.exe",
  INVESTBOX_DB_PATH:"Z:\\forbidden-fallback.db",SQLITE_PATH:"Z:\\forbidden-fallback.db"};
let running;
async function launch(label) {
  const profile = join(isolation,label); mkdirSync(profile,{recursive:true});
  const env = {...baseEnv,LOCALAPPDATA:join(profile,"local"),APPDATA:join(profile,"roaming"),TEMP:profile,TMP:profile};
  const user = join(env.LOCALAPPDATA,"InvestBox");
  const child = spawn(exe,[`--remote-debugging-port=${port}`],{cwd:program,env,windowsHide:true,stdio:["ignore","pipe","pipe"]});
  child.stdout.resume(); child.stderr.resume();
  let exited = false; const exit = new Promise((resolve) => child.once("exit",(code)=>{exited=true;resolve(code);}));
  running={child,exit,user};
  async function targets(){ return (await fetch(`http://127.0.0.1:${port}/json/list`,{signal:AbortSignal.timeout(1000)})).json(); }
  async function connect(predicate) {
    let target;
    for(let n=0;n<700;n++) {
      if(exited) throw new Error("Application exited before acceptance completed");
      try { target=(await targets()).find(predicate); if(target) break; } catch { /* Owned endpoint starts asynchronously. */ }
      await delay(200);
    }
    assert.ok(target,"Application page unavailable");
    const socket=new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve,reject)=>{socket.addEventListener("open",resolve,{once:true});socket.addEventListener("error",reject,{once:true});});
    let seq=0;const pending=new Map();
    socket.addEventListener("message",(event)=>{const value=JSON.parse(event.data);pending.get(value.id)?.(value);});
    const call=(method,params={})=>new Promise((resolve,reject)=>{
      const id=++seq;const timer=setTimeout(()=>{pending.delete(id);reject(new Error("Local UI request timed out"));},25000);
      pending.set(id,(value)=>{clearTimeout(timer);pending.delete(id);if(value.error||value.result?.exceptionDetails)reject(new Error("Local UI operation failed"));else resolve(value.result);});
      socket.send(JSON.stringify({id,method,params}));
    });
    return {socket,call,evaluate:async(expression)=>(await call("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true})).result.value};
  }
  async function waitStep(page,step) {
    for(let n=0;n<900;n++){
      const state=await page.evaluate("window.investboxSetup.status()");
      if(state.step===step)return state;
      if(state.step==="error")throw new Error("Startup reported an error");
      await delay(200);
    }
    throw new Error("Setup did not finish within its bounded deadline");
  }
  return {child,user,env,exit,connect,waitStep};
}
async function close(session,page){
  await page.call("Browser.close").catch(()=>undefined); page.socket.close();
  assert.equal(await Promise.race([session.exit,delay(15000).then(()=>{throw new Error("Application did not close");})]),0);
  for(const p of [3000,4000,8000]) await assert.rejects(fetch(`http://localhost:${p}/health`,{signal:AbortSignal.timeout(800)}));
  running=undefined;
}
async function screen(condition){
  const start=Date.now();const response=await fetch("http://localhost:4000/screening/run",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({universe:"a_share",logic:"AND",conditions:[condition]}),signal:AbortSignal.timeout(15000)});
  const body=await response.json();assert.equal(response.status,200);assert.ok(Date.now()-start<15000);
  report.screening.push({condition,http:response.status,ms:Date.now()-start,matched:body.matched_count,missing:body.skipped_count,dates:[...new Set(body.matched_stocks.map((s)=>s.trade_date))]});
}
const timeout=setTimeout(()=>running?.child.kill(),360000);
try {
  let first, active, activeFile, activeHash;
  if(!resume) {
  first=await launch("normal");
  const wizard=await first.connect((entry)=>entry.url.endsWith("/setup.html"));
  await first.waitStep(wizard,"welcome");
  assert.equal(existsSync(join(first.user,"settings.json")),false);
  await wizard.evaluate("document.getElementById('start').click()");
  await first.waitStep(wizard,"token");
  const original=JSON.parse(readFileSync(join(first.user,"update-data/active.json"),"utf8"));
  report.initialDate=original.latest_trade_date;
  assert.equal(hash(seed),seedHash);
  for(const url of ["http://localhost:8000/health","http://localhost:4000/health","http://localhost:3000/screening"]) assert.equal((await fetch(url)).status,200);
  // Credential appears only in this local runtime message, never in diagnostics/files/args/env.
  await wizard.evaluate(`(()=>{document.getElementById('token').value=${JSON.stringify(token)};document.getElementById('save').click();return true})()`);
  const ready=await first.waitStep(wizard,"ready");assert.equal(ready.failed,false);
  assert.equal(await wizard.evaluate("document.getElementById('token').value"),"");
  assert.equal((await wizard.evaluate("document.body.innerText")).includes(token),false);
  assert.equal(readFileSync(join(first.user,"credentials/tushare.dpapi")).includes(Buffer.from(token)),false);
  await wizard.evaluate("document.getElementById('finish').click()"); wizard.socket.close();
  const page=await first.connect((entry)=>entry.url==="http://localhost:3000/screening");
  assert.equal(await page.evaluate("typeof window.investboxSetup"),"undefined");
  const status=await(await fetch("http://localhost:4000/data/status")).json();
  assert.equal(status.is_ready,true);assert.equal(status.counts.daily_basic,0);
  assert.ok(status.database_path.toLowerCase().startsWith(first.user.toLowerCase()));
  for(const condition of [{field:"ma20",operator:">",value:{field_ref:"ma60"}},
    {field:"ma5",operator:"crosses_above",value:{field_ref:"ma20"}},
    {field:"macd_signal",operator:"=",value:"golden_cross"}]) await screen(condition);
  const panel=await first.connect((entry)=>entry.url.endsWith("/updates.html"));
  assert.equal((await panel.evaluate("window.investboxUpdates.testToken()")).message,"Token 可用。");
  const beforePointer=readFileSync(join(first.user,"update-data/active.json"));
  active=JSON.parse(beforePointer);activeFile=join(first.user,"update-data/versions",active.file);activeHash=hash(activeFile);
  // Simulate Windows file occupancy; only the private update lock is held, queries remain usable.
  const lockPath=join(first.user,"update-data/update.lock");
  const lock=spawn(ps,["-NoProfile","-NonInteractive","-Command",`$f=[IO.File]::Open(${quote(lockPath)},'Open','ReadWrite','None');[Console]::WriteLine('LOCKED');[Console]::In.ReadLine() | Out-Null;$f.Dispose()`],{windowsHide:true,stdio:["pipe","pipe","ignore"]});
  try {
    await new Promise((resolve,reject)=>{lock.stdout.once("data",(data)=>String(data).includes("LOCKED")?resolve():reject(new Error("Lock not acquired")));lock.once("exit",()=>reject(new Error("Lock helper exited")));});
    await panel.evaluate("window.investboxUpdates.check()");
    let snapshot;
    for(let n=0;n<200;n++){snapshot=await panel.evaluate("window.investboxUpdates.status()");if(snapshot.status.phase==="failed")break;await delay(100);}
    assert.equal(snapshot.status.phase,"failed");
    assert.equal(hash(activeFile),activeHash);assert.equal(readFileSync(join(first.user,"update-data/active.json")).equals(beforePointer),true);
    await screen({field:"ma20",operator:">",value:5});
    checkpoint("failed_update_keeps_old_screening");
  } finally { lock.stdin.end(); await new Promise((resolve)=>lock.once("exit",resolve)); }
  panel.socket.close();await close(first,page);
  const savedSeed=assertOwned(seed+".saved");renameSync(assertOwned(seed),savedSeed);
  // Existing user must launch with no seed and without asking for a Token again.
  const second=await launch("normal");const secondPage=await second.connect((entry)=>entry.url==="http://localhost:3000/screening");
  assert.equal(readFileSync(join(first.user,"update-data/active.json")).equals(beforePointer),true);
  assert.equal(hash(activeFile),activeHash);
  await close(second,secondPage);renameSync(savedSeed,assertOwned(seed));
  checkpoint("first_run_auto_seed_token_update");checkpoint("second_run_no_seed_no_token_prompt");checkpoint("user_version_not_overwritten");
  // Fresh user: missing/corrupt seed reports an error and creates no empty user DB.
  for(const mode of ["missing","corrupt"]){
    renameSync(assertOwned(seed),savedSeed);if(mode==="corrupt")writeFileSync(assertOwned(seed),"broken seed",{flag:"wx"});
    const session=await launch(mode);const view=await session.connect((entry)=>entry.url.endsWith("/setup.html"));
    await session.waitStep(view,"welcome");await view.evaluate("document.getElementById('start').click()");
    let state;for(let n=0;n<150;n++){state=await view.evaluate("window.investboxSetup.status()");if(state.step==="error")break;await delay(100);}
    assert.equal(state.step,"error");assert.match(state.message,/初始数据/);
    const versions=join(session.user,"update-data/versions");
    assert.equal(existsSync(versions) ? files(versions).filter((file)=>file.endsWith(".db")).length : 0,0);
    await close(session,view);if(mode==="corrupt")unlinkSync(assertOwned(seed));renameSync(savedSeed,assertOwned(seed));
    checkpoint(`${mode}_seed_error_no_empty_database`);
  }
  } else {
    for(const step of ["failed_update_keeps_old_screening","first_run_auto_seed_token_update","second_run_no_seed_no_token_prompt","missing_seed_error_no_empty_database","corrupt_seed_error_no_empty_database"]) assert.ok(report.steps.includes(step));
    first=await launch("normal");const page=await first.connect((entry)=>entry.url==="http://localhost:3000/screening");await close(first,page);
    active=JSON.parse(readFileSync(join(first.user,"update-data/active.json"),"utf8"));activeFile=join(first.user,"update-data/versions",active.file);activeHash=hash(activeFile);
    report.initialDate=JSON.parse(readFileSync(join(program,"resources/seed/manifest.json"),"utf8")).latest_trade_date;
  }
  if(!process.argv.includes("--token-failure-only")) {
  // Corrupt user version is preserved, never repaired by silently importing seed.
  // Hide the valid rollback journal for this one case; otherwise recovery to its previous
  // verified version is the correct behavior, not an error or a seed replacement.
  const journalPath=assertOwned(join(first.user,"update-data/switch.json"));
  const journalCopy=assertOwned(journalPath+".saved");
  if(existsSync(journalPath))renameSync(journalPath,journalCopy);
  const protectedCopy=assertOwned(activeFile+".saved");copyFileSync(activeFile,protectedCopy);
  writeFileSync(assertOwned(activeFile),"broken user data");
  const corrupt=await launch("normal");const errorView=await corrupt.connect((entry)=>entry.url.endsWith("/setup.html"));
  let state;for(let n=0;n<150;n++){state=await errorView.evaluate("window.investboxSetup.status()");if(state.step==="error")break;await delay(100);}
  assert.equal(state.step,"error");assert.equal(readFileSync(activeFile,"utf8"),"broken user data");
  await close(corrupt,errorView);copyFileSync(protectedCopy,assertOwned(activeFile));
  if(existsSync(journalCopy))renameSync(journalCopy,journalPath);
  // A crash during pointer activation is recovered before services and without consulting seed.
  const candidate={file:randomUUID().replaceAll("-","")+".db",sha256:"0".repeat(64),latest_trade_date:active.latest_trade_date};
  writeFileSync(assertOwned(join(first.user,"update-data/switch.json")),JSON.stringify({phase:"activating",ticket:"acceptance",previous:active,candidate}));
  writeFileSync(assertOwned(join(first.user,"update-data/active.json")),JSON.stringify(candidate));
  const recovery=await launch("normal");const recoveryPage=await recovery.connect((entry)=>entry.url==="http://localhost:3000/screening");
  assert.equal(JSON.parse(readFileSync(join(first.user,"update-data/active.json"),"utf8")).file,active.file);
  assert.equal(hash(activeFile),activeHash);await close(recovery,recoveryPage);
  checkpoint("corrupt_user_preserved");checkpoint("activation_interruption_recovered");checkpoint("all_owned_services_cleaned");
  }
  // An invalid test credential must never be reported as a successful update. The same
  // startup fallback permits browsing local data on source/network failures.
  const offline=await launch("token-failure");const tokenView=await offline.connect((entry)=>entry.url.endsWith("/setup.html"));
  await offline.waitStep(tokenView,"welcome");await tokenView.evaluate("document.getElementById('start').click()");
  await offline.waitStep(tokenView,"token");
  await tokenView.evaluate("document.getElementById('token').value='InvalidAcceptanceCredentialOnly123456';document.getElementById('test').click()");
  let feedback;
  for(let n=0;n<400;n++){feedback=await tokenView.evaluate("document.getElementById('feedback').textContent");if(feedback)break;await delay(100);}
  assert.equal(feedback,"Token 无效或当前无法访问行情服务。");
  await tokenView.evaluate("document.getElementById('save').click()");
  const offlineReady=await offline.waitStep(tokenView,"ready");assert.equal(offlineReady.failed,true);
  await tokenView.evaluate("document.getElementById('finish').click()");tokenView.socket.close();
  const offlinePage=await offline.connect((entry)=>entry.url==="http://localhost:3000/screening");
  const offlineData=await(await fetch("http://localhost:4000/data/status")).json();assert.equal(offlineData.is_ready,true);
  assert.equal(offlineData.latest_trade_date,JSON.parse(readFileSync(join(program,"resources/seed/manifest.json"),"utf8")).latest_trade_date);
  await close(offline,offlinePage);checkpoint("token_test_failure_is_explicit");checkpoint("startup_update_failure_allows_local_screening_page");
  verifyProgram();
  for(const file of files(join(isolation,"normal"))) if(!file.endsWith("tushare.dpapi")) assert.equal(readFileSync(file).includes(Buffer.from(token)),false);
  report.latestDate=active.latest_trade_date;
  report.verified=true;report.externalMachineAcceptance="pending";
  writeFileSync(join(isolation,"verification.json"),JSON.stringify(report,null,2));console.log(JSON.stringify(report));
} finally { clearTimeout(timeout);if(running){running.child.kill();await running.exit;} }
