import assert from "node:assert/strict";
import { test } from "node:test";
import { preflightCredential } from "./credential-preflight.js";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { runUpdateWorker } from "./update-worker.js";
import { productionEnvironment } from "./portable.js";

test("preflight passes a synthetic credential only to the stdin launcher", async () => {
  let calls = 0;
  assert.deepEqual(await preflightCredential({readForWorker:()=>"SyntheticPreflightOnly2026"}, async value=>{
    calls++; assert.equal(value,"SyntheticPreflightOnly2026"); return {state:"CREDENTIAL_OK"};
  }), {state:"CREDENTIAL_OK"});
  assert.equal(calls,1);
});
for (const state of ["CONFIG_NOT_FOUND", "DPAPI_DECRYPT_FAILED", "CREDENTIAL_FORMAT_INVALID", "CREDENTIAL_READ_FAILED"]) {
  test(`preflight ${state} never starts the worker`, async()=>{
    assert.deepEqual(await preflightCredential({readForWorker:()=>{throw Error(state);}},async()=>{assert.fail("Worker must not run");}),{state});
  });
}
test("worker crash and malformed response are fixed and redact raw errors",async()=>{
  const vault={readForWorker:()=>"SyntheticPreflightOnly2026"};
  assert.deepEqual(await preflightCredential(vault,async()=>{throw Error("private-path and SyntheticPreflightOnly2026");}),{state:"CREDENTIAL_WORKER_FAILED"});
  assert.deepEqual(await preflightCredential(vault,async()=>({state:"private-path and SyntheticPreflightOnly2026"})),{state:"CREDENTIAL_WORKER_FAILED"});
});

const repo = fileURLToPath(new URL("../../../", import.meta.url));
const python = join(repo, ".venv-py313/Scripts/python.exe");
test("a real worker exiting without a result is sanitized", {skip:process.platform!=="win32" || !existsSync(python)}, async()=>{
  const work = mkdtempSync(join(tmpdir(),"investbox-preflight-crash-"));
  const log = join(work,"result.jsonl");
  const result = await preflightCredential({readForWorker:()=>"SyntheticPreflightOnly2026"},stdinData=>runUpdateWorker(join(repo,"apps/desktop"),{
    executable:python,args:["-I","-B","-c","import sys; sys.stdin.buffer.read(513); sys.exit(7)"],
    cwd:work,log,stdinData,cleanEnv:true,env:productionEnvironment(work),
  },AbortSignal.timeout(10000)));
  assert.deepEqual(result,{state:"CREDENTIAL_WORKER_FAILED"});
  if(existsSync(log)) assert.equal(readFileSync(log,"utf8").includes("SyntheticPreflightOnly2026"),false);
});
