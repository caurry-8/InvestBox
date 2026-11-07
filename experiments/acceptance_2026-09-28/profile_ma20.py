"""MA20 技术筛选路径的耗时分解（只读）—— **优化后**走真实 Provider 代码路径。

跑法（仓库根）：
    services/analysis/.venv/Scripts/python.exe experiments/acceptance_2026-09-28/profile_ma20.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "services" / "analysis"))

from app.config import Settings  # noqa: E402
from app.deps import _resolve_database, create_quote_provider, create_repository  # noqa: E402
from app.indicators.technical import compute_technical_metrics  # noqa: E402


async def main() -> None:
    settings = Settings(_env_file=str(REPO / "services" / "analysis" / ".env"))
    repo = create_repository(settings)
    await repo.load()
    stocks = [s for s in repo.stocks if s.exchange.value in ("SSE", "SZSE")]
    symbols = [s.symbol for s in stocks]
    print(f"股票池: {len(symbols)} 只（沪深）")

    provider = create_quote_provider(settings)
    days = settings.screening_quote_days
    print(f"quote_days = {days}")

    # --- 阶段 A: 真实批量取数（SQL + 行 -> DailyQuote） ---
    t0 = time.perf_counter()
    quotes_by_symbol = await provider.fetch_daily_quotes_many(symbols, days=days)
    t_fetch = time.perf_counter() - t0
    total = sum(len(v) for v in quotes_by_symbol.values())
    print(f"\n[阶段 A] fetch_daily_quotes_many（SQL + 对象构造 + 窗口）: {t_fetch*1000:.1f} ms")
    print(f"    返回标的 {len(quotes_by_symbol)}，行情总行数 {total}")

    # --- 阶段 B: 技术指标 ---
    t0 = time.perf_counter()
    metrics = {}
    for sym, qs in quotes_by_symbol.items():
        if qs:
            metrics[sym] = compute_technical_metrics(qs)
    t_ind = time.perf_counter() - t0
    print(f"[阶段 B] compute_technical_metrics（全池）           : {t_ind*1000:.1f} ms")

    t_all = t_fetch + t_ind
    print("\n" + "=" * 68)
    print(f"  技术路径合计: {t_all*1000:.1f} ms")
    print(f"    取数+构造 {t_fetch*1000:8.1f} ms  ({t_fetch/t_all*100:4.1f}%)")
    print(f"    指标计算  {t_ind*1000:8.1f} ms  ({t_ind/t_all*100:4.1f}%)")

    # 抽样校验：MA20 与「完整数列取尾」逐位一致
    from app.indicators.series import simple_moving_average, trend_of, last_defined
    import random

    random.seed(0)
    sample = random.sample([q for q in quotes_by_symbol.values() if q], 200)
    mismatches = 0
    for qs in sample:
        closes = [b.close for b in sorted(qs, key=lambda b: b.trade_date)]
        full = simple_moving_average(closes, 20)
        m = compute_technical_metrics(qs)
        if m.ma20 != last_defined(full) or m.ma20_trend != trend_of(full):
            mismatches += 1
    print(f"\n[校验] 抽样 200 只：MA20/ma20_trend 与完整数列不一致 = {mismatches}")


if __name__ == "__main__":
    asyncio.run(main())
