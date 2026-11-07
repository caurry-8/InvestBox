import assert from "node:assert/strict";
import { test } from "node:test";
import { createServer } from "node:http";
import { ServiceManager, probeService, validateHealth, type ManagerIO, type Service, type Probe } from "./service-manager.js";
import { sameLocalEndpoint, allowNavigation, allowClipboardWrite, setting } from "./config.js";

const analysis: Service = { name: "Analysis", identity: "analysis", port: 8000, url: "http://localhost:8000/health", timeoutMs: 900 };
const api: Service = { ...analysis, name: "API", identity: "api", port: 4000 };

test("clipboard permission permits only sanitized writes from the owned screening main frame", () => {
  assert.equal(allowClipboardWrite("clipboard-sanitized-write", true, true, "http://localhost:3000/screening"), true);
  for (const permission of ["clipboard-read", "deprecated-sync-clipboard-read", "media", "notifications", "unknown"]) {
    assert.equal(allowClipboardWrite(permission, true, true, "http://localhost:3000/screening"), false);
  }
  for (const url of ["https://remote.test/screening", "http://localhost:4000/screening", "file:///setup.html",
    "http://localhost:3000/stocks/000001", "http://user@localhost:3000/screening", "bad"]) {
    assert.equal(allowClipboardWrite("clipboard-sanitized-write", true, true, url), false);
  }
  assert.equal(allowClipboardWrite("clipboard-sanitized-write", false, true, "http://localhost:3000/screening"), false);
  assert.equal(allowClipboardWrite("clipboard-sanitized-write", true, false, "http://localhost:3000/screening"), false);
});

function fixture(probes: Record<string, Probe[]>) {
  let time = 0;
  const starts: string[] = [], stops: string[] = [];
  const io: ManagerIO = {
    probe: async (s) => { const values = probes[s.name]; return values.length > 1 ? values.shift()! : values[0]; },
    start: async (s) => { starts.push(s.name); return { isAlive: () => true, stop: async () => { stops.push(s.name); } }; },
    now: () => time, sleep: async (ms) => { time += ms; }, report: () => undefined,
  };
  return { io, starts, stops };
}

test("reuse healthy service, own only missing service, repeated start/stop are idempotent", async () => {
  const f = fixture({ Analysis: ["ready"], API: ["absent", "ready"] });
  const manager = new ServiceManager([analysis, api], f.io);
  await Promise.all([manager.start(), manager.start()]);
  await manager.stop(); await manager.stop();
  assert.deepEqual(f.starts, ["API"]);
  assert.deepEqual(f.stops, ["API"]);
});

test("unknown occupied port never starts or stops that service; rollback own earlier services", async () => {
  const f = fixture({ Analysis: ["absent", "ready"], API: ["conflict"] });
  await assert.rejects(new ServiceManager([analysis, api], f.io).start(), /端口 4000/);
  assert.deepEqual(f.starts, ["Analysis"]);
  assert.deepEqual(f.stops, ["Analysis"]);
});

test("startup timeout is bounded and cleans up owned processes", async () => {
  const f = fixture({ Analysis: ["absent"] });
  await assert.rejects(new ServiceManager([analysis], f.io).start(), /启动超时/);
  assert.deepEqual(f.stops, ["Analysis"]);
});

test("startup crash does not leave earlier services running", async () => {
  const f = fixture({ Analysis: ["absent", "ready"], API: ["absent"] });
  const start = f.io.start;
  f.io.start = async (s) => { if (s.identity === "api") throw new Error("spawn failed"); return start(s); };
  await assert.rejects(new ServiceManager([analysis, api], f.io).start(), /spawn failed/);
  assert.deepEqual(f.stops, ["Analysis"]);
});

test("child exiting before ready is reported immediately", async () => {
  const f = fixture({ Analysis: ["absent"] });
  f.io.start = async () => ({ isAlive: () => false, stop: async () => { f.stops.push("Analysis"); } });
  await assert.rejects(new ServiceManager([analysis], f.io).start(), /进程已退出/);
  assert.deepEqual(f.stops, ["Analysis"]);
});

