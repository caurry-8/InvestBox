"""Offline-only merge/switch tests: synthetic SQLite files, never credentials or network."""

import json
import math
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
import update_worker as worker
from app.domain.quote import DailyQuote
from app.indicators.family import NXX_FIELDS, family_series
from app.storage.schema import SCHEMA_DDL
from daily_update import DailyManagedStore
from history_upgrade import HISTORY_KIND, prepare_history
from update_worker import UpdateError, atomic_json, digest, read_only


def create_db(path, days, *, source=False):
    with closing(sqlite3.connect(path)) as c:
        for ddl in SCHEMA_DDL:
            c.execute(ddl)
        c.execute("INSERT INTO schema_meta VALUES('schema_version','3')")
        c.execute(
            "INSERT INTO stocks(ts_code,symbol,name,exchange,market,"
            "list_status,list_date,updated_at) "
            "VALUES('000001.SZ','000001','合成','SZSE','CN','listed','2000-01-01','original')"
        )
        for i, day in enumerate(days):
            value = 10 + math.sin(i / 8)
            c.execute(
                "INSERT INTO daily_quotes(ts_code,trade_date,open,high,low,close,pre_close,"
                "pct_chg,volume,amount,updated_at) VALUES('000001.SZ',?,?,20,1,?,10,?,100,1000,?)",
                (day, value, value, 99 if source else None, "source" if source else "original"),
            )
        c.commit()


@pytest.fixture
def case(tmp_path):
    days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat()
            for i in range(300) if (date(2025, 1, 1) + timedelta(days=i)).weekday() < 5]
    imported = tmp_path / "original.db"
    create_db(imported, days[100:])
    directory = tmp_path / "resource"
    directory.mkdir()
    source = directory / "history.db"
    create_db(source, days[:-1], source=True)
    metadata = {"kind": HISTORY_KIND, "id": "history-500-v1", "sha256": digest(source),
                "quotes": len(days) - 1, "first_trade_date": days[0],
                "latest_trade_date": days[-2],
                "warnings": ["4个覆盖告警日期", "758只历史缺口，26只近期关注", "缺口原因未知"]}
    atomic_json(directory / "manifest.json", metadata)
    user = tmp_path / "user"
    user.mkdir()
    for name in ("settings.json", "credential.dpapi", "existing.log"):
        (user / name).write_bytes(b"synthetic-preserve-exactly")
    store = DailyManagedStore(user, imported)
    with store.lock():
        store.bootstrap()
    return store, directory, days, imported


def rows(path):
    with closing(read_only(path)) as c:
        return c.execute("SELECT * FROM daily_quotes ORDER BY ts_code,trade_date").fetchall()


def test_merge_preserves_all_existing_fields_null_newer_other_tables_and_files(case):
    store, resource, days, original = case
    old = store.current()
    old["daily_receipts"] = {"2026-01-01": {"complete": True}}
    atomic_json(store.manifest, old)
    path = store.version_path(old)
    original_hash, old_hash = digest(original), digest(path)
    resource_hash = digest(resource / "history.db")
    existing = rows(path)
    protected = {p: p.read_bytes() for p in store.root.parent.iterdir() if p.is_file()}
    with store.lock():
        result = prepare_history(store, resource)
        assert store.current() == old  # Preparation never switches Analysis input.
        assert result["inserted"] == 100
        assert result["before"] == len(days) - 100 and result["after"] == len(days)
        assert result["latest_trade_date"] == days[-1]  # Resource latest is older.
        assert result["warnings"]
        journal = json.loads(store.journal.read_text("utf-8"))
        candidate = store.versions / journal["candidate"]["file"]
        merged = {r[:2]: r for r in rows(candidate)}
        assert all(merged[r[:2]] == r for r in existing)
        store.switch("activate", result["ticket"])
        store.switch("commit", result["ticket"])
        repeated = prepare_history(store, resource)
    assert repeated["state"] == "current" and repeated["inserted"] == 0
    assert "history-500-v1" in store.current()["history_upgrades"]
    assert store.current()["daily_receipts"] == old["daily_receipts"]
    assert (digest(original), digest(path), digest(resource / "history.db")) == (
        original_hash, old_hash, resource_hash,
    )
    assert all(p.read_bytes() == data for p, data in protected.items())


@pytest.mark.parametrize("phase", ["prepared", "activating"])
def test_interrupted_switch_recovers_old_database_and_does_not_mark_upgrade(case, phase):
    store, resource, _, _ = case
    previous = store.current()
    result = prepare_history(store, resource)
    if phase == "activating":
        store.switch("activate", result["ticket"])
    reopened = DailyManagedStore(store.root.parent)
    with reopened.lock():
        reopened.bootstrap()
    assert reopened.current() == previous
    assert "history_upgrades" not in reopened.current()
    assert prepare_history(reopened, resource)["inserted"] == 100


def test_analysis_failure_rollback_restores_marker_and_database(case):
    store, resource, _, _ = case
    old = store.current()
    result = prepare_history(store, resource)
    store.switch("activate", result["ticket"])
    store.switch("rollback", result["ticket"])
    assert store.current() == old
    assert prepare_history(store, resource)["inserted"] == 100


