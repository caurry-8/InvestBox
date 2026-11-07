"""只读诊断：算出窗口内「应当有数据但本地缺失」的日期，并统计错误码。

不做任何写入，不调用 Tushare。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

DB = Path(r"D:\Users\PC\Desktop\database\investbox.db")

# 2026 年 A 股休市日（沪深北交易所公告；见 REPORT.md 引用）
HOLIDAYS_2026 = {
    "2026-01-01", "2026-01-02", "2026-01-03",
    "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19",
    "2026-02-20", "2026-02-21", "2026-02-22", "2026-02-23",
    "2026-04-04", "2026-04-05", "2026-04-06",
    "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
    "2026-06-19", "2026-06-20", "2026-06-21",
    "2026-09-25", "2026-09-26", "2026-09-27",
    "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04",
    "2026-10-05", "2026-10-06", "2026-10-07",
}


def main() -> int:
    conn = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    cur = conn.cursor()
    present = {
        r[0] for r in cur.execute("SELECT DISTINCT trade_date FROM daily_quotes")
    }

    start = date(2026, 3, 10)  # 本轮窗口起点
    end = date(2026, 9, 26)  # 本轮窗口终点（today）

    missing_trading: list[str] = []
    missing_holiday: list[str] = []
    cursor = start
    while cursor <= end:
        iso = cursor.isoformat()
        if cursor.weekday() < 5:
            if iso in present:
                pass
            elif iso in HOLIDAYS_2026:
                missing_holiday.append(iso)
            else:
                missing_trading.append(iso)
        elif iso not in present:
            pass  # 周末，无需数据
        cursor += timedelta(days=1)

    print(f"窗口：{start} .. {end}")
    print(f"本地已有交易日：{len(present & {d for d in present})} 个（全表）")
    print()
    print(f"### 真实交易日但本地缺失：{len(missing_trading)} 天")
    for d in missing_trading:
        print("   ", d)
    print()
    print(f"### 休市日（本不该有数据，trade_cal 失败后被误请求）：{len(missing_holiday)} 天")
    print("   ", ", ".join(missing_holiday) or "（无）")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
