// Private candidate acceptance: no credentials or developer/user database access.
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, readdirSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve, dirname } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const zip=resolve(process.argv[2]);
const resume=process.argv.find(value=>value.startsWith("--resume="))?.slice(9);
const startupOnly=process.argv.includes("--startup-only");
const testBase=resume ? undefined : mkdtempSync(join(tmpdir(),"InvestBox-private-candidate-"));
const isolation=resume ? resolve(resume) : process.argv.includes("--unicode-path") ? join(testBase,"中文 空格 (2)") : testBase;
mkdirSync(isolation,{recursive:true});
if(resume){assert.equal(dirname(isolation).toLowerCase(),resolve(tmpdir()).toLowerCase());assert.ok(isolation.split(/[\\/]/).at(-1).startsWith("InvestBox-private-candidate-"));}
const windows=process.env.SystemRoot || "C:\\Windows", ps=join(windows,"System32/WindowsPowerShell/v1.0/powershell.exe");
const quote=value=>"'"+value.replaceAll("'","''")+"'";
if(!resume)execFileSync(ps,["-NoProfile","-NonInteractive","-Command",`Expand-Archive -LiteralPath ${quote(zip)} -DestinationPath ${quote(isolation)}`],{windowsHide:true,timeout:180000});
const program=join(isolation,"InvestBox-win32-x64"), exe=join(program,"InvestBox.exe");
const manifest=JSON.parse(readFileSync(join(program,"manifest.json"),"utf8"));
assert.equal(manifest.privateTest,true);assert.equal(manifest.offline,true);
const user=join(isolation,`InvestBox-TestData-${manifest.buildId}`);
const decoy=join(isolation,"daily-decoy"), daily=join(decoy,"Local/InvestBox");
mkdirSync(join(daily,"credentials"),{recursive:true});mkdirSync(join(decoy,"Roaming"),{recursive:true});mkdirSync(join(isolation,"temp"),{recursive:true});
const decoyFiles={"settings.json":JSON.stringify({databasePath:"Z:\\FORBIDDEN-DAILY-DATABASE.db"}),"credentials/tushare.dpapi":"SYNTHETIC-NONCREDENTIAL-SENTINEL"};
for(const [name,content] of Object.entries(decoyFiles))writeFileSync(join(daily,name),content);
const hash=file=>createHash("sha256").update(readFileSync(file)).digest("hex");
const verifyResources=()=>{for(const item of manifest.files)assert.equal(hash(join(program,item.path)),item.sha256,item.path);};
verifyResources();assert.equal(hash(join(program,"resources/history-upgrade/history.db")),"df81ac172d244cd301e942125a2e811c58b559c7358f2363cb7ffd28b9d689fa");
const previous=resume ? JSON.parse(readFileSync(join(isolation,"PRIVATE-ACCEPTANCE.json"),"utf8")) : undefined;
if(previous){assert.equal(previous.buildId,manifest.buildId);writeFileSync(join(isolation,`PRIVATE-ACCEPTANCE-previous-${Date.now()}.json`),JSON.stringify(previous,null,2));}
const report={isolation,program,user,buildId:manifest.buildId,screenings:[],setupSteps:previous?.setupSteps??[],resumedHarness:!!resume,externalRendererRequests:[]};
const save=()=>writeFileSync(join(isolation,"PRIVATE-ACCEPTANCE.json"),JSON.stringify(report,null,2));
const port=9341;
for(const p of [3000,4000,8000,port]){
  try {await fetch(`http://127.0.0.1:${p}/health`,{signal:AbortSignal.timeout(1000)});throw new Error(`Port ${p} occupied; preserved`);}
  catch(error){if(error.cause?.code!=="ECONNREFUSED")throw error;}
}
const env={SystemRoot:windows,WINDIR:windows,ComSpec:join(windows,"System32/cmd.exe"),PATH:`${windows}\\System32;${windows}`,
  APPDATA:join(decoy,"Roaming"),LOCALAPPDATA:join(decoy,"Local"),USERPROFILE:decoy,TEMP:join(isolation,"temp"),TMP:join(isolation,"temp"),
  NUMBER_OF_PROCESSORS:"2",PROCESSOR_ARCHITECTURE:"AMD64",NODE_PATH:"Z:\\missing-node",PYTHONPATH:"Z:\\missing-python",PYTHONHOME:"Z:\\missing-python",
  SQLITE_PATH:"Z:\\FORBIDDEN-FALLBACK.db",INVESTBOX_DB_PATH:"Z:\\FORBIDDEN-FALLBACK.db",npm_node_execpath:"Z:\\missing-node.exe"};
