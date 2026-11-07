import assert from "node:assert/strict";
import { it } from "node:test";
import { copyStockCodes } from "./screening-clipboard";

it("按当前顺序复制全部六位代码，每行一个，保留前导零且不混入其他字段", async () => {
  const rows = [
    { symbol: "920001", name: "北交所股票" },
    { symbol: "000001", name: "平安银行" },
    { symbol: "688001", name: "科创板股票" },
  ];
  let text = "";
  assert.equal(await copyStockCodes(rows, async (value) => { text = value; }), 3);
  assert.equal(text, "920001\n000001\n688001");
  assert.ok(text.split("\n").every((code) => /^\d{6}$/.test(code)));
  assert.deepEqual(rows.map((row) => row.symbol), ["920001", "000001", "688001"]);
});

it("复制完整结果，不受页面可视行数影响，排序后沿用新顺序", async () => {
  const rows = Array.from({ length: 3000 }, (_, i) => ({ symbol: String(i).padStart(6, "0") })).reverse();
  let text = "";
  assert.equal(await copyStockCodes(rows, async (value) => { text = value; }), 3000);
  assert.deepEqual(text.split("\n"), rows.map((row) => row.symbol));
});

it("空结果不调用系统剪贴板，不覆盖旧内容", async () => {
  let text = "原有剪贴板";
  assert.equal(await copyStockCodes([], async (value) => { text = value; }), 0);
  assert.equal(text, "原有剪贴板");
});

it("拒绝非标准代码，不静默漏掉股票或补造代码", async () => {
  for (const symbol of ["1", "00001", "000001.SZ", "ABCDEF", "000001 ", "１２３４５６"]) {
    let called = false;
    await assert.rejects(copyStockCodes([{ symbol }], async () => { called = true; }), /六位股票代码/);
    assert.equal(called, false);
  }
});

it("剪贴板拒绝时不宣称成功", async () => {
  await assert.rejects(copyStockCodes([{ symbol: "000001" }], async () => {
    throw new Error("permission denied");
  }), /permission denied/);
});
