"""MA20 筛选路径耗时剖析（只读，直连本地 SQLite）。

把 `/screening/run` 里 `universe=a_share` + `MA20 > 10` 的每一步单独计时，
找出优化后**仍然**占时间的是哪一段。

数据库以只读方式打开（`mode=ro`），本脚本不写任何东西。
"""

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
from app.datasource.sqlite.quote_provider import SqliteQuoteProvider  # noqa: E402
from app.datasource.sqlite.market_provider import SqliteMarketProvider  # noqa: E402
from app.datasource.sqlite.financial_provider import SqliteFinancialProvider  # noqa: E402
from app.datasource.sqlite.valuation_provider import SqliteValuationProvider  # noqa: E402
from app.screening.engine import ScreeningEngine  # noqa: E402
from app.screening.universes.a_share import AShareUniverseProvider  # noqa: E402
from app.screening.universes import (  # noqa: E402
    TargetDataStatus,
    UniverseCapability,
    classify_target,
    required_capabilities,
)
from app.screening.validator import ScreeningValidator  # noqa: E402


class Timer:
    def __init__(self) -> None:
        self.marks: list[tuple[str, float]] = []
        self._last = time.perf_counter()

    def mark(self, label: str) -> None:
        now = time.perf_counter()
        self.marks.append((label, now - self._last))
        self._last = now

    def report(self) -> None:
        total = sum(delta for _, delta in self.marks)
        print(f"{'阶段':<44} {'耗时':>9}  {'占比':>7}")
        print("-" * 66)
        for label, delta in self.marks:
            share = (delta / total * 100) if total else 0.0
            print(f"{label:<44} {delta:>8.3f}s  {share:>6.1f}%")
        print("-" * 66)
        print(f"{'合计':<44} {total:>8.3f}s")


async def main() -> int:
    settings = Settings(_env_file=str(ANALYSIS / ".env"))
    print(f"stock_provider = {settings.stock_provider}")
    print(f"quote_days     = {settings.screening_quote_days}")

    database = _resolve_database(settings)
    repository = StockRepository(SqliteStockProvider(database))

    timer = Timer()
    await repository.load()
    timer.mark("1. repository.load() 股票列表")

    provider = AShareUniverseProvider(
        repository,
        SqliteQuoteProvider(database),
        SqliteFinancialProvider(database),
        SqliteValuationProvider(database),
        SqliteMarketProvider(database),
        quote_days=settings.screening_quote_days,
        quote_failure_threshold=settings.screening_quote_failure_threshold,
        financial_failure_threshold=settings.screening_financial_failure_threshold,
        valuation_failure_threshold=settings.screening_valuation_failure_threshold,
        market_failure_threshold=settings.screening_market_failure_threshold,
    )

    rule_payload = {
        "universe": "a_share",
        "logic": "and",
        "conditions": [{"field": "ma20", "operator": ">", "value": 10}],
    }
    report, rule = ScreeningValidator().inspect(rule_payload)
    assert rule is not None, report.errors
    required = required_capabilities(report.referenced_fields)
    print(f"required capabilities = {sorted(c.value for c in required)}")
    timer.mark("2. 校验规则")

    universe = await provider.load(required=required)
    timer.mark("3. provider.load()（取数 + 建 target）")

    targets = universe.targets_for(None)
    unavailable = universe.unavailable_for(None)
    timer.mark("4. targets_for / unavailable_for")

    statuses = {t.symbol: classify_target(t, report.referenced_fields) for t in targets}
    evaluated = sum(1 for s in statuses.values() if s is TargetDataStatus.EVALUATED)
    timer.mark("5. classify_target 全池")

    engine = ScreeningEngine(targets)
    outcome = engine.run(rule, market=None, limit=None, include_failed=True)
    timer.mark("6. engine.run() 逐只判断")

    print()
    timer.report()
    print()
    print(f"universe_size   = {len(targets) + len(unavailable)}")
    print(f"evaluated_count = {evaluated}")
    print(f"skipped_count   = {len(targets) - evaluated}")
    print(f"unavailable     = {len(unavailable)}")
    print(f"matched_count   = {outcome.matched_total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
