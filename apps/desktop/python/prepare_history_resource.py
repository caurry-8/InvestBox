"""Hash-pinned private-test history resource. No credentials, download, or schema writes."""

from __future__ import annotations

import argparse
import json
import shutil
from contextlib import closing
from pathlib import Path

from history_upgrade import HISTORY_KIND
from update_worker import UpdateError, atomic_json, digest, inspect, no_links, read_only


def prepare_resource(source: Path, checksum: str, directory: Path) -> dict:
    source, directory = no_links(source), no_links(directory)
    if directory.exists() or digest(source) != checksum:
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    if any(Path(str(source) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    inspect(source)
    with closing(read_only(source)) as connection:
        for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            name = '"' + table.replace('"', '""') + '"'
            if (
                table not in ("stocks", "daily_quotes", "schema_meta", "sqlite_sequence")
                and connection.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone()
            ):
                raise UpdateError("HISTORY_RESOURCE_INVALID")
        if connection.execute("SELECT key,value FROM schema_meta").fetchall() != [
            ("schema_version", "3"),
        ]:
            raise UpdateError("HISTORY_RESOURCE_INVALID")
        quotes, first, latest, days = connection.execute(
            "SELECT COUNT(*),MIN(trade_date),MAX(trade_date),COUNT(DISTINCT trade_date) "
            "FROM daily_quotes"
        ).fetchone()
        stocks = connection.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
    if (stocks, quotes, first, latest, days) != (
        5568, 2707105, "2024-09-19", "2026-10-16", 500,
    ):
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    directory.mkdir(parents=True)
    target = directory / "history.db"
    shutil.copyfile(source, target)
    if digest(target) != checksum or digest(source) != checksum:
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    metadata = {
        "kind": HISTORY_KIND, "id": "daily-history-20261016-v1-private", "sha256": checksum,
        "stocks": stocks, "quotes": quotes, "first_trade_date": first,
        "latest_trade_date": latest, "market_dates": days, "private_test_only": True,
        "warnings": [
            "2025-04-29、2025-04-30、2026-04-29、2026-04-30 存在股票覆盖告警。",
            "758 只股票存在历史缺口，其中 26 只需关注近期计算影响。",
            "000407 在 2025 年缺少 10 个市场行情日期，原因未知，未补造行情。",
            "原有 pct_chg NULL 不填充；升级成功不代表所有行情完整。",
        ],
    }
    atomic_json(directory / "manifest.json", metadata)
    return metadata


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare_resource(args.source, args.sha256, args.output)), flush=True)
