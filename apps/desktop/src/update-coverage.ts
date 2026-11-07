/** Presentation only: never infer coverage from HTTP success or database readiness. */
export function coverageView(value: unknown): { complete: boolean; text: string } {
  if (!Array.isArray(value) || !value.length) return { complete: false, text: "股票池覆盖统计缺失，覆盖完整性待核实。" };
  let complete = true;
  const text = value.map((item: unknown) => {
    if (!item || typeof item !== "object") { complete = false; return "覆盖统计无效，待核实。"; }
    const row = item as Record<string, unknown>;
    const { rows, pool_size: pool, covered, missing } = row;
    if (![rows, pool, covered, missing].every(n => typeof n === "number" && Number.isSafeInteger(n) && n >= 0)
      || (pool as number) !== (covered as number) + (missing as number) || (rows as number) < (covered as number)) {
      complete = false; return "覆盖统计不完整，待核实。";
    }
    const outside = (rows as number) - (covered as number);
    const verified = row.complete === true && missing === 0 && (rows as number) > 0 && (pool as number) > 0;
    complete &&= verified;
    const codes = Array.isArray(row.outside_pool_codes) ? row.outside_pool_codes.filter((code): code is string => typeof code === "string" && /^\d{6}\.(SH|SZ|BJ)$/.test(code)) : [];
    const date = typeof row.trade_date === "string" && /^\d{4}-\d{2}-\d{2}$/.test(row.trade_date) ? row.trade_date : "日期待核实";
    return `${date}：请求返回 ${rows} 条；池内覆盖 ${covered} / ${pool} 只，缺失 ${missing} 只${missing ? "（原因待核实，不推断为停牌）" : ""}；池外返回 ${outside} 个（不计入池内覆盖）${outside ? `：${codes.length === outside ? codes.join("、") : "代码清单待核实"}` : ""}。${verified ? "当前股票池覆盖完整。" : "未确认股票池覆盖完整。"}`;
  });
  return { complete, text: text.join("\n") };
}