let running,page;
async function connect(updatePanel=false){
  let target;
  for(let n=0;n<180;n++){
    if(running.exited)throw new Error("Application exited before UI startup");
    try {target=(await(await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(x=>x.type==="page"&&(updatePanel ? x.url.includes("updates.html") : !x.url.includes("updates.html")));if(target)break;}catch{/* Starting own endpoint. */}
    await delay(200);
  }
  assert.ok(target,"No packaged page");
  const socket=new WebSocket(target.webSocketDebuggerUrl);await new Promise((r,j)=>{socket.addEventListener("open",r,{once:true});socket.addEventListener("error",j,{once:true});});
  let sequence=0;const pending=new Map();
  socket.addEventListener("message",event=>{
    const value=JSON.parse(event.data);if(value.id)pending.get(value.id)?.(value);
    if(value.method==="Network.requestWillBeSent"&&/^https?:/.test(value.params.request.url)){
      const host=new URL(value.params.request.url).hostname;
      if(!["localhost","127.0.0.1","[::1]"].includes(host)){report.externalRendererRequests.push(host);save();}
    }
  });
  const call=(method,params={})=>new Promise((r,j)=>{const id=++sequence;const timer=setTimeout(()=>{pending.delete(id);j(new Error("CDP operation timeout"));},30000);pending.set(id,value=>{clearTimeout(timer);pending.delete(id);if(value.error||value.result?.exceptionDetails)j(new Error(JSON.stringify(value.error||value.result.exceptionDetails)));else r(value.result);});socket.send(JSON.stringify({id,method,params}));});
  await call("Network.enable");
  return {socket,call,eval:async expression=>(await call("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true,userGesture:true})).result.value};
}
async function launch(first){
  const child=spawn(exe,[`--remote-debugging-port=${port}`,`--user-data-dir=${daily}`,"--disable-gpu"],{cwd:program,env,windowsHide:true,stdio:["ignore","pipe","pipe"]});
  let stderr="";child.stdout.resume();child.stderr.on("data",b=>{stderr=(stderr+b).slice(-4000);});
  const state={child,exited:false,exit:new Promise(r=>child.once("exit",code=>{state.exited=true;r(code);})),stderr:()=>stderr};running=state;
  page=await connect();
  if(first){
    for(let n=0;n<1200;n++){
      const value=await page.eval("window.investboxSetup?.status()");
      if(value){if(report.setupSteps.at(-1)!==value.step){report.setupSteps.push(value.step);save();console.log('SETUP',value.step);}
        assert.notEqual(value.step,"token","Private build must never request a Token");assert.notEqual(value.step,"error",value.message);
        if(value.step==="welcome")await page.eval("window.investboxSetup.start()");
        if(value.step==="ready"){assert.equal(value.failed,false,value.message);await page.eval("window.investboxSetup.finish()");break;}}
      await delay(250);
    }
  }
  for(let n=0;n<1200;n++){if(running.exited)throw new Error("Packaged app exited: "+running.stderr());if(await page.eval("location.pathname==='/screening' && !!document.querySelector('[aria-label=\"条件 1 字段\"]')"))return;await delay(250);}
  throw new Error("Packaged screening startup timed out");
}
async function close(){
  await page.call("Browser.close").catch(()=>undefined);page.socket.close();
  const code=await Promise.race([running.exit,delay(20000).then(()=>{throw new Error("App did not cleanly exit");})]);assert.equal(code,0);
  for(const p of [3000,4000,8000]){
    for(let n=0;n<30;n++){try{await fetch(`http://127.0.0.1:${p}/health`,{signal:AbortSignal.timeout(500)});await delay(100);}catch(error){assert.equal(error.cause?.code,"ECONNREFUSED");break;}}
  }
  running=undefined;
}
async function set(label,value){
  await page.eval(`(()=>{const e=document.querySelector('[aria-label='+JSON.stringify(${JSON.stringify(label)})+']');if(!e)throw Error('Missing control');const prototype=e.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(prototype,'value').set.call(e,${JSON.stringify(value)});e.dispatchEvent(new Event(e.tagName==='SELECT'?'change':'input',{bubbles:true}));})()`);await delay(80);
}
async function run(label){
  const index=await page.eval("window.__privateRuns.length");
  await page.eval("document.querySelector('[data-testid=\"screening-run-drafts\"]').click()");
  for(let n=0;n<1400;n++){const data=await page.eval(`window.__privateRuns[${index}]`);if(data){assert.equal(data.http,200,label+': '+JSON.stringify(data));report.screenings.push({label,...data});save();console.log('SCREENING',label,data.elapsed_ms,data.matched,data.missing);await delay(700);return data;}await delay(100);}
  throw new Error(label+" no submitted/result request");
}
async function boards(names){
  await page.eval(`(()=>{const group=document.querySelector('[aria-label="市场板块"]');for(const b of group.querySelectorAll('[aria-pressed]')){const yes=${JSON.stringify(names)}.some(name=>b.textContent.trim().startsWith(name));if((b.getAttribute('aria-pressed')==='true')!==yes)b.click();}})()`);await delay(150);
}
try{
  save();await launch(!resume);report.firstStartup=true;
  report.health={};
  for(const [name,url] of Object.entries({analysis:"http://127.0.0.1:8000/health",api:"http://127.0.0.1:4000/health",web:"http://127.0.0.1:3000/screening"})){
    const response=await fetch(url,{signal:AbortSignal.timeout(10000)});assert.equal(response.status,200,name);report.health[name]=response.status;
  }
  for(const [name,content] of Object.entries(decoyFiles))assert.equal(readFileSync(join(daily,name),"utf8"),content);
  assert.ok(existsSync(join(user,"update-data/active.json")));assert.equal(existsSync(join(user,"credentials")),false);
  const status=await(await fetch("http://localhost:4000/data/status")).json();assert.ok(resolve(status.database_path).startsWith(resolve(user)+"\\"));report.databasePath=status.database_path;
  const identityScript = `$ErrorActionPreference='Stop'; $listeners=@(Get-NetTCPConnection -State Listen -LocalPort 8000); if($listeners.Count -eq 0){throw 'No listener'}; foreach($listener in $listeners){$p=Get-CimInstance Win32_Process -Filter (\"ProcessId=\"+$listener.OwningProcess); if($p.ExecutablePath -ne ${quote(join(program,"resources/runtime/analysis/InvestBox.Analysis.exe"))} -or -not $p.CommandLine.Contains(${quote(status.database_path)})){throw 'Analysis is not owned by this isolated package'}}; 'OWNED'`;
  assert.match(execFileSync(ps,["-NoProfile","-NonInteractive","-Command",identityScript],{encoding:"utf8",windowsHide:true}),/OWNED/);report.analysisIdentityConfirmed=true;
  const active=JSON.parse(readFileSync(join(user,"update-data/active.json"),"utf8"));assert.ok(active.history_upgrades);report.latest=active.latest_trade_date;assert.equal(report.latest,"2026-10-16");
  const panel=await connect(true);
  const offline=await panel.eval("window.investboxUpdates.status()");assert.equal(offline.offline,true);assert.equal(offline.tokenConfigured,false);
  for(let n=0;n<50;n++){if(await panel.eval("!!document.getElementById('token')?.disabled"))break;await delay(100);}
  assert.equal(await panel.eval("['token','save','test','clear'].every(id=>document.getElementById(id).disabled)"),true);
  assert.match((await panel.eval("window.investboxUpdates.saveToken('BLOCKED_TEST_INPUT')")).message,/不保存/);
  assert.match((await panel.eval("window.investboxUpdates.testToken()")).message,/不连接/);
  await panel.eval("window.investboxUpdates.check()");
  for(let n=0;n<100;n++){const state=await panel.eval("window.investboxUpdates.status()");if(!state.status.busy){assert.equal(state.status.phase,"disabled");break;}await delay(100);}
  report.offlineTokenAndUpdateBlocked=true;panel.socket.close();
  await page.eval(`window.__privateRuns=[];const originalFetch=window.fetch;window.fetch=async(...args)=>{const isRun=String(args[0]).endsWith('/screening/run'),start=performance.now();const response=await originalFetch(...args);if(isRun){const body=await response.clone().json();window.__privateRuns.push({http:response.status,elapsed_ms:performance.now()-start,request:JSON.parse(args[1].body),matched:body.matched_count,missing:body.skipped_count,returned:body.returned_count,truncated:body.truncated,stock407Matched:body.matched_stocks?.some(s=>s.symbol==='000407'),resultSymbols:body.matched_stocks?.map(s=>s.symbol),tradeDates:[...new Set(body.matched_stocks?.map(s=>s.trade_date))].sort(),normalized_rule:body.normalized_rule});}return response;};`);
  if(startupOnly){
    await boards(["主板","科创板","创业板","北交所"]);await set("条件 1 字段","ma20");await set("条件 1 数值","0");
    const simple=await run("中文路径启动后 MA20 > 0");assert.ok(simple.matched>0);report.unicodePathStartup=true;
  } else {
  const options=await page.eval("[...document.querySelector('[aria-label=\"条件 1 字段\"]').options].map(o=>o.value)");
  for(const name of ['ma120','macd_signal','nxx_decision','close','expma12'])assert.ok(options.includes(name));assert.ok(!options.includes('pe'));
  report.boardSelections=[];
  for(const names of [["主板"],["科创板"],["主板","科创板"],["科创板","创业板","北交所"],["主板","科创板","创业板","北交所"],["主板","创业板","北交所"]]){
    await boards(names);
    const selected=await page.eval("[...document.querySelector('[aria-label=\"市场板块\"]').querySelectorAll('[aria-pressed=true]')].map(b=>b.textContent.trim().replace(/\\s*[✓✔].*$/,''))");
    assert.deepEqual(selected,names);report.boardSelections.push({requested:names,selected});save();
  }
  await boards([]);assert.equal(await page.eval("document.querySelector('[data-testid=\"screening-run-drafts\"]').disabled"),true);report.emptyBoardsRejected=true;
  await boards(["主板","科创板"]);await set("条件 1 字段","ma120");await set("条件 1 比较对象类型","field");await set("条件 1 比较对象","ma60");
  const comparison=await run("主板+科创板 AND MA120 > MA60");assert.ok(comparison.matched>0);
  const codes=await page.eval("[...document.querySelectorAll('[data-testid=\"screening-result-table\"] tbody tr')].map(tr=>[...tr.cells[0].querySelectorAll('span')].map(e=>e.textContent.trim()).find(t=>/^\\d{6}\\.(SH|SZ|BJ)$/.test(t)).slice(0,6))");
  assert.ok(codes.length&&codes.some(code=>code.startsWith('0')));
  await page.eval("document.querySelector('[data-testid=\"screening-copy-codes\"]').click()");await delay(400);
  const clipboard=execFileSync(ps,["-NoProfile","-NonInteractive","-Command","Get-Clipboard -Raw"],{encoding:"utf8",windowsHide:true}).trim();assert.deepEqual(clipboard.split(/\r?\n/),codes);assert.ok(codes.every(code=>/^\d{6}$/.test(code)));report.clipboard={count:codes.length,order:true,leadingZero:true};
  await boards(["主板","科创板","创业板","北交所"]);
  await set("条件 1 字段","ma5");await set("条件 1 比较符","crosses_above");await set("条件 1 比较对象","ma120");await set("条件 1 最近有效交易日数","7");
  const ma=await run("MA5 最近7个有效交易日上穿 MA120");assert.equal(ma.request.conditions[0].lookback_days,7);
  await set("条件 1 最近有效交易日数","0");assert.equal(await page.eval("document.querySelector('[data-testid=\"screening-run-drafts\"]').disabled"),true);report.invalidWindowRejected=true;
  await set("条件 1 字段","nxx_decision");await set("条件 1 最近有效交易日数","10");const nxx=await run("NXX 决策线上穿牛熊线 最近10日");assert.equal(nxx.truncated,false);assert.equal(nxx.stock407Matched,false);
  for(let n=0;n<4;n++){await page.eval("[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='+ 添加条件').click()");await delay(100);}
  await set("条件 2 字段","ma120");await set("条件 2 比较对象类型","field");await set("条件 2 比较对象","ma60");
  await set("条件 3 字段","macd_dif");await set("条件 3 数值","-100");
  await set("条件 4 字段","close");await set("条件 4 比较符","crosses_above");await set("条件 4 比较对象","bbi");await set("条件 4 最近有效交易日数","5");
  await set("条件 5 字段","expma12");await set("条件 5 最近有效交易日数","5");
  const mixed=await run("NXX + MA120 + MACD + BBI + EXPMA");assert.equal(mixed.matched,2);assert.equal(mixed.missing,78);
  for(let n=5;n>=2;n--){await page.eval(`document.querySelector('[aria-label="删除条件 ${n}"]').click()`);await delay(100);}
  await set("条件 1 字段","close");await set("条件 1 比较符","crosses_above");await set("条件 1 比较对象","bbi");await set("条件 1 最近有效交易日数","5");await run("股价 最近5日上穿 BBI");
  await set("条件 1 字段","expma12");await set("条件 1 最近有效交易日数","5");await run("EXPMA12 最近5日上穿 EXPMA50");
  await set("条件 1 字段","macd_signal");await set("条件 1 MACD 事件","golden_cross");await run("MACD 金叉");
  const expectedCounts=[[3126,78],[389,86],[201,69],[2,78],[1200,17],[224,38],[62,19]];
  for(let n=0;n<expectedCounts.length;n++)assert.deepEqual([report.screenings[n].matched,report.screenings[n].missing],expectedCounts[n],report.screenings[n].label);
  await set("条件 1 字段","ma20");await set("条件 1 数值","999999999");const empty=await run("空结果剪贴板保护");assert.equal(empty.matched,0);assert.equal(await page.eval("document.querySelector('[data-testid=\"screening-copy-codes\"]').disabled"),true);assert.equal(execFileSync(ps,["-NoProfile","-NonInteractive","-Command","Get-Clipboard -Raw"],{encoding:"utf8",windowsHide:true}).trim(),clipboard);report.emptyClipboardPreserved=true;
  }
  const versionCount=readdirSync(join(user,"update-data/versions")).filter(name=>name.endsWith('.db')).length;const beforeHash=hash(status.database_path);
  await close();report.firstExitClean=true;await launch(false);assert.equal(hash(status.database_path),beforeHash);assert.equal(readdirSync(join(user,"update-data/versions")).filter(name=>name.endsWith('.db')).length,versionCount);report.secondStartupPreserved=true;
  await close();report.secondExitClean=true;
  for(const [name,content] of Object.entries(decoyFiles))assert.equal(readFileSync(join(daily,name),"utf8"),content);
  assert.equal(existsSync(join(user,"credentials")),false);verifyResources();assert.deepEqual(report.externalRendererRequests,[]);report.resourcesUnchanged=true;report.dailyDecoyUnchanged=true;report.noCredentials=true;
  const apiLogs=readdirSync(join(user,"logs")).map(name=>join(user,"logs",name,"api.log")).filter(existsSync).map(file=>readFileSync(file,"utf8")).join("\n");assert.match(apiLogs,/timeoutMs:\s*120000/);report.privateDiagnosticBudgetMs=120000;
  const analysisLogs=readdirSync(join(user,"logs")).flatMap(name=>{const dir=join(user,"logs",name);return readdirSync(dir).filter(file=>/^analysis(?:-\d+)?\.log$/.test(file)).map(file=>join(dir,file));}).map(file=>readFileSync(file,"utf8")).join("\n");
  report.analysisTimings=analysisLogs.split(/\r?\n/).filter(line=>line.startsWith('{"event": "private_screening_timing"')).map(line=>JSON.parse(line));
  assert.equal(report.analysisTimings.length,report.screenings.length);assert.ok(report.analysisTimings.every(t=>t.http_status===200&&t.analysis_ms>=t.quote_load_ms&&t.quote_load_ms>=t.database_read_ms));
  for(let n=0;n<report.screenings.length;n++)Object.assign(report.screenings[n],report.analysisTimings[n]);
  report.passed=true;save();console.log(JSON.stringify({passed:true,isolation,user,screenings:report.screenings.length,clipboard:report.clipboard}));
}catch(error){report.error=String(error.stack||error);save();console.error(report.error);if(running){try{await close();}catch{running?.child.kill();}}process.exitCode=1;}
