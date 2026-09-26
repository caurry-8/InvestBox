"""121 积分低成本模式：`daily_basic` / `valuation` 的「只同步最新交易日」测试。

验收重点：

- **A** latest-only —— 本地有历史缺口 + 最新交易日缺失 → 只请求最新交易日；
- **B** 最新日期已存在 → **0 次请求**；
- **C** 最新数据尚未发布 → `waiting_for_source`，且不回头补旧缺口；
- **D** 1 小时限频 → 最多一次请求、不重试三次、不白等；
- **E** valuation 跟随最新 `daily_basic`，上游没到位就不伪造；
- **F** financial 无权限的跳过机制不回归；
- **G** `daily_quote` 的缺口修复能力不受影响（`latest_only=False` 也仍在）；
- **H** universe 仍然 skipped、股票池不被改动。

所有用例都用 `httpx.MockTransport`，**零真实 Tushare 请求**。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.storage.connection import Database
from app.storage.repository import (
    DailyBasicRepository,
    DailyQuoteRepository,
    StockTableRepository,
    SyncRecordRepository,
    SyncStateRepository,
    ValuationRepository,
)
from app.sync.base import SyncStatus
from app.sync.datasource import TushareBulkClient
from app.sync.errors import RATE_LIMIT_CODE, UNAUTHORIZED_APIS
from app.sync.latest_only import (
    SOURCE_DAILY_QUOTES,
    SOURCE_NONE,
    SOURCE_TRADE_CAL,
    build_latest_plan,
    resolve_latest_target,
)
from app.sync.orchestrator import SyncOrchestrator
from app.sync.sync_basic import DailyBasicSync
from app.sync.sync_quotes import DailyQuoteSync
from app.sync.sync_valuations import ValuationSync

TODAY = date.today()

#: 远端「最新交易日」—— 故意取一个过去的工作日，避免依赖真实日历
LATEST = (TODAY - timedelta(days=1)).isoformat()
#: 本地 daily_basic 停留的历史日期（真实场景是 2026-03-09）
STALE = "2026-03-09"
#: 缺口中间的旧日期（绝不该被请求）
GAP = "2026-03-10"

RATE_LIMIT_HOURLY_MSG = (
    "抱歉，您访问接口(daily_basic)频率超限(1次/小时)，具体频次详情："
    "https://tushare.pro/document/1?doc_id=108。"
)
NO_PERMISSION_MSG = (
    "抱歉，您没有接口(fina_indicator)访问权限，权限的具体详情访问："
    "https://tushare.pro/document/1?doc_id=108。"
)

_BASIC_FIELDS = [
    "ts_code",
    "trade_date",
    "close",
    "pct_chg",
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
]

_QUOTE_FIELDS = [
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "vol",
    "amount",
]


class Recorder:
    """记录每个 api 被调用了多少次、带了什么参数。"""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.params: dict[str, list[dict]] = {}

    def bump(self, api: str, params: dict) -> None:
        self.calls[api] = self.calls.get(api, 0) + 1
        self.params.setdefault(api, []).append(params)

    def count(self, api: str) -> int:
        return self.calls.get(api, 0)

    @property
    def total(self) -> int:
        return sum(self.calls.values())


class FakeClock:
    """假时钟 —— 限频等待必须是确定性的，否则测试会真等一小时。"""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += max(0.0, seconds)

    @property
    def total_slept(self) -> float:
        return sum(self.slept)


@pytest.fixture(autouse=True)
def _clean_unauthorized_registry() -> Iterator[None]:
    UNAUTHORIZED_APIS.clear()
    try:
        yield
    finally:
        UNAUTHORIZED_APIS.clear()


# ---------------------------------------------------------------- transport


def _ok(fields: list[str], items: list[list]) -> httpx.Response:
    return httpx.Response(
        200, text=json.dumps({"code": 0, "msg": "", "data": {"fields": fields, "items": items}})
    )


def _biz_error(code: int, msg: str) -> httpx.Response:
    return httpx.Response(200, text=json.dumps({"code": code, "msg": msg, "data": None}))


def _basic_row(symbol: str, compact: str) -> list:
    return [
        symbol,
        compact,
        12.5,
        1.2,
        3.4,
        2.1,
        1.5,
        22.0,
        20.5,
        4.2,
        8.0,
        7.5,
        100.0,
        90.0,
        80.0,
        2.0e6,
        1.8e6,
    ]


def _quote_row(symbol: str, compact: str) -> list:
    return [symbol, compact, 10.0, 11.0, 9.0, 10.5, 10.0, 1000.0, 10000.0]


def _make_transport(
    recorder: Recorder,
    *,
    trade_dates: list[str] | None = None,
    daily_basic_response: Callable[[str], httpx.Response] | None = None,
    daily_response: Callable[[str], httpx.Response] | None = None,
    fina_response: Callable[[], httpx.Response] | None = None,
) -> httpx.MockTransport:
    """按 `api_name` 分发的 MockTransport（默认全部成功）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        api = str(payload.get("api_name"))
        params = payload.get("params") or {}
        recorder.bump(api, params)

        if api == "trade_cal":
            days = trade_dates or []
            return _ok(["cal_date", "is_open"], [[d.replace("-", ""), 1] for d in days])

        if api == "daily_basic":
            compact = str(params.get("trade_date") or "")
            if daily_basic_response is not None:
                return daily_basic_response(compact)
            return _ok(_BASIC_FIELDS, [_basic_row("600519.SH", compact)])

        if api == "daily":
            compact = str(params.get("trade_date") or "")
            if daily_response is not None:
                return daily_response(compact)
            return _ok(_QUOTE_FIELDS, [_quote_row("600519.SH", compact)])

        if api == "fina_indicator":
            if fina_response is not None:
                return fina_response()
            return _ok([], [])

        return _ok([], [])

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------- fixtures


