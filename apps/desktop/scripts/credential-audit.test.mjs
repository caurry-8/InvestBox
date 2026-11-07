import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { assertNoCredentials } from "./credential-audit.mjs";

test("release scanner rejects credential files/values without reading developer configuration", () => {
  for (const path of [".env", "resources/.env.local", "credentials/tushare.dpapi", ".npmrc"])
    assert.throws(() => assertNoCredentials(path, Buffer.from("")));
  const secret = "syntheticTokenOnlyForThisTest";
  assert.throws(() => assertNoCredentials("config.json", Buffer.from(`{"TUSHARE_TOKEN":"${secret}"}`)), error => !error.message.includes(secret));
  assert.doesNotThrow(() => assertNoCredentials("app.js", Buffer.from('const TUSHARE_TOKEN = "";')));
  assert.throws(() => assertNoCredentials("private.pem", Buffer.from("-----BEGIN PRIVATE KEY-----")));
  const build = readFileSync(new URL("./build-portable.mjs", import.meta.url), "utf8");
  assert.ok(!build.includes("for (const envFile"));
  assert.ok(build.includes("credentialConfigurationNotRead: true"));
  assert.ok(build.includes("!privateTest && !familyCandidate"));
  assert.ok(build.includes("privateTest || familyCandidate"));
  assert.ok(build.includes('join(standalone, standaloneApp)'));
});

test("library class exports are not secret literals; named literal credentials remain blocked", () => {
  assert.doesNotThrow(() => assertNoCredentials("api.mjs", Buffer.from("exports.AuthenticationMD5Password = AuthenticationMD5Password;")));
  assert.doesNotThrow(() => assertNoCredentials("InvestBox.exe", Buffer.from("password: internalPasswordReference")));
  assert.throws(() => assertNoCredentials("config.txt", Buffer.from("PASSWORD=syntheticSecretForTestOnly")));
  for (const key of ["TUSHARE_TOKEN", "LLM_API_KEY", "API_SECRET", "PASSWORD"]) {
    assert.throws(() => assertNoCredentials("app.js", Buffer.from(`const ${key} = 'syntheticSecretForTestOnly';`)));
  }
});
