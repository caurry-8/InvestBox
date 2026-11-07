"""定位「API matched 数」与「直接 SQL 复算」的差异（只读）。

两个可疑点：
1. `change_pct > 3`：API 519 vs SQL 518；
2. `MA20 > 10`：API 3333 vs SQL 3328。

把两边的 ts_code 集合都取出来做集合差，再核对：
- `daily_quotes(2026-09-29)` 里有没有 `stocks` 表里不存在的 ts_code；
- 沪深股票池里有多少只**没有** 09-29 行情行（= `data_unavailable` 的口径）；
- `technical_metrics` 在 09-29 覆盖了多少只（MA20 的另一种来源）。
"""

from __future__ import annotations

import json
import sqlite3
import urllib.request

API = "http://localhost:4000/screening/run"
DB = r"D:\Users\PC\Desktop\database\investbox.db"
LATEST = "2026-09-29"


def api_matched(field: str, op: str, value: float) -> tuple[list[str], dict]:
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
    with opener.open(request, timeout=120) as response:
        body = json.loads(response.read().decode("utf-8"))
    return [s["ts_code"] for s in body["matched_stocks"]], body


def main() -> None:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    cur = conn.cursor()

    print("=" * 78)
    print("① change_pct > 3")
    print("=" * 78)
    api_codes, body = api_matched("change_pct", ">", 3)
    api_set = set(api_codes)
    sql_rows = cur.execute(
        """
        SELECT q.ts_code, q.pct_chg FROM daily_quotes q
        JOIN stocks s ON s.ts_code = q.ts_code
        WHERE q.trade_date = ? AND s.exchange IN ('SSE','SZSE') AND q.pct_chg > 3
        """,
        (LATEST,),
    ).fetchall()
    sql_set = {r[0] for r in sql_rows}
    print(f"API matched = {len(api_set)}   SQL = {len(sql_set)}")
    print(f"只在 API 里 ({len(api_set - sql_set)}): {sorted(api_set - sql_set)}")
    print(f"只在 SQL 里 ({len(sql_set - api_set)}): {sorted(sql_set - api_set)}")
    if api_set - sql_set:
        for code in sorted(api_set - sql_set):
            row = cur.execute(
                "SELECT ts_code, trade_date, pct_chg FROM daily_quotes WHERE ts_code=? AND trade_date=?",
                (code, LATEST),
            ).fetchone()
            st = cur.execute("SELECT exchange, name FROM stocks WHERE ts_code=?", (code,)).fetchone()
            print(f"    {code}: quotes={row}  stocks={st}")
            # 该标的所有 09-29 前后的行
            around = cur.execute(
                "SELECT trade_date, pct_chg FROM daily_quotes WHERE ts_code=? "
                "AND trade_date >= '2026-09-20' ORDER BY trade_date",
                (code,),
            ).fetchall()
            print(f"      近几日: {around}")

    print()
    print("=" * 78)
    print("② MA20 > 10")
    print("=" * 78)
    api_ma_codes, body_ma = api_matched("ma20", ">", 10)
    api_ma = set(api_ma_codes)
    # 引擎是自己用 daily_quotes 最近 20 根算的？先看 technical_metrics
    tm_rows = cur.execute(
        """
        SELECT t.ts_code, t.ma20 FROM technical_metrics t
        JOIN stocks s ON s.ts_code = t.ts_code
        WHERE t.trade_date = ? AND s.exchange IN ('SSE','SZSE') AND t.ma20 > 10
        """,
        (LATEST,),
    ).fetchall()
    tm_set = {r[0] for r in tm_rows}
    print(f"API matched = {len(api_ma)}   technical_metrics(ma20>10) = {len(tm_set)}")
    print(f"只在 API ({len(api_ma - tm_set)}): {sorted(api_ma - tm_set)[:20]}")
    print(f"只在 TM  ({len(tm_set - api_ma)}): {sorted(tm_set - api_ma)[:20]}")

    # 用 daily_quotes 最近 20 个交易日收盘价自己算 MA20，与两边比
    dates = [
        r[0]
        for r in cur.execute(
            "SELECT DISTINCT trade_date FROM daily_quotes WHERE trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT 20",
            (LATEST,),
        )
    ]
    print(f"最近 20 个交易日: {dates[0]} … {dates[-1]}（共 {len(dates)}）")
    tail = cur.execute(
        """
        SELECT q.ts_code, q.close FROM daily_quotes q
        JOIN stocks s ON s.ts_code = q.ts_code
        WHERE q.trade_date IN (SELECT DISTINCT trade_date FROM daily_quotes
                               WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 20)
          AND s.exchange IN ('SSE','SZSE')
        ORDER BY q.ts_code, q.trade_date
        """,
        (LATEST,),
    ).fetchall()
    per: dict[str, list[float]] = {}
    for code, close in tail:
        if close is None:
            continue
        per.setdefault(code, []).append(float(close))
    own = {
        code: sum(values) / len(values)
        for code, values in per.items()
        if len(values) == len(dates)
    }
    own_set = {code for code, value in own.items() if value > 10.0}
    print(f"自己用 daily_quotes 算 MA20 > 10 = {len(own_set)}")
    print(f"  只在 API ({len(api_ma - own_set)}): {sorted(api_ma - own_set)[:20]}")
    print(f"  只在 自算 ({len(own_set - api_ma)}): {sorted(own_set - api_ma)[:20]}")

    print()
    print("=" * 78)
    print("③ 口径核对")
    print("=" * 78)
    phantom = cur.execute(
        "SELECT COUNT(*) FROM daily_quotes q WHERE q.trade_date=? "
        "AND NOT EXISTS (SELECT 1 FROM stocks s WHERE s.ts_code=q.ts_code)",
        (LATEST,),
    ).fetchone()[0]
    print(f"daily_quotes({LATEST}) 里 stocks 表没有的 ts_code 数 = {phantom}")
    for row in cur.execute(
        "SELECT q.ts_code FROM daily_quotes q WHERE q.trade_date=? "
        "AND NOT EXISTS (SELECT 1 FROM stocks s WHERE s.ts_code=q.ts_code)",
        (LATEST,),
    ):
        print(f"    {row[0]}")

    no_row = cur.execute(
        """
        SELECT COUNT(*) FROM stocks s WHERE s.exchange IN ('SSE','SZSE')
          AND NOT EXISTS (SELECT 1 FROM daily_quotes q
                          WHERE q.ts_code=s.ts_code AND q.trade_date=?)
        """,
        (LATEST,),
    ).fetchone()[0]
    print(f"沪深股票池里没有 {LATEST} 行情行的只数 = {no_row}")

    api_unavail = [s["ts_code"] for s in body["unavailable_stocks"]]
    print(f"API data_unavailable_count = {body['data_unavailable_count']}  {api_unavail}")

    print()
    print(f"technical_metrics 覆盖 {LATEST}:")
    for row in cur.execute(
        """
        SELECT s.exchange, COUNT(*) FROM technical_metrics t
        JOIN stocks s ON s.ts_code=t.ts_code
        WHERE t.trade_date=? GROUP BY s.exchange
        """,
        (LATEST,),
    ):
        print(f"    {row[0]}: {row[1]}")
    print(f"technical_metrics 在 {LATEST} 的 ma20 为 NULL 的只数 = " + str(
        cur.execute(
            "SELECT COUNT(*) FROM technical_metrics WHERE trade_date=? AND ma20 IS NULL",
            (LATEST,),
        ).fetchone()[0]
    ))

    conn.close()


if __name__ == "__main__":
    main()