def _database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "inv.db")
    database.initialize()
    return database


def _seed_quotes(database: Database, dates: list[str]) -> None:
    rows = [
        {
            "ts_code": "600519.SH",
            "trade_date": day,
            "open": 10.0,
            "high": 11.0,
            "low": 9.0,
            "close": 10.5,
            "volume": 1000.0,
        }
        for day in dates
    ]
    with database.connect() as conn:
        DailyQuoteRepository(conn).upsert(rows)


def _seed_basic(database: Database, dates: list[str], *, symbol: str = "600519.SH") -> None:
    rows = [
        {
            "ts_code": symbol,
            "trade_date": day,
            "close": 12.5,
            "turnover_rate": 3.4,
            "volume_ratio": 1.5,
            "pe": 22.0,
            "pe_ttm": 20.5,
            "pb": 4.2,
            "ps_ttm": 7.5,
            "total_mv": 2.0e6,
            "circ_mv": 1.8e6,
        }
        for day in dates
    ]
    with database.connect() as conn:
        DailyBasicRepository(conn).upsert(rows)


def _seed_stocks(database: Database, count: int) -> None:
    rows = [
        {
            "ts_code": f"{600000 + i}.SH",
            "symbol": str(600000 + i),
            "name": f"样本{i}",
            "exchange": "SSE",
            "market": "CN",
            "list_status": "L",
        }
        for i in range(count)
    ]
    with database.connect() as conn:
        StockTableRepository(conn).upsert(rows)


def _state(database: Database, data_type: str) -> dict:
    with database.connect() as conn:
        row = SyncStateRepository(conn).get(data_type)
    assert row is not None
    return {
        "latest_trade_date": row.latest_trade_date,
        "sync_status": row.sync_status,
        "notes": row.notes,
    }


def _last_record(database: Database, sync_type: str) -> dict:
    with database.connect() as conn:
        record = SyncRecordRepository(conn).latest_for_type(sync_type)
    assert record is not None
    return {"status": record.status, "error_code": record.error_code, "notes": record.error_message}


def _client(recorder: Recorder, clock: FakeClock, **kwargs) -> TushareBulkClient:
    return TushareBulkClient(
        token="t",
        timeout=5,
        transport=_make_transport(recorder, **kwargs),
        clock=clock,
        sleep=clock.sleep,
    )


def _run_daily_basic(
    database: Database,
    recorder: Recorder,
    *,
    latest_only: bool = True,
    max_dates_per_run: int = 45,
    clock: FakeClock | None = None,
    **transport_kwargs,
) -> tuple[object, FakeClock]:
    fake = clock or FakeClock()
    client = _client(recorder, fake, **transport_kwargs)
    sync = DailyBasicSync(
        database,
        client,
        bootstrap_lookback_days=10,
        max_dates_per_run=max_dates_per_run,
        latest_only=latest_only,
        sleep=fake.sleep,
        rate_limit_wait_seconds=0.0,
    )
    return asyncio.run(sync.sync()), fake


