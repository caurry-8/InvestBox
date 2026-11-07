"""All databases and source responses here are synthetic, outside the developer database."""

import asyncio
import copy
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date, timedelta

import pytest
import update_worker as worker
from app.storage.schema import SCHEMA_DDL


def synthetic_sandbox(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "sandbox.json").write_text(json.dumps({"kind": worker.SANDBOX_KIND}), "utf-8")
    # Pick an actual recent weekday only to keep the existing non-future normalizer valid.
    today = date.today()
    while today.weekday() >= 5:
        today -= timedelta(days=1)
    before = today - timedelta(days=1)
    while before.weekday() >= 5:
        before -= timedelta(days=1)
    old, new = before.isoformat(), today.isoformat()
    stocks = [
        {
            "ts_code": f"00000{i}.SZ",
            "symbol": f"00000{i}",
            "name": f"合成股票{i}",
            "exchange": "SZSE",
            "market": "CN",
            "list_status": "listed",
            "list_date": "2000-01-01",
        }
        for i in (1, 2)
    ]

    def quote(code, day):
        return {
            "ts_code": code,
            "trade_date": day.replace("-", ""),
            "open": 10,
            "high": 12,
            "low": 9,
            "close": 11,
            "pre_close": 10,
            "pct_chg": 10,
            "vol": 100,
            "amount": 1100,
        }

    def basic(code, day):
        return {
            "ts_code": code,
            "trade_date": day.replace("-", ""),
            "close": 11,
            "turnover_rate": 1,
            "volume_ratio": 1,
            "pe": None,
            "pe_ttm": None,
            "pb": 2,
            "total_mv": 1234,
        }

    calendar = {
        (before + timedelta(days=n)).isoformat(): (before + timedelta(days=n)).weekday() < 5
        for n in range((today - before).days + 1)
    }
    days = {
        day: {
            "published": True,
            "suspensions_complete": True,
            "suspended": [],
            "quotes": [quote(s["ts_code"], day) for s in stocks],
            "basic": [basic(s["ts_code"], day) for s in stocks],
        }
        for day, is_open in calendar.items()
        if is_open
    }
    fixture = {
        "kind": worker.SANDBOX_KIND,
        "today": new,
        "calendar": calendar,
        "universe_complete": True,
        "stocks": stocks,
        "days": days,
    }
    seed = root / "seed.db"
    with closing(sqlite3.connect(seed)) as connection:
        for ddl in SCHEMA_DDL:
            connection.execute(ddl)
        connection.execute("INSERT INTO schema_meta VALUES ('schema_version','3')")
        connection.execute("INSERT INTO schema_meta VALUES ('desktop_synthetic_fixture','1')")
        connection.commit()
    database = worker.StageDatabase(seed)
    with database.connect() as connection:
        worker.StockTableRepository(connection).upsert(stocks)
        worker.DailyQuoteRepository(connection).upsert(worker.prepare_quotes(days[old]["quotes"]))
        worker.DailyBasicRepository(connection).upsert(worker.prepare_basic(days[old]["basic"]))
    database.close()
    (root / "fixture.json").write_text(json.dumps(fixture), "utf-8")
    return fixture, old, new


@pytest.fixture
def sandbox(tmp_path):
    fixture, old, new = synthetic_sandbox(tmp_path)
    store = worker.ManagedStore(tmp_path)
    store.bootstrap()
    return store, fixture, old, new


def prepare(store, fixture):
    return asyncio.run(store.prepare(worker.FixtureSource(fixture)))


