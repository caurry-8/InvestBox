"""Restricted update regression tests: synthetic transport and temporary stores only."""
import asyncio
import json
from contextlib import closing
from datetime import date

import daily_update as daily
import httpx
import pytest
from daily_plan import DailyPlan
from test_daily_update import Source, row, start
from test_daily_update import seed as seed  # noqa: PLC0414 - pytest fixture re-export
from update_worker import UpdateError, digest, main, read_only

DAY = "2026-08-19"

@pytest.mark.parametrize("outcome", ["empty", "timeout", "error", "rate"])
def test_post_budget_counts_failed_attempts(outcome):
    posts = []
    def handle(request):
        if request.method == "HEAD":
            return httpx.Response(200)
        payload = json.loads(request.content)
        posts.append(payload["params"])
        assert payload["api_name"] == "daily"
        if outcome == "timeout":
            raise httpx.ReadTimeout("synthetic")
        if outcome == "error":
            return httpx.Response(503, json={"code": -1})
        if outcome == "rate":
            return httpx.Response(200, json={"code": 40203, "msg": "每分钟最多访问"})
        return httpx.Response(200, json={"code": 0, "data": {"fields": list(daily.FIELDS), "items": []}})
    async def run():
        source = daily.TushareDailySource("synthetic123456789", transport=httpx.MockTransport(handle), single_date=DAY)
        try:
            try:
                await source.fetch(DAY)
            except (UpdateError, daily.TushareApiError):
                pass
            with pytest.raises(UpdateError, match="REQUEST_BUDGET_EXHAUSTED"):
                await source.fetch(DAY)
            with pytest.raises(UpdateError, match="SINGLE_DATE_MISMATCH"):
                await source.fetch("2026-08-20")
            assert source.requests == 1
            assert source.budget_events == ["REQUEST_BUDGET_EXHAUSTED"]
        finally:
            await source.aclose()
    asyncio.run(run())
    assert posts == [{"trade_date": "20260819"}]

def test_concurrent_fetch_cannot_double_post():
    posts = []
    async def handle(request):
        await asyncio.sleep(0)
        if request.method == "POST":
            posts.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"fields": list(daily.FIELDS), "items": []}})
    async def run():
        source = daily.TushareDailySource("synthetic123456789", transport=httpx.MockTransport(handle), single_date=DAY)
        try:
            results = await asyncio.gather(source.fetch(DAY), source.fetch(DAY), return_exceptions=True)
            assert sum(isinstance(r, UpdateError) for r in results) == 1
            assert source.requests == 1
        finally:
            await source.aclose()
    asyncio.run(run())
    assert len(posts) == 1

def test_single_plan_and_candidate_isolation(seed, tmp_path):
    original = digest(seed)
    store = start(seed, tmp_path)
    old = store.current()
    old_hash = digest(store.version_path(old))
    source = Source({DAY: [row(f"{n:06d}.SZ", DAY) for n in range(100)]})
    source.single_date = DAY
    plan = DailyPlan(store, old, date(2026, 8, 19), single_date=DAY)
    assert plan.pending(DAY) == [DAY]
    result = asyncio.run(store.prepare_daily(source, single_date=DAY))
    assert source.calls == [DAY] and result["state"] == "prepared"
    assert result["scope"] == "single-date"
    assert store.current() == old and digest(store.version_path(old)) == old_hash
    assert digest(seed) == original
    store.switch("activate", result["ticket"])
    store.switch("commit", result["ticket"])
    with closing(read_only(store.version_path(store.current()))) as connection:
        assert connection.execute("SELECT sync_status FROM sync_state WHERE data_type='daily_quote'").fetchone()[0] == "pending"
    repeat = Source({}); repeat.single_date = DAY
    assert asyncio.run(store.prepare_daily(repeat, single_date=DAY))["state"] == "current"
    assert repeat.calls == []

@pytest.mark.parametrize("failure", [[], UpdateError("NETWORK_TIMEOUT")])
def test_empty_failure_preserves_active(seed, tmp_path, failure):
    store = start(seed, tmp_path)
    old = store.current()
    source = Source({DAY: failure}); source.single_date = DAY
    try:
        asyncio.run(store.prepare_daily(source, single_date=DAY))
    except UpdateError:
        pass
    assert source.calls == [DAY] and store.current() == old

@pytest.mark.parametrize("extra", [[], ["--single-date", "20260819"],
    ["--single-date", "20260230", "--request-budget", "1", "--credential-root", "C:/normal"],
    ["--single-date", "20260819", "--request-budget", "2", "--credential-root", "C:/normal"]])
def test_invalid_cli_before_store(monkeypatch, tmp_path, capsys, extra):
    import daily_update
    monkeypatch.setattr(daily_update, "DailyManagedStore", lambda *a, **k: pytest.fail("store accessed"))
    args = ["--daily-root", str(tmp_path / "test"), "--operation", "prepare", "--token-stdin", *extra]
    if not extra:
        args += ["--request-budget", "1"]
    with pytest.raises(SystemExit):
        main(args)
    assert "INVALID_SINGLE_DATE" in capsys.readouterr().out


def test_worker_passes_only_test_root_and_single_day(seed, tmp_path, monkeypatch, capsys):
    import io
    import sys
    from types import SimpleNamespace
    store = start(seed, tmp_path)
    normal = tmp_path / "normal-profile"
    normal.mkdir()
    (normal / "settings.json").write_text('{"protected":true}')
    # prepare_daily's isinstance contract requires a type, so use a synthetic subclass.
    class FakeSource(Source):
        def __init__(self, token, *, single_date):
            assert token == "synthetic123456789"
            super().__init__({DAY: [row(f"{n:06d}.SZ", DAY) for n in range(100)]})
            self.single_date = single_date
            self.request_gate = None
            instances.append(self)
    instances = []
    monkeypatch.setattr(daily, "TushareDailySource", FakeSource)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"synthetic123456789")))
    old = store.current()
    enabled = [True]
    def audit(event, args):
        if enabled[0] and event in ("open", "sqlite3.connect") and args:
            assert not str(args[0]).lower().startswith(str(normal).lower()), "normal profile accessed"
    sys.addaudithook(audit)
    try:
        main(["--daily-root", str(tmp_path / "user"), "--credential-root", str(normal),
              "--single-date", "20260819", "--request-budget", "1", "--operation", "prepare", "--token-stdin"])
    finally:
        enabled[0] = False
    output = capsys.readouterr().out
    assert '"state": "prepared"' in output
    assert "synthetic123456789" not in output
    assert instances[0].calls == [DAY]
    assert store.current() == old
    assert list(normal.iterdir()) == [normal / "settings.json"]
    assert (normal / "settings.json").read_text() == '{"protected":true}'

@pytest.mark.parametrize("relation", ["same", "parent", "child", "relative"])
def test_worker_path_rejection_before_access(tmp_path, monkeypatch, capsys, relation):
    import daily_update
    monkeypatch.setattr(daily_update, "DailyManagedStore", lambda *a, **k: pytest.fail("store accessed"))
    credential = tmp_path / "normal"
    roots = {"same": credential, "parent": tmp_path, "child": credential / "child", "relative": "relative"}
    with pytest.raises(SystemExit):
        main(["--daily-root", str(roots[relation]), "--credential-root", str(credential),
              "--single-date", "20260819", "--request-budget", "1", "--operation", "prepare", "--token-stdin"])
    assert "UNSAFE_PATH" in capsys.readouterr().out
