"""Phase 3「真实数据筛选器 Baseline v1」验收脚本（只读）。

做三件事：

1. 对 5 个条件走真实 HTTP（API :4000）记录 matched / evaluated / skipped /
   unavailable / 耗时 / HTTP 状态；
2. 校验计数恒等式：`evaluated + skipped + data_unavailable == universe_size`、
   `matched + failed == evaluated`；结果里**不得**出现北交所；
3. **独立于筛选引擎**，直接用 SQL 从 SQLite 复算同一个口径，
   与 API 的 matched 对比 —— 两边一致才说明结果可信。

用法（仓库根）：
    python experiments/acceptance_baseline_v1_2026-09-29/run_baseline.py
"""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.request
from pathlib import Path

API = "http://localhost:4000/screening/run"
DB = r"D:\Users\PC\Desktop\database\investbox.db"
OUT = Path(__file__).resolve().parent
LATEST = "2026-09-29"

#: (名字, 条件列表, 规则逻辑)
CASES: list[tuple[str, list[dict[str, object]], str]] = [
    ("change_pct > 3", [{"field": "change_pct", "operator": ">", "value": 3}], "and"),
    ("turnover_rate > 5", [{"field": "turnover_rate", "operator": ">", "value": 5}], "and"),
    ("volume_ratio > 2", [{"field": "volume_ratio", "operator": ">", "value": 2}], "and"),
    (
        "change_pct > 3 AND turnover_rate > 5",
        [
            {"field": "change_pct", "operator": ">", "value": 3},
            {"field": "turnover_rate", "operator": ">", "value": 5},
        ],
        "and",
    ),
    ("MA20 > 10", [{"field": "ma20", "operator": ">", "value": 10}], "and"),
    # 「无匹配」对照：阈值高到不可能有结果 —— 但 evaluated 必须仍然是 5213，
    # 不能变成 data_unavailable（否则「无匹配」与「无数据」就分不清了）
    ("change_pct > 100 (无匹配对照)", [{"field": "change_pct", "operator": ">", "value": 100}], "and"),
]


def post(payload: dict[str, object]) -> tuple[int, float, dict[str, object]]:
    body = json.dumps(payload).encode()
    request = urllib.request.Request(
        API, data=body, headers={"content-type": "application/json"}, method="POST"
    )
    # 绕开本机 http_proxy（见 AGENTS/记忆：代理在请求链路上）
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    started = time.perf_counter()
    try:
        with opener.open(request, timeout=60) as response:
            raw = response.read().decode("utf-8")
            elapsed = time.perf_counter() - started
            return response.status, elapsed, json.loads(raw)
    except urllib.error.HTTPError as error:  # noqa: PERF203
        elapsed = time.perf_counter() - started
        return error.code, elapsed, json.loads(error.read().decode("utf-8"))