@pytest.mark.parametrize("failure", ["corrupt_source", "invalid_row", "seal", "interrupted_insert"])
def test_prepare_failure_never_changes_active_database(case, monkeypatch, failure):
    store, resource, _, _ = case
    old = store.current()
    old_hash = digest(store.version_path(old))
    if failure == "corrupt_source":
        (resource / "history.db").write_bytes(b"not sqlite")
    if failure == "invalid_row":
        with closing(sqlite3.connect(resource / "history.db")) as c:
            c.execute("UPDATE daily_quotes SET close=NULL")
            c.commit()
        meta = json.loads((resource / "manifest.json").read_text("utf-8"))
        atomic_json(resource / "manifest.json", {**meta, "sha256": digest(resource / "history.db")})
    if failure == "seal":
        def fail(_):
            raise UpdateError("CORRUPT_DATABASE")
        monkeypatch.setattr(store, "seal", fail)
    def progress(event):
        if failure == "interrupted_insert" and event["state"] == "history_validating":
            raise RuntimeError("simulated termination after candidate transaction")
    with pytest.raises((UpdateError, RuntimeError)):
        prepare_history(store, resource, progress)
    assert store.current() == old and digest(store.version_path(old)) == old_hash
    assert not store.journal.exists()


def test_corrupt_candidate_cannot_activate(case):
    store, resource, _, _ = case
    old = store.current()
    result = prepare_history(store, resource)
    candidate = store.version_path(json.loads(store.journal.read_text("utf-8"))["candidate"])
    candidate.write_bytes(b"corrupt candidate")
    with pytest.raises(UpdateError, match="VERSION_CHANGED"):
        store.switch("activate", result["ticket"])
    assert store.current() == old
    store.recover()
    assert store.current() == old


def test_changed_resource_cannot_reuse_completed_version_id(case):
    store, resource, _, _ = case
    result = prepare_history(store, resource)
    store.switch("activate", result["ticket"])
    store.switch("commit", result["ticket"])
    with closing(sqlite3.connect(resource / "history.db")) as c:
        c.execute("UPDATE daily_quotes SET amount=2000")
        c.commit()
    meta = json.loads((resource / "manifest.json").read_text("utf-8"))
    atomic_json(resource / "manifest.json", {**meta, "sha256": digest(resource / "history.db")})
    with pytest.raises(UpdateError, match="HISTORY_RESOURCE_INVALID"):
        prepare_history(store, resource)


def test_merged_history_uses_stable_nxx_start_and_keeps_prefix_on_append(case):
    store, resource, _, _ = case
    result = prepare_history(store, resource)
    with closing(read_only(Path(result["database_path"]))) as c:
        bars = [DailyQuote(symbol=r[0], trade_date=date.fromisoformat(r[1]),
                           open=r[2], high=r[3], low=r[4], close=r[5], volume=r[6])
                for r in c.execute("SELECT ts_code,trade_date,open,high,low,close,volume "
                                   "FROM daily_quotes ORDER BY trade_date")]
    prefix = family_series(bars[:-1], NXX_FIELDS, len(bars) - 1)
    full = family_series(bars, NXX_FIELDS, len(bars))
    assert len(bars) > 120
    for name in NXX_FIELDS:
        assert prefix[name] == pytest.approx(full[name][:-1])


def test_offline_cli_does_not_read_stdin_or_construct_provider(case, monkeypatch, capsys):
    store, resource, _, _ = case
    import daily_update

    class ForbiddenInput:
        @property
        def buffer(self):
            raise AssertionError("Offline history must not read credentials")

    def forbidden_provider(*_args, **_kwargs):
        raise AssertionError("Offline history must not construct a network source")

    monkeypatch.setattr(worker.sys, "stdin", ForbiddenInput())
    monkeypatch.setattr(daily_update, "TushareDailySource", forbidden_provider)
    worker.main(["--daily-root", str(store.root.parent), "--operation", "prepare-history",
                 "--history-directory", str(resource)])
    values = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert values[-1]["result"]["inserted"] == 100
    assert values[-1]["result"]["state"] == "prepared"


def test_awaiting_switch_cannot_start_another_history_upgrade(case):
    store, resource, _, _ = case
    previous = store.current()
    prepare_history(store, resource)
    with pytest.raises(UpdateError, match="UPDATE_BUSY"):
        prepare_history(store, resource)
    assert store.current() == previous


def test_disk_full_fails_before_candidate_copy(case):
    store, resource, _, _ = case
    previous = store.current()
    versions = set(store.versions.iterdir())
    store.free_space = lambda: 0
    with pytest.raises(UpdateError, match="DISK_FULL"):
        prepare_history(store, resource)
    assert store.current() == previous and set(store.versions.iterdir()) == versions


@pytest.mark.parametrize("value", [float("inf"), "invalid"])
def test_nonfinite_or_nonnumeric_source_never_becomes_active(case, value):
    store, resource, _, _ = case
    previous = store.current()
    with closing(sqlite3.connect(resource / "history.db")) as c:
        c.execute("UPDATE daily_quotes SET amount=?", (value,))
        c.commit()
    meta = json.loads((resource / "manifest.json").read_text("utf-8"))
    atomic_json(resource / "manifest.json", {**meta, "sha256": digest(resource / "history.db")})
    with pytest.raises(UpdateError, match="HISTORY_RESOURCE_INVALID"):
        prepare_history(store, resource)
    assert store.current() == previous
