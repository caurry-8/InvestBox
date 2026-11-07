"""只读性能测量：逐只查询 vs 批量 SQL（不修改任何数据）。

用法：python measure.py
数据库以 **只读模式** 打开（mode=ro），不会写入任何内容。
"""

from __future__ import annotations

import sqlite3
import time

DB = r"D:\Users\PC\Desktop\database\investbox.db"
ENCODING = "utf-8"


def connect() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True)


def timed(label: str, fn):
    t0 = time.monotonic()
    result = fn()
    elapsed = time.monotonic() - t0
    print(f"  {label:<58} {elapsed:7.3f}s")
    return elapsed, result


def main() -> None:
    conn = connect()
    cur = conn.cursor()

    symbols = [
        row[0]
        for row in cur.execute(
            "SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE') ORDER BY ts_code"
        )
    ]
    print(f"沪深标的数: {len(symbols)}")
    print(
        "daily_quotes 行数:",
        cur.execute("SELECT COUNT(*) FROM daily_quotes").fetchone()[0],
    )
    print(
        "daily_basic 行数:",
        cur.execute("SELECT COUNT(*) FROM daily_basic").fetchone()[0],
    )
    print()

    print("=== A. market 路径（daily_basic，当前实现：逐只）===")

    def per_symbol_market() -> int:
        got = 0
        for code in symbols:
            rows = cur.execute(
                "SELECT ts_code, trade_date, pct_chg, turnover_rate, turnover_rate_f, "
                "volume_ratio, close FROM daily_basic WHERE ts_code = ? "
                "ORDER BY trade_date DESC LIMIT 1",
                (code,),
            ).fetchall()
            if rows:
                got += 1
        return got

    _, got = timed("A1 逐只查询 daily_basic（当前实现）", per_symbol_market)
    print(f"      命中 {got} / {len(symbols)}")

    def batch_basic() -> dict[str, tuple]:
        out: dict[str, tuple] = {}
        for code, td, tr, vr in cur.execute(
            """
            SELECT b.ts_code, b.trade_date, b.turnover_rate, b.volume_ratio
            FROM daily_basic b
            JOIN (SELECT ts_code, MAX(trade_date) AS md FROM daily_basic GROUP BY ts_code) m
              ON m.ts_code = b.ts_code AND b.trade_date = m.md
            """
        ):
            out[code] = (td, tr, vr)
        return out

    _, basic_map = timed("A2 批量：daily_basic 每只标的最新一行", batch_basic)
    print(f"      返回 {len(basic_map)} 只（全表）")

    def batch_basic_full_scan() -> dict[str, tuple]:
        latest: dict[str, tuple] = {}
        for code, td, tr, vr in cur.execute(
            "SELECT ts_code, trade_date, turnover_rate, volume_ratio FROM daily_basic"
        ):
            cur_best = latest.get(code)
            if cur_best is None or td > cur_best[0]:
                latest[code] = (td, tr, vr)
        return latest

    _, full = timed("A3 批量：daily_basic 全表扫描 + Python 取最新", batch_basic_full_scan)
    assert len(full) == len(basic_map), (len(full), len(basic_map))
    print(f"      与 A2 结果一致 ✓（{len(full)} 只）")
    print()

    print("=== B. market 路径（daily_quotes 取 pct_chg，新增批量）===")

    def batch_quotes_latest() -> dict[str, tuple]:
        out: dict[str, tuple] = {}
        for code, td, close in cur.execute(
            """
            SELECT q.ts_code, q.trade_date, q.close
            FROM daily_quotes q
            JOIN (SELECT ts_code, MAX(trade_date) AS md FROM daily_quotes GROUP BY ts_code) m
              ON m.ts_code = q.ts_code AND q.trade_date = m.md
            """
        ):
            out[code] = (td, close)
        return out

    _, quotes_map = timed("B1 批量：daily_quotes 每只标的最新一行（GROUP BY）", batch_quotes_latest)
    print(f"      返回 {len(quotes_map)} 只（全表）")

    def quotes_max_index() -> str | None:
        return cur.execute("SELECT MAX(trade_date) FROM daily_quotes").fetchone()[0]

    _, latest_date = timed("B2 只取全市场最新交易日（索引）", quotes_max_index)
    print(f"      最新交易日 = {latest_date}")

    def quotes_for_latest_date() -> int:
        return cur.execute(
            "SELECT COUNT(*) FROM daily_quotes WHERE trade_date = ?", (latest_date,)
        ).fetchone()[0]

    _, n = timed("B3 只取「最新交易日」当天全市场行数", quotes_for_latest_date)
    print(f"      当天行数 = {n}")
    print()

    print("=== C. technical 路径（daily_quotes，逐只取 120 根）===")
    sample = symbols[:400]

    def per_symbol_quotes(sample_list: list[str]) -> int:
        total = 0
        for code in sample_list:
            rows = cur.execute(
                "SELECT ts_code, trade_date, open, high, low, close, pre_close, volume, amount "
                "FROM daily_quotes WHERE ts_code = ? ORDER BY trade_date",
                (code,),
            ).fetchall()
            total += len(rows)
        return total

    elapsed, rows = timed(f"C1 逐只查询前 {len(sample)} 只（各约 120 根）", lambda: per_symbol_quotes(sample))
    per_stock = elapsed / len(sample)
    print(f"      共 {rows} 行；单只 {per_stock * 1000:.2f} ms")
    print(f"      外推到 {len(symbols)} 只 ≈ {per_stock * len(symbols):.2f}s")

    def batch_all_quotes() -> int:
        return len(
            cur.execute(
                "SELECT ts_code, trade_date, open, high, low, close, pre_close, volume, amount "
                "FROM daily_quotes ORDER BY ts_code, trade_date"
            ).fetchall()
        )

    timed("C2 批量：全表一次取回（766k 行）", batch_all_quotes)
    conn.close()


if __name__ == "__main__":
    main()
