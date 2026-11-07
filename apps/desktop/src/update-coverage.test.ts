import assert from "node:assert/strict";
import { test } from "node:test";
import { coverageView } from "./update-coverage.js";

test("complete local pool is distinguished from response count", () => {
  const value = coverageView([{ rows: 2, pool_size: 2, covered: 2, missing: 0, complete: true }]);
  assert.equal(value.complete, true);
  assert.match(value.text, /池内覆盖 2 \/ 2/);
});
test("13 unknown missing and nine outside codes remain separately visible", () => {
  const codes = ["001246.SZ", "301569.SZ", "301660.SZ", "301716.SZ", "920157.BJ", "920162.BJ", "920196.BJ", "920201.BJ", "920202.BJ"];
  const value = coverageView([{ trade_date: "2026-10-19", rows: 5564, pool_size: 5568, covered: 5555, missing: 13, complete: false, outside_pool_codes: codes }]);
  assert.equal(value.complete, false);
  for (const text of ["5555 / 5568", "缺失 13", "原因待核实", "池外返回 9", ...codes]) assert.ok(value.text.includes(text));
});
test("missing, empty, inconsistent and zero responses cannot imply full coverage", () => {
  for (const value of [undefined, [], [{}], [{ complete: true }], [{ rows: 0, pool_size: 0, covered: 0, missing: 0, complete: true }], [{ rows: 1, pool_size: 2, covered: 2, missing: 0, complete: true }]]) assert.equal(coverageView(value).complete, false);
});
