"""MA20 性能优化：**新旧两条实现路径的逐位等价性验证**（只读，不改数据库）。

做法：把「优化前的写法」与「优化后的写法」在同一进程里各跑一遍，
在**全部沪深 5222 只标的**的真实数据上逐字段比较。

优化前的写法都还在源码里（`simple_moving_average` / `_to_quotes` /
`apply_days_window` / `list_for_symbol`），所以不需要 stash 就能对照。

数据库用 `mode=ro` 打开：本脚本**不写任何东西**。
"""

from __future__ import annotations

import sqlite3
import statistics
import sys
import time
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "services" / "analysis"))

from app.datasource.quote_provider import apply_days_window  # noqa: E402
from app.datasource.sqlite.quote_provider import (  # noqa: E402
    _to_quotes,
    _to_quotes_for_symbol,
)
from app.indicators.models import TechnicalMetrics  # noqa: E402
from app.indicators.series import (  # noqa: E402
    last_defined,
    simple_moving_average,
    simple_moving_average_tail,
    trend_of,
)
from app.indicators.technical import (  # noqa: E402
    MA20_PERIOD,
    MA60_PERIOD,
    VOLUME_MA_PERIOD,
    compute_technical_metrics,
)
from app.storage.connection import DatabaseConnection  # noqa: E402
from app.storage.repository import DailyQuoteRepository  # noqa: E402

DB_PATH = Path(r"D:\Users\PC\Desktop\database\investbox.db")
QUOTE_DAYS = 120

failures: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        failures.append(message)


def open_readonly() -> DatabaseConnection:
    raw = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    raw.row_factory = sqlite3.Row
    return DatabaseConnection(raw)


# ---------------------------------------------------------------- 参考实现


def reference_technical_metrics(quotes) -> TechnicalMetrics:
    """**优化前**的 `compute_technical_metrics`：先算完整 SMA 数列再取尾部。

    只还原被改动的那几行；MACD / RSI / prepare_quotes 与生产代码共用。
    """
    from app.indicators.technical import _compute_macd, prepare_quotes
    from app.indicators.series import wilder_rsi

    bars = prepare_quotes(quotes)
    closes = [bar.close for bar in bars]
    volumes = [bar.volume for bar in bars]

    ma20_series = simple_moving_average(closes, MA20_PERIOD)
    ma60_series = simple_moving_average(closes, MA60_PERIOD)
    volume_ma_series = simple_moving_average(volumes, VOLUME_MA_PERIOD)

    macd_dif, macd_dea, macd_histogram, macd_signal = _compute_macd(closes)
    rsi_series = wilder_rsi(closes, RSI_PERIOD_REF)

    latest = bars[-1]
    return TechnicalMetrics(
        symbol=latest.symbol,
        trade_date=latest.trade_date,
        bar_count=len(bars),
        price_basis=_price_basis(),
        ma20=last_defined(ma20_series),
        ma60=last_defined(ma60_series),
        ma20_trend=trend_of(ma20_series),
        ma60_trend=trend_of(ma60_series),
        macd=macd_histogram,
        macd_dif=macd_dif,
        macd_dea=macd_dea,
        macd_signal=macd_signal,
        rsi=last_defined(rsi_series),
        volume=latest.volume,
        volume_ma20=last_defined(volume_ma_series),
    )


def _price_basis():
    from app.indicators.models import PriceBasis

    return PriceBasis.RAW


RSI_PERIOD_REF = 14


# ---------------------------------------------------------------- 主流程


