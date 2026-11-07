"""Offline history merge using the existing managed-version switch journal.

No resource is shipped or discovered from development databases by this module.
An explicitly supplied, hash-pinned local resource is required. Only a fresh
managed candidate is writable; existing rows (including NULLs) are immutable.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from update_worker import UpdateError, atomic_json, digest, inspect, no_links

HISTORY_KIND = "investbox-history-upgrade-v1"


def prepare_history(store, directory: Path, progress=lambda _event: None) -> dict:
    directory = no_links(directory)
    metadata = json.loads(no_links(directory / "manifest.json").read_text("utf-8"))
    source = no_links(directory / "history.db")
    upgrade_id = metadata.get("id", "")
    if (
        metadata.get("kind") != HISTORY_KIND
        or not isinstance(upgrade_id, str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", upgrade_id)
        or not isinstance(metadata.get("warnings"), list)
        or not all(isinstance(item, str) for item in metadata["warnings"])
    ):
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    # The resource is sealed, unlike a live user database. Never ignore committed WAL.
    if any(Path(str(source) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    checksum = digest(source)
    if checksum != metadata.get("sha256"):
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    inspect(source)
    previous = store.current()
    if store.journal.exists() and json.loads(store.journal.read_text("utf-8"))["phase"] in (
        "prepared", "activating",
    ):
        raise UpdateError("UPDATE_BUSY")
    upgrades = previous.get("history_upgrades", {})
    if not isinstance(upgrades, dict):
        raise UpdateError("HISTORY_RESOURCE_INVALID")
    if upgrade_id in upgrades:
        if (
            not isinstance(upgrades[upgrade_id], dict)
            or upgrades[upgrade_id].get("sha256") != checksum
        ):
            raise UpdateError("HISTORY_RESOURCE_INVALID")
        return {"state": "current", "scope": "history", "inserted": 0,
                "warnings": metadata["warnings"], **store.verify(previous)}
    original = store.version_path(previous)
    if source == original or source.parent == store.versions:
        raise UpdateError("UNSAFE_PATH")
    if store.free_space() < original.stat().st_size * 3 + source.stat().st_size * 2 + 16777216:
        raise UpdateError("DISK_FULL")
    progress({"state": "history_merging", "completed": 0, "total": 3})
    stage = store.backup(original)
    with closing(sqlite3.connect(stage, uri=True)) as connection:
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA temp_store=MEMORY")
        for alias, path in (("baseline", original), ("history", source)):
            connection.execute(
                f"ATTACH DATABASE ? AS {alias}",
                (path.as_uri() + "?mode=ro&immutable=1",),
            )
        schema = connection.execute(
            "SELECT type,name,sql FROM main.sqlite_master ORDER BY type,name"
        ).fetchall()
        columns = [row[1] for row in connection.execute("PRAGMA main.table_info(daily_quotes)")]
        if set(columns) != {
            row[1] for row in connection.execute("PRAGMA history.table_info(daily_quotes)")
        }:
            raise UpdateError("HISTORY_RESOURCE_INVALID")
        source_pk = [row[1] for row in connection.execute(
            "PRAGMA history.table_info(daily_quotes)"
        ) if row[5]]
        target_pk = [row[1] for row in connection.execute(
            "PRAGMA main.table_info(daily_quotes)"
        ) if row[5]]
        if source_pk != ["ts_code", "trade_date"] or target_pk != source_pk:
            raise UpdateError("HISTORY_RESOURCE_INVALID")
        source_stats = connection.execute(
            "SELECT COUNT(*),MIN(trade_date),MAX(trade_date) FROM history.daily_quotes"
        ).fetchone()
        if source_stats != (metadata.get("quotes"), metadata.get("first_trade_date"),
                            metadata.get("latest_trade_date")) or not source_stats[0]:
            raise UpdateError("HISTORY_RESOURCE_INVALID")
        # Validate source OHLCV without normalizing or filling any field.
        if connection.execute(
            "SELECT 1 FROM history.daily_quotes WHERE ts_code IS NULL OR ts_code='' "
            "OR trade_date IS NULL OR date(trade_date) IS NOT trade_date "
            "OR open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL "
            "OR volume IS NULL OR low<=0 OR high<low OR open<low OR open>high "
            "OR close<low OR close>high OR volume<0 LIMIT 1"
        ).fetchone():
            raise UpdateError("HISTORY_RESOURCE_INVALID")
        numeric = ("open", "high", "low", "close", "pre_close", "pct_chg", "volume", "amount")
        invalid_numeric = " OR ".join(
            f'("{name}" IS NOT NULL AND (typeof("{name}") NOT IN (\'integer\',\'real\') '
            f'OR abs("{name}")>1.7976931348623157e308))' for name in numeric
        )
        if connection.execute(
            "SELECT 1 FROM history.daily_quotes WHERE " + invalid_numeric + " LIMIT 1"
        ).fetchone():
            raise UpdateError("HISTORY_RESOURCE_INVALID")
        before = connection.execute("SELECT COUNT(*) FROM main.daily_quotes").fetchone()[0]
        expected = connection.execute(
            "SELECT COUNT(*) FROM history.daily_quotes h WHERE NOT EXISTS "
            "(SELECT 1 FROM baseline.daily_quotes b WHERE b.ts_code=h.ts_code "
            "AND b.trade_date=h.trade_date)"
        ).fetchone()[0]
        names = ",".join(f'"{name}"' for name in columns)
        connection.execute(
            f"INSERT INTO main.daily_quotes ({names}) SELECT {names} "
            "FROM history.daily_quotes WHERE 1 "
            "ON CONFLICT(ts_code,trade_date) DO NOTHING"
        )
        connection.commit()
        progress({"state": "history_validating", "completed": 1, "total": 3})
        differences = " OR ".join(f'a."{name}" IS NOT b."{name}"' for name in columns)
        if connection.execute(
            "SELECT 1 FROM baseline.daily_quotes b LEFT JOIN main.daily_quotes a "
            "USING(ts_code,trade_date) WHERE a.ts_code IS NULL OR " + differences + " LIMIT 1"
        ).fetchone():
            raise UpdateError("HISTORY_VALIDATION_FAILED")
        for (table,) in connection.execute(
            "SELECT name FROM baseline.sqlite_master WHERE type='table' AND name!='daily_quotes'"
        ).fetchall():
            name = '"' + table.replace('"', '""') + '"'
            for left, right in (("main", "baseline"), ("baseline", "main")):
                if connection.execute(
                    f"SELECT * FROM {left}.{name} EXCEPT SELECT * FROM {right}.{name} LIMIT 1"
                ).fetchone():
                    raise UpdateError("HISTORY_VALIDATION_FAILED")
        after, first, latest = connection.execute(
            "SELECT COUNT(*),MIN(trade_date),MAX(trade_date) FROM main.daily_quotes"
        ).fetchone()
        duplicate = connection.execute(
            "SELECT 1 FROM main.daily_quotes GROUP BY ts_code,trade_date HAVING COUNT(*)>1 LIMIT 1"
        ).fetchone()
        if after != before + expected or duplicate or schema != connection.execute(
            "SELECT type,name,sql FROM main.sqlite_master ORDER BY type,name"
        ).fetchall():
            raise UpdateError("HISTORY_VALIDATION_FAILED")
    candidate = store.seal(stage)  # Existing integrity_check, checkpoint, fsync and SHA-256.
    if digest(source) != checksum or store.current() != previous:
        raise UpdateError("VERSION_CHANGED")
    candidate["history_upgrades"] = {
        **upgrades, upgrade_id: {"sha256": checksum, "inserted": expected,
                               "warnings": metadata["warnings"]},
    }
    ticket = uuid.uuid4().hex
    audit = {"before": before, "inserted": expected, "after": after,
             "first_trade_date": first, "latest_trade_date": latest,
             "existing_rows_changed": 0, "warnings": metadata["warnings"]}
    atomic_json(store.journal, {"phase": "prepared", "ticket": ticket,
                               "previous": previous, "candidate": candidate,
                               "scope": "history", "history_audit": audit})
    progress({"state": "history_validated", "completed": 3, "total": 3})
    return {"state": "prepared", "scope": "history", "ticket": ticket,
            **audit, **store.verify(candidate)}
