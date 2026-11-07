"""`AShareUniverseProvider.load()` 内部耗时细分（只读）。

把 `load()` 里做实事的三段单独计时：
  1. `_read_quotes_many`   —— 一个连接跑完 5222 条 SQL（IO）
  2. `_to_quotes_for_symbol` 循环 —— 原始行 → DailyQuote 对象（CPU）
  3. `build_targets`       —— TargetInput → ScreeningTarget（CPU）
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ANALYSIS = REPO_ROOT / "services" / "analysis"
sys.path.insert(0, str(ANALYSIS))

from datetime import date  # noqa: E402

from app.config import Settings  # noqa: E402
from app.deps import _resolve_database  # noqa: E402
from app.repository import StockRepository  # noqa: E402
from app.datasource.sqlite import SqliteStockProvider  # noqa: E402
from app.datasource.sqlite.quote_provider import (  # noqa: E402
    SqliteQuoteProvider,
    _symbol_to_ts_code,
    _to_quotes_for_symbol,
    _to_quotes,
)
from app.datasource.quote_provider import apply_days_window  # noqa: E402
from app.screening.target_adapter import TargetInput, build_targets  # noqa: E402


def t(label: str, fn):
    start = time.perf_counter()
    value = fn()
    delta = time.perf_counter() - start
    print(f"  {label:<46} {delta:>8.3f}s")
    return value, delta


async def main() -> int:
    settings = Settings(_env_file=str(ANALYSIS / ".env"))
    database = _resolve_database(settings)
    repository = StockRepository(SqliteStockProvider(database))
    await repository.load()

    stocks = [s for s in repository.stocks if s.exchange.value in ("SSE", "SZSE")]
    symbols = [s.symbol for s in stocks]
    days = settings.screening_quote_days
    provider = SqliteQuoteProvider(database)

    print(f"标的数 = {len(symbols)}，days = {days}")
    print()
    print("--- provider.load() 内部细分 ---")

    ts_codes = {symbol: _symbol_to_ts_code(symbol) for symbol in symbols}
    unique = tuple(dict.fromkeys(ts_codes.values()))

    rows_by_ts_code, t_sql = t(
        "1. _read_quotes_many（一个连接跑 5222 条 SQL）",
        lambda: provider._read_quotes_many(unique, None, None),
    )

    total_rows = sum(len(v) for v in rows_by_ts_code.values())
    print(f"      → 读回原始行 {total_rows} 行")

    quotes_map, t_obj = t(
        "2. _to_quotes_for_symbol × 5222（行 → DailyQuote）",
        lambda: {
            symbol: _to_quotes_for_symbol(ts_code, rows_by_ts_code.get(ts_code, ()), days)
            for symbol, ts_code in ts_codes.items()
        },
    )
    total_quotes = sum(len(v) for v in quotes_map.values())
    print(f"      → 构造 DailyQuote {total_quotes} 个")

    # 对照：优化前的写法（dict 行 + 全量构造 + 截尾）
    def _old_path():
        out = {}
        for symbol, ts_code in ts_codes.items():
            dict_rows = [dict(zip(("ts_code", "trade_date", "open", "high", "low", "close",
                                   "pre_close", "volume", "amount"), row, strict=True))
                         for row in rows_by_ts_code.get(ts_code, ())]
            out[symbol] = apply_days_window(_to_quotes(dict_rows), days)
        return out

    _, t_old = t("2b. 【对照】优化前：dict 行 + 全量构造 + 截尾", _old_path)

    inputs = [
        TargetInput(
            stock=stock,
            quotes=tuple(quotes_map.get(stock.symbol, ())),
            financials=None,
            valuations=None,
            market=None,
        )
        for stock in stocks
    ]
    _, t_build = t("3. build_targets（TargetInput → ScreeningTarget）", lambda: build_targets(inputs))

    print()
    print(f"  取数(IO)   : {t_sql:.3f}s")
    print(f"  构造对象   : {t_obj:.3f}s  （优化前同口径 {t_old:.3f}s，省 {t_old - t_obj:.3f}s）")
    print(f"  建 target  : {t_build:.3f}s")
    print(f"  合计       : {t_sql + t_obj + t_build:.3f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
