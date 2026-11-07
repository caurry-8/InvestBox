"""只读测量：技术路径（120 天行情）的瓶颈在哪。

对比三种取法（都只读真实库）：
  A. 现状：每只标的各开一个连接（`SqliteQuoteProvider` 的路径）
  B. 一个连接 + 5222 次单点 SQL（隔离「连接开销」与「查询开销」）
  C. 一条窗口函数 SQL 一次取回全池（批量化的候选实现）
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

DB = Path(r"D:\Users\PC\Desktop\database\investbox.db")
WINDOW_DAYS = 120
PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=5000",
    "PRAGMA temp_store=MEMORY",
)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB), check_same_thread=False)
    for pragma in PRAGMAS:
        conn.execute(pragma)
    conn.row_factory = sqlite3.Row
    return conn


def hs_codes(conn: sqlite3.Connection) -> list[str]:
    return [
        str(row["ts_code"])
        for row in conn.execute(
            "SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE') ORDER BY ts_code"
        )
    ]


def measure_a(codes: list[str]) -> tuple[float, int]:
    """A：每只一个连接（现状）。"""
    start = time.monotonic()
    rows = 0
    for ts_code in codes:
        conn = connect()
        try:
            rows += len(
                conn.execute(
                    "SELECT ts_code, trade_date, open, high, low, close, volume, amount, pre_close "
                    "FROM daily_quotes WHERE ts_code = ? ORDER BY trade_date DESC LIMIT ?",
                    (ts_code, WINDOW_DAYS),
                ).fetchall()
            )
        finally:
            conn.close()
    return time.monotonic() - start, rows


def measure_b(codes: list[str]) -> tuple[float, int]:
    """B：一个连接 + 5222 次单点 SQL。"""
    conn = connect()
    try:
        start = time.monotonic()
        rows = 0
        for ts_code in codes:
            rows += len(
                conn.execute(
                    "SELECT ts_code, trade_date, open, high, low, close, volume, amount, pre_close "
                    "FROM daily_quotes WHERE ts_code = ? ORDER BY trade_date DESC LIMIT ?",
                    (ts_code, WINDOW_DAYS),
                ).fetchall()
            )
        return time.monotonic() - start, rows
    finally:
        conn.close()


def measure_c(codes: list[str]) -> tuple[float, int]:
    """C：一条窗口函数 SQL 取回全池最近 120 天。"""
    conn = connect()
    try:
        start = time.monotonic()
        rows = conn.execute(
            """
            SELECT ts_code, trade_date, open, high, low, close, volume, amount, pre_close
            FROM (
              SELECT ts_code, trade_date, open, high, low, close, volume, amount, pre_close,
                     ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) AS rn
              FROM daily_quotes
            )
            WHERE rn <= ?
            """,
            (WINDOW_DAYS,),
        ).fetchall()
        return time.monotonic() - start, len(rows)
    finally:
        conn.close()


def main() -> None:
    conn = connect()
    try:
        codes = hs_codes(conn)
    finally:
        conn.close()
    print(f"沪深标的数: {len(codes)}   窗口: {WINDOW_DAYS} 天\n")

    for label, fn in (("A 每只一个连接（现状）", measure_a), ("B 一个连接+逐只SQL", measure_b),
                      ("C 一条窗口函数SQL", measure_c)):
        elapsed, rows = asyncio.new_event_loop().run_until_complete(
            asyncio.to_thread(lambda fn=fn: fn(codes))
        ) if False else (fn(codes))
        print(f"  {label:<24} {elapsed:7.2f}s   行数 {rows}")


if __name__ == "__main__":
    main()
