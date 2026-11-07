"""一次性数据回填：把 Tushare `daily` 的 2026-09-24 `pct_chg` 补进现有 `daily_quotes`。

**只做两件事**：

1. 向 Tushare `daily` 请求**唯一一个交易日** `2026-09-24`（1 次请求，无重试循环）；
2. 对 `daily_quotes` 里**已经存在**的该日行执行
   `UPDATE daily_quotes SET pct_chg = ? WHERE ts_code = ? AND trade_date = '2026-09-24'`。

**不做的事**（逐条对应约束）：

- 不 `CREATE` / `DROP` / `DELETE` / `INSERT`，不重建、不清空 `daily_quotes`；
- 不调 `Database.initialize()`（不触发建表、不触发 schema 迁移）；
- 不 bootstrap、不拉历史、不碰其他交易日；
- `UPDATE` 只设置 `pct_chg` 一列 —— 连 `updated_at` 都不动；
- 只处理 `stocks.exchange IN ('SSE','SZSE')` 的行，**BSE 一律跳过**；
- 拿不到数据就停下报告，不换数据源、不伪造。

回填前后各拍一次全库快照：行数、各列聚合、以及**除 `pct_chg` 外所有列的 SHA-256**
（按 `(ts_code, trade_date)` 有序流式哈希）—— 两次摘要相同即证明没有第二个字段被动过。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

# ---- 允许复用生产实现（只读导入，不修改任何生产文件）----
REPO = Path(r"D:\Users\PC\Desktop\InvestBox")
sys.path.insert(0, str(REPO / "services" / "analysis"))

from app.config import Settings  # noqa: E402
from app.datasource.tushare import post_tushare_api  # noqa: E402

#: 与服务运行时同一份配置。`Settings.env_file` 是相对 CWD 的 `.env`，
#: 而本脚本从 `experiments/` 下执行，所以显式指向服务目录里的那一份
#: —— 不复制 Token、不新造配置源。
ENV_FILE = REPO / "services" / "analysis" / ".env"

# ---------------------------------------------------------------- 常量

DB_PATH = Path(r"D:\Users\PC\Desktop\database\investbox.db")
TARGET_DATE = "2026-09-24"
COMPACT_DATE = "20260924"
API_NAME = "daily"
FIELDS = "ts_code,trade_date,pct_chg"
TIMEOUT = 30.0

OUT = Path(__file__).parent

#: 参与「除 pct_chg 外是否被动过」校验的全部列（`pct_chg` 刻意不在其中）
DIGEST_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "updated_at",
)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def snapshot(conn: sqlite3.Connection, label: str) -> dict[str, object]:
    """拍快照：行数 / 日期分布 / pct_chg 空值数 / 除 pct_chg 外全列摘要。"""
    started = time.monotonic()
    total = conn.execute("SELECT COUNT(*) FROM daily_quotes").fetchone()[0]
    null_total = conn.execute(
        "SELECT COUNT(*) FROM daily_quotes WHERE pct_chg IS NULL"
    ).fetchone()[0]
    on_date = conn.execute(
        "SELECT COUNT(*) FROM daily_quotes WHERE trade_date = ?", (TARGET_DATE,)
    ).fetchone()[0]
    null_on_date = conn.execute(
        "SELECT COUNT(*) FROM daily_quotes WHERE trade_date = ? AND pct_chg IS NULL",
        (TARGET_DATE,),
    ).fetchone()[0]
    latest = conn.execute("SELECT MAX(trade_date) FROM daily_quotes").fetchone()[0]
    per_date = [
        [row[0], row[1]]
        for row in conn.execute(
            "SELECT trade_date, COUNT(*) FROM daily_quotes GROUP BY trade_date "
            "ORDER BY trade_date DESC LIMIT 5"
        )
    ]
    columns = [row[1] for row in conn.execute('PRAGMA table_info("daily_quotes")')]

    digest = hashlib.sha256()
    rows = 0
    sql = f"SELECT {', '.join(DIGEST_COLUMNS)} FROM daily_quotes ORDER BY ts_code, trade_date"
    for row in conn.execute(sql):
        digest.update(repr(tuple(row)).encode("utf-8"))
        digest.update(b"\n")
        rows += 1

    result = {
        "label": label,
        "total_rows": total,
        "rows_on_target_date": on_date,
        "null_pct_chg_total": null_total,
        "null_pct_chg_on_target_date": null_on_date,
        "latest_trade_date": latest,
        "rows_per_date_top5": per_date,
        "columns": columns,
        "digest_excluding_pct_chg": digest.hexdigest(),
        "digest_rows": rows,
        "seconds": round(time.monotonic() - started, 2),
    }
    print(f"[快照 {label}] 总行数={total}  该日行数={on_date}  "
          f"pct_chg 空值(全库)={null_total}  该日空值={null_on_date}  "
          f"最新交易日={latest}  摘要={digest.hexdigest()[:16]}…  ({result['seconds']}s)")
    return result


async def fetch_daily() -> dict[str, float | None]:
    """**唯一一次** Tushare 请求。返回 `{ts_code: pct_chg}`。"""
    token = (
        Settings(_env_file=ENV_FILE) if ENV_FILE.exists() else Settings()
    ).tushare_token
    if not token:
        raise SystemExit("未配置 TUSHARE_TOKEN，停止（不回退、不伪造）。")

    payload = {
        "api_name": API_NAME,
        "token": token,
        "params": {"trade_date": COMPACT_DATE},
        "fields": FIELDS,
    }
    print(f"[请求] {API_NAME}  trade_date={COMPACT_DATE}  fields={FIELDS}  —— 仅此一次")
    body = await post_tushare_api(payload, timeout=TIMEOUT)

    data = body.get("data")
    if not isinstance(data, dict):
        raise SystemExit(f"返回结构异常：缺少 data（{json.dumps(body, ensure_ascii=False)[:200]}）")
    fields = data.get("fields")
    items = data.get("items")
    if not isinstance(fields, list) or not isinstance(items, list):
        raise SystemExit("返回结构异常：缺少 fields / items")

    (OUT / "raw_response.json").write_text(
        json.dumps({"fields": fields, "items": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[返回] fields={fields}  行数={len(items)}")

    index = {str(name): position for position, name in enumerate(fields)}
    out: dict[str, float | None] = {}
    for row in items:
        if not isinstance(row, list):
            continue
        ts_code = row[index["ts_code"]] if "ts_code" in index else None
        if ts_code is None:
            continue
        raw = row[index["pct_chg"]] if "pct_chg" in index else None
        out[str(ts_code)] = None if raw is None else float(raw)  # type: ignore[arg-type]
    return out


def main() -> None:
    log: list[str] = []
    conn = _connect()
    try:
        before = snapshot(conn, "回填前")

        returned = asyncio.run(fetch_daily())
        log.append(f"daily 返回行数 = {len(returned)}")

        hs_codes = {
            str(row[0])
            for row in conn.execute(
                "SELECT ts_code FROM stocks WHERE exchange IN ('SSE','SZSE')"
            )
        }
        existing_on_date = {
            str(row[0])
            for row in conn.execute(
                "SELECT ts_code FROM daily_quotes WHERE trade_date = ?", (TARGET_DATE,)
            )
        }
        log.append(f"库内该日已存在行 = {len(existing_on_date)}")
        log.append(f"沪深标的（stocks 表）= {len(hs_codes)}")

        bse_returned = sum(1 for ts in returned if ts.endswith(".BJ"))
        null_returned = sum(1 for value in returned.values() if value is None)
        not_in_db = [ts for ts in returned if ts not in existing_on_date]

        eligible = [
            (value, ts)
            for ts, value in returned.items()
            if value is not None and ts in existing_on_date and ts in hs_codes
        ]
        eligible.sort()
        log.append(f"Tushare 返回中的 BSE 行 = {bse_returned}（跳过）")
        log.append(f"Tushare 返回 pct_chg 为 null 的行 = {null_returned}（不写）")
        log.append(f"返回了但库内该日没有该行 = {len(not_in_db)}（不插入）")
        log.append(f"待写 pct_chg 的行数 = {len(eligible)}")

        if not eligible:
            raise SystemExit("没有任何可写的行 —— 停止，不做任何修改。")

        statements = [
            f"UPDATE daily_quotes SET pct_chg=? WHERE ts_code=? AND trade_date='{TARGET_DATE}'"
            f"  -- {len(eligible)} 次"
        ]

        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(
                "UPDATE daily_quotes SET pct_chg = ? "
                "WHERE ts_code = ? AND trade_date = ?",
                [(value, ts, TARGET_DATE) for value, ts in eligible],
            )
            written = conn.total_changes
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.append(f"实际 UPDATE 影响行数 = {written}")

        after = snapshot(conn, "回填后")

        (OUT / "backfill_log.json").write_text(
            json.dumps(
                {
                    "target_date": TARGET_DATE,
                    "statements_executed": statements,
                    "log": log,
                    "before": before,
                    "after": after,
                    "excluded_examples": not_in_db[:10],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        print("\n================ 校验 ================")
        checks = {
            "总行数不变": before["total_rows"] == after["total_rows"],
            "该日行数不变": before["rows_on_target_date"] == after["rows_on_target_date"],
            "除 pct_chg 外全列摘要不变": (
                before["digest_excluding_pct_chg"] == after["digest_excluding_pct_chg"]
            ),
            "列结构不变": before["columns"] == after["columns"],
            "最新交易日不变": before["latest_trade_date"] == after["latest_trade_date"],
            "日期分布不变": before["rows_per_date_top5"] == after["rows_per_date_top5"],
            "行数一致（摘要覆盖）": before["digest_rows"] == after["digest_rows"],
        }
        for name, ok in checks.items():
            print(f"  {'OK ' if ok else 'FAIL'}  {name}")
        print()
        print(f"  pct_chg 空值：{before['null_pct_chg_total']} → {after['null_pct_chg_total']}")
        print(f"  该日 pct_chg 空值：{before['null_pct_chg_on_target_date']}"
              f" → {after['null_pct_chg_on_target_date']}")
        print(f"  最新 trade_date：{after['latest_trade_date']}")

        if not all(checks.values()):
            raise SystemExit("\n有校验未通过 —— 需要人工检查！")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