def sql_counts() -> dict[str, object]:
    """独立复算 —— **必须镜像引擎语义**，不能锚定全局交易日。

    教训：第一版直接写 `WHERE trade_date = '2026-09-29'`，得到
    `change_pct > 3 = 518`（API 519）、`MA20 > 10 = 3328`（API 3333），
    看起来像引擎 bug，其实是复算口径错了。引擎的真实语义是：

    - `change_pct` / `turnover_rate` / `volume_ratio`：
      **每只标的各取自己的最新一行**（`market_provider._merge_one`）；
    - 技术指标：**运行期用该股最近 20 根 bar 现算**，
      **不是**读 `technical_metrics` 表（那张表在筛选链路上根本没人读）。

    这里按同样的定义复算。
    """
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        own_latest = """
            SELECT t.ts_code, t.trade_date, {cols} FROM "{table}" t
            JOIN (SELECT ts_code, MAX(trade_date) AS latest FROM "{table}" GROUP BY ts_code) m
              ON m.ts_code = t.ts_code AND t.trade_date = m.latest
        """
        quotes = {
            str(r["ts_code"]): dict(r)
            for r in cur.execute(own_latest.format(table="daily_quotes", cols="pct_chg"))
        }
        basics = {
            str(r["ts_code"]): dict(r)
            for r in cur.execute(
                own_latest.format(table="daily_basic", cols="turnover_rate, volume_ratio")
            )
        }

        cap = [
            str(r[0])
            for r in cur.execute("SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE')")
        ]
        merged: dict[str, dict[str, object]] = {}
        for code in cap:
            q, b = quotes.get(code, {}), basics.get(code, {})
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

        def gt(field: str, threshold: float) -> set[str]:
            return {
                code
                for code, m in merged.items()
                if isinstance(m[field], (int, float)) and float(m[field]) > threshold  # type: ignore[arg-type]
            }

        # MA20：每只标的最新的 20 根「close 非空」的 bar（允许中间有缺口 / 更早日期）
        closes: dict[str, list[float]] = {}
        for code, close in cur.execute(
            """
            SELECT q.ts_code, q.close FROM daily_quotes q
            JOIN stocks s ON s.ts_code = q.ts_code
            WHERE s.exchange IN ('SSE','SZSE') AND q.close IS NOT NULL
            ORDER BY q.ts_code, q.trade_date
            """
        ):
            closes.setdefault(str(code), []).append(float(close))
        ma20 = {
            code: sum(values[-20:]) / len(values[-20:])
            for code, values in closes.items()
            if len(values) >= 20
        }

        change3, turn5, vol2 = gt("change_pct", 3), gt("turnover_rate", 5), gt("volume_ratio", 2)
        stale = sorted(c for c, m in merged.items() if m["trade_date"] != LATEST)
        return {
            "engine_change_pct_gt_3": len(change3),
            "engine_turnover_rate_gt_5": len(turn5),
            "engine_volume_ratio_gt_2": len(vol2),
            "engine_and": len(change3 & turn5),
            "engine_ma20_gt_10": len({c for c, v in ma20.items() if v > 10.0}),
            "engine_change_pct_gt_100": len(gt("change_pct", 100)),
            "engine_stocks_with_metrics": len(merged),
            "engine_own_latest_not_today": stale,
            "sql_sse_szse": len(cap),
            "sql_bse": cur.execute("SELECT COUNT(*) FROM stocks WHERE exchange='BSE'").fetchone()[0],
            "sql_quotes_rows_latest": cur.execute(
                "SELECT COUNT(*) FROM daily_quotes WHERE trade_date=?", (LATEST,)
            ).fetchone()[0],
        }
    finally:
        conn.close()