def _run_valuation(database: Database, recorder: Recorder, *, latest_only: bool = True) -> object:
    fake = FakeClock()
    client = _client(recorder, fake)
    sync = ValuationSync(
        database,
        client,
        bootstrap_lookback_days=10,
        latest_only=latest_only,
        sleep=fake.sleep,
        rate_limit_wait_seconds=0.0,
    )
    return asyncio.run(sync.sync())


# ===================================================================== 目标解析


class TestResolveLatestTarget:
    def test_daily_quotes_wins_and_needs_no_extra_request(self) -> None:
        target, source = resolve_latest_target(quote_latest=LATEST, today=TODAY)
        assert target == LATEST
        assert source == SOURCE_DAILY_QUOTES

    def test_falls_back_to_calendar_only_when_quotes_missing(self) -> None:
        target, source = resolve_latest_target(
            quote_latest=None,
            calendar_dates=["2026-03-09", LATEST, "2026-09-18"],
            today=TODAY,
        )
        assert target == LATEST
        assert source == SOURCE_TRADE_CAL

    def test_future_dates_are_never_targeted(self) -> None:
        """绝不请求未来交易日 —— 系统「今天」不是 trade_date。"""
        future = (TODAY + timedelta(days=5)).isoformat()
        target, source = resolve_latest_target(
            quote_latest=future,
            calendar_dates=[future, LATEST],
            today=TODAY,
        )
        assert target == LATEST
        assert source == SOURCE_TRADE_CAL

    def test_weekend_gives_yesterday_not_today(self) -> None:
        """周末 / 节假日：目标停在最后一个**有数据**的交易日，不是「今天」。"""
        # 假设今天是周六，行情最后一天是周五
        saturday = date(2026, 9, 26)
        friday = "2026-09-25"
        target, _ = resolve_latest_target(quote_latest=friday, today=saturday)
        assert target == friday

    def test_nothing_usable_returns_none(self) -> None:
        target, source = resolve_latest_target(quote_latest=None, calendar_dates=[], today=TODAY)
        assert target is None
        assert source == SOURCE_NONE

    def test_plan_treats_older_target_as_up_to_date(self) -> None:
        plan = build_latest_plan(
            target="2026-03-09",
            source=SOURCE_DAILY_QUOTES,
            local_latest="2026-09-23",
            target_exists=False,
        )
        assert plan.is_up_to_date is True


# ===================================================================== A


