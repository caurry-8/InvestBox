import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { assertPrivateDatabase, checkPrivateSettings, desktopScreeningTimeout, privateTestDirectory } from "./private-test.js";

test("long diagnostic wait is restricted to private builds; normal desktop keeps 15 seconds", () => {
  assert.equal(desktopScreeningTimeout(false), "15000");
  assert.equal(desktopScreeningTimeout(true), "120000");
});

test("double-click test data is a versioned sibling of the application, outside daily data", () => {
  assert.equal(privateTestDirectory("C:\\Tests\\Program\\InvestBox.exe", "test-123", "C:\\Users\\Me\\AppData\\Local\\InvestBox"), "C:\\Tests\\InvestBox-TestData-test-123");
  assert.throws(() => privateTestDirectory("C:\\Users\\Me\\AppData\\Local\\InvestBox\\Program\\InvestBox.exe", "test-123", "C:\\Users\\Me\\AppData\\Local\\InvestBox"), /之外/);
  assert.throws(() => privateTestDirectory("C:\\Tests\\Program\\InvestBox.exe", "../escape", "C:\\Users\\Me\\InvestBox"), /标识/);
});

test("test settings cannot import an external database or bypass containment with a prefix", () => {
  const user = mkdtempSync(join(tmpdir(), "investbox-private-policy-"));
  checkPrivateSettings(user);
  writeFileSync(join(user, "settings.json"), JSON.stringify({ databasePath: join(user, "data.db") }));
  checkPrivateSettings(user);
  mkdirSync(join(user, "versions"));
  assertPrivateDatabase(user, join(user, "versions", "test.db"));
  assert.throws(() => assertPrivateDatabase(user, user + "-other\\data.db"), /独立测试目录/);
  writeFileSync(join(user, "settings.json"), JSON.stringify({ databasePath: "C:\\Daily\\investbox.db" }));
  assert.throws(() => checkPrivateSettings(user), /独立测试目录/);
});
