"""Only synthetic HTTP/temporary databases. Never construct a real transport."""

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import daily_update as daily
import httpx
import pytest
from daily_plan import reserve_request
from test_daily_update import Source, row, start
from test_daily_update import seed as seed
from update_worker import UpdateError, atomic_json, digest, read_only


def full(day):
    return [row(f"{n:06d}.SZ", day) for n in range(100)]


def apply(store, result):
    store.switch("activate", result["ticket"])
    store.switch("commit", result["ticket"])


def test_older_gap_is_not_hidden_by_latest_and_existing_fields_survive(seed, tmp_path):
    gap = "2026-08-17"
    with closing(sqlite3.connect(seed)) as c:
        c.execute("DELETE FROM daily_quotes WHERE ts_code='000001.SZ' AND trade_date=?", (gap,))
        c.execute(
            "UPDATE daily_quotes SET pct_chg=NULL WHERE ts_code='000002.SZ' AND trade_date=?",
            (gap,),
        )
        c.commit()
    store = start(seed, tmp_path)
    previous = store.current()
    previous["daily_receipts"].pop(gap)
    atomic_json(store.manifest, previous)
    original = digest(store.version_path(previous))
    with closing(read_only(store.version_path(previous))) as c:
        existing = c.execute("SELECT * FROM daily_quotes").fetchall()
    result = asyncio.run(store.prepare_daily(Source({gap: full(gap)}), as_of=date(2026, 8, 18)))
    assert (
        result["remaining_dates"] == 1
    )  # Preserved NULL conflicts with response; never fake success.
    assert result["latest_trade_date"] == "2026-08-18"
    assert digest(store.version_path(previous)) == original
    apply(store, result)
    with closing(read_only(store.version_path(store.current()))) as c:
        merged = {r[:2]: r for r in c.execute("SELECT * FROM daily_quotes")}
        assert all(merged[r[:2]] == r for r in existing)
        assert (
            c.execute(
                "SELECT pct_chg FROM daily_quotes WHERE ts_code='000002.SZ' AND trade_date=?",
                (gap,),
            ).fetchone()[0]
            is None
        )
        assert (
            c.execute(
                "SELECT COUNT(*) FROM daily_quotes WHERE ts_code='000001.SZ' AND trade_date=?",
                (gap,),
            ).fetchone()[0]
            == 1
        )


def test_three_markets_checked_independently(seed):
    with closing(sqlite3.connect(seed)) as c:
        for code, exchange in [("600000.SH", "SSE"), ("920001.BJ", "BSE")]:
            c.execute(
                "INSERT INTO stocks SELECT ?,?,name,fullname,?,market,list_status,"
                "list_date,curr_type,pinyin_initials,updated_at FROM stocks LIMIT 1",
                (code, code[:6], exchange),
            )
            c.execute(
                "INSERT INTO daily_quotes SELECT ?,trade_date,open,high,low,close,"
                "pre_close,pct_chg,volume,amount,updated_at FROM daily_quotes "
                "WHERE ts_code='000000.SZ'",
                (code,),
            )
        c.commit()
    policy = daily.CoveragePolicy(seed)
    day = "2026-08-19"
    rows = full(day) + [row("600000.SH", day), row("920001.BJ", day)]
    assert all(m["status"] == "verified" for m in policy.validate(rows, day)["markets"].values())
    for absent in ("SSE", "SZSE", "BSE"):
        kept = [r for r in rows if policy.exchanges[r["ts_code"]] != absent]
        with pytest.raises(UpdateError, match="INCOMPLETE_COVERAGE"):
            policy.validate(kept, day)
    partial = policy.validate(rows[2:], day)
    assert not partial["complete"] and partial["markets"]["SZSE"]["status"] == "unknown"


def test_long_window_commits_bounded_batches_and_repeat_has_no_duplicates(seed, tmp_path):
    store = start(seed, tmp_path)
    first = date(2026, 8, 19)
    target = first + timedelta(days=59)
    days = [(first + timedelta(days=n)).isoformat() for n in range(60)]
    counts = []
    for _ in range(2):
        source = Source({d: full(d) for d in days})
        result = asyncio.run(store.prepare_daily(source, as_of=target))
        counts.append(len(source.calls))
        apply(store, result)
    assert counts == [45, 15]
    repeat = Source({})
    assert asyncio.run(store.prepare_daily(repeat, as_of=target))["state"] == "current"
    assert not repeat.calls
    with closing(read_only(store.version_path(store.current()))) as c:
        assert (
            c.execute(
                "SELECT 1 FROM daily_quotes GROUP BY ts_code,trade_date HAVING COUNT(*)>1"
            ).fetchone()
            is None
        )
    ledger = json.loads((store.root / "daily-plan.json").read_text("utf-8"))
    assert all(ledger["dates"][d]["state"] == "verified" for d in days)


def test_interrupted_run_reuses_downloads_but_not_success_before_activation(seed, tmp_path):
    store = start(seed, tmp_path)
    old = store.current()
    first, second = "2026-08-19", "2026-08-20"
    with pytest.raises(UpdateError, match="NO_PERMISSION"):
        asyncio.run(
            store.prepare_daily(
                Source({first: full(first), second: UpdateError("NO_PERMISSION")}),
                as_of=date(2026, 8, 20),
            )
        )
    assert store.current() == old
    resumed = Source({second: full(second)})
    result = asyncio.run(store.prepare_daily(resumed, as_of=date(2026, 8, 20)))
    assert resumed.calls == [second]  # First day's verified payload survived the interruption.
    assert store.current() == old
    apply(store, result)
    store.switch("rollback", result["ticket"])
    assert store.current() == old
    assert (
        json.loads((store.root / "daily-plan.json").read_text("utf-8"))["dates"][first]["state"]
        != "verified"
    )


