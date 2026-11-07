import assert from "node:assert/strict";
import { test } from "node:test";
import { UpdateController, type UpdateIO, type UpdateStatus } from "./update-controller.js";

function setup(simulation = true) {
  const calls: string[] = [], statuses: UpdateStatus[] = [];
  const io: UpdateIO = {
    simulation, inspect: async () => ({ database_path: "old.db", latest_trade_date: "2026-01-02" }),
    worker: async (operation, _ticket, _signal, progress) => {
      calls.push(operation);
      if (operation === "prepare") { progress?.({ completed: 1, total: 1 }); return { state: "prepared", ticket: "ticket", database_path: "new.db", latest_trade_date: "2026-01-05", coverage: [{ rows: 2, pool_size: 2, covered: 2, missing: 0, complete: true }] }; }
      return { database_path: operation === "rollback" ? "old.db" : "new.db" };
    },
    pauseQueries: async () => { calls.push("pause"); return async () => { calls.push("resume"); }; },
    stopAnalysis: async () => { calls.push("stop"); },
    startAnalysis: async (path) => { calls.push(`start:${path}`); },
    changed: (status) => { statuses.push({ ...status }); },
  };
  return { io, calls, statuses, controller: new UpdateController(io) };
}

test("applied batch with unresolved dates is partial, never complete success", async () => {
  const f = setup(false); f.io.live = true;
  const original = f.io.worker;
  f.io.worker = async (...args) => ({ ...await original(...args), ...(args[0] === "prepare" ? { remaining_dates: 7 } : {}) });
  await f.controller.check();
  assert.equal(f.controller.status.phase, "partial");
  assert.match(f.controller.status.message, /7.*待核实/);
  assert.ok(f.calls.includes("commit"));
  assert.ok(!f.statuses.some(s => s.phase === "success"));
});

test("private offline checks only inspect local data and never launch a Token/provider worker", async () => {
  const f = setup(false); f.io.live = true; f.io.offline = true;
  await f.controller.check(); await f.controller.check();
  assert.deepEqual(f.calls, []);
  assert.equal(f.controller.status.phase, "disabled");
  assert.match(f.controller.status.message, /不连接 Tushare/);
});

test("offline history merge uses the same switch lifecycle without a daily/Token request", async () => {
  const f = setup(false); f.io.live = true; f.io.offline = true;
  const daily = f.io.worker;
  f.io.worker = async (op, ticket, signal, progress) => {
    if (op === "prepare-history") {
      f.calls.push(op);
      progress?.({ state: "history_validating", completed: 1, total: 3 });
      return { state: "prepared", ticket: "history-ticket", database_path: "new.db", latest_trade_date: "2026-01-02" };
    }
    return daily(op, ticket, signal, progress);
  };
  await f.controller.upgradeHistory();
  assert.deepEqual(f.calls, ["prepare-history", "pause", "stop", "activate", "start:new.db", "commit", "resume"]);
  assert.equal(f.controller.status.latestDate, "2026-01-02");
  assert.match(f.controller.status.message, /历史行情合并/);
  assert.match(f.controller.status.message, /告警仍保留/);
});

test("completed history marker does not restart Analysis or request a Token", async () => {
  const f = setup(false); f.io.live = true;
  f.io.worker = async (op) => { f.calls.push(op); return { state: "current" }; };
  await f.controller.upgradeHistory();
  assert.deepEqual(f.calls, ["prepare-history"]);
  assert.equal(f.controller.status.phase, "current");
});

test("history Analysis health failure restores old database via existing rollback", async () => {
  const f = setup(false); f.io.live = true;
  const worker = f.io.worker;
  f.io.worker = async (op, ticket, signal, progress) => {
    if (op === "prepare-history") {
      f.calls.push(op);
      return { state: "prepared", ticket: "history", database_path: "new.db", latest_trade_date: "2026-01-02" };
    }
    return worker(op, ticket, signal, progress);
  };
  f.io.startAnalysis = async (path) => { f.calls.push(`start:${path}`); if (path === "new.db") throw new Error("health"); };
  await f.controller.upgradeHistory();
  assert.equal(f.controller.status.phase, "failed");
  assert.deepEqual(f.calls.slice(-4), ["stop", "rollback", "start:old.db", "resume"]);
});

test("history resource validation failure leaves running services intact", async () => {
  const f = setup(false); f.io.live = true;
  f.io.worker = async (op) => { f.calls.push(op); throw new Error("HISTORY_RESOURCE_INVALID"); };
  await f.controller.upgradeHistory();
  assert.deepEqual(f.calls, ["prepare-history"]);
  assert.equal(f.controller.status.phase, "failed");
  assert.match(f.controller.status.message, /历史数据资源/);
});

test("ordinary startup and manual check remain disabled; never construct provider or restart services", async () => {
  const f = setup(false);
  await f.controller.check(); await f.controller.check();
  assert.equal(f.controller.status.phase, "disabled");
  assert.equal(f.controller.status.latestDate, "2026-01-02");
  assert.deepEqual(f.calls, []);
  assert.match(f.controller.status.message, /无法确认是否最新/);
});

test("no Token keeps local data usable and never reports a successful update or switches services", async () => {
  const f = setup(false);
  f.io.live = true;
  f.io.worker = async () => { throw new Error("TOKEN_NOT_CONFIGURED"); };
  await f.controller.check();
  assert.equal(f.controller.status.phase, "failed");
  assert.match(f.controller.status.message, /请先配置 Tushare Token/);
  assert.match(f.controller.status.message, /当前数据仍可使用/);
  assert.equal(f.controller.status.latestDate, "2026-01-02");
  assert.deepEqual(f.calls, []);
});

