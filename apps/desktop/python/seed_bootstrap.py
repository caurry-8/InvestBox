"""Read-only bundled seed -> existing managed version protocol. Never replace user data."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

from daily_update import DailyManagedStore
from update_worker import UpdateError, atomic_json, digest, inspect, no_links, read_only

SEED_KIND = "investbox-public-daily-seed-v1"


def validate_seed(directory: Path) -> Path:
    path = no_links(directory / "investbox-seed.db")
    manifest = no_links(directory / "manifest.json")
    if not path.is_file() or not manifest.is_file():
        raise UpdateError("SEED_MISSING")
    metadata = json.loads(manifest.read_text("utf-8"))
    if metadata.get("kind") != SEED_KIND or metadata.get("sha256") != digest(path):
        raise UpdateError("SEED_INVALID")
    status = inspect(path)
    with closing(read_only(path)) as connection:
        # All other schema-v3 tables must be empty; the freshly created file has no old free pages.
        for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if (
                table not in ("stocks", "daily_quotes", "schema_meta", "sqlite_sequence")
                and connection.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone()
            ):
                raise UpdateError("SEED_INVALID")
        if connection.execute("SELECT key,value FROM schema_meta").fetchall() != [
            ("schema_version", "3")
        ]:
            raise UpdateError("SEED_INVALID")
        stocks = connection.execute("SELECT count(*) FROM stocks").fetchone()[0]
        quotes = connection.execute("SELECT count(*) FROM daily_quotes").fetchone()[0]
        if stocks != metadata.get("stocks") or quotes != metadata.get("quotes") or not stocks:
            raise UpdateError("SEED_INVALID")
        if status["latest_trade_date"] != metadata.get("latest_trade_date"):
            raise UpdateError("SEED_INVALID")
    return path


def bootstrap_family(user: Path, seed_directory: Path) -> dict:
    user = no_links(user)
    root = no_links(user / "update-data")
    manifest = no_links(root / "active.json")
    origin = no_links(root / "seed-origin.json")
    # Recover first: old settings may refer to a previous/missing version. Never seed over it.
    if manifest.exists() or (root / "switch.json").exists():
        store = DailyManagedStore(user)
        with store.lock():
            return {**store.bootstrap(), "initialized": False}
    legacy = None
    settings = no_links(user / "settings.json")
    if settings.exists():
        value = json.loads(settings.read_text("utf-8"))
        selected = value.get("databasePath")
        if not isinstance(selected, str) or not selected:
            raise UpdateError("EXISTING_DATA_INVALID")
        legacy = no_links(Path(selected))
        if not legacy.is_file():
            raise UpdateError("EXISTING_DATA_INVALID")
    elif (user / "investbox.db").exists():
        legacy = no_links(user / "investbox.db")
    if root.exists() and any(root.iterdir()) and not origin.exists() and legacy is None:
        raise UpdateError("EXISTING_DATA_INVALID")
    if legacy is not None:
        store = DailyManagedStore(user, legacy)
        with store.lock():
            return {**store.bootstrap(), "initialized": False}
    # A prior seed import can be resumed without overwriting its abandoned unique candidate.
    if origin.exists() and json.loads(origin.read_text("utf-8")).get("phase") != "initializing":
        raise UpdateError("EXISTING_DATA_INVALID")
    seed = validate_seed(seed_directory)
    root.mkdir(parents=True, exist_ok=True)
    metadata = {"phase": "initializing", "seed_sha256": digest(seed)}
    if not origin.exists():
        atomic_json(origin, metadata)
    store = DailyManagedStore(user, seed)
    with store.lock():
        result = store.bootstrap()
        atomic_json(origin, {**metadata, "phase": "complete"})
    return {**result, "initialized": True}
