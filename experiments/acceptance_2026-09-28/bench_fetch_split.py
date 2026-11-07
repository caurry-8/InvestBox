"""取数阶段再细分：SQL 抓行 vs 对象构造（优化后）。"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "services" / "analysis"))

from app.config import Settings  # noqa: E402
from app.deps import create_quote_provider, create_repository  # noqa: E402
from app.datasource.sqlite.quote_provider import (  # noqa: E402
    SqliteQuoteProvider,
    _to_quotes_for_symbol,
)
from app.domain.stock import EXCHANGE_SUFFIX, infer_exchange  # noqa: E402
from app.search.engine import normalize_symbol  # noqa: E402


def t(fn):
    t0 = time.perf_counter()
    r = fn()
    return r, time.perf_counter() - t0


async def main() -> None:
    settings = Settings(_env_file=str(REPO / "services" / "analysis" / ".env"))
    repo = create_repository(settings)
    await repo.load()
    stocks = [s for s in repo.stocks if s.exchange.value in ("SSE", "SZSE")]

    def to_ts(sym):
        r = normalize_symbol(sym)
        code, ex = r if r else (sym, None)
        ex = ex or infer_exchange(code)
        return f"{code}.{EXCHANGE_SUFFIX.get(ex, '')}" if ex else code

    codes = tuple(dict.fromkeys(to_ts(s.symbol) for s in stocks))
    provider: SqliteQuoteProvider = create_quote_provider(settings)  # type: ignore[assignment]

    rows, t_sql = t(lambda: provider._read_quotes_many(codes, None, None))
    print(f"SQL 抓行（5222 条，{sum(len(v) for v in rows.values())} 行） : {t_sql*1000:8.1f} ms", flush=True)

    objs, t_obj = t(lambda: {k: _to_quotes_for_symbol(k, v) for k, v in rows.items()})
    print(f"对象构造 _to_quotes_for_symbol                 : {t_obj*1000:8.1f} ms", flush=True)
    print(f"合计                                            : {(t_sql+t_obj)*1000:8.1f} ms", flush=True)

    import sqlite3

    # Row 索引取值 vs 键名取值 vs tuple 索引取值
    sample_rows = [r for rs in list(rows.values())[:400] for r in rs]
    tuples = [tuple(r) for r in sample_rows]
    n = len(sample_rows)
    print(f"\n样本行数 {n}", flush=True)

    def row_index():
        c = 0.0
        for r in sample_rows:
            c += r[5]
        return c

    def row_key():
        c = 0.0
        for r in sample_rows:
            c += r["close"]
        return c

    def tup_index():
        c = 0.0
        for r in tuples:
            c += r[5]
        return c

    for label, fn in (("sqlite3.Row r[5]", row_index), ("sqlite3.Row r['close']", row_key), ("tuple r[5]", tup_index)):
        _, dt = t(fn)
        print(f"  {label:<26} {dt*1000:7.1f} ms / {n} 行", flush=True)

    print(f"\nsqlite3.Row 对象大小相关：type(row)={type(sample_rows[0])}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
