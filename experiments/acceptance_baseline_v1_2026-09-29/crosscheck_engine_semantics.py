"""按**引擎的真实语义**独立复算，与 API 的 matched 数对账（只读）。

引擎语义（来自 `app/datasource/sqlite/market_provider.py::_merge_one`
与 `app/screening/technical_adapter.py`）：

1. `change_pct` / `turnover_rate` / `volume_ratio`
   —— **每只标的各取自己的最新交易日那一行**（不是全库锚定同一天）：

   ```
   quote_date = 该股 daily_quotes 的 MAX(trade_date)
   basic_date = 该股 daily_basic  的 MAX(trade_date)
   trade_date = max(quote_date, basic_date)        # 该股自己的「当日」
   change_pct    = pct_chg        if quote_date == trade_date else None
   turnover_rate = turnover_rate  if basic_date == trade_date else None
   ```

   → 关键推论：停牌/当日无数据的标的，用的是**它自己上一个有数据的交易日**的值；
     `trade_date` 不一致的那一边则为 `None`（= 数据不足）。
2. 技术指标 —— **不是**读 `technical_metrics` 表，而是运行期
   `QuoteProvider` 取该股最近 N 根 bar → `compute_technical_metrics`。
   MA20 因此是「该股自己最近 20 根 bar（允许中间有缺口）」的收盘均值。

本脚本按上面的定义复算，再与 API 对比。
"""

from __future__ import annotations

import json
import sqlite3
import urllib.request
from collections import defaultdict
from datetime import date

API = "http://localhost:4000/screening/run"
DB = r"D:\Users\PC\Desktop\database\investbox.db"
LATEST = "2026-09-29"
MA_WINDOW = 20


