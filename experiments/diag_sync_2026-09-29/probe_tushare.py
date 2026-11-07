"""只读探针：直接问 Tushare「这几天到底有没有日线数据」。

**不碰数据库、不写任何东西、不改任何代码。** 只用 `daily` 这一个接口
（本地 45 次/分钟，调用成本可忽略）。

**刻意不调 `trade_cal`**：它在 121 积分下是 1 次/分钟 ~ 1 次/小时、
窗口不稳定（见 `app/sync/date_loop.py` 的说明）。这里是诊断，
不该把那一份额度占掉 —— 真正的修复（跑一次 sync）第一步就要用 `trade_cal`。

用法：
    cd services/analysis && ./.venv/Scripts/python.exe ../../experiments/diag_sync_2026-09-29/probe_tushare.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "services" / "analysis"))

from app.config import get_settings  # noqa: E402
from app.sync.datasource import TushareBulkClient, TushareBulkFetchError  # noqa: E402

#: 2026-09-25 法定节假日、09-26 周六 —— 两个「确定没有数据」的日子当对照组，
#: 用来验证「返回 0 行」确实等于「那天不是交易日 / 没有数据」
DATES: tuple[tuple[str, str], ...] = (
    ("20260925", "周五 —— 已知节假日（对照组）"),
    ("20260926", "周六 —— 周末（对照组）"),
    ("20260928", "周一 —— 待查"),
    ("20260929", "周二 —— 今天，待查"),
)


async def main() -> int:
    settings = get_settings()
    if not settings.tushare_token:
        print("未配置 TUSHARE_TOKEN，无法探测。")
        return 2

    client = TushareBulkClient(settings.tushare_token, timeout=settings.stock_request_timeout)
    print(f"接口=daily（trade_date 单日）  本地节流=45 次/分钟\n")
    print(f"{'日期':<12}{'行数':>8}  说明")
    print("-" * 72)

    for compact, note in DATES:
        try:
            rows = await client.fetch_daily_quotes(trade_date=compact)
        except TushareBulkFetchError as error:
            print(f"{compact:<12}{'ERR':>8}  {note}")
            print(f"              -> {type(error).__name__}: {str(error)[:220]}")
            continue

        print(f"{compact:<12}{len(rows):>8}  {note}")
        if rows:
            sample = rows[0]
            keys = ("ts_code", "trade_date", "close", "pct_chg", "vol")
            print("              首行: " + ", ".join(f"{k}={sample.get(k)}" for k in keys))
            hs = [r for r in rows if str(r.get("ts_code", "")).endswith((".SH", ".SZ"))]
            print(f"              其中沪深（.SH/.SZ）={len(hs)} 行，全市场={len(rows)} 行")

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
