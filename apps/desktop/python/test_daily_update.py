"""Synthetic daily-only tests. No real credentials, network or developer database."""

import asyncio
import copy
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import daily_update as daily
import httpx
import pytest
from app.storage.connection import Database
from app.storage.schema import SCHEMA_DDL
from app.sync.sync_state import build_data_status
from update_worker import UpdateError, atomic_json, digest, read_only


def row(code, day):
    return dict(
        ts_code=code,
        trade_date=day.replace("-", ""),
        open=10,
        high=12,
        low=9,
        close=11,
        pre_close=10,
        change=1,
        pct_chg=10,
        vol=100,
        amount=1100,
    )


@pytest.fixture
def seed(tmp_path):
    path = tmp_path / "import.db"
    with closing(sqlite3.connect(path)) as c:
        for sql in SCHEMA_DDL:
            c.execute(sql)
        c.execute("INSERT INTO schema_meta(key,value) VALUES ('schema_version','3')")
        for n in range(100):
            code = f"{n:06d}.SZ"
            c.execute(
                "INSERT INTO stocks(ts_code,symbol,name,exchange,market,"
                "list_status,list_date,updated_at) "
                "VALUES (?,?,?,'SZSE','CN','listed','2000-01-01','2026-08-18T00:00:00')",
                (code, str(n), "合成"),
            )
            # A varied but valid history, deliberately no daily_basic dependency.
            for i in range(110):
                day = date(2026, 5, 1) + timedelta(days=i)
                if day.weekday() < 5 and n != 99:
                    c.execute(
                        "INSERT INTO daily_quotes(ts_code,trade_date,open,high,low,close,"
                        "pre_close,pct_chg,volume,amount,updated_at) "
                        "VALUES (?,?,10,12,9,11,10,10,100,1100,'2026-08-18T00:00:00')",
                        (code, day.isoformat()),
                    )
        c.commit()
    return path


class Source:
    tls_verified = False

    def __init__(self, days):
        self.days, self.calls = days, []

    async def fetch(self, day):
        self.calls.append(day)
        value = self.days.get(day, [])
        if isinstance(value, Exception):
            raise value
        return value

    async def aclose(self):
        pass


def start(seed, tmp_path):
    store = daily.DailyManagedStore(tmp_path / "user", seed)
    store.bootstrap()
    # Model a previously verified online baseline. Legacy/unverified imports have
    # dedicated plan tests; never infer these receipts merely from local MAX.
    previous = store.current()
    first = date(2026, 5, 1)
    last = date.fromisoformat(previous["latest_trade_date"])
    previous["daily_receipts"] = {
        (first + timedelta(days=n)).isoformat(): {"complete": True}
        for n in range((last - first).days + 1)
    }
    atomic_json(store.manifest, previous)
    return store


def test_incremental_repeat_and_scope(seed, tmp_path):
    original = digest(seed)
    store = start(seed, tmp_path)
    before = store.current()
    before["history_upgrades"] = {"completed-history": {"sha256": "synthetic", "inserted": 100}}
    atomic_json(store.manifest, before)
    first = date.fromisoformat(before["latest_trade_date"]) + timedelta(days=1)
    second = first + timedelta(days=1)
    data = {
        day.isoformat(): [row(f"{n:06d}.SZ", day.isoformat()) for n in range(100)]
        for day in (first, second)
    }
    source = Source(data)
    result = asyncio.run(store.prepare_daily(source, as_of=second))
    assert result["state"] == "prepared" and result["indicator_samples"] == 3
    assert source.calls == list(data)
    assert store.current() == before  # Never switch before all validation.
    store.switch("activate", result["ticket"])
    store.switch("commit", result["ticket"])
    assert store.current()["history_upgrades"] == before["history_upgrades"]
    with closing(read_only(store.version_path(store.current()))) as c:
        count = c.execute("SELECT count(*) FROM daily_quotes").fetchone()[0]
        assert c.execute("SELECT count(*) FROM daily_basic").fetchone()[0] == 0
    repeat = Source({})
    assert asyncio.run(store.prepare_daily(repeat, as_of=second))["state"] == "current"
    assert repeat.calls == [] and digest(seed) == original
    with closing(read_only(store.version_path(store.current()))) as c:
        assert c.execute("SELECT count(*) FROM daily_quotes").fetchone()[0] == count


