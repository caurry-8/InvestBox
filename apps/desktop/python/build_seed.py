"""Explicit developer build tool: reconstruct public schema-v3 data from an isolated copy.

No raw backup file, sync logs, private metadata, free pages or source paths enter the seed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.storage.schema import SCHEMA_DDL
from daily_update import validate_indicators
from seed_bootstrap import SEED_KIND, validate_seed
from update_worker import atomic_json, digest, inspect, no_links, read_only

STOCK_COLUMNS = (
    "ts_code",
    "symbol",
    "name",
    "fullname",
    "exchange",
    "market",
    "list_status",
    "list_date",
    "curr_type",
    "pinyin_initials",
)
QUOTE_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "pct_chg",
    "volume",
    "amount",
)


def generate(source: Path, output: Path, *, screening=True) -> dict:
    source, output = no_links(source), no_links(output)
    if source == output or output.exists():
        raise ValueError("Output must be a new file")
    source_hash = digest(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    snapshot = output.with_suffix(".source-copy.db")
    if snapshot.exists():
        raise ValueError("Fresh build directory required")
    with closing(read_only(source)) as original, closing(sqlite3.connect(snapshot)) as copy:
        original.backup(copy)
    checked = inspect(snapshot)
    latest = checked["latest_trade_date"]
    if not latest:
        raise ValueError("Existing history required")
    with closing(read_only(snapshot)) as original, closing(sqlite3.connect(output)) as target:
        for ddl in SCHEMA_DDL:
            target.execute(ddl)
        target.execute("INSERT INTO schema_meta VALUES ('schema_version','3')")
        for table, columns in (("stocks", STOCK_COLUMNS), ("daily_quotes", QUOTE_COLUMNS)):
            select = ",".join(columns)
            cursor = original.execute(f"SELECT {select} FROM {table}")
            placeholders = ",".join("?" for _ in columns)
            insert = f"INSERT INTO {table}({select},updated_at) VALUES ({placeholders},?)"
            while rows := cursor.fetchmany(10000):
                # Strip per-machine ingestion timestamps; retain only public market snapshot date.
                target.executemany(insert, [(*row, latest + "T00:00:00") for row in rows])
        target.commit()
        target.execute("PRAGMA journal_mode=DELETE")
        counts = {
            table: target.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("stocks", "daily_quotes")
        }
        earliest = target.execute("SELECT min(trade_date) FROM daily_quotes").fetchone()[0]
        codes = {
            row[0]
            for row in target.execute(
                "SELECT ts_code FROM stocks "
                "WHERE exchange IN ('SSE','SZSE') AND list_status='listed'"
            )
        }
    samples = asyncio.run(validate_indicators(output, codes))
    metadata = {
        "kind": SEED_KIND,
        "schema": 3,
        "sha256": digest(output),
        "stocks": counts["stocks"],
        "quotes": counts["daily_quotes"],
        "latest_trade_date": latest,
        "earliest_trade_date": earliest,
        "indicator_samples": samples,
        "scope": "public_stock_metadata_and_daily_only",
    }
    atomic_json(output.parent / "manifest.json", metadata)
    validate_seed(output.parent)
    if screening:
        import app.config
        from app.config import Settings

        app.config.get_settings = lambda: Settings(
            _env_file=None,
            stock_provider="sqlite",
            sqlite_path=str(output),
            sqlite_read_only=True,
            desktop_daily_only=True,
            stock_enable_fallback=False,
            tushare_token="",
            llm_api_key="",
        )
        from app.main import create_app
        from fastapi.testclient import TestClient

        with TestClient(create_app()) as client:
            response = client.post(
                "/screening/run",
                json={
                    "universe": "a_share",
                    "logic": "AND",
                    "conditions": [
                        {"field": "ma20", "operator": ">", "value": {"field_ref": "ma60"}}
                    ],
                },
            )
            if response.status_code != 200:
                raise ValueError("Seed screening failed")
            result = response.json()
            metadata["screening"] = {
                "http": 200,
                "universe": result["universe_size"],
                "matched": result["matched_count"],
            }
    if digest(source) != source_hash:
        raise ValueError("Source changed during seed build")
    atomic_json(output.parent / "manifest.json", metadata)
    return metadata


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-copy", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(generate(args.source_copy, args.output)), flush=True)