def api_run(field: str, op: str, value: float) -> dict:
    payload = {
        "universe": "a_share",
        "logic": "and",
        "conditions": [{"field": field, "operator": op, "value": value}],
    }
    request = urllib.request.Request(
        API, data=json.dumps(payload).encode(),
        headers={"content-type": "application/json"}, method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=180) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cap = {r[0] for r in cur.execute("SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE')")}
    print(f"沪深股票池 = {len(cap)}")

    # ---------- 1) 每只标的自己的最新一行 ----------
    def own_latest(table: str, columns: str) -> dict[str, dict[str, object]]:
        sql = f"""
            SELECT t.ts_code, t.trade_date, {columns} FROM "{table}" t
            JOIN (SELECT ts_code, MAX(trade_date) AS latest FROM "{table}" GROUP BY ts_code) m
              ON m.ts_code = t.ts_code AND t.trade_date = m.latest
        """
        return {str(r["ts_code"]): dict(r) for r in cur.execute(sql)}

    q_latest = own_latest("daily_quotes", "pct_chg")
    b_latest = own_latest("daily_basic", "turnover_rate, volume_ratio")

    merged: dict[str, dict[str, object]] = {}
    for code in cap:
        q, b = q_latest.get(code, {}), b_latest.get(code, {})
        qd, bd = q.get("trade_date"), b.get("trade_date")
        candidates = [d for d in (qd, bd) if d]
        if not candidates:
            continue
        td = max(candidates)
        merged[code] = {
            "trade_date": td,
            "change_pct": q.get("pct_chg") if qd == td else None,
            "turnover_rate": b.get("turnover_rate") if bd == td else None,
            "volume_ratio": b.get("volume_ratio") if bd == td else None,
        }

    stale_codes = sorted(c for c, m in merged.items() if m["trade_date"] != LATEST)
    print(f"有行情指标的标的 = {len(merged)}；其中「自己的最新日 ≠ {LATEST}」= {len(stale_codes)}")
    for code in stale_codes:
        row = cur.execute("SELECT name, exchange FROM stocks WHERE ts_code=?", (code,)).fetchone()
        print(
            f"    {code} {row[1]} {row[0]}: 取值日={merged[code]['trade_date']} "
            f"pct_chg={merged[code]['change_pct']} turnover={merged[code]['turnover_rate']} "
            f"vol_ratio={merged[code]['volume_ratio']}"
        )

    # ---------- 2) 按引擎语义复算 5 个条件 ----------
    def gt(field: str, threshold: float) -> set[str]:
        return {
            code
            for code, m in merged.items()
            if isinstance(m[field], (int, float)) and float(m[field]) > threshold  # type: ignore[arg-type]
        }

    calc = {
        "change_pct > 3": gt("change_pct", 3),
        "turnover_rate > 5": gt("turnover_rate", 5),
        "volume_ratio > 2": gt("volume_ratio", 2),
        "change_pct > 3 AND turnover_rate > 5": gt("change_pct", 3) & gt("turnover_rate", 5),
    }

    # ---------- 3) MA20：每只标的自取最近 20 根 bar 算 SMA ----------
    dates = [
        r[0]
        for r in cur.execute(
            "SELECT DISTINCT trade_date FROM daily_quotes WHERE trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            (LATEST, MA_WINDOW),
        )
    ]
    threshold_date = min(dates)
    closes: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for code, td, close in cur.execute(
        """
        SELECT q.ts_code, q.trade_date, q.close FROM daily_quotes q
        JOIN stocks s ON s.ts_code = q.ts_code
        WHERE s.exchange IN ('SSE','SZSE') AND q.trade_date >= ?
        """,
        (threshold_date,),
    ):
        if close is not None:
            closes[str(code)].append((str(td), float(close)))
    ma20: dict[str, float] = {}
    for code, rows in closes.items():
        rows.sort()
        tail = rows[-MA_WINDOW:]
        ma20[code] = sum(v for _, v in tail) / len(tail)
    # 不足 20 根 → 引擎会算不出来（跳过），这里也剔除
    ma20 = {c: v for c, v in ma20.items() if len(closes[c]) >= MA_WINDOW}
    calc["MA20 > 10"] = {c for c, v in ma20.items() if v > 10.0}

    # ---------- 4) 对账 ----------
    print()
    print(f"{'条件':<44}{'API':>7}{'复算':>8}{'一致':>7}{'差集(API-复算)':>16}")
    all_ok = True
    report: dict[str, object] = {}
    for name, field, op, value in [
        ("change_pct > 3", "change_pct", ">", 3),
        ("turnover_rate > 5", "turnover_rate", ">", 5),
        ("volume_ratio > 2", "volume_ratio", ">", 2),
        ("change_pct > 3 AND turnover_rate > 5", "change_pct", ">", 3),
        ("MA20 > 10", "ma20", ">", 10),
    ]:
        body = api_run(field, op, value)
        api_set = {s["ts_code"] for s in body["matched_stocks"]}
        calc_set = calc[name]
        same = api_set == calc_set
        all_ok = all_ok and same
        extra = sorted(api_set - calc_set)
        print(f"{name:<44}{len(api_set):>7}{len(calc_set):>8}{('OK' if same else 'DIFF'):>7}{len(extra):>10}")
        report[name] = {
            "api": len(api_set),
            "recomputed": len(calc_set),
            "equal": same,
            "api_only": extra,
            "calc_only": sorted(calc_set - api_set),
            "api_counts": {
                k: body[k]
                for k in (
                    "universe_size",
                    "evaluated_count",
                    "skipped_count",
                    "data_unavailable_count",
                    "matched_count",
                )
            },
        }
        if extra and len(extra) <= 8:
            for code in extra:
                row = cur.execute(
                    "SELECT t.trade_date, t.pct_chg FROM daily_quotes t WHERE t.ts_code=? "
                    "AND t.trade_date=(SELECT MAX(trade_date) FROM daily_quotes WHERE ts_code=?)",
                    (code, code),
                ).fetchone()
                print(f"      API-only {code}: 该股最新行情 {row}  复算MA20={ma20.get(code)}")

    # ---------- 5) 两个具体案例的条件明细 ----------
    print()
    print("--- 600293.SH 在三元组条件下的实际取值（API 口径）---")
    for field in ("change_pct", "turnover_rate"):
        body = api_run(field, ">", 3 if field == "change_pct" else 5)
        detail = next(
            (s for s in body["matched_stocks"] + body["failed_stocks"] if s["ts_code"] == "600293.SH"),
            None,
        )
        print(f"  {field}: {json.dumps(detail, ensure_ascii=False) if detail else '既不在 matched 也不在 failed'}")

    (__import__("pathlib").Path(__file__).resolve().parent / "crosscheck.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print()
    print("全部一致" if all_ok else "❌ 仍有差异，见 crosscheck.json")
    conn.close()


if __name__ == "__main__":
    main()