def test_empty_dates_are_neutral_not_success(seed, tmp_path):
    store = start(seed, tmp_path)
    before = store.current()
    day = date.fromisoformat(before["latest_trade_date"]) + timedelta(days=3)
    result = asyncio.run(store.prepare_daily(Source({}), as_of=day))
    assert result["state"] == "no_new_data" and len(result["empty_dates"]) == 3
    assert store.current() == before and not store.journal.exists()


@pytest.mark.parametrize("count,passes", [(98, True), (50, False), (1, False)])
def test_observed_coverage_not_fixed_count(seed, count, passes):
    policy = daily.CoveragePolicy(seed)
    rows = [row(f"{n:06d}.SZ", "2026-08-20") for n in range(count)]
    if passes:
        assert policy.validate(rows, "2026-08-20")["missing"] == 2
    else:
        with pytest.raises(UpdateError, match="INCOMPLETE_COVERAGE"):
            policy.validate(rows, "2026-08-20")


@pytest.mark.parametrize(
    "error",
    ["NO_PERMISSION", "AUTH_FAILED", "NETWORK_TIMEOUT", "RATE_LIMITED", "INVALID_SOURCE_DATA"],
)
def test_partial_update_failure_keeps_original(seed, tmp_path, error):
    store = start(seed, tmp_path)
    before = store.current()
    first = date.fromisoformat(before["latest_trade_date"]) + timedelta(days=1)
    second = first + timedelta(days=1)
    source = Source(
        {
            first.isoformat(): [row(f"{n:06d}.SZ", first.isoformat()) for n in range(99)],
            second.isoformat(): UpdateError(error),
        }
    )
    with pytest.raises(UpdateError, match=error):
        asyncio.run(store.prepare_daily(source, as_of=second))
    assert store.current() == before
    assert store.verify(before)["latest_trade_date"] == before["latest_trade_date"]


@pytest.mark.parametrize(
    "mutation,code",
    [
        (lambda rows: rows.append(copy.copy(rows[0])), "DUPLICATE_SOURCE_KEYS"),
        (lambda rows: rows[0].update(trade_date="20260821"), "INVALID_SOURCE_DATE"),
        (lambda rows: rows[0].update(close=float("nan")), "INVALID_SOURCE_DATA"),
        (lambda rows: rows[0].update(change=None), "INVALID_SOURCE_DATA"),
    ],
)
def test_invalid_daily(mutation, code):
    rows = [row("000001.SZ", "2026-08-20")]
    mutation(rows)
    with pytest.raises(UpdateError, match=code):
        daily.validate_daily(rows, "2026-08-20")


def test_truncation_limit(seed):
    with pytest.raises(UpdateError, match="POSSIBLE_TRUNCATION"):
        daily.CoveragePolicy(seed).validate([{}] * 6000, "2026-08-20")


def test_readiness_is_opt_in_and_daily_date(seed):
    database = Database(seed, read_only=True)
    try:
        assert not build_data_status(database).is_ready
        status = build_data_status(database, require_daily_basic=False)
        assert status.is_ready and status.counts["daily_basic"] == 0
        assert status.latest_trade_date == "2026-08-18"
    finally:
        database.close()


@pytest.mark.parametrize("phase", ["prepared", "activating"])
def test_daily_store_interruption_recovers_verified_old_version(seed, tmp_path, phase):
    store = start(seed, tmp_path)
    previous = store.current()
    day = date.fromisoformat(previous["latest_trade_date"]) + timedelta(days=1)
    result = asyncio.run(
        store.prepare_daily(
            Source({day.isoformat(): [row(f"{n:06d}.SZ", day.isoformat()) for n in range(99)]}),
            as_of=day,
        )
    )
    if phase == "activating":
        store.switch("activate", result["ticket"])
    recovered = daily.DailyManagedStore(tmp_path / "user")
    recovered.bootstrap()
    assert recovered.current() == previous