test("prepare, drain, switch, health/start, commit and resume occur in order", async () => {
  const f = setup(); await f.controller.check();
  assert.deepEqual(f.calls, ["prepare", "pause", "stop", "activate", "start:new.db", "commit", "resume"]);
  assert.equal(f.controller.status.phase, "success");
  assert.equal(f.controller.status.latestDate, "2026-01-05");
  assert.ok(f.statuses.some((s) => s.completed === 1));
  assert.match(f.controller.status.message, /仅模拟/);
});

test("repeated clicks share a single update and closing cancels bounded worker", async () => {
  const f = setup();
  f.io.worker = async (_operation, _ticket, signal) => new Promise((_resolve, reject) => {
    signal.addEventListener("abort", () => reject(new Error("CANCELLED")), { once: true });
  });
  const first = f.controller.check();
  assert.equal(f.controller.check(), first);
  await new Promise((resolve) => setImmediate(resolve));
  await f.controller.close();
  assert.equal(f.controller.status.phase, "failed");
  assert.equal(f.controller.status.busy, false);
});

for (const code of ["NO_PERMISSION", "NETWORK_TIMEOUT", "RATE_LIMITED", "NOT_PUBLISHED", "INCOMPLETE_COVERAGE", "DISK_FULL"]) {
  test(`${code} never displays complete success and keeps old version`, async () => {
    const f = setup();
    f.io.worker = async () => { throw new Error(code); };
    await f.controller.check();
    assert.equal(f.controller.status.phase, "failed");
    assert.equal(f.controller.status.latestDate, "2026-01-02");
    assert.equal(f.statuses.some((s) => s.phase === "success"), false);
    assert.deepEqual(f.calls, []);
  });
}

test("new Analysis health failure rolls back and starts previous database before resuming", async () => {
  const f = setup();
  const start = f.io.startAnalysis;
  f.io.startAnalysis = async (path) => { await start(path); if (path === "new.db") throw new Error("health failed"); };
  await f.controller.check();
  assert.equal(f.controller.status.phase, "failed");
  assert.deepEqual(f.calls.slice(-4), ["stop", "rollback", "start:old.db", "resume"]);
  assert.match(f.controller.status.message, /已回退/);
});

test("drain failure does not stop Analysis or replace the running version", async () => {
  const f = setup(); f.io.pauseQueries = async () => { throw new Error("QUERIES_BUSY"); };
  await f.controller.check();
  assert.deepEqual(f.calls, ["prepare", "rollback"]);
  assert.equal(f.controller.status.phase, "failed");
});

test("rollback failure stays explicit and never resumes unsafe queries", async () => {
  const f = setup();
  f.io.startAnalysis = async () => { throw new Error("health failed"); };
  await f.controller.check();
  assert.equal(f.controller.status.phase, "rollback_failed");
  assert.equal(f.calls.includes("resume"), false);
});

test("already current does not restart any service", async () => {
  const f = setup(); f.io.worker = async () => ({ state: "current" });
  await f.controller.check();
  assert.equal(f.controller.status.phase, "current");
  assert.deepEqual(f.calls, []);
});

test("live daily update uses existing drain/switch lifecycle and truthful status", async () => {
  const f = setup(false); f.io.live = true;
  await f.controller.check();
  assert.equal(f.controller.status.phase, "success");
  assert.match(f.controller.status.message, /请求成功.*数据已写入/);
  assert.doesNotMatch(f.controller.status.message, /仅模拟/);
  assert.deepEqual(f.calls, ["prepare", "pause", "stop", "activate", "start:new.db", "commit", "resume"]);
});

test("empty daily is no new data, never a fake complete update or an API error", async () => {
  const f = setup(false); f.io.live = true;
  f.io.worker = async () => ({ state: "no_new_data" });
  await f.controller.check();
  assert.equal(f.controller.status.phase, "current");
  assert.match(f.controller.status.message, /暂无新的交易日行情/);
  assert.deepEqual(f.calls, []);
});

test("live progress distinguishes validation from date probing", async () => {
  const f = setup(false); f.io.live = true;
  f.io.worker = async (_op, _ticket, _signal, progress) => {
    progress?.({ completed: 1, total: 1, state: "validating" });
    return { state: "current" };
  };
  await f.controller.check();
  assert.ok(f.statuses.some((status) => status.message.includes("正在验证数据完整性")));
});

for (const code of ["CONFIG_NOT_FOUND", "DPAPI_DECRYPT_FAILED", "CREDENTIAL_FORMAT_INVALID", "CREDENTIAL_READ_FAILED", "TOKEN_NOT_CONFIGURED", "TLS_ERROR", "AUTH_FAILED", "POSSIBLE_TRUNCATION", "INVALID_SOURCE_DATA"]) {
  test(`live ${code} is explicit and never switches`, async () => {
    const f = setup(false); f.io.live = true;
    f.io.worker = async () => { throw new Error(code); };
    await f.controller.check();
    assert.equal(f.controller.status.phase, "failed");
    assert.equal(f.controller.status.latestDate, "2026-01-02");
    assert.equal(f.controller.status.message.includes(code), false);
    assert.deepEqual(f.calls, []);
  });
}

for (const coverage of [undefined, [], [{ rows: 5564, pool_size: 5568, covered: 5555, missing: 13, complete: false }]]) {
  test(`live missing or partial coverage stays partial: ${JSON.stringify(coverage)}`, async () => {
    const f = setup(false); f.io.live = true;
    const worker = f.io.worker;
    f.io.worker = async (...args) => ({ ...await worker(...args), ...(args[0] === "prepare" ? { coverage } : {}) });
    await f.controller.check();
    assert.equal(f.controller.status.phase, "partial");
    assert.match(f.controller.status.message, /不能确认全部更新成功/);
  });
}