def test_empty_gap_remains_unknown_after_later_date_and_is_retried(seed, tmp_path):
    store = start(seed, tmp_path)
    first, second = "2026-08-19", "2026-08-20"
    result = asyncio.run(
        store.prepare_daily(Source({second: full(second)}), as_of=date(2026, 8, 20))
    )
    assert result["remaining_dates"] == 1 and result["empty_dates"] == [first]
    apply(store, result)
    source = Source({first: full(first)})
    repaired = asyncio.run(store.prepare_daily(source, as_of=date(2026, 8, 20)))
    assert source.calls == [first] and repaired["remaining_dates"] == 0
    assert repaired["latest_trade_date"] == second


def test_legacy_data_without_receipts_is_unverified(seed, tmp_path):
    store = daily.DailyManagedStore(tmp_path / "user", seed)
    store.bootstrap()
    source = Source({})
    result = asyncio.run(store.prepare_daily(source, as_of=date(2026, 8, 18)))
    assert len(source.calls) == 45
    assert result["remaining_dates"] > 45
    assert result["state"] == "no_new_data"


def test_new_dates_are_not_starved_by_legacy_verification(seed, tmp_path):
    store = daily.DailyManagedStore(tmp_path / "user", seed)
    store.bootstrap()
    day = "2026-08-19"
    source = Source({day: full(day)})
    result = asyncio.run(store.prepare_daily(source, as_of=date(2026, 8, 19)))
    assert source.calls[0] == day and len(source.calls) == 45
    assert result["latest_trade_date"] == day and result["remaining_dates"] > 0


def test_rate_slots_survive_worker_recreation_without_tokens(tmp_path):
    waits = []

    async def sleep(value):
        waits.append(value)

    asyncio.run(reserve_request(tmp_path, now=lambda: 100, sleep=sleep))
    asyncio.run(reserve_request(tmp_path, now=lambda: 100, sleep=sleep))
    assert waits == pytest.approx([60 / 45])
    assert json.loads((tmp_path / "daily-rate.json").read_text("utf-8"))["next"] == pytest.approx(
        100 + 120 / 45
    )


def test_download_corruption_never_becomes_success_and_keeps_old_database(seed, tmp_path):
    store = start(seed, tmp_path)
    previous = store.current()
    first, second = "2026-08-19", "2026-08-20"
    with pytest.raises(UpdateError):
        asyncio.run(
            store.prepare_daily(
                Source({first: full(first), second: UpdateError("NETWORK_TIMEOUT")}),
                as_of=date(2026, 8, 20),
            )
        )
    (store.root / "daily-responses" / (first + ".json")).write_text("[]", "utf-8")
    with pytest.raises(UpdateError, match="INVALID_PLAN"):
        asyncio.run(store.prepare_daily(Source({}), as_of=date(2026, 8, 20)))
    assert store.current() == previous


def test_elapsed_budget_checkpoints_one_day_without_increasing_date_limit(
    seed, tmp_path, monkeypatch
):
    store = start(seed, tmp_path)
    clock = iter([0, 61])
    monkeypatch.setattr(daily, "monotonic", lambda: next(clock))
    result = asyncio.run(
        store.prepare_daily(
            Source({"2026-08-19": full("2026-08-19")}),
            as_of=date(2026, 8, 20),
        )
    )
    assert result["remaining_dates"] == 1
    apply(store, result)
    assert store.current()["latest_trade_date"] == "2026-08-19"


def test_timeout_and_rate_limit_retry_only_mock_transport(seed, tmp_path, monkeypatch):
    from app.sync.datasource import fetch_with_retry

    async def no_wait(_):
        pass

    async def retry(fn, **kwargs):
        return await fetch_with_retry(fn, **kwargs, sleep=no_wait)

    monkeypatch.setattr(daily, "fetch_with_retry", retry)
    for failure in ("timeout", "limited"):
        store = start(seed, tmp_path / failure)
        calls = []

        def handle(request, calls=calls, failure=failure):
            if request.method == "HEAD":
                return httpx.Response(200)
            calls.append(request.method)
            if len(calls) == 1:
                if failure == "timeout":
                    raise httpx.ReadTimeout("synthetic-secret-not-logged")
                return httpx.Response(200, json={"code": 40203, "msg": "访问频率超限"})
            rows = full("2026-08-19")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "fields": list(daily.FIELDS),
                        "items": [[r[f] for f in daily.FIELDS] for r in rows],
                    },
                },
            )

        source = daily.TushareDailySource(
            "syntheticTokenOnlyForTests", transport=httpx.MockTransport(handle), sleep=no_wait
        )
        result = asyncio.run(store.prepare_daily(source, as_of=date(2026, 8, 19)))
        assert len(calls) == 2 and result["remaining_dates"] == 0
        artifacts = "".join(p.read_text("utf-8") for p in store.root.rglob("*.json"))
        assert (
            "syntheticTokenOnlyForTests" not in artifacts
            and "synthetic-secret-not-logged" not in artifacts
        )
