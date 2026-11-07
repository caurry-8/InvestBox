import assert from "node:assert/strict";
import { test } from "node:test";
import { createServer } from "node:http";
import { RuntimeHealthMonitor, ServiceManager, probeServiceHealth, probeService, type HealthProbe, type Service } from "./service-manager.js";

const service: Service = { name: "Analysis", identity: "analysis", port: 8000, url: "http://127.0.0.1:8000/health", timeoutMs: 1000 };
const healthy: HealthProbe = { state: "ready", reason: "healthy", elapsedMs: 2 };
const timeout: HealthProbe = { state: "unresponsive", reason: "timeout", elapsedMs: 2500 };
function fixture() {
  let time = 0, alive: boolean | undefined = true, probe = healthy;
  const logs: Record<string, unknown>[] = [];
  const monitor = new RuntimeHealthMonitor([service], {
    now: () => time, alive: () => alive, probe: async () => probe,
    report: (line) => { logs.push(JSON.parse(line)); },
  });
  return { monitor, logs, time: (value: number) => { time = value; },
    alive: (value: boolean | undefined) => { alive = value; }, probe: (value: HealthProbe) => { probe = value; } };
}

test("one health timeout recovers without global failure and resets its retry history", async () => {
  const f = fixture(); f.probe(timeout);
  assert.equal(await f.monitor.check(), false);
  f.time(15000); f.probe(healthy); assert.equal(await f.monitor.check(), false);
  assert.equal(f.logs[1].event, "health_recovered");
  f.time(200000); f.probe(timeout); assert.equal(await f.monitor.check(), false);
  assert.equal(f.logs[2].failures, 1);
});

test("busy screening health timeouts tolerate a 120 second request without changing its budget", async () => {
  const f = fixture(); f.probe(timeout);
  for (let ms = 0; ms <= 120000; ms += 15000) {
    f.time(ms); assert.equal(await f.monitor.check(), false);
  }
  f.time(125000); f.probe(healthy); assert.equal(await f.monitor.check(), false);
  assert.equal(f.logs.at(-1)?.event, "health_recovered");
});

test("actual owned process exit is fatal even if its old port returns a healthy response", async () => {
  let alive = true;
  const manager = new ServiceManager([service], { now: Date.now, sleep: async () => {}, report: () => {},
    probe: async () => alive ? "absent" : "ready",
    start: async () => { alive = false; return { isAlive: () => !alive, stop: async () => {} }; } });
  await manager.start(); // start fixture sets its process alive.
  assert.equal(manager.processAlive("analysis"), true);
  alive = true;
  const logs: string[] = [];
  const monitor = new RuntimeHealthMonitor([service], { now: Date.now, report: line => { logs.push(line); },
    alive: name => manager.processAlive(name), probe: async () => healthy });
  assert.equal(await monitor.check(), true);
  assert.equal(JSON.parse(logs[0]).reason, "process_exited");
  await manager.stop();
});

test("process exiting during a health probe is also detected", async () => {
  let alive = true;
  const monitor = new RuntimeHealthMonitor([service], { now: Date.now, report: () => {}, alive: () => alive,
    probe: async () => { alive = false; return healthy; } });
  assert.equal(await monitor.check(), true);
});

test("confirmed service identity mismatch is immediately fatal", async () => {
  const f = fixture(); f.probe({ state: "conflict", reason: "identity_mismatch", elapsedMs: 1, status: 200 });
  assert.equal(await f.monitor.check(), true);
  assert.equal(f.logs[0].reason, "identity_mismatch");
});

test("persistent unresponsiveness expires the recovery deadline", async () => {
  const f = fixture(); f.probe(timeout); assert.equal(await f.monitor.check(), false);
  f.time(149999); assert.equal(await f.monitor.check(), false);
  f.time(150000); assert.equal(await f.monitor.check(), true);
  assert.equal(f.logs.at(-1)?.event, "health_fatal");
});

test("retry count is bounded and maintenance clears stale observations", async () => {
  const f = fixture(); f.probe(timeout);
  for (let n = 1; n < 12; n++) assert.equal(await f.monitor.check(), false);
  assert.equal(await f.monitor.check(), true);
  f.monitor.reset(); assert.equal(await f.monitor.check(), false);
});

test("external unreachable services get a bounded grace, never treated as owned exits", async () => {
  const f = fixture(); f.alive(undefined); f.probe({ state: "absent", reason: "unreachable", elapsedMs: 2 });
  assert.equal(await f.monitor.check(), false);
  f.time(150000); assert.equal(await f.monitor.check(), true);
  assert.equal(f.logs.at(-1)?.reason, "unreachable");
});

test("HTTP health classification distinguishes wrong identity, temporary HTTP errors and real timeout", async () => {
  let mode = "wrong";
  const server = createServer((_req, res) => {
    if (mode === "timeout") return;
    res.statusCode = mode === "error" ? 503 : 200;
    res.end(JSON.stringify({ status: "ok", service: mode === "wrong" ? "api" : "analysis", version: "0.1.0" }));
  });
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address(); assert.ok(address && typeof address !== "string");
    const item = { ...service, port: address.port, url: `http://127.0.0.1:${address.port}/health` };
    assert.equal((await probeServiceHealth(item)).reason, "identity_mismatch");
    mode = "error"; assert.equal((await probeServiceHealth(item)).state, "unresponsive");
    assert.equal(await probeService(item), "conflict", "Startup must not reuse an unhealthy listener");
    mode = "timeout"; const result = await probeServiceHealth(item);
    assert.equal(result.state, "unresponsive"); assert.equal(result.reason, "timeout");
    mode = "ready"; assert.equal((await probeServiceHealth(item)).state, "ready");
  } finally { server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve())); }
});
