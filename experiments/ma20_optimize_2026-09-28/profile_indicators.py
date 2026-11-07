"""技术指标计算本身的耗时（只读）—— 优化后剩下的主要 CPU 成本在哪。"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ANALYSIS = REPO_ROOT / "services" / "analysis"
sys.path.insert(0, str(ANALYSIS))

from app.config import Settings  # noqa: E402
from app.deps import _resolve_database  # noqa: E402
from app.repository import StockRepository  # noqa: E402
from app.datasource.sqlite import SqliteStockProvider  # noqa: E402
from app.datasource.sqlite.quote_provider import (  # noqa: E402
    SqliteQuoteProvider,
    _symbol_to_ts_code,
    _to_quotes_for_symbol,
)
from app.indicators.technical import compute_technical_metrics  # noqa: E402
from app.indicators.series import (  # noqa: E402
    exponential_moving_average,
    simple_moving_average_tail,
    wilder_rsi,
)


async def main() -> int:
    settings = Settings(_env_file=str(ANALYSIS / ".env"))
    database = _resolve_database(settings)
    repository = StockRepository(SqliteStockProvider(database))
    await repository.load()

    stocks = [s for s in repository.stocks if s.exchange.value in ("SSE", "SZSE")]
    days = settings.screening_quote_days
    provider = SqliteQuoteProvider(database)
    ts_codes = {s.symbol: _symbol_to_ts_code(s.symbol) for s in stocks}
    rows = provider._read_quotes_many(tuple(dict.fromkeys(ts_codes.values())), None, None)
    quotes_map = {
        sym: _to_quotes_for_symbol(tc, rows.get(tc, ()), days) for sym, tc in ts_codes.items()
    }
    quotes_list = [q for q in quotes_map.values() if q]
    print(f"有行情的标的 {len(quotes_list)} 只")

    start = time.perf_counter()
    metrics = [compute_technical_metrics(q) for q in quotes_list]
    whole = time.perf_counter() - start
    print(f"  compute_technical_metrics × {len(quotes_list):<5}  {whole:>7.3f}s")

    # 拆分为 SMA 尾巴 / MACD(EMA) / RSI 三段
    start = time.perf_counter()
    for q in quotes_list:
        closes = [b.close for b in q]
        vols = [b.volume for b in q]
        simple_moving_average_tail(closes, 20)
        simple_moving_average_tail(closes, 60)
        simple_moving_average_tail(vols, 20)
    sma = time.perf_counter() - start
    print(f"    其中 3 条 SMA 尾巴                            {sma:>7.3f}s")

    start = time.perf_counter()
    for q in quotes_list:
        closes = [b.close for b in q]
        exponential_moving_average(closes, 12)
        exponential_moving_average(closes, 26)
    ema = time.perf_counter() - start
    print(f"    其中 EMA12 + EMA26（MACD 主体）               {ema:>7.3f}s")

    start = time.perf_counter()
    for q in quotes_list:
        wilder_rsi([b.close for b in q], 14)
    rsi = time.perf_counter() - start
    print(f"    其中 RSI(14)                                 {rsi:>7.3f}s")

    start = time.perf_counter()
    for q in quotes_list:
        [b.close for b in q]
    build_lists = time.perf_counter() - start
    print(f"    其中「构造 closes 列表」（q 内已含）           {build_lists:>7.3f}s")

    print(f"\n  matched na 检查: {sum(1 for m in metrics if m.ma20 is not None)} 只有 MA20")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