class TestLatestOnlyRequestsOnlyTheLatestDate:
    def test_only_latest_date_is_requested(self, tmp_path: Path) -> None:
        """A. 本地有 2026-03-09（历史缺口一堆），行情已到最新 → 只请求最新那天。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [STALE, LATEST])
        recorder = Recorder()

        outcome, _ = _run_daily_basic(database, recorder)

        assert recorder.count("daily_basic") == 1
        assert recorder.params["daily_basic"] == [{"trade_date": LATEST.replace("-", "")}]
        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert outcome.latest_trade_date == LATEST  # type: ignore[attr-defined]

        # 旧缺口（2026-03-10 等）一个都没被请求
        requested = {p["trade_date"] for p in recorder.params["daily_basic"]}
        assert GAP.replace("-", "") not in requested

        # 历史数据保留，不做删除
        with database.connect() as conn:
            assert DailyBasicRepository(conn).count() == 2

        state = _state(database, "daily_basic")
        assert state["sync_status"] == "success"
        assert state["latest_trade_date"] == LATEST
        assert "latest-only" in (state["notes"] or "")

    def test_notes_show_target_and_source(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [LATEST])
        recorder = Recorder()

        outcome, _ = _run_daily_basic(database, recorder)
        notes = outcome.notes or ""  # type: ignore[attr-defined]
        assert f"目标交易日 {LATEST}" in notes
        assert "daily_quotes" in notes
        assert f"本地最新：{STALE}" in notes

    def test_cold_start_uses_trade_calendar(self, tmp_path: Path) -> None:
        """本地一条行情都没有 → 退一步问交易日历（唯一会用到 trade_cal 的场景）。"""
        database = _database(tmp_path)
        recorder = Recorder()

        outcome, _ = _run_daily_basic(database, recorder, trade_dates=[GAP, LATEST])

        assert recorder.count("trade_cal") == 1
        assert recorder.count("daily_basic") == 1
        assert recorder.params["daily_basic"][0]["trade_date"] == LATEST.replace("-", "")
        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]

    def test_daily_basic_target_never_exceeds_today(self, tmp_path: Path) -> None:
        """行情 / 日历里出现未来日期也绝不请求它。"""
        database = _database(tmp_path)
        future = (TODAY + timedelta(days=3)).isoformat()
        _seed_quotes(database, [future])
        recorder = Recorder()

        outcome, _ = _run_daily_basic(database, recorder, trade_dates=[future])

        assert recorder.count("daily_basic") == 0, "未来日期不允许被请求"
        assert outcome.records_count == 0  # type: ignore[attr-defined]


# ===================================================================== B


class TestLatestDateAlreadyPresent:
    def test_zero_requests_when_latest_is_present(self, tmp_path: Path) -> None:
        """B. 最新交易日已经在本地 → 一个请求都不发。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE, LATEST])
        _seed_quotes(database, [STALE, LATEST])
        recorder = Recorder()

        outcome, _ = _run_daily_basic(database, recorder)

        assert recorder.total == 0, f"不该有请求，实际 {recorder.calls}"
        assert outcome.records_count == 0  # type: ignore[attr-defined]
        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert "已在本地" in (outcome.notes or "")  # type: ignore[attr-defined]

        state = _state(database, "daily_basic")
        assert state["sync_status"] == "success"
        assert state["latest_trade_date"] == LATEST

    def test_second_run_after_latest_sync_is_idempotent(self, tmp_path: Path) -> None:
        """第一轮拉到最新 → 第二轮 0 请求。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [STALE, LATEST])
        recorder = Recorder()

        _run_daily_basic(database, recorder)
        assert recorder.count("daily_basic") == 1

        _run_daily_basic(database, recorder)
        assert recorder.count("daily_basic") == 1, "第二轮不该重复请求"


# ===================================================================== C


class TestLatestNotPublished:
    def test_not_published_keeps_waiting_and_does_not_backfill(self, tmp_path: Path) -> None:
        """C. 最新交易日数据源还没发布 → waiting_for_source，且不回头补旧缺口。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [STALE, LATEST])
        recorder = Recorder()

        def daily_basic_response(_compact: str) -> httpx.Response:
            return _ok(_BASIC_FIELDS, [])  # 交易日但 0 行 → 尚未发布

        outcome, _ = _run_daily_basic(database, recorder, daily_basic_response=daily_basic_response)

        assert outcome.status == SyncStatus.WAITING_FOR_SOURCE  # type: ignore[attr-defined]
        assert outcome.error_code == "TUSHARE_DATA_NOT_PUBLISHED"  # type: ignore[attr-defined]
        # 水位停在本地已有的那一天，不是「最新」
        assert outcome.latest_trade_date == STALE  # type: ignore[attr-defined]

        # 只请求了最新那天，没有回头补 2026-03-10
        assert recorder.count("daily_basic") == 1
        requested = recorder.params["daily_basic"][0]["trade_date"]
        assert requested == LATEST.replace("-", "")

        with database.connect() as conn:
            assert DailyBasicRepository(conn).latest_trade_date() == STALE, "绝不伪造当天数据"
            assert DailyBasicRepository(conn).count() == 1

        state = _state(database, "daily_basic")
        assert state["sync_status"] == "waiting_for_source"
        assert state["latest_trade_date"] == STALE
        assert "尚未发布" in (state["notes"] or "")
        assert "不回头补历史缺口" in (state["notes"] or "")

    def test_next_run_retries_the_latest_date_only(self, tmp_path: Path) -> None:
        """等下一次 sync 时**只重新检查最新交易日**，不是去补历史。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [STALE, LATEST])
        recorder = Recorder()

        def not_yet(_compact: str) -> httpx.Response:
            return _ok(_BASIC_FIELDS, [])

        _run_daily_basic(database, recorder, daily_basic_response=not_yet)
        # 第二轮：数据发布了
        _run_daily_basic(database, recorder)

        assert recorder.count("daily_basic") == 2
        assert [p["trade_date"] for p in recorder.params["daily_basic"]] == [
            LATEST.replace("-", ""),
            LATEST.replace("-", ""),
        ], "两轮都只碰最新交易日"

    def test_record_status_stays_within_allowed_set(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [LATEST])
        recorder = Recorder()

        _run_daily_basic(
            database,
            recorder,
            daily_basic_response=lambda _c: _ok(_BASIC_FIELDS, []),
        )

        record = _last_record(database, "daily_basic")
        assert record["status"] == "partial"
        assert record["error_code"] == "TUSHARE_DATA_NOT_PUBLISHED"


# ===================================================================== D


class TestHourlyRateLimit:
    def test_one_request_only_and_no_retry_wait(self, tmp_path: Path) -> None:
        """D. 1 次/小时 → 只打一次、不重试三次、不白等 120s。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [LATEST])
        recorder = Recorder()

        outcome, clock = _run_daily_basic(
            database,
            recorder,
            daily_basic_response=lambda _c: _biz_error(RATE_LIMIT_CODE, RATE_LIMIT_HOURLY_MSG),
        )

        assert recorder.count("daily_basic") == 1, "限频后必须立刻停手，不能重试"
        assert clock.total_slept == 0.0, "一小时窗口内重试没有意义，不该白等"

        assert outcome.status == SyncStatus.THROTTLED  # type: ignore[attr-defined]
        assert outcome.error_code == "TUSHARE_RATE_LIMITED"  # type: ignore[attr-defined]
        assert outcome.is_source_fault is False  # type: ignore[attr-defined]
        assert "不是数据源故障" in (outcome.error_message or "")  # type: ignore[attr-defined]

        state = _state(database, "daily_basic")
        assert state["sync_status"] == "waiting_for_source", "限频不能写成 failed"
        assert state["latest_trade_date"] == STALE
        assert "限频" in (state["notes"] or "")
        assert "1 次/小时" in (state["notes"] or "") or "小时窗口" in (state["notes"] or "")

        record = _last_record(database, "daily_basic")
        assert record["status"] == "partial"

    def test_limit_is_honoured_before_the_request(self) -> None:
        """限频保护是**发请求之前**生效的：间隔 3600s。"""
        from app.sync.ratelimit import resolve_policy

        policy = resolve_policy("daily_basic")
        assert policy.per_hour == 1
        assert policy.min_interval_seconds == pytest.approx(3600.0)

    def test_network_error_is_still_a_real_failure(self, tmp_path: Path) -> None:
        """真故障不能因为「限频不算故障」就被吞掉。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        _seed_quotes(database, [LATEST])

        def boom(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("simulated connection error")

        fake = FakeClock()
        client = TushareBulkClient(
            token="t", timeout=5, transport=httpx.MockTransport(boom), clock=fake, sleep=fake.sleep
        )
        sync = DailyBasicSync(
            database,
            client,
            bootstrap_lookback_days=10,
            latest_only=True,
            sleep=fake.sleep,
            rate_limit_wait_seconds=0.0,
        )
        outcome = asyncio.run(sync.sync())

        assert outcome.status == SyncStatus.FAILED
        assert outcome.is_source_fault is True
        state = _state(database, "daily_basic")
        assert state["sync_status"] == "failed"


# ===================================================================== E


class TestValuationFollowsLatestDailyBasic:
    def test_derives_latest_valuation_when_upstream_ready(self, tmp_path: Path) -> None:
        """E1. 最新 daily_basic 成功 → 派生最新 valuation（不发任何请求）。"""
        database = _database(tmp_path)
        _seed_quotes(database, [LATEST])
        _seed_basic(database, [LATEST])
        recorder = Recorder()

        outcome = _run_valuation(database, recorder)

        assert recorder.total == 0, f"估值不该发请求，实际 {recorder.calls}"
        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert outcome.latest_trade_date == LATEST  # type: ignore[attr-defined]

        with database.connect() as conn:
            rows = conn.query_all("SELECT * FROM valuation_metrics WHERE trade_date = ?", (LATEST,))
        assert len(rows) == 1
        assert rows[0]["pe"] == pytest.approx(20.5), "pe 优先取 pe_ttm"
        assert rows[0]["pb"] == pytest.approx(4.2)
        assert rows[0]["dividend_yield"] is None, "没有可靠来源时不编造股息率"

    def test_waits_for_upstream_without_fabricating(self, tmp_path: Path) -> None:
        """E2. 最新 daily_basic 尚未到位 → waiting_for_source，不伪造、不单独请求。"""
        database = _database(tmp_path)
        _seed_quotes(database, [LATEST])
        _seed_basic(database, [STALE])
        recorder = Recorder()

        outcome = _run_valuation(database, recorder)

        assert recorder.total == 0, "不为了估值单独请求 Tushare"
        assert outcome.status == SyncStatus.WAITING_FOR_SOURCE  # type: ignore[attr-defined]
        assert "等待上游 daily_basic" in (outcome.error_message or "")  # type: ignore[attr-defined]

        with database.connect() as conn:
            count_latest = conn.query_one(
                "SELECT COUNT(*) AS n FROM valuation_metrics WHERE trade_date = ?", (LATEST,)
            )
            assert count_latest is not None and count_latest["n"] == 0, "绝不用旧日期冒充最新"

        state = _state(database, "valuation")
        assert state["sync_status"] == "waiting_for_source"
        assert f"目标交易日 {LATEST}" in (state["notes"] or "")

    def test_valuation_is_idempotent_once_derived(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_quotes(database, [LATEST])
        _seed_basic(database, [LATEST])
        recorder = Recorder()

        _run_valuation(database, recorder)
        with database.connect() as conn:
            before = ValuationRepository(conn).count()
        _run_valuation(database, recorder)
        with database.connect() as conn:
            after = ValuationRepository(conn).count()

        assert before == after == 1
        assert recorder.total == 0
        assert "已在本地" in (_state(database, "valuation")["notes"] or "")


# ===================================================================== F/G/H


def _orchestrator_settings(**overrides) -> Settings:
    base = {
        "tushare_token": "t",
        "sync_lookback_days": 10,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


class TestExistingBehaviourIsPreserved:
    def test_daily_quote_gap_repair_still_works(self, tmp_path: Path) -> None:
        """G. `daily_quote` 的缺口修复能力不受 latest-only 影响。"""
        database = _database(tmp_path)
        d1 = (TODAY - timedelta(days=4)).isoformat()
        d2 = (TODAY - timedelta(days=3)).isoformat()
        d3 = (TODAY - timedelta(days=2)).isoformat()
        _seed_quotes(database, [d1, d3])  # d2 缺失
        recorder = Recorder()
        fake = FakeClock()
        client = _client(recorder, fake, trade_dates=[d1, d2, d3])
        sync = DailyQuoteSync(
            database,
            client,
            bootstrap_lookback_days=10,
            max_dates_per_run=45,
            sleep=fake.sleep,
            rate_limit_wait_seconds=0.0,
        )

        asyncio.run(sync.sync())

        assert recorder.count("daily") == 1
        assert recorder.params["daily"][0]["trade_date"] == d2.replace("-", ""), "只补缺口"

    def test_daily_basic_window_mode_still_fills_gaps(self, tmp_path: Path) -> None:
        """G'. `latest_only=False` 时 daily_basic 仍然补历史缺口（通用能力保留）。"""
        database = _database(tmp_path)
        _seed_basic(database, [STALE])
        d1 = (TODAY - timedelta(days=3)).isoformat()
        d2 = (TODAY - timedelta(days=2)).isoformat()
        d3 = (TODAY - timedelta(days=1)).isoformat()
        recorder = Recorder()

        _run_daily_basic(database, recorder, latest_only=False, trade_dates=[STALE, d1, d2, d3])

        requested = [p["trade_date"] for p in recorder.params["daily_basic"]]
        assert requested == [d1.replace("-", ""), d2.replace("-", ""), d3.replace("-", "")], (
            "缺口补齐模式应当逐日请求窗口内缺失的交易日"
        )

    def test_financial_no_permission_skip_does_not_regress(self, tmp_path: Path) -> None:
        """F. 无权限的跳过机制不回归：第一次试一次，第二次 0 请求。"""
        database = _database(tmp_path)
        _seed_stocks(database, 3)
        _seed_quotes(database, [LATEST])
        _seed_basic(database, [LATEST])
        recorder = Recorder()
        transport = _make_transport(
            recorder,
            trade_dates=[LATEST],
            fina_response=lambda: _biz_error(RATE_LIMIT_CODE, NO_PERMISSION_MSG),
        )

        def run() -> object:
            orchestrator = SyncOrchestrator.from_settings(
                settings=_orchestrator_settings(),
                database=database,
                transport=transport,
            )
            return asyncio.run(orchestrator.incremental_sync())

        first = run()
        assert recorder.count("fina_indicator") == 1, "第一次应当真的去试一次"
        financial = next(o for o in first.outcomes if o.sync_type == "financial")  # type: ignore[attr-defined]
        assert financial.status == SyncStatus.UNAVAILABLE
        assert first.ok is True  # type: ignore[attr-defined]

        second = run()
        assert recorder.count("fina_indicator") == 1, "第二次必须跳过（不发请求）"
        skipped = next(o for o in second.outcomes if o.sync_type == "financial")  # type: ignore[attr-defined]
        assert skipped.status == SyncStatus.UNAVAILABLE
        assert "跳过" in (skipped.notes or "")

    def test_universe_is_skipped_and_pool_untouched(self, tmp_path: Path) -> None:
        """H. 本地已有股票池 → universe 跳过、不请求 stock_basic、池子不变。"""
        database = _database(tmp_path)
        _seed_stocks(database, 7)
        _seed_quotes(database, [LATEST])
        _seed_basic(database, [LATEST])
        recorder = Recorder()
        inner = _make_transport(recorder, trade_dates=[LATEST])

        def handler(request: httpx.Request) -> httpx.Response:
            api = str(json.loads(request.content).get("api_name"))
            if api == "stock_basic":
                raise AssertionError("普通增量 sync 不该请求 stock_basic")
            return inner.handle_request(request)

        orchestrator = SyncOrchestrator.from_settings(
            settings=_orchestrator_settings(),
            database=database,
            transport=httpx.MockTransport(handler),
        )
        report = asyncio.run(orchestrator.incremental_sync())

        universe = next(o for o in report.outcomes if o.sync_type == "universe")
        assert universe.status == SyncStatus.SKIPPED
        assert recorder.count("stock_basic") == 0
        with database.connect() as conn:
            assert StockTableRepository(conn).count() == 7, "股票池不能被改动"

    def test_orchestrator_wires_latest_only_daily_basic(self, tmp_path: Path) -> None:
        """编排层必须把 latest-only 配置真正传进 `DailyBasicSync`。"""
        database = _database(tmp_path)
        _seed_stocks(database, 3)
        _seed_quotes(database, [LATEST])
        _seed_basic(database, [STALE])
        recorder = Recorder()

        orchestrator = SyncOrchestrator.from_settings(
            settings=_orchestrator_settings(),
            database=database,
            transport=_make_transport(recorder, trade_dates=[LATEST]),
        )
        report = asyncio.run(orchestrator.incremental_sync())

        basic = next(o for o in report.outcomes if o.sync_type == "daily_basic")
        assert basic.status == SyncStatus.SUCCESS
        assert "latest-only" in (basic.notes or "")
        # 只请求了最新交易日，没有去补 2026-03-10 之类的旧缺口
        assert recorder.count("daily_basic") == 1
        assert recorder.params["daily_basic"][0]["trade_date"] == LATEST.replace("-", "")

    def test_orchestrator_can_be_switched_back_to_gap_repair(self, tmp_path: Path) -> None:
        """`SYNC_DAILY_BASIC_LATEST_ONLY=false` 时回到缺口补齐（通用能力保留）。"""
        database = _database(tmp_path)
        _seed_stocks(database, 3)
        _seed_quotes(database, [LATEST])
        _seed_basic(database, [STALE])
        recorder = Recorder()
        clock = FakeClock()

        orchestrator = SyncOrchestrator.from_settings(
            settings=_orchestrator_settings(
                sync_daily_basic_latest_only=False,
                sync_daily_basic_max_dates_per_run=45,
            ),
            database=database,
            transport=_make_transport(recorder, trade_dates=[LATEST]),
            # `trade_cal` 是 1 次/分钟：缺口补齐路径下 daily_quote 与 daily_basic
            # 会各调一次，第二次必须等满窗口 —— 注入假 sleep 才不会真睡 60 秒。
            clock=clock,
            sleep=clock.sleep,
        )
        report = asyncio.run(orchestrator.incremental_sync())

        basic = next(o for o in report.outcomes if o.sync_type == "daily_basic")
        notes = basic.notes or ""
        assert "latest-only" not in notes, "关掉开关后不该再走 latest-only 分支"
        assert "窗口" in notes, "应当回到「固定回看窗口」口径"
        assert recorder.count("daily_basic") == 1
