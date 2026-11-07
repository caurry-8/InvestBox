"""测算「把 5222 只 x 120 根行情一次性materialize」的峰值内存。"""
from __future__ import annotations
import sys, tracemalloc
from pathlib import Path
sys.path.insert(0, r"D:/Users/PC/Desktop/InvestBox/services/analysis")
from app.storage.connection import Database
from app.storage.repository import DailyQuoteRepository
from app.datasource.sqlite.quote_provider import _row_to_quote
from app.datasource.quote_provider import apply_days_window

DB = Path(r"D:/Users/PC/Desktop/database/investbox.db")
db = Database(DB); db.initialize()
with db.connect() as conn:
    codes = [r[0] for r in conn.query_all("SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE') ORDER BY ts_code")]

tracemalloc.start()
base = tracemalloc.get_traced_memory()[0]
out: dict[str, list] = {}
with db.connect() as conn:
    repo = DailyQuoteRepository(conn)
    for code in codes:
        rows = repo.list_for_symbol(code)
        out[code] = apply_days_window([q for r in rows if (q := _row_to_quote(r)) is not None], 120)
cur, peak = tracemalloc.get_traced_memory()
print(f"标的数: {len(codes)}  对象数: {sum(len(v) for v in out.values())}")
print(f"Python 对象净增: {(cur-base)/1024/1024:.1f} MiB   峰值: {peak/1024/1024:.1f} MiB")
db.close()