def test_incremental_commit_dedup_and_read_only_previous(sandbox):
    store, fixture, old, new = sandbox
    original = store.current()
    old_path = store.version_path(original)
    before = old_path.read_bytes()
    source = worker.FixtureSource(fixture)
    events = []
    result = asyncio.run(store.prepare(source, events.append))
    assert result["state"] == "prepared"
    assert store.current() == original
    assert source.calls == [("quotes", new), ("basic", new)]
    assert events[-1]["completed"] == events[-1]["total"] == 1
    assert old_path.read_bytes() == before
    ticket = result["ticket"]
    store.switch("activate", ticket)
    store.switch("commit", ticket)
    assert store.current()["latest_trade_date"] == new
    source = worker.FixtureSource(fixture)
    assert asyncio.run(store.prepare(source))["state"] == "current"
    assert source.calls == []
    with closing(worker.read_only(store.version_path(store.current()))) as connection:
        assert connection.execute("SELECT COUNT(*) FROM daily_quotes").fetchone()[0] == 4
    assert old_path.read_bytes() == before
    assert old < new


@pytest.mark.parametrize("code", ["NO_PERMISSION", "NETWORK_TIMEOUT", "RATE_LIMITED"])
def test_source_errors_keep_old_database(sandbox, code):
    store, fixture, _, _ = sandbox
    original = store.current()
    fixture["error"] = code
    with pytest.raises(worker.UpdateError, match=code):
        prepare(store, fixture)
    assert store.current() == original


@pytest.mark.parametrize(
    "failure",
    [
        "partial",
        "duplicate",
        "null",
        "date",
        "unpublished",
        "empty",
        "suspension_unknown",
        "universe",
        "calendar",
    ],
)
def test_incomplete_data_never_activates(sandbox, failure):
    store, fixture, _, new = sandbox
    original = store.current()
    day = fixture["days"][new]
    if failure == "partial":
        day["quotes"].pop()
    elif failure == "duplicate":
        day["quotes"][1] = copy.deepcopy(day["quotes"][0])
    elif failure == "null":
        day["quotes"][0]["close"] = None
    elif failure == "date":
        day["quotes"][0]["trade_date"] = "20000101"
    elif failure == "unpublished":
        day["published"] = False
    elif failure == "empty":
        day["basic"] = []
    elif failure == "suspension_unknown":
        day["suspensions_complete"] = False
    elif failure == "universe":
        fixture["universe_complete"] = False
    elif failure == "calendar":
        fixture["calendar"].pop(new)
    with pytest.raises(worker.UpdateError):
        prepare(store, fixture)
    assert store.current() == original
    assert not store.journal.exists()


def test_suspension_is_explicit_and_does_not_create_fake_bars(sandbox):
    store, fixture, _, new = sandbox
    detail = fixture["days"][new]
    detail["suspended"] = ["000002.SZ"]
    detail["quotes"] = detail["quotes"][:1]
    detail["basic"] = detail["basic"][:1]
    result = prepare(store, fixture)
    with closing(worker.read_only(worker.Path(result["database_path"]))) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM daily_quotes WHERE trade_date=?", (new,)
            ).fetchone()[0]
            == 1
        )


def test_weekend_and_non_trading_days_use_explicit_calendar(sandbox):
    store, fixture, old, _ = sandbox
    fixture["today"] = (date.fromisoformat(old) + timedelta(days=3)).isoformat()
    fixture["calendar"] = {
        old: True,
        **{(date.fromisoformat(old) + timedelta(days=n)).isoformat(): False for n in (1, 2, 3)},
    }
    result = prepare(store, fixture)
    assert result["state"] == "current"
    assert result["latest_trade_date"] == old


def test_unpublished_source_cannot_certify_even_present_local_day(sandbox):
    store, fixture, old, _ = sandbox
    fixture["today"] = old
    fixture["calendar"] = {old: True}
    fixture["days"][old]["published"] = False
    with pytest.raises(worker.UpdateError, match="NOT_PUBLISHED"):
        prepare(store, fixture)


@pytest.mark.parametrize("phase", ["prepared", "activating"])
def test_crash_before_commit_recovers_previous_version(sandbox, phase):
    store, fixture, _, _ = sandbox
    previous = store.current()
    result = prepare(store, fixture)
    if phase == "activating":
        store.switch("activate", result["ticket"])
    restarted = worker.ManagedStore(store.sandbox)
    restarted.bootstrap()
    assert restarted.current() == previous
    assert worker.Path(result["database_path"]).exists()


