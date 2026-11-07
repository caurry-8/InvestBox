"""拆解「每次新建连接」的成本构成（只读）。"""
from __future__ import annotations
import sqlite3, time
from pathlib import Path

DB = str(Path(r"D:/Users/PC/Desktop/database/investbox.db"))
N = 500

def bench(label, pragmas):
    t0 = time.monotonic()
    for _ in range(N):
        c = sqlite3.connect(DB, check_same_thread=False)
        for p in pragmas:
            c.execute(p)
        c.execute("SELECT 1").fetchone()
        c.close()
    el = time.monotonic() - t0
    print(f"  {label:<46} {el/N*1000:6.3f} ms/连接   外推 5222 次 = {el/N*5222:6.2f}s")

bench("不设任何 PRAGMA", [])
bench("仅 journal_mode=WAL", ["PRAGMA journal_mode = WAL"])
bench("仅 synchronous=NORMAL", ["PRAGMA synchronous = NORMAL"])
bench("仅 foreign_keys=ON", ["PRAGMA foreign_keys = ON"])
bench("仅 busy_timeout=5000", ["PRAGMA busy_timeout = 5000"])
bench("仅 temp_store=MEMORY", ["PRAGMA temp_store = MEMORY"])
bench("当前 _apply_pragmas 的全部 5 条", [
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA foreign_keys = ON",
    "PRAGMA busy_timeout = 5000",
    "PRAGMA temp_store = MEMORY",
])
bench("去掉 journal_mode 后的 4 条", [
    "PRAGMA synchronous = NORMAL",
    "PRAGMA foreign_keys = ON",
    "PRAGMA busy_timeout = 5000",
    "PRAGMA temp_store = MEMORY",
])
