// Explicit real-environment verification. Starts an API to stand in for an existing dev service.
// Requires all three ports to be free initially; cleans up only its own test API at the end.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve, dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { startWindowsJob } from "./windows-process.js";
import { probeService, type Service } from "./service-manager.js";

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const root = resolve(desktopRoot, "../..");
const services: Service[] = [
  { name: "Analysis", identity: "analysis", port: 8000, url: "http://localhost:8000/health", timeoutMs: 30000 },
  { name: "API", identity: "api", port: 4000, url: "http://localhost:4000/health", timeoutMs: 30000 },
  { name: "Web", identity: "web", port: 3000, url: "http://localhost:3000/screening", timeoutMs: 90000 },
];
for (const service of services) assert.equal(await probeService(service), "absent", "Reuse verification requires free ports; existing services will never be stopped");
const log = join(mkdtempSync(join(tmpdir(), "investbox-reuse-")), "api.log");
const api = await startWindowsJob(desktopRoot, {
  executable: process.execPath,
  args: ["--import", pathToFileURL(join(root, "node_modules/tsx/dist/loader.mjs")).href, "src/index.ts"],
  cwd: join(root, "apps/api"), log,
});
try {
  for (let i = 0; i < 100 && await probeService(services[1]) !== "ready"; i++) await delay(100);
  assert.equal(await probeService(services[1]), "ready");
  const electron = createRequire(import.meta.url)("electron") as string;
  const child = spawn(electron, [join(desktopRoot, "dist/smoke.js")], { cwd: desktopRoot, stdio: "inherit", windowsHide: false });
  const timeout = setTimeout(() => child.kill(), 180000);
  const exit = await new Promise<number | null>((resolve, reject) => { child.once("error", reject); child.once("exit", resolve); });
  clearTimeout(timeout);
  assert.equal(exit, 0);
  await delay(500);
  assert.equal(await probeService(services[1]), "ready", "Externally owned API must survive desktop close");
  assert.equal(await probeService(services[0]), "absent");
  assert.equal(await probeService(services[2]), "absent");
  console.log("Reuse smoke passed: desktop stopped its Analysis/Web; pre-existing API stayed healthy.");
} finally {
  await api.stop();
}
assert.equal(await probeService(services[1]), "absent");
