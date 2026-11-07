"""验收用只读快照脚本。

用法：
    python snapshot.py <输出 json 路径> [标签]

只读 SELECT，绝不写入任何表；不 import 生产 app 包，直接用 sqlite3，
避免任何副作用（不初始化 schema、不建连接池）。
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

DB = Path(r"D:\Users\PC\Desktop\database\investbox.db")

TABLES = [
    "stocks",
    "daily_quotes",
    "daily_basic",
    "financial_metrics",
    "valuation_metrics",
    "technical_metrics",
    "sync_state",
    "sync_records",
]

# 沪深两市（北交所 BSE 本次不纳入口径）
TARGET_EXCHANGES = ("SSE", "SZSE")


def q(cur: sqlite3.Cursor, sql: str, args: tuple = ()) -> list[tuple]:
    return list(cur.execute(sql, args))


def main() -> int:
    out_path = Path(sys.argv[1])
    label = sys.argv[2] if len(sys.argv) > 2 else ""
    uri = f"file:{DB.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    cur = conn.cursor()
    snap: dict = {"label": label, "database_path": str(DB)}

    # 1. 表计数
    counts = {}
    for t in TABLES:
        try:
            counts[t] = cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        except sqlite3.Error as exc:  # 表可能不存在
            counts[t] = f"ERROR: {exc}"
    snap["counts"] = counts

    # 2. 交易所分布 + 沪深目标范围
    by_exchange = dict(q(cur, "SELECT exchange, COUNT(*) FROM stocks GROUP BY exchange"))
    snap["stocks_by_exchange"] = by_exchange
    snap["target_universe"] = {
        "exchanges": list(TARGET_EXCHANGES),
        "count": sum(by_exchange.get(e, 0) for e in TARGET_EXCHANGES),
        "bse_ignored": by_exchange.get("BSE", 0),
        "all": sum(by_exchange.values()),
    }

    # 3. daily_quotes 日期分布（最近 15 个交易日）
    snap["daily_quotes_latest_dates"] = [
        {"trade_date": d, "rows": n}
        for d, n in q(
            cur,
            "SELECT trade_date, COUNT(*) FROM daily_quotes "
            "GROUP BY trade_date ORDER BY trade_date DESC LIMIT 15",
        )
    ]
    rng = cur.execute(
        "SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM daily_quotes"
    ).fetchone()
    snap["daily_quotes_range"] = {"min": rng[0], "max": rng[1], "rows": rng[2]}

    # 3b. 2026-09-25 目标日：全市场 / 沪深拆分
    target_day = "2026-09-25"
    snap["target_day"] = {
        "trade_date": target_day,
        "rows_all": cur.execute(
            "SELECT COUNT(*) FROM daily_quotes WHERE trade_date = ?", (target_day,)
        ).fetchone()[0],
        "rows_hs": cur.execute(
            "SELECT COUNT(*) FROM daily_quotes dq JOIN stocks s ON s.ts_code = dq.ts_code "
            "WHERE dq.trade_date = ? AND s.exchange IN ('SSE','SZSE')",
            (target_day,),
        ).fetchone()[0],
        "rows_hs_by_exchange": dict(
            q(
                cur,
                "SELECT s.exchange, COUNT(*) FROM daily_quotes dq "
                "JOIN stocks s ON s.ts_code = dq.ts_code "
                "WHERE dq.trade_date = ? AND s.exchange IN ('SSE','SZSE') "
                "GROUP BY s.exchange",
                (target_day,),
            )
        ),
    }

    # 3c. 前一个交易日（2026-09-24）作为对照
    snap["prev_day"] = {
        "trade_date": "2026-09-24",
        "rows_hs": cur.execute(
            "SELECT COUNT(*) FROM daily_quotes dq JOIN stocks s ON s.ts_code = dq.ts_code "
            "WHERE dq.trade_date = '2026-09-24' AND s.exchange IN ('SSE','SZSE')"
        ).fetchone()[0],
    }

    # 4. 技术指标日期分布
    snap["technical_latest_dates"] = [
        {"trade_date": d, "rows": n}
        for d, n in q(
            cur,
            "SELECT trade_date, COUNT(*) FROM technical_metrics "
            "GROUP BY trade_date ORDER BY trade_date DESC LIMIT 10",
        )
    ]
    snap["technical_hs_latest"] = [
        {"trade_date": d, "rows": n}
        for d, n in q(
            cur,
            "SELECT t.trade_date, COUNT(*) FROM technical_metrics t "
            "JOIN stocks s ON s.ts_code = t.ts_code "
            "WHERE s.exchange IN ('SSE','SZSE') "
            "GROUP BY t.trade_date ORDER BY t.trade_date DESC LIMIT 5",
        )
    ]

    # 5. daily_basic / valuation 分布
    for table in ("daily_basic", "valuation_metrics"):
        snap[f"{table}_latest_dates"] = [
            {"trade_date": d, "rows": n}
            for d, n in q(
                cur,
                f"SELECT trade_date, COUNT(*) FROM {table} "
                "GROUP BY trade_date ORDER BY trade_date DESC LIMIT 5",
            )
        ]

    # 6. sync_state 全量
    snap["sync_state"] = [
        {
            "data_type": r[0],
            "latest_trade_date": r[1],
            "last_synced_at": r[2],
            "sync_status": r[3],
            "records_synced": r[4],
            "notes": r[5],
        }
        for r in q(
            cur,
            "SELECT data_type, latest_trade_date, last_synced_at, sync_status, "
            "records_synced, notes FROM sync_state ORDER BY data_type",
        )
    ]

    # 7. sync_records 尾部
    snap["sync_records_tail"] = [
        {
            "id": r[0],
            "sync_type": r[1],
            "trade_date": r[2],
            "started_at": r[3],
            "finished_at": r[4],
            "status": r[5],
            "records_count": r[6],
            "error_code": r[7],
            "error_message": r[8],
        }
        for r in q(
            cur,
            "SELECT id, sync_type, trade_date, started_at, finished_at, status, "
            "records_count, error_code, error_message FROM sync_records "
            "ORDER BY id DESC LIMIT 15",
        )
    ]
    snap["sync_records_max_id"] = cur.execute("SELECT MAX(id) FROM sync_records").fetchone()[0]
    snap["sync_records_total"] = cur.execute("SELECT COUNT(*) FROM sync_records").fetchone()[0]

    conn.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[snapshot] {label or out_path.name} -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
