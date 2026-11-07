"""诊断用：记录任何指向「桌面 database/」的 sqlite3.connect（只打印，不干预）。"""
import sqlite3
import sys

_real = sqlite3.connect


def _probe(database, *args, **kwargs):
    text = str(database).replace("\\", "/")
    if "Desktop/database" in text:
        print(f"[PROBE] sqlite3.connect -> {text}", file=sys.stderr, flush=True)
        import traceback

        traceback.print_stack(file=sys.stderr)
    return _real(database, *args, **kwargs)


sqlite3.connect = _probe
