"""数据装载策略对比基准（只读）。

对比：当前逐只 dict / 逐只 tuple / 单条 IN 查询 / 单次全表有序扫描。
"""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "services" / "analysis"))

DB = Path(r"D:\Users\PC\Desktop\database\investbox.db")
COLS = "ts_code, trade_date, open, high, low, close, pre_close, volume, amount"
SQL_ONE = f"SELECT {COLS} FROM daily_quotes WHERE ts_code = ? ORDER BY trade_date"

from app.config import Settings  # noqa: E402
from app.deps import create_repository  # noqa: E402
import asyncio  # noqa: E402


async def main() -> None:
    settings = Settings(_env_file=str(REPO / "services" / "analysis" / ".env"))
    repo = create_repository(settings)
    await repo.load()
    stocks = [s for s in repo.stocks if s.exchange.value in ("SSE", "SZSE")]
    from app.domain.stock import EXCHANGE_SUFFIX, infer_exchange
    from app.search.engine import normalize_symbol

    def to_ts(sym: str) -> str:
        r = normalize_symbol(sym)
        code, ex = r if r else (sym, None)
        ex = ex or infer_exchange(code)
        return f"{code}.{EXCHANGE_SUFFIX.get(ex, '')}" if ex else code

    codes = tuple(dict.fromkeys(to_ts(s.symbol) for s in stocks))
    print(f"codes: {len(codes)}")

    def bench(label, fn, repeat=2):
        best = min(_time(fn) for _ in range(repeat))
        print(f"  {label:<52} {best*1000:8.1f} ms")
        return best

    def _time(fn):
        t0 = time.perf_counter()
        fn()
        return time.perf_counter() - t0

    print("\n--- A: 当前（逐只 + dict(row)） ---")
    def a():
        conn = sqlite3.connect(str(DB))
        conn.row_factory = sqlite3.Row
        out = {}
        for c in codes:
            out[c] = [dict(r) for r in conn.execute(SQL_ONE, (c,)).fetchall()]
        conn.close()
        return out
    bench("A 逐只 + dict(row)", a)

    print("\n--- B: 逐只 + tuple（无 dict） ---")
    def b():
        conn = sqlite3.connect(str(DB))
        out = {}
        for c in codes:
            out[c] = conn.execute(SQL_ONE, (c,)).fetchall()
        conn.close()
        return out
    bench("B 逐只 + tuple", b)

    print("\n--- C: 单条 IN 查询 + tuple，Python 分组 ---")
    def c():
        conn = sqlite3.connect(str(DB))
        out: dict[str, list] = {k: [] for k in codes}
        CH = 900
        for i in range(0, len(codes), CH):
            chunk = codes[i:i + CH]
            ph = ",".join("?" * len(chunk))
            sql = f"SELECT {COLS} FROM daily_quotes WHERE ts_code IN ({ph}) ORDER BY ts_code, trade_date"
            for row in conn.execute(sql, chunk):
                out[row[0]].append(row)
        conn.close()
        return out
    bench("C 单条 IN 查询 + tuple", c)

    print("\n--- D: 单次全表有序扫描 + tuple ---")
    def d():
        conn = sqlite3.connect(str(DB))
        out: dict[str, list] = {}
        sql = f"SELECT {COLS} FROM daily_quotes ORDER BY ts_code, trade_date"
        for row in conn.execute(sql):
            out.setdefault(row[0], []).append(row)
        conn.close()
        return out
    bench("D 全表扫描 + tuple", d)

    print("\n--- E: 逐只 + 只取最后 N 行（子查询 LIMIT，N=120） ---")
    sql_lim = (
        f"SELECT {COLS} FROM (SELECT {COLS} FROM daily_quotes WHERE ts_code = ? "
        "ORDER BY trade_date DESC LIMIT 120) ORDER BY trade_date"
    )
    def e():
        conn = sqlite3.connect(str(DB))
        out = {}
        for c in codes:
            out[c] = conn.execute(sql_lim, (c,)).fetchall()
        conn.close()
        return out
    bench("E 逐只 + LIMIT 120 子查询", e)

    print("\n--- F: 逐只 dict → DailyQuote 对象构造 ---")
    from app.datasource.sqlite.quote_provider import _to_quotes
    rows_dict = a()
    bench("F dict → DailyQuote（当前）", lambda: {k: _to_quotes(v) for k, v in rows_dict.items()}, repeat=1)

    print("\n--- G: tuple → DailyQuote（跳过 dict，直接索引） ---")
    rows_tup = b()

    def g():
        from datetime import date
        from app.domain.quote import DailyQuote
        out = {}
        for c, rows in rows_tup.items():
            sym = c.split(".")[0]
            out[c] = [
                DailyQuote(
                    symbol=sym,
                    trade_date=date.fromisoformat(r[1][:10]),
                    open=r[2], high=r[3], low=r[4], close=r[5],
                    volume=r[7], amount=r[8], pre_close=r[6],
                )
                for r in rows
            ]
        return out
    bench("G tuple → DailyQuote", g, repeat=1)


if __name__ == "__main__":
    asyncio.run(main())
