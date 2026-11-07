"""Explicit opt-in live acceptance; only a previously isolated backup may be mutated.

Never run implicitly in tests/builds. Token is read in memory, never emitted or persisted.
Historical as-of cases exercise the real endpoint against a deliberately lagging copy.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date
from pathlib import Path

from daily_update import DailyManagedStore, TushareDailySource
from dotenv import dotenv_values
from update_worker import atomic_json, digest, error_code, read_only


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--isolated-root", type=Path, required=True)
    args = parser.parse_args()
    root = args.isolated_root.resolve(strict=True)
    repo = Path(__file__).resolve().parents[3]
    if not root.is_relative_to(repo) or not root.parts[len(repo.parts)].startswith(".tmp-"):
        raise ValueError("Independent project-local .tmp root required")
    base = root / "source-copy.db"
    if not base.is_file() or root.is_symlink() or base.is_symlink():
        raise ValueError("Independent backup required")
    token = (
        os.getenv("TUSHARE_TOKEN")
        or dotenv_values(repo / "services/analysis/.env").get("TUSHARE_TOKEN")
        or dotenv_values(repo / ".env").get("TUSHARE_TOKEN")
    )
    if not token:
        print(json.dumps({"error": "TOKEN_NOT_CONFIGURED"}))
        return 1
    before = digest(base)
    output = []
    # The folder must be fresh: avoid overwriting previous acceptance evidence.
    run = root / f"live-{time.time_ns()}"
    run.mkdir()
    cases = [
        ("single", "2026-10-14", "2026-10-15"),
        ("multiple", "2026-10-13", "2026-10-15"),
        ("weekend", "2026-10-09", "2026-10-11"),
        ("holiday", "2026-09-30", "2026-10-01"),
        ("current_day", None, None),
    ]
    for name, cutoff, through in cases:
        case = run / name
        case.mkdir()
        seed = case / "import.db"
        with closing(read_only(base)) as source, closing(sqlite3.connect(seed)) as target:
            source.backup(target)
            if cutoff:
                target.execute("DELETE FROM daily_quotes WHERE trade_date>?", (cutoff,))
            target.commit()
        store = DailyManagedStore(case / "user", seed)
        store.bootstrap()
        initial = store.current()
        source = TushareDailySource(token)
        started = time.perf_counter()
        result = asyncio.run(
            store.prepare_daily(source, as_of=date.fromisoformat(through) if through else None)
        )
        elapsed = round((time.perf_counter() - started) * 1000)
        if result["state"] == "prepared":
            store.switch("activate", result["ticket"])
            store.switch("commit", result["ticket"])
        active = store.version_path(store.current())
        with closing(read_only(active)) as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            total = connection.execute("SELECT count(*) FROM daily_quotes").fetchone()[0]
            assert not connection.execute(
                "SELECT ts_code,trade_date,count(*) FROM daily_quotes "
                "GROUP BY ts_code,trade_date HAVING count(*)>1 LIMIT 1"
            ).fetchone()
        record = {
            "case": name,
            "as_of": through or "actual Shanghai date",
            "state": result["state"],
            "from": initial["latest_trade_date"],
            "latest": store.current()["latest_trade_date"],
            "http_requests": source.requests,
            "elapsed_ms": elapsed,
            "tls_verified": result.get("tls_verified"),
            "coverage": result.get("coverage", []),
            "empty_dates": result.get("empty_dates", []),
            "database_path": str(active),
            "quote_rows": total,
        }
        if result["state"] == "prepared":
            repeat = TushareDailySource(token)
            repeated = asyncio.run(
                store.prepare_daily(repeat, as_of=date.fromisoformat(through) if through else None)
            )
            record["repeat"] = {"state": repeated["state"], "requests": repeat.requests}
            assert repeated["state"] == "current" and repeat.requests == 0
        output.append(record)
        print(json.dumps(record), flush=True)
    assert digest(base) == before
    atomic_json(run / "report.json", {"cases": output, "backup_unchanged": True})
    print(json.dumps({"report": str(run / "report.json"), "backup_unchanged": True}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # Never print provider bodies, settings or credential-containing tracebacks.
        print(json.dumps({"error": error_code(error), "type": type(error).__name__}))
        sys.exit(1)