test("close while spawning waits for ownership registration then stops the new child", async () => {
  const f = fixture({ Analysis: ["absent"] });
  let release!: () => void;
  const started = new Promise<void>((resolve) => { release = resolve; });
  let spawning!: () => void;
  const spawningSignal = new Promise<void>((resolve) => { spawning = resolve; });
  f.io.start = async () => { spawning(); await started; return { isAlive: () => true, stop: async () => { f.stops.push("Analysis"); } }; };
  const manager = new ServiceManager([analysis], f.io);
  const starting = manager.start();
  await spawningSignal;
  const stopped = manager.stop();
  release();
  await assert.rejects(starting, /取消/);
  await stopped;
  assert.deepEqual(f.stops, ["Analysis"]);
});

test("health identity and navigation constraints reject unrelated services/remote origins", () => {
  assert.equal(validateHealth(analysis, 200, JSON.stringify({ status: "ok", service: "analysis", version: "0.1.0" })), true);
  for (const body of ['{"status":"ok","service":"other"}', "bad json"]) assert.equal(validateHealth(analysis, 200, body), false);
  assert.equal(validateHealth(analysis, 503, "{}"), false);
  assert.equal(sameLocalEndpoint("http://127.0.0.1:8000", 8000), true);
  for (const url of ["http://other:8000", "http://localhost:8000/path", "http://token@localhost:8000", "https://localhost:8000"]) assert.equal(sameLocalEndpoint(url, 8000), false);
  assert.equal(allowNavigation("http://localhost:3000/screening"), true);
  assert.equal(allowNavigation("http://localhost:3000.evil.test/screening"), false);
  assert.equal(allowNavigation("file:///C:/private"), false);
  assert.equal(setting(".", [], "INVESTBOX_TEST_UNSET_CONFIG_KEY", "fallback"), "fallback");
});

test("actual pre-existing HTTP server is reused and survives manager shutdown", async () => {
  const server = createServer((_req, res) => { res.setHeader("content-type", "application/json"); res.end(JSON.stringify({ service: "api", status: "ok", version: "0.1.0" })); });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address(); assert.ok(address && typeof address !== "string");
    const service = { ...api, port: address.port, url: `http://127.0.0.1:${address.port}/health` };
    const manager = new ServiceManager([service], { ...fixture({}).io, probe: probeService, start: async () => { throw new Error("must reuse"); } });
    await manager.start(); await manager.stop();
    assert.equal(await probeService(service), "ready");
  } finally { server.closeAllConnections(); await new Promise<void>((resolve) => server.close(() => resolve())); }
});

test("maintenance cannot stop or replace reused external Analysis", async () => {
  const f = fixture({ Analysis: ["ready"] });
  const manager = new ServiceManager([analysis], f.io);
  await manager.start();
  assert.equal(manager.owns("analysis"), false);
  await assert.rejects(manager.stopService("analysis"), /外部/);
  await assert.rejects(manager.startService("analysis"), /外部/);
  assert.deepEqual(f.stops, []);
});

test("owned Analysis replacement preserves API", async () => {
  const f = fixture({ Analysis: ["absent", "ready", "absent", "ready"], API: ["absent", "ready"] });
  const manager = new ServiceManager([analysis, api], f.io);
  await manager.start();
  await manager.stopService("analysis"); await manager.startService("analysis");
  assert.deepEqual(f.stops, ["Analysis"]);
  assert.deepEqual(f.starts, ["Analysis", "API", "Analysis"]);
  await manager.stop();
  assert.equal(f.stops.filter((s) => s === "API").length, 1);
});

test("close during Analysis replacement waits for registration and reclaims the new process", async () => {
  const f = fixture({ Analysis: ["absent", "ready", "absent"] });
  const manager = new ServiceManager([analysis], f.io);
  await manager.start(); await manager.stopService("analysis");
  let release!: () => void, entered!: () => void;
  const waiting = new Promise<void>((resolve) => { release = resolve; });
  const spawning = new Promise<void>((resolve) => { entered = resolve; });
  f.io.start = async () => { entered(); await waiting; return { isAlive: () => true, stop: async () => { f.stops.push("replacement"); } }; };
  const restarting = manager.startService("analysis");
  await spawning;
  const closing = manager.stop();
  release();
  await assert.rejects(restarting, /启动失败/);
  await closing;
  assert.deepEqual(f.stops, ["Analysis", "replacement"]);
});