def main() -> int:
    if not DB_PATH.exists():
        print(f"数据库不存在：{DB_PATH}")
        return 2

    conn = open_readonly()
    repo = DailyQuoteRepository(conn)

    symbols: list[str] = []
    with conn.raw:
        rows = conn.raw.execute(
            "SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE') ORDER BY ts_code"
        ).fetchall()
        symbols = [str(row[0]) for row in rows]
    print(f"沪深标的数：{len(symbols)}")

    # -------------------------------------------------- 1) SMA 尾部等价
    print("\n[1] simple_moving_average_tail 与「完整数列取尾」逐位比较")
    sma_checked = 0
    for ts_code in symbols:
        rows_dict = repo.list_for_symbol(ts_code)
        if not rows_dict:
            continue
        closes = [float(r["close"]) for r in rows_dict]
        volumes = [float(r["volume"]) for r in rows_dict]
        for values, window in (
            (closes, MA20_PERIOD),
            (closes, MA60_PERIOD),
            (volumes, VOLUME_MA_PERIOD),
        ):
            full_tail = simple_moving_average(values, window)[-2:]
            new_tail = simple_moving_average_tail(values, window, 2)
            if full_tail != new_tail:
                failures.append(
                    f"SMA 尾部不一致 {ts_code} window={window}: {full_tail} != {new_tail}"
                )
                break
        sma_checked += 1
    print(f"    比较了 {sma_checked} 只标的 × 3 条 SMA（逐位相同，含 None 与浮点位模式）")

    # -------------------------------------------------- 2) 行情对象构造等价
    print("\n[2] _to_quotes_for_symbol 与「_to_quotes + apply_days_window」逐位比较")
    quote_checked = 0
    for ts_code in symbols:
        dict_rows = repo.list_for_symbol(ts_code)
        tuple_rows = repo.list_rows_for_symbol(ts_code)
        # 两种读取本身应给出同样的内容（字典按 _QUOTE_COLUMNS 顺序取值）
        if [tuple(r.values()) for r in dict_rows] != [tuple(r) for r in tuple_rows]:
            failures.append(f"list_for_symbol 与 list_rows_for_symbol 行内容不一致：{ts_code}")
            continue

        old = apply_days_window(_to_quotes(dict_rows), QUOTE_DAYS)
        new = _to_quotes_for_symbol(ts_code, tuple_rows, QUOTE_DAYS)
        if old != new:
            failures.append(
                f"行情对象不一致 {ts_code}: old={len(old)} new={len(new)}"
                f" first_diff={_first_diff(old, new)}"
            )
            continue
        # days=None 也要一致
        old_all = _to_quotes(dict_rows)
        new_all = _to_quotes_for_symbol(ts_code, tuple_rows, None)
        if old_all != new_all:
            failures.append(f"行情对象不一致(days=None) {ts_code}")
            continue
        quote_checked += 1
    print(f"    比较了 {quote_checked} 只标的的行情对象序列（含 days=120 与 days=None）")

    # -------------------------------------------------- 3) 技术指标等价
    print("\n[3] compute_technical_metrics 与「优化前实现」逐字段比较")
    metrics_checked = 0
    skipped_no_data = 0
    for ts_code in symbols:
        tuple_rows = repo.list_rows_for_symbol(ts_code)
        quotes = _to_quotes_for_symbol(ts_code, tuple_rows, QUOTE_DAYS)
        if not quotes:
            skipped_no_data += 1
            continue
        new = compute_technical_metrics(quotes)
        old = reference_technical_metrics(quotes)
        if old != new:
            failures.append(f"技术指标不一致 {ts_code}:\n    old={old}\n    new={new}")
            continue
        metrics_checked += 1
    print(f"    比较了 {metrics_checked} 只标的技术指标（无行情跳过 {skipped_no_data} 只）")

    # -------------------------------------------------- 4) 批量路径计时
    print("\n[4] 批量取数耗时（新路径，真实全池）")
    t0 = time.perf_counter()
    with open_readonly() as conn2:
        repo2 = DailyQuoteRepository(conn2)
        for ts_code in symbols:
            repo2.list_rows_for_symbol(ts_code)
    t1 = time.perf_counter()
    print(f"    一个连接跑完 {len(symbols)} 条 SQL：{t1 - t0:.2f}s")

    conn.close()

    # -------------------------------------------------- 汇总
    print("\n" + "=" * 60)
    if failures:
        print(f"❌ 发现 {len(failures)} 处不一致：")
        for item in failures[:20]:
            print("   -", item)
        return 1
    print("✅ 全部逐位一致，未发现任何口径变化")
    return 0


def _first_diff(old, new):
    for index, (a, b) in enumerate(zip(old, new)):
        if a != b:
            return f"{index}({a!r} vs {b!r})"
    return f"length {len(old)} vs {len(new)}"


if __name__ == "__main__":
    raise SystemExit(main())
