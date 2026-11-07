/** 复制当前结果顺序中的全部代码，不从表格可视区域截取，也不做数字转换。 */
export async function copyStockCodes(
  rows: readonly { symbol: string }[],
  writeText: (text: string) => Promise<void>,
): Promise<number> {
  if (rows.length === 0) return 0;
  if (rows.some(({ symbol }) => !/^\d{6}$/.test(symbol))) {
    throw new Error("结果中存在非标准六位股票代码，未复制，请重新筛选后重试。");
  }
  await writeText(rows.map(({ symbol }) => symbol).join("\n"));
  return rows.length;
}
