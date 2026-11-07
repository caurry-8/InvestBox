"""真实数据的「无交易日历 → daily 回退」端到端验证（**会写库**）。

这是本轮任务里**唯一**允许的数据写入：把 2026-09-28 / 2026-09-29 的真实
行情补进 `daily_quotes`（此前库里停在 2026-09-24）。

刻意**不请求 `trade_cal`**（保住 121 积分账号那 1 次/分钟 ~ 1 次/小时的配额）：
把客户端的 `fetch_trade_calendar` 替换成「抛 40203 限频」，
复现真实故障（2026-09-26 那轮的实际报文），于是 `DailyQuoteSync` 必须走
回退路径。除这一次替换之外，**`daily` 走真实网络、真实 token、真实限流器**。

用法（必须在 services/analysis 下运行，否则读不到 .env）：

    ./.venv/Scripts/python.exe ../../experiments/sync_fallback_2026-09-29/run_fallback_sync.py
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "analysis"))

from app.config import get_settings  # noqa: E402
from app.storage.connection import Database  # noqa: E402
from app.sync.cli import _resolve_db_path  # noqa: E402
from app.sync.datasource import TushareApiError, TushareBulkClient  # noqa: E402
from app.sync.errors import TushareErrorKind  # noqa: E402
from app.sync.orchestrator import build_rate_limit_policies  # noqa: E402
from app.sync.sync_quotes import DailyQuoteSync  # noqa: E402

#: 2026-09-26 那轮真实收到的 40203 原文
RATE_LIMIT_MESSAGE = (
    "Tushare 返回错误码 40203：抱歉，您访问接口(trade_cal)频率超限(1次/分钟)，"
    "具体频次详情：https://tushare.pro/document/1?doc_id=108。（接口=trade_cal；HTTP 402）"
)


def _readonly_counts(db_path: Path) -> dict[str, object]:
    """只读快照，用于对照「写入前 / 写入后」。"""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        per_day = list(
            cur.execute(
                "SELECT trade_date, COUNT(*) FROM daily_quotes "
                "WHERE trade_date >= '2026-09-20' GROUP BY trade_date ORDER BY trade_date"
            )
        )
        latest = cur.execute("SELECT MAX(trade_date) FROM daily_quotes").fetchone()[0]
        total = cur.execute("SELECT COUNT(*) FROM daily_quotes").fetchone()[0]
        return {"per_day": per_day, "latest": latest, "total": total}
    finally:
        conn.close()


def main() -> int:
    settings = get_settings()
    db_path = _resolve_db_path(None, settings) or Database().path
    print(f"[db] {db_path}")
    print(f"[db] 写入前：{_readonly_counts(db_path)}")
    print()

    database = Database(path=db_path)
    bulk = TushareBulkClient(
        settings.tushare_token,
        timeout=settings.stock_request_timeout,
        policies=build_rate_limit_policies(settings),
    )

    calls: list[str] = []

    async def failing_trade_cal(*, start_date: str, end_date: str) -> list[str]:
        """**不发任何 HTTP 请求** —— 直接复现 40203，省下 trade_cal 配额。"""
        calls.append("trade_cal(blocked)")
        raise TushareApiError(
            RATE_LIMIT_MESSAGE,
            api_name="trade_cal",
            kind=TushareErrorKind.RATE_LIMITED,
            tushare_code=40203,
            http_status=402,
        )

    bulk.fetch_trade_calendar = failing_trade_cal  # type: ignore[method-assign]

    sync = DailyQuoteSync(
        database,
        bulk,
        bootstrap_lookback_days=settings.sync_lookback_days,
        max_dates_per_run=settings.sync_daily_max_dates_per_run,
        fallback_window_days=settings.sync_fallback_window_days,
    )
    outcome = asyncio.run(sync.sync())

    print("[outcome]")
    for key, value in outcome.to_dict().items():
        print(f"  {key}: {value}")
    print(f"  trade_cal 请求次数: {len(calls)}（刻意短路，0 次真实请求）")
    print()

    after = _readonly_counts(db_path)
    print(f"[db] 写入后：{after}")

    # 覆盖质量：沪深 5222 只里，2026-09-29 实际有多少只有数据
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT s.exchange, COUNT(*) FROM daily_quotes q "
            "JOIN stocks s ON s.ts_code = q.ts_code "
            "WHERE q.trade_date = '2026-09-29' GROUP BY s.exchange"
        ).fetchall()
        print(f"[coverage] 2026-09-29 按交易所：{rows}")
        ok = cur.execute(
            "SELECT COUNT(*) FROM daily_quotes q JOIN stocks s ON s.ts_code = q.ts_code "
            "WHERE q.trade_date = '2026-09-29' AND s.exchange IN ('SSE','SZSE')"
        ).fetchone()[0]
        bse = cur.execute(
            "SELECT COUNT(*) FROM daily_quotes q JOIN stocks s ON s.ts_code = q.ts_code "
            "WHERE q.trade_date = '2026-09-29' AND s.exchange = 'BSE'"
        ).fetchone()[0]
        print(f"[coverage] 沪深 = {ok}；北交所（不参与筛选，仍原样入库）= {bse}")
    finally:
        conn.close()

    return 0 if outcome.status == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
