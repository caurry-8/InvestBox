import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { inside, prepareWeb, productionEnvironment, saveDatabaseSelection } from "./portable.js";

test("production children receive only explicit system/runtime environment, never dev keys or paths", () => {
  const previous = process.env.TUSHARE_TOKEN;
  process.env.TUSHARE_TOKEN = "synthetic-test-secret";
  try {
    const env = productionEnvironment("C:\\Users\\Test\\InvestBox", { ELECTRON_RUN_AS_NODE: "1" });
    assert.equal(env.TUSHARE_TOKEN, undefined);
    assert.equal(env.PYTHONPATH, undefined);
    assert.equal(env.NODE_PATH, undefined);
    assert.equal(env.NODE_OPTIONS, undefined);
    assert.equal(env.npm_node_execpath, undefined);
    assert.equal(env.ELECTRON_RUN_AS_NODE, "1");
    assert.equal(env.NODE_ENV, "production");
    assert.match(env.TEMP, /InvestBox/);
    assert.ok(!env.PATH.includes("nodejs"));
  } finally {
    if (previous === undefined) delete process.env.TUSHARE_TOKEN;
    else process.env.TUSHARE_TOKEN = previous;
  }
});

test("path containment cannot be bypassed by sibling directory prefixes", () => {
  assert.equal(inside("C:\\Apps\\InvestBox", "C:\\Apps\\InvestBox\\resources"), true);
  assert.equal(inside("C:\\Apps\\InvestBox", "C:\\Apps\\InvestBox-Data"), false);
});

test("Web runs from a per-user writable copy and never modifies release resources", () => {
  const temp = mkdtempSync(join(tmpdir(), "investbox-web-copy-"));
  const resources = join(temp, "release"), user = join(temp, "user");
  const source = join(resources, "runtime/web/apps/web");
  mkdirSync(source, { recursive: true });
  writeFileSync(join(resources, "runtime/build-info.json"), JSON.stringify({ buildId: "test-build-1" }));
  writeFileSync(join(source, "server.js"), "original");
  const entry = prepareWeb(resources, user);
  assert.ok(inside(user, entry));
  writeFileSync(entry, "user-runtime-change");
  assert.equal(prepareWeb(resources, user), entry);
  assert.equal(readFileSync(entry, "utf8"), "user-runtime-change");
  assert.equal(readFileSync(join(source, "server.js"), "utf8"), "original");
});

test("invalid build identifier cannot escape user runtime directory", () => {
  const temp = mkdtempSync(join(tmpdir(), "investbox-build-id-"));
  mkdirSync(join(temp, "runtime"));
  writeFileSync(join(temp, "runtime/build-info.json"), JSON.stringify({ buildId: "../../unsafe" }));
  assert.throws(() => prepareWeb(temp, join(temp, "user")), /不合法/);
});

test("database selection preserves unrelated settings and never overwrites invalid JSON", () => {
  const dir = mkdtempSync(join(tmpdir(), "investbox-settings-"));
  const file = join(dir, "settings.json");
  writeFileSync(file, JSON.stringify({ databasePath: "old.db", theme: "dark", nested: { keep: true } }));
  saveDatabaseSelection(dir, "new.db");
  assert.deepEqual(JSON.parse(readFileSync(file, "utf8")), { databasePath: "new.db", theme: "dark", nested: { keep: true } });
  const saved = readFileSync(file, "utf8");
  saveDatabaseSelection(dir, "new.db");
  assert.equal(readFileSync(file, "utf8"), saved);
  writeFileSync(file, "broken configuration");
  assert.throws(() => saveDatabaseSelection(dir, "other.db"));
  assert.equal(readFileSync(file, "utf8"), "broken configuration");
});
