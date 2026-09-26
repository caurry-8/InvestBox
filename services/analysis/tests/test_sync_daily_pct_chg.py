"""日线行情同步必须把 `pct_chg`（涨跌幅）拉回来并落库。

`daily_quotes.pct_chg` 是涨跌幅的**唯一来源**（`daily_basic.pct_chg` 在真实
数据里恒为 NULL）。这条链路上有三段，任何一段漏了都会让
`screening/run` 里 `change_pct` 恒为 NULL：

1. `TushareBulkClient` 请求 `daily` 时的 `fields` 要含 `pct_chg`；
2. `DailyQuoteSync._prepare_rows` 要原样透传；
3. `DailyQuoteRepository.upsert` 要把它写进列里。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.storage.connection import Database
from app.storage.repository import StockTableRepository
from app.sync.base import SyncStatus
from app.sync.datasource import TushareBulkClient
from app.sync.sync_quotes import DailyQuoteSync

TRADE_DATE = "2026-09-24"
COMPACT_DATE = "20260924"

DAILY_FIELDS = [
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "pct_chg",
    "vol",
    "amount",
]

DAILY_ROW = ["600519.SH", COMPACT_DATE, 10.0, 11.0, 9.5, 10.5, 10.0, 5.0, 1000.0, 10000.0]


def _ok(fields: list[str], items: list[list[object]]) -> httpx.Response:
    return httpx.Response(
        200,
        text=json.dumps({"code": 0, "msg": "", "data": {"fields": fields, "items": items}}),
    )


class _Recorder:
    """记录每个接口收到的 `fields`。"""

    def __init__(self) -> None:
        self.fields: dict[str, str] = {}
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        api = str(payload.get("api_name"))
        self.calls.append(api)
        self.fields[api] = str(payload.get("fields") or "")
        if api == "trade_cal":
            return _ok(["cal_date", "is_open"], [[COMPACT_DATE, 1]])
        if api == "daily":
            return _ok(DAILY_FIELDS, [DAILY_ROW])
        return _ok([], [])


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


def _client(handler: object, clock: _Clock) -> TushareBulkClient:
    return TushareBulkClient(
        token="t",
        timeout=5,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        clock=clock,
        sleep=clock.sleep,
    )


@pytest.fixture(autouse=True)
def _freeze_today(monkeypatch: pytest.MonkeyPatch) -> None:
    """把「今天」钉死，否则同步窗口会随真实日期漂移。"""
    fixed = date(2026, 9, 26)

    class _FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return fixed

    monkeypatch.setattr("app.sync.sync_quotes.date", _FixedDate)


def test_daily_request_asks_for_pct_chg() -> None:
    """`daily` 的 `fields` 必须含 `pct_chg`（换手率 / 量比仍属 daily_basic）。"""
    recorder = _Recorder()
    clock = _Clock()
    bulk = _client(recorder.handler, clock)

    asyncio.run(bulk.fetch_daily_quotes(trade_date=TRADE_DATE))

    assert "pct_chg" in recorder.fields["daily"].split(",")


def test_daily_range_request_asks_for_pct_chg() -> None:
    """区间模式（bootstrap）同样要 `pct_chg` —— 两条路径保持一致。"""
    recorder = _Recorder()
    clock = _Clock()
    bulk = _client(recorder.handler, clock)

    asyncio.run(bulk.fetch_daily_quotes_range(start_date="2026-01-01", end_date=TRADE_DATE))

    assert "pct_chg" in recorder.fields["daily"].split(",")


def test_daily_basic_does_not_own_change_pct() -> None:
    """反向确认契约：`daily_basic` 请求里**不**依赖 `pct_chg` 作为涨跌幅来源。"""
    recorder = _Recorder()
    clock = _Clock()
    bulk = _client(recorder.handler, clock)

    asyncio.run(bulk.fetch_daily_basic(trade_date=TRADE_DATE))

    # daily_basic 仍然请求 turnover_rate / volume_ratio，这是它真正的职责
    requested = recorder.fields["daily_basic"].split(",")
    assert "turnover_rate" in requested
    assert "volume_ratio" in requested


def test_sync_persists_pct_chg(tmp_path: Path) -> None:
    """端到端：同步一次之后 `daily_quotes.pct_chg` 真的有值。"""
    recorder = _Recorder()
    clock = _Clock()
    database = Database(tmp_path / "sync.db")
    database.initialize()
    try:
        bulk = _client(recorder.handler, clock)
        with database.connect() as conn:
            StockTableRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "symbol": "600519",
                        "name": "贵州茅台",
                        "exchange": "SSE",
                        "market": "CN",
                        "list_status": "L",
                    }
                ]
            )

        sync = DailyQuoteSync(database, bulk, bootstrap_lookback_days=30, sleep=clock.sleep)
        outcome = asyncio.run(sync.sync())

        assert outcome.status == SyncStatus.SUCCESS
        with database.connect() as conn:
            row = conn.query_one(
                "SELECT trade_date, close, pct_chg FROM daily_quotes WHERE ts_code = '600519.SH'"
            )
        assert row is not None
        assert row["trade_date"] == TRADE_DATE
        assert row["close"] == pytest.approx(10.5)
        assert row["pct_chg"] == pytest.approx(5.0)
    finally:
        database.close()
