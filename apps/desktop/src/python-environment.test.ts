import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { resolve } from "node:path";

const root = fileURLToPath(new URL("../../../", import.meta.url));
for (const file of ["apps/desktop/src/main.ts", "apps/desktop/src/update-smoke.ts", "apps/desktop/src/daily-update-smoke.ts", "apps/desktop/scripts/build-portable.mjs", "tasks/sync-data.ps1"]) {
  test(`${file} uses the stable project environment without legacy fallback`, () => {
    const source = readFileSync(resolve(root, file), "utf8");
    assert.ok(source.includes(".venv-py313/Scripts/python.exe"));
    assert.equal(source.includes("services/analysis/.venv/Scripts/python.exe"), false);
    assert.equal(source.includes(".tmp-desktop-build/python"), false);
  });
}
test("stable environment is ignored and packaged Analysis keeps its bundled runtime", () => {
  assert.ok(readFileSync(resolve(root,".gitignore"),"utf8").split(/\r?\n/).includes(".venv-py313/"));
  assert.ok(readFileSync(resolve(root,"apps/desktop/src/main.ts"),"utf8").includes('app.isPackaged ? join(process.resourcesPath, "runtime/analysis/InvestBox.Analysis.exe")'));
});