def test_explicit_rollback_and_changed_candidate(sandbox):
    store, fixture, _, _ = sandbox
    previous = store.current()
    result = prepare(store, fixture)
    path = worker.Path(result["database_path"])
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE daily_quotes SET close=99")
        connection.commit()
    with pytest.raises(worker.UpdateError, match="VERSION_CHANGED"):
        store.switch("activate", result["ticket"])
    store.switch("rollback", result["ticket"])
    assert store.current() == previous


def test_disk_full_and_atomic_manifest_failure_keep_previous(sandbox, monkeypatch):
    store, fixture, _, _ = sandbox
    previous = store.current()
    store.free_space = lambda: 0
    with pytest.raises(worker.UpdateError, match="DISK_FULL"):
        prepare(store, fixture)
    assert store.current() == previous
    store.free_space = lambda: 10**12
    result = prepare(store, fixture)
    original_replace = worker.os.replace

    def fail_manifest(source, target):
        if target == store.manifest:
            raise PermissionError("simulated Windows sharing violation")
        original_replace(source, target)

    monkeypatch.setattr(worker.os, "replace", fail_manifest)
    with pytest.raises(PermissionError):
        store.switch("activate", result["ticket"])
    assert store.current() == previous
    monkeypatch.setattr(worker.os, "replace", original_replace)
    store.recover()
    assert store.current() == previous


def test_wal_backup_and_corrupt_database(sandbox):
    store, _, _, _ = sandbox
    with closing(sqlite3.connect(store.seed)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO schema_meta VALUES ('wal-test','committed')")
        writer.commit()
        copied = store.backup(store.seed)
        with closing(worker.read_only(copied)) as connection:
            assert connection.execute(
                "SELECT value FROM schema_meta WHERE key='wal-test'"
            ).fetchone() == ("committed",)
        assert worker.Path(str(store.seed) + "-wal").exists()
    store.seed.write_bytes(b"invalid SQLite")
    # Once imported, a managed snapshot does not depend on the external source remaining available.
    restarted = worker.ManagedStore(store.sandbox)
    assert restarted.bootstrap()["database_path"] == str(store.version_path(store.current()))


def test_no_real_provider_or_unmarked_database_can_be_enabled(sandbox, monkeypatch, capsys):
    store, _, _, _ = sandbox
    import httpx

    monkeypatch.setattr(httpx.AsyncClient, "__init__", lambda *a, **kw: pytest.fail("network"))
    with pytest.raises(SystemExit):
        worker.main([])
    assert "REAL_UPDATES_DISABLED" in capsys.readouterr().out
    other_root = store.sandbox / "unmarked"
    synthetic_sandbox(other_root)
    with closing(sqlite3.connect(other_root / "seed.db")) as connection:
        connection.execute("DELETE FROM schema_meta WHERE key='desktop_synthetic_fixture'")
        connection.commit()
    with pytest.raises(worker.UpdateError, match="SYNTHETIC_DATABASE_REQUIRED"):
        worker.ManagedStore(other_root)


def test_pending_switch_rejects_second_prepare_and_kernel_lock(sandbox):
    store, fixture, _, _ = sandbox
    prepare(store, fixture)
    with pytest.raises(worker.UpdateError, match="UPDATE_BUSY"):
        prepare(store, fixture)
    other = worker.ManagedStore(store.sandbox)
    with store.lock(), pytest.raises(worker.UpdateError, match="UPDATE_BUSY"), other.lock():
        pass


def test_interruption_during_stage_keeps_old_queryable(sandbox):
    store, fixture, old, _ = sandbox
    original = store.current()

    def interrupt(event):
        if event["completed"]:
            raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(store.prepare(worker.FixtureSource(fixture), interrupt))
    assert store.current() == original
    with closing(worker.read_only(store.version_path(original))) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM daily_quotes WHERE trade_date=? AND close>5", (old,)
            ).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize("corrupt", ["candidate", "manifest"])