def test_daily_switch_failure_never_loses_old_pointer(seed, tmp_path, monkeypatch):
    import update_worker

    store = start(seed, tmp_path)
    previous = store.current()
    day = date.fromisoformat(previous["latest_trade_date"]) + timedelta(days=1)
    result = asyncio.run(
        store.prepare_daily(
            Source({day.isoformat(): [row(f"{n:06d}.SZ", day.isoformat()) for n in range(99)]}),
            as_of=day,
        )
    )
    replace = update_worker.os.replace

    def fail_pointer(source, target):
        if target == store.manifest:
            raise PermissionError("synthetic Windows sharing violation")
        return replace(source, target)

    monkeypatch.setattr(update_worker.os, "replace", fail_pointer)
    with pytest.raises(PermissionError):
        store.switch("activate", result["ticket"])
    assert store.current() == previous
    monkeypatch.setattr(update_worker.os, "replace", replace)
    store.bootstrap()
    assert store.current() == previous


@pytest.mark.parametrize(
    "failure,expected", [(302, "HTTPS_REDIRECT_BLOCKED"), ("cert", "TLS_ERROR")]
)
def test_tls_probe_never_sends_token_on_failure(failure, expected):
    calls = []

    def handle(request):
        calls.append(request.method)
        assert not request.content
        if failure == "cert":
            raise httpx.ConnectError("CERTIFICATE_VERIFY_FAILED")
        return httpx.Response(failure)

    async def run():
        source = daily.TushareDailySource(
            "syntheticTokenOnlyForTests", transport=httpx.MockTransport(handle)
        )
        try:
            with pytest.raises(UpdateError, match=expected):
                await source.fetch("2026-08-20")
        finally:
            await source.aclose()

    asyncio.run(run())
    assert calls == ["HEAD"]


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"code": 40203, "msg": "权限不足，无权访问"}, "NO_PERMISSION"),
        ({"code": -1, "msg": "token无效"}, "AUTH_FAILED"),
        ({"code": 40203, "msg": "访问频率超限"}, "RATE_LIMITED"),
        ({"code": 0, "data": {"fields": [], "items": [[1]]}}, "INVALID_SOURCE_DATA"),
    ],
)
def test_https_error_classification_sanitized(body, expected):
    methods = []

    def handle(request):
        methods.append(request.method)
        if request.method == "HEAD":
            return httpx.Response(200)
        assert request.url.scheme == "https"
        assert json.loads(request.content)["api_name"] == "daily"
        return httpx.Response(200, json=body)

    async def run():
        source = daily.TushareDailySource(
            "syntheticTokenOnlyForTests", transport=httpx.MockTransport(handle)
        )
        try:
            with pytest.raises((UpdateError, daily.TushareApiError), match=expected):
                await source.fetch("2026-08-20")
        finally:
            await source.aclose()

    asyncio.run(run())
    assert methods == ["HEAD", "POST"]


def test_transport_timeout_is_sanitized_and_retryable():
    from app.sync.datasource import TushareApiError
    from app.sync.errors import TushareErrorKind

    def handle(request):
        if request.method == "HEAD":
            return httpx.Response(200)
        # Even an upstream exception containing sensitive text must not escape.
        raise httpx.ReadTimeout("syntheticTokenOnlyForTests must be hidden")

    async def run():
        source = daily.TushareDailySource(
            "syntheticTokenOnlyForTests", transport=httpx.MockTransport(handle)
        )
        try:
            with pytest.raises(TushareApiError) as caught:
                await source.fetch("2026-08-20")
            assert caught.value.kind is TushareErrorKind.NETWORK
            assert "syntheticToken" not in str(caught.value)
        finally:
            await source.aclose()

    asyncio.run(run())


def test_coverage_outside_codes_are_separate_from_pool(seed):
    policy = daily.CoveragePolicy(seed)
    day = "2026-08-20"
    rows = [row(code, day) for code in sorted(policy.eligible(day))]
    rows.append(row("999999.SZ", day))
    result = policy.validate(rows, day)
    assert result["outside_pool_codes"] == ["999999.SZ"]
    assert result["covered"] == result["pool_size"]
    assert result["rows"] == result["covered"] + 1
    assert result["missing"] == 0
