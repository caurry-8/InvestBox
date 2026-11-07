import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { singleDateOptions } from "./single-date-update.js";

const root = mkdtempSync(join(tmpdir(), "InvestBox-single-date-synthetic-"));
const credential = join(root, "normal-profile"), data = join(root, "independent");
mkdirSync(credential); mkdirSync(data);
const args = ["--single-date-update=1", `--update-data-root=${data}`, "--trade-date=20261019"];
test("default unchanged; explicit root goes only to worker, credential context unchanged", () => {
  assert.equal(singleDateOptions([], credential), undefined);
  const result = singleDateOptions(args, credential)!;
  assert.equal(result.dataRoot, data);
  assert.equal(result.args[result.args.indexOf("--credential-root") + 1], credential);
  assert.equal(result.args[result.args.indexOf("--daily-root") + 1], data);
  assert.deepEqual(result.args.slice(-5), ["--request-budget", "1", "--operation", "prepare", "--token-stdin"]);
});
for (const bad of [args.slice(1), args.slice(0,2), [...args, "--trade-date=20261019"],
  [...args, "--user-data-dir=C:/other"], [...args, "--update-simulation=C:/other"],
  [...args, "--request-budget=2"], args.map(a => a.startsWith("--trade-date=") ? "--trade-date=20260230" : a),
  args.map(a => a.startsWith("--update-data-root=") ? `--update-data-root=${credential}` : a),
  args.map(a => a.startsWith("--update-data-root=") ? `--update-data-root=${root}` : a),
  args.map(a => a.startsWith("--update-data-root=") ? "--update-data-root=relative" : a)]) {
  test(`fail closed ${JSON.stringify(bad)}`, () => assert.throws(() => singleDateOptions(bad, credential)));
}