def test_committed_version_corruption_recovers_verified_previous(sandbox, corrupt):
    store, fixture, _, _ = sandbox
    previous = store.current()
    result = prepare(store, fixture)
    store.switch("activate", result["ticket"])
    store.switch("commit", result["ticket"])
    if corrupt == "candidate":
        worker.Path(result["database_path"]).write_bytes(b"broken candidate")
    else:
        store.manifest.write_text("broken json", "utf-8")
    restarted = worker.ManagedStore(store.sandbox)
    restarted.bootstrap()
    assert restarted.current() == previous


def test_partial_latest_day_is_refetched_not_skipped(tmp_path):
    fixture, old, _ = synthetic_sandbox(tmp_path)
    with closing(sqlite3.connect(tmp_path / "seed.db")) as connection:
        connection.execute("DELETE FROM daily_quotes WHERE ts_code='000002.SZ'")
        connection.commit()
    store = worker.ManagedStore(tmp_path)
    store.bootstrap()
    source = worker.FixtureSource(fixture)
    result = asyncio.run(store.prepare(source))
    assert ("quotes", old) in source.calls
    with closing(worker.read_only(worker.Path(result["database_path"]))) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM daily_quotes WHERE trade_date=?", (old,)
            ).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize("code", ["NO_PERMISSION", "RATE_LIMITED", "NETWORK_TIMEOUT"])
def test_fetch_errors_are_classified_without_promoting_stage(sandbox, code):
    store, fixture, _, new = sandbox
    before = store.current()
    fixture["days"][new]["error"] = code
    with pytest.raises(worker.TushareApiError) as caught:
        prepare(store, fixture)
    assert worker.error_code(caught.value) == code
    assert store.current() == before


def test_killed_writer_cannot_damage_active_read_only_version(sandbox):
    store, _, old, _ = sandbox
    previous = store.current()
    active_path = store.version_path(previous)
    stage = store.backup(active_path)
    script = """
import sqlite3,sys
c=sqlite3.connect(sys.argv[1])
c.execute('PRAGMA journal_mode=WAL')
c.execute('BEGIN IMMEDIATE')
c.execute('UPDATE daily_quotes SET close=999')
print('STAGING_TRANSACTION_OPEN',flush=True)
sys.stdin.readline()
"""
    child = subprocess.Popen(
        [sys.executable, "-B", "-c", script, str(stage)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "STAGING_TRANSACTION_OPEN"
        child.kill()
        child.wait(timeout=5)
        assert store.current() == previous
        with closing(worker.read_only(active_path)) as connection:
            assert (
                connection.execute(
                    "SELECT COUNT(*) FROM daily_quotes WHERE trade_date=? AND close<999", (old,)
                ).fetchone()[0]
                == 2
            )
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)


def test_error_codes_are_specific_and_paths_cannot_escape(sandbox):
    store, _, _, _ = sandbox
    for path in ("../outside.db", "C:outside.db", "foo.db:stream.db", "ordinary.db"):
        with pytest.raises(worker.UpdateError, match="UNSAFE_PATH"):
            store.version_path({"file": path})
    for code, expected in (
        (sqlite3.SQLITE_NOTADB, "CORRUPT_DATABASE"),
        (sqlite3.SQLITE_FULL, "DISK_FULL"),
        (sqlite3.SQLITE_BUSY, "DATABASE_BUSY"),
    ):
        error = sqlite3.DatabaseError("sensitive source message")
        error.sqlite_errorcode = code
        assert worker.error_code(error) == expected
    assert worker.error_code(PermissionError("private file path")) == "FILE_PERMISSION"


if __name__ == "__main__":
    synthetic_sandbox(worker.Path(sys.argv[1]))
