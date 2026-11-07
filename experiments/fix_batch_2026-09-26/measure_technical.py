"""只读耗时拆解：technical 路径（逐只取行情 + 算指标）。

不修改任何代码或数据；以只读方式打开数据库。
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(r"D:\Users\PC\Desktop\InvestBox\services\analysis")))

from app.indicators import compute_technical_metrics  # noqa: E402
from app.storage.connection import Database  # noqa: E402
from app.storage.repository import DailyQuoteRepository  # noqa: E402

DB_PATH = Path(r"D:\Users\PC\Desktop\database\investbox.db")
DAYS = 120


def symbols(conn: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in conn.execute(
            "SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE') ORDER BY ts_code"
        )
    ]


def main() -> None:
    ro = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    codes = symbols(ro)
    print(f"沪深标的数: {len(codes)}")

    # --- 1) 当前 provider 路径：每只标的各开一个连接（Database.connect）
    database = Database(DB_PATH)
    database.initialize()

    def per_symbol_with_new_connections() -> int:
        n = 0
        for code in codes:
            with database.connect() as conn:
                rows = DailyQuoteRepository(conn).list_for_symbol(code)
            n += len(rows)
        return n

    t0 = time.monotonic()
    total_rows = per_symbol_with_new_connections()
    t_conn = time.monotonic() - t0
    print(f"1) 每只各开一个连接（当前实现）           {t_conn:7.3f}s  rows={total_rows}")

    # --- 2) 单连接 + 逐只查询
    def per_symbol_single_connection() -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        with database.connect() as conn:
            repo = DailyQuoteRepository(conn)
            for code in codes:
                out[code] = repo.list_for_symbol(code)
        return out

    t0 = time.monotonic()
    quotes_by_symbol = per_symbol_single_connection()
    t_single = time.monotonic() - t0
    print(f"2) 单连接 + 逐只查询                     {t_single:7.3f}s")

    # --- 3) 指标计算
    def compute_all() -> int:
        ok = 0
        for code, rows in quotes_by_symbol.items():
            bars = [
                {
                    "trade_date": r["trade_date"],
                    "open": r["open"],
                    "high": r["high"],
                    "low": r["low"],
                    "close": r["close"],
                    "volume": r["volume"],
                }
                for r in rows
            ]
            try:
                metrics = compute_technical_metrics(bars)
            except Exception:  # noqa: BLE001
                continue
            if metrics:
                ok += 1
        return ok

    t0 = time.monotonic()
    computed = compute_all()
    t_ind = time.monotonic() - t0
    print(f"3) 技术指标计算（{computed} 只）              {t_ind:7.3f}s")

    # --- 4) 单查询取回同一批数据
    def one_query() -> int:
        cur = ro.execute(
            "SELECT ts_code, trade_date, open, high, low, close, pre_close, volume, amount "
            "FROM daily_quotes ORDER BY ts_code, trade_date"
        )
        return sum(1 for _ in cur)

    t0 = time.monotonic()
    rows = one_query()
    t_one = time.monotonic() - t0
    print(f"4) 一次查询取回全表（{rows} 行）            {t_one:7.3f}s")

    print()
    print(f"   current(default path) ≈ {t_conn + t_ind:.2f}s（连接开销 {t_conn - t_single:.2f}s）")
    print(f"   batched(单连接)       ≈ {t_single + t_ind:.2f}s")
    print(f"   batched(单查询)       ≈ {t_one + t_ind:.2f}s")
    database.close()
    ro.close()


if __name__ == "__main__":
    asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())
    main()
