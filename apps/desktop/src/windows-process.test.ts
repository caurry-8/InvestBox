import assert from "node:assert/strict";
import { test } from "node:test";
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve, join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { startWindowsJob } from "./windows-process.js";

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const temp = mkdtempSync(join(tmpdir(), "investbox-desktop-tests-"));
// Synthetic processes only; no application services/database/synchronization.
const code = `const {spawn}=require('node:child_process');const http=require('node:http'); const child=spawn(process.execPath,['-e',"require('node:http').createServer((q,s)=>s.end('child')).listen(0,'127.0.0.1',function(){console.log('CHILD '+this.address().port)})"],{stdio:['ignore','inherit','inherit']}); http.createServer((q,s)=>s.end('parent')).listen(0,'127.0.0.1',function(){console.log('PARENT '+this.address().port)});`;

async function ports(log: string) {
  for (let i = 0; i < 100; i++) {
    try {
      const text = readFileSync(log, "utf8");
      const found = [...text.matchAll(/(?:PARENT|CHILD) (\d+)/g)].map((match) => Number(match[1]));
      if (found.length === 2) return found;
    } catch { /* Native log file is still being created. */ }
    await delay(100);
  }
  throw new Error("Synthetic process did not listen");
}
async function assertClosed(values: number[]) {
  for (const port of values) {
    for (let i = 0; i < 60; i++) {
      try { await fetch(`http://127.0.0.1:${port}`, { signal: AbortSignal.timeout(400) }); await delay(100); }
      catch { break; }
    }
    await assert.rejects(fetch(`http://127.0.0.1:${port}`, { signal: AbortSignal.timeout(500) }));
  }
}

test("Windows Job kills only its service and descendant on normal close, including paths with spaces", { skip: process.platform !== "win32" }, async () => {
  const log = join(temp, "space 中文 output.log");
  const process = await startWindowsJob(desktopRoot, { executable: globalThis.process.execPath, args: ["-e", code], cwd: desktopRoot, log });
  try {
    const values = await ports(log);
    for (const port of values) assert.equal((await fetch(`http://127.0.0.1:${port}`)).status, 200);
    await process.stop();
    await assertClosed(values);
  } finally { await process.stop(); }
});

test("owner crash closes supervisor stdin and kills entire owned Job", { skip: process.platform !== "win32" }, async () => {
  const log = join(temp, "owner-crash.log");
  const module = fileURLToPath(new URL("./windows-process.ts", import.meta.url));
  const script = `import {startWindowsJob} from ${JSON.stringify(new URL(`file:///${module.replaceAll("\\", "/")}`).href)}; await startWindowsJob(${JSON.stringify(desktopRoot)},${JSON.stringify({ executable: process.execPath, args: ["-e", code], cwd: desktopRoot, log })});`;
  const owner = spawn(process.execPath, ["--import", "tsx", "--input-type=module", "-e", script], { cwd: desktopRoot, windowsHide: true, stdio: "ignore" });
  try {
    const values = await ports(log);
    owner.kill();
    await assertClosed(values);
  } finally { owner.kill(); }
});

test("finite update worker exit is observable while owner stdin remains open", { skip: process.platform !== "win32" }, async () => {
  const log = join(temp, "finite-worker.log");
  const worker = await startWindowsJob(desktopRoot, { executable: process.execPath, args: ["-e", "console.log('worker-done')"], cwd: desktopRoot, log });
  try {
    for (let n = 0; n < 50 && worker.isAlive(); n++) await delay(100);
    assert.equal(worker.isAlive(), false);
    assert.match(readFileSync(log, "utf8"), /worker-done/);
  } finally { await worker.stop(); }
});

test("bounded secret reaches worker by anonymous stdin only and EOF is delivered", { skip: process.platform !== "win32" }, async () => {
  const log = join(temp, "stdin-worker.log");
  const secret = "syntheticTokenForTransportTest";
  const worker = await startWindowsJob(desktopRoot, { executable: process.execPath,
    args: ["-e", "let b='';process.stdin.on('data',s=>b+=s);process.stdin.on('end',()=>console.log('STDIN_BYTES '+Buffer.byteLength(b)))"],
    cwd: desktopRoot, log, stdinData: secret });
  try {
    for (let n = 0; n < 100 && worker.isAlive(); n++) await delay(100);
    assert.equal(worker.isAlive(), false);
    const output = readFileSync(log, "utf8");
    assert.match(output, new RegExp(`STDIN_BYTES ${secret.length}`));
    assert.equal(output.includes(secret), false);
  } finally { await worker.stop(); }
});