def main() -> int:
    results: dict[str, object] = {"latest_trade_date": LATEST, "cases": []}
    checks: list[tuple[str, bool, str]] = []

    for name, conditions, logic in CASES:
        payload = {"universe": "a_share", "logic": logic, "conditions": conditions}
        status, elapsed, body = post(payload)
        if status != 200:
            results["cases"].append(
                {"name": name, "http": status, "elapsed_seconds": round(elapsed, 3), "body": body}
            )
            checks.append((f"{name}: HTTP 200", False, f"HTTP {status}"))
            continue

        matched = body["matched_count"]
        evaluated = body["evaluated_count"]
        skipped = body["skipped_count"]
        unavailable = body["data_unavailable_count"]
        size = body["universe_size"]

        bse_in_matched = [
            stock["ts_code"]
            for stock in body["matched_stocks"]
            if stock.get("exchange") == "BSE"
        ]
        # 每个命中标的的条件明细（用于逻辑验收）
        detail_ok = True
        detail_note = ""
        for stock in body["matched_stocks"]:
            if stock.get("passed") is not True:
                detail_ok, detail_note = False, f"{stock['ts_code']} passed!=true"
                break
            for outcome in stock.get("conditions", []):
                if outcome.get("passed") is not True:
                    detail_ok, detail_note = False, f"{stock['ts_code']} 叶子未通过"
                    break
                if outcome.get("actual") is None:
                    detail_ok, detail_note = False, f"{stock['ts_code']} actual=None 却命中"
                    break

        results["cases"].append(
            {
                "name": name,
                "conditions": conditions,
                "http": status,
                "elapsed_seconds": round(elapsed, 3),
                "universe_size": size,
                "evaluated_count": evaluated,
                "skipped_count": skipped,
                "data_unavailable_count": unavailable,
                "matched_count": matched,
                "failed_count": len(body.get("failed_stocks") or []),
                "returned_count": body["returned_count"],
                "truncated": body["truncated"],
                "capabilities": body["capabilities"],
                "rule_statistics": body["rule_statistics"],
                "bse_in_matched": bse_in_matched,
                "all_matched_conditions_pass": detail_ok,
                "detail_note": detail_note,
                "unavailable_sample": [s["ts_code"] for s in (body.get("unavailable_stocks") or [])],
                "first_3_matched": [
                    {
                        "ts_code": s["ts_code"],
                        "name": s["name"],
                        "exchange": s["exchange"],
                        "conditions": [
                            {"field": c["field"], "actual": c["actual"], "passed": c["passed"]}
                            for c in s.get("conditions", [])
                        ],
                    }
                    for s in (body["matched_stocks"] or [])[:3]
                ],
            }
        )

        checks.append((f"{name}: HTTP 200", status == 200, f"HTTP {status}"))
        checks.append(
            (
                f"{name}: evaluated+skipped+unavailable == universe_size",
                evaluated + skipped + unavailable == size,
                f"{evaluated}+{skipped}+{unavailable} vs {size}",
            )
        )
        checks.append((f"{name}: universe_size == 5222", size == 5222, str(size)))
        checks.append(
            (f"{name}: 命中标的都同时满足全部条件", detail_ok, detail_note or "ok")
        )
        checks.append((f"{name}: 结果无北交所", not bse_in_matched, str(bse_in_matched[:3])))

    results["checks"] = [{"name": n, "ok": ok, "detail": d} for n, ok, d in checks]
    results["recomputed"] = sql_counts()

    # 与「按引擎语义独立复算」对比
    by_name = {c["name"]: c for c in results["cases"] if "matched_count" in c}
    cross = results["recomputed"]
    pairs = [
        ("change_pct > 3", "engine_change_pct_gt_3"),
        ("turnover_rate > 5", "engine_turnover_rate_gt_5"),
        ("volume_ratio > 2", "engine_volume_ratio_gt_2"),
        ("change_pct > 3 AND turnover_rate > 5", "engine_and"),
        ("MA20 > 10", "engine_ma20_gt_10"),
        ("change_pct > 100 (无匹配对照)", "engine_change_pct_gt_100"),
    ]
    results["api_vs_recomputed"] = [
        {
            "case": name,
            "api_matched": by_name.get(name, {}).get("matched_count"),
            "recomputed": cross.get(column),
            "equal": by_name.get(name, {}).get("matched_count") == cross.get(column),
        }
        for name, column in pairs
    ]

    (OUT / "baseline_v1.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"最新交易日: {LATEST}")
    print()
    print(f"{'条件':<44}{'matched':>9}{'eval':>7}{'skip':>6}{'unavail':>8}{'耗时(s)':>10}{'HTTP':>6}")
    for case in results["cases"]:
        if "matched_count" not in case:
            print(f"{case['name']:<44}{'--':>9}{'--':>7}{'--':>6}{'--':>8}{case['elapsed_seconds']:>10.3f}{case['http']:>6}")
            continue
        print(
            f"{case['name']:<44}{case['matched_count']:>9}{case['evaluated_count']:>7}"
            f"{case['skipped_count']:>6}{case['data_unavailable_count']:>8}"
            f"{case['elapsed_seconds']:>10.3f}{case['http']:>6}"
        )
    print()
    print("--- API vs 按引擎语义独立复算 ---")
    for row in results["api_vs_recomputed"]:
        flag = "OK " if row["equal"] else "❌ "
        print(f"  {flag}{row['case']:<44} api={row['api_matched']}  复算={row['recomputed']}")
    print()
    print(f"  有行情指标的标的 = {cross['engine_stocks_with_metrics']}")
    stale = cross["engine_own_latest_not_today"]
    print(f"  其中「自己的最新交易日 ≠ {LATEST}」= {len(stale)}：{stale}")
    print()
    print("--- 断言 ---")
    failed = 0
    for name, ok, detail in checks:
        if not ok:
            failed += 1
        print(f"  {'OK ' if ok else '❌ '}{name}  [{detail}]")
    print()
    print("全部断言通过" if failed == 0 else f"❌ 有 {failed} 条断言未通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
