"""阶段 4（指标计算）细化基准：全量 vs 按字段裁剪。"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "services" / "analysis"))

from app.config import Settings  # noqa: E402
from app.deps import create_repository  # noqa: E402
from app.indicators.technical import compute_technical_metrics, prepare_quotes  # noqa: E402
from app.indicators.series import (  # noqa: E402
    exponential_moving_average,
    difference_series,
    detect_macd_signals,
    last_defined,
    macd_histogram_series,
    simple_moving_average,
    trend_of,
    wilder_rsi,
)
from app.datasource.sqlite.quote_provider import SqliteQuoteProvider, _to_quotes  # noqa: E402


def bench(label, fn, repeat=3):
    best = min(_t(fn) for _ in range(repeat))
    print(f"  {label:<46} {best*1000:8.1f} ms")
    return best


def _t(fn):
    t0 = time.perf_counter()
    fn()
    return time.perf_counter() - t0


async def main() -> None:
    settings = Settings(_env_file=str(REPO / "services" / "analysis" / ".env"))
    repo = create_repository(settings)
    await repo.load()
    stocks = [s for s in repo.stocks if s.exchange.value in ("SSE", "SZSE")]
    db = SqliteQuoteProvider.__init__.__globals__  # noqa
    from app.deps import _resolve_database
    provider = SqliteQuoteProvider(_resolve_database(settings))
    from app.domain.stock import EXCHANGE_SUFFIX, infer_exchange
    from app.search.engine import normalize_symbol

    def to_ts(sym):
        r = normalize_symbol(sym)
        code, ex = r if r else (sym, None)
        ex = ex or infer_exchange(code)
        return f"{code}.{EXCHANGE_SUFFIX.get(ex, '')}" if ex else code

    codes = tuple(dict.fromkeys(to_ts(s.symbol) for s in stocks))
    rows = provider._read_quotes_many(codes, None, None)
    windowed = {k: _to_quotes(v)[-120:] for k, v in rows.items()}
    quotes = [q for q in windowed.values() if q]
    print(f"股票数: {len(quotes)}")

    print("\n=== 阶段 4：指标计算 ===")
    bench("全量 compute_technical_metrics（当前）",
          lambda: [compute_technical_metrics(q) for q in quotes])

    def only_ma20():
        out = []
        for q in quotes:
            bars = prepare_quotes(q)
            closes = [b.close for b in bars]
            ma20 = simple_moving_average(closes, 20)
            out.append(last_defined(ma20))
        return out
    bench("只算 MA20（含 prepare_quotes）", only_ma20)

    def prepare_only():
        return [prepare_quotes(q) for q in quotes]
    bench("只 prepare_quotes", prepare_only)

    def no_prepare_ma20():
        out = []
        for q in quotes:
            closes = [b.close for b in q]
            ma20 = simple_moving_average(closes, 20)
            out.append(last_defined(ma20))
        return out
    bench("只算 MA20（跳过 prepare_quotes）", no_prepare_ma20)

    print("\n=== 阶段 4 细分（全量，逐项） ===")
    def parts():
        for q in quotes:
            bars = prepare_quotes(q)
            closes = [b.close for b in bars]
            volumes = [b.volume for b in bars]
            simple_moving_average(closes, 20)
            simple_moving_average(closes, 60)
            simple_moving_average(volumes, 20)
            if len(closes) >= 34:
                ef = exponential_moving_average(closes, 12)
                es = exponential_moving_average(closes, 26)
                dif = difference_series(ef, es)
                dea = exponential_moving_average(dif, 9)
                macd_histogram_series(dif, dea)
                detect_macd_signals(dif, dea)
            wilder_rsi(closes, 14)
    bench("细分合计", parts)

    def sma_only():
        for q in quotes:
            closes = [b.close for b in q]
            simple_moving_average(closes, 20)
            simple_moving_average(closes, 60)
    bench("3×SMA 中的 2 个", sma_only)

    def rsi_only():
        for q in quotes:
            closes = [b.close for b in q]
            wilder_rsi(closes, 14)
    bench("RSI", rsi_only)

    def ema_only():
        for q in quotes:
            closes = [b.close for b in q]
            if len(closes) >= 34:
                ef = exponential_moving_average(closes, 12)
                es = exponential_moving_average(closes, 26)
                dif = difference_series(ef, es)
                dea = exponential_moving_average(dif, 9)
                macd_histogram_series(dif, dea)
                detect_macd_signals(dif, dea)
    bench("MACD（EMA12/26/9+dif+hist+signal）", ema_only)


if __name__ == "__main__":
    asyncio.run(main())
