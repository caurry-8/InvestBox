"""日期驱动同步的增量边界与状态机测试。

验收重点（本次任务的核心）：

1. **只处理新增交易日** —— 本地已有的日期一个请求都不发；
2. **缺口会被补齐** —— bootstrap 被限频打断留下的空洞，下一轮能补上；
3. **限频不算数据源故障** —— 状态是 `throttled`，`SyncReport.ok` 仍为 True；
4. **数据未发布不推进水位** —— 状态 `waiting_for_source`，`latest_trade_date`
   停在连续水位上，绝不写当天的假数据；
5. **无权限不反复请求** —— 跨进程也跳过。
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
    DailyQuoteRepository,
    StockTableRepository,
    SyncRecordRepository,
    SyncStateRepository,
)
from app.sync.base import SyncStatus, next_day_iso, window_start_iso
from app.sync.datasource import TushareBulkClient
from app.sync.errors import RATE_LIMIT_CODE, UNAUTHORIZED_APIS, TushareErrorKind, error_code_for
from app.sync.orchestrator import SyncOrchestrator
from app.sync.sync_quotes import DailyQuoteSync

TODAY = date.today()
D1 = (TODAY - timedelta(days=4)).isoformat()
D2 = (TODAY - timedelta(days=3)).isoformat()
D3 = (TODAY - timedelta(days=2)).isoformat()
D4 = (TODAY - timedelta(days=1)).isoformat()

RATE_LIMIT_MSG = "抱歉，您每分钟最多访问该接口1次，权限的具体详情访问：https://tushare.pro/document/1?doc_id=108。"
NO_PERMISSION_MSG = (
    "抱歉，您没有访问该接口的权限，权限的具体详情访问：https://tushare.pro/document/1?doc_id=108。"
)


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


class FakeClock:
    """假时钟 —— 限频等待必须是确定性的，否则测试会真等 60 秒。"""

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


def _ok(fields: list[str], items: list[list]) -> httpx.Response:
    return httpx.Response(
        200, text=json.dumps({"code": 0, "msg": "", "data": {"fields": fields, "items": items}})
    )


def _biz_error(code: int, msg: str) -> httpx.Response:
    return httpx.Response(200, text=json.dumps({"code": code, "msg": msg, "data": None}))


def _quote_row(symbol: str, trade_date_compact: str) -> list:
    return [symbol, trade_date_compact, 10.0, 11.0, 9.0, 10.5, 10.0, 1000.0, 10000.0]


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


def _make_transport(
    recorder: Recorder,
    *,
    trade_dates: list[str],
    daily_response: Callable[[str], httpx.Response] | None = None,
) -> httpx.MockTransport:
    """按 `api_name` 分发的 MockTransport。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        api = str(payload.get("api_name"))
        params = payload.get("params") or {}
        recorder.bump(api, params)

        if api == "trade_cal":
            items = [[day.replace("-", ""), 1] for day in trade_dates]
            return _ok(["cal_date", "is_open"], items)

        if api == "daily":
            compact = str(params.get("trade_date") or "")
            if daily_response is not None:
                return daily_response(compact)
            return _ok(_QUOTE_FIELDS, [_quote_row("600519.SH", compact)])

        return _ok([], [])

    return httpx.MockTransport(handler)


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


def _sync_state(database: Database, data_type: str) -> dict:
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
    return {"status": record.status, "error_code": record.error_code}


def _client(
    recorder: Recorder,
    *,
    trade_dates: list[str],
    clock: FakeClock,
    daily_response: Callable[[str], httpx.Response] | None = None,
) -> TushareBulkClient:
    """构造一个用假时钟的客户端 —— 限频等待不会真的睡。"""
    return TushareBulkClient(
        token="t",
        timeout=5,
        transport=_make_transport(recorder, trade_dates=trade_dates, daily_response=daily_response),
        clock=clock,
        sleep=clock.sleep,
    )


def _run_sync(
    database: Database,
    recorder: Recorder,
    *,
    trade_dates: list[str],
    max_dates_per_run: int = 45,
    daily_response: Callable[[str], httpx.Response] | None = None,
    clock: FakeClock | None = None,
) -> object:
    fake = clock or FakeClock()
    client = _client(
        recorder,
        trade_dates=trade_dates,
        clock=fake,
        daily_response=daily_response,
    )
    sync = DailyQuoteSync(
        database,
        client,
        bootstrap_lookback_days=10,
        max_dates_per_run=max_dates_per_run,
        sleep=fake.sleep,
        rate_limit_wait_seconds=0.0,
    )
    return asyncio.run(sync.sync())


# ===================================================================== 增量


class TestIncrementalBoundary:
    def test_only_missing_dates_are_requested(self, tmp_path: Path) -> None:
        """本地已有 D1/D2/D3，窗口内还有 D4 → 只请求 D4。"""
        database = _database(tmp_path)
        _seed_quotes(database, [D1, D2, D3])
        recorder = Recorder()

        outcome = _run_sync(database, recorder, trade_dates=[D1, D2, D3, D4])

        assert recorder.count("daily") == 1
        assert recorder.params["daily"][0]["trade_date"] == D4.replace("-", "")
        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]

    def test_fully_synced_window_makes_zero_data_requests(self, tmp_path: Path) -> None:
        """全都同步过了 → 一个 `daily` 请求都不发（幂等）。"""
        database = _database(tmp_path)
        _seed_quotes(database, [D1, D2, D3, D4])
        recorder = Recorder()

        outcome = _run_sync(database, recorder, trade_dates=[D1, D2, D3, D4])

        assert recorder.count("daily") == 0
        assert outcome.records_count == 0  # type: ignore[attr-defined]
        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert "无需请求" in (outcome.notes or "")  # type: ignore[attr-defined]

    def test_gap_in_the_middle_is_filled(self, tmp_path: Path) -> None:
        """D2 缺、D1/D3 有 → 只补 D2（不重复请求 D3）。"""
        database = _database(tmp_path)
        _seed_quotes(database, [D1, D3])
        recorder = Recorder()

        _run_sync(database, recorder, trade_dates=[D1, D2, D3])

        assert recorder.count("daily") == 1
        assert recorder.params["daily"][0]["trade_date"] == D2.replace("-", "")

    def test_second_run_after_gap_fill_is_idempotent(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_quotes(database, [D1])
        recorder = Recorder()

        _run_sync(database, recorder, trade_dates=[D1, D2])
        assert recorder.count("daily") == 1

        _run_sync(database, recorder, trade_dates=[D1, D2])
        assert recorder.count("daily") == 1, "第二次不该重复请求已经成功的日期"

    def test_per_run_cap_defers_the_rest(self, tmp_path: Path) -> None:
        """每轮上限生效：只请求前 N 天，其余记到 deferred。"""
        database = _database(tmp_path)
        recorder = Recorder()

        outcome = _run_sync(database, recorder, trade_dates=[D1, D2, D3, D4], max_dates_per_run=2)

        assert recorder.count("daily") == 2
        assert outcome.status == SyncStatus.PARTIAL  # type: ignore[attr-defined]
        assert "推迟 2 天" in (outcome.notes or "")  # type: ignore[attr-defined]

    def test_missing_middle_date_does_not_let_watermark_jump_over_it(self, tmp_path: Path) -> None:
        """D2 拿不到、D3 有数据时，水位必须停在 D1 —— 不能因为 D3 成功就宣布同步到 D3。

        这是「同一次运行里出现空洞」的情形：`MAX(trade_date)` 会给出 D3，
        但那样 D2 的空洞就被藏起来了。
        """
        database = _database(tmp_path)
        recorder = Recorder()

        def daily_response(compact: str) -> httpx.Response:
            if compact == D2.replace("-", ""):
                return _ok(_QUOTE_FIELDS, [])  # 交易日但 0 行 → 尚未发布
            return _ok(_QUOTE_FIELDS, [_quote_row("600519.SH", compact)])

        outcome = _run_sync(
            database,
            recorder,
            trade_dates=[D1, D2, D3],
            daily_response=daily_response,
        )

        assert outcome.status == SyncStatus.WAITING_FOR_SOURCE  # type: ignore[attr-defined]
        assert outcome.latest_trade_date == D1, "水位不该跳过缺失的 D2"
        state = _sync_state(database, "daily_quote")
        assert state["latest_trade_date"] == D1
        assert state["sync_status"] == "waiting_for_source"

    def test_gap_stays_in_pending_for_the_next_run(self, tmp_path: Path) -> None:
        """水位停在 D1 之后，D2 仍然在下一轮的待同步列表里（不会被永久跳过）。"""
        database = _database(tmp_path)
        recorder = Recorder()

        def daily_response(compact: str) -> httpx.Response:
            if compact == D2.replace("-", ""):
                return _ok(_QUOTE_FIELDS, [])
            return _ok(_QUOTE_FIELDS, [_quote_row("600519.SH", compact)])

        _run_sync(
            database,
            recorder,
            trade_dates=[D1, D2, D3],
            daily_response=daily_response,
        )
        assert recorder.count("daily") == 3

        # 第二轮：D2 这次有数据了，只应请求 D2（D1/D3 已在本地）
        recorder2 = Recorder()
        _run_sync(database, recorder2, trade_dates=[D1, D2, D3])
        assert recorder2.count("daily") == 1
        assert recorder2.params["daily"][0]["trade_date"] == D2.replace("-", "")


# ===================================================================== 状态机


class TestNotPublished:
    def test_not_published_does_not_advance_or_fabricate(self, tmp_path: Path) -> None:
        """今天是交易日但数据还没发布 → waiting_for_source，且不写当天数据。"""
        database = _database(tmp_path)
        recorder = Recorder()

        def daily_response(compact: str) -> httpx.Response:
            if compact == TODAY.strftime("%Y%m%d"):
                return _ok(_QUOTE_FIELDS, [])
            return _ok(_QUOTE_FIELDS, [_quote_row("600519.SH", compact)])

        outcome = _run_sync(
            database,
            recorder,
            trade_dates=[D1, D2, TODAY.isoformat()],
            daily_response=daily_response,
        )

        assert outcome.status == SyncStatus.WAITING_FOR_SOURCE  # type: ignore[attr-defined]
        assert outcome.error_code == error_code_for(TushareErrorKind.NOT_PUBLISHED)  # type: ignore[attr-defined]
        # 水位停在昨天，不是今天
        assert outcome.latest_trade_date == D2  # type: ignore[attr-defined]

        with database.connect() as conn:
            latest = DailyQuoteRepository(conn).latest_trade_date()
        assert latest == D2, "绝不能凭空造出今天的数据"

        state = _sync_state(database, "daily_quote")
        assert state["sync_status"] == "waiting_for_source"

    def test_record_status_stays_within_allowed_set(self, tmp_path: Path) -> None:
        """`sync_records.status` 只有 running/success/failed/partial —— waiting 映射成 partial。"""
        database = _database(tmp_path)
        recorder = Recorder()

        def daily_response(_compact: str) -> httpx.Response:
            return _ok(_QUOTE_FIELDS, [])

        _run_sync(database, recorder, trade_dates=[D1], daily_response=daily_response)

        record = _last_record(database, "daily_quote")
        assert record["status"] == "partial"
        assert record["error_code"] == "TUSHARE_DATA_NOT_PUBLISHED"


class TestThrottledIsNotAFault:
    def test_rate_limit_reports_throttled_not_failed(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        recorder = Recorder()

        def daily_response(_compact: str) -> httpx.Response:
            return _biz_error(RATE_LIMIT_CODE, RATE_LIMIT_MSG)

        outcome = _run_sync(database, recorder, trade_dates=[D1, D2], daily_response=daily_response)

        assert outcome.status == SyncStatus.THROTTLED  # type: ignore[attr-defined]
        assert outcome.error_code == "TUSHARE_RATE_LIMITED"  # type: ignore[attr-defined]
        assert outcome.is_source_fault is False  # type: ignore[attr-defined]
        assert "不是数据源故障" in (outcome.error_message or "")  # type: ignore[attr-defined]

        state = _sync_state(database, "daily_quote")
        assert state["sync_status"] == "waiting_for_source", "限频不能写成 failed"

        record = _last_record(database, "daily_quote")
        assert record["status"] == "partial"
        assert record["error_code"] == "TUSHARE_RATE_LIMITED"

    def test_throttle_stops_the_loop_immediately(self, tmp_path: Path) -> None:
        """限频后立刻停手 —— 不把剩下的日期继续打一遍。"""
        database = _database(tmp_path)
        recorder = Recorder()

        def daily_response(_compact: str) -> httpx.Response:
            return _biz_error(RATE_LIMIT_CODE, RATE_LIMIT_MSG)

        _run_sync(database, recorder, trade_dates=[D1, D2, D3, D4], daily_response=daily_response)

        # 第一个日期最多重试 3 次（max_attempts），之后立刻 break —— 不碰后三个日期
        assert recorder.count("daily") <= 3


# ===================================================================== 无权限


class TestWindowStart:
    def test_fixed_lookback_when_local_is_recent(self) -> None:
        start = window_start_iso(200, today=date(2026, 9, 24), resume_from="2026-09-23")
        assert start == "2026-03-08", "本地只落后一天时用固定回看窗口"

    def test_resume_from_wins_when_local_lags_far_behind(self) -> None:
        """本地落后超过回看窗口时，窗口起点前移 —— 否则老缺口会被滑出窗口、永远补不上。

        现实场景：`daily_basic` 停在 2026-03-09，而今天已经是 12-01；
        若窗口只回看 200 天（起点 05-15），03-10 之后的缺口就再也补不回来了。
        """
        start = window_start_iso(200, today=date(2026, 12, 1), resume_from="2026-03-10")
        assert start == "2026-03-10"

    def test_no_resume_from_keeps_fixed_window(self) -> None:
        start = window_start_iso(200, today=date(2026, 12, 1), resume_from=None)
        assert start == "2026-05-15"

    def test_next_day_iso(self) -> None:
        assert next_day_iso("2026-03-09") == "2026-03-10"
        assert next_day_iso("2026-12-31") == "2027-01-01"
        assert next_day_iso(None) is None
        assert next_day_iso("not-a-date") is None


class TestPermissionSkipAcrossRuns:
    """跨两轮真实编排：无权限第一次撞到，第二次不再请求。"""

    def _settings(self) -> Settings:
        return Settings(_env_file=None, tushare_token="t", sync_lookback_days=10)

    def test_second_run_does_not_request_fina_indicator(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        # 有股票池 → universe 会跳过，不会因 stock_basic 干扰计数
        with database.connect() as conn:
            StockTableRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "symbol": "600519",
                        "name": "贵州茅台",
                        "exchange": "SSE",
                        "market": "CN",
                        "list_status": "listed",
                    }
                ]
            )

        calls = {"fina_indicator": 0, "stock_basic": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            api = str(json.loads(request.content).get("api_name"))
            if api == "stock_basic":
                calls["stock_basic"] += 1
                raise AssertionError("增量 sync 不该请求 stock_basic")
            if api == "fina_indicator":
                calls["fina_indicator"] += 1
                return httpx.Response(
                    200,
                    text=json.dumps({"code": 40203, "msg": NO_PERMISSION_MSG, "data": None}),
                )
            if api == "trade_cal":
                return _ok(["cal_date", "is_open"], [])
            return _ok([], [])

        clock = FakeClock()

        def run() -> object:
            orchestrator = SyncOrchestrator.from_settings(
                settings=self._settings(),
                database=database,
                transport=httpx.MockTransport(handler),
                # 一个 `incremental_sync` 里 daily_quote 与 daily_basic（冷启动）各调一次
                # `trade_cal`，第二次要等满 1 分钟窗口 —— 注入假 sleep 才不会真睡。
                clock=clock,
                sleep=clock.sleep,
            )
            return asyncio.run(orchestrator.incremental_sync())

        first = run()
        assert calls["fina_indicator"] == 1, "第一次应当真的去试一次"
        financial = next(o for o in first.outcomes if o.sync_type == "financial")  # type: ignore[attr-defined]
        assert financial.status == SyncStatus.UNAVAILABLE
        assert financial.error_code == "TUSHARE_NO_PERMISSION"
        # 无权限不该让整份报告变成失败
        assert first.ok is True  # type: ignore[attr-defined]

        second = run()
        assert calls["fina_indicator"] == 1, (
            "第二次必须跳过（同一进程内已登记 + 跨进程读 sync_records）"
        )
        skipped = next(o for o in second.outcomes if o.sync_type == "financial")  # type: ignore[attr-defined]
        assert skipped.status == SyncStatus.UNAVAILABLE
        assert "跳过" in (skipped.notes or "")


class TestNoPermissionIsNotRepeated:
    def _settings(self, tmp_path: Path) -> Settings:
        return Settings(
            _env_file=None,
            tushare_token="t",
            sync_skip_known_denied=True,
        )

    def test_orchestrator_skips_when_last_run_was_denied(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        recorder = Recorder()

        # 先写入一条「上次无权限」的审计记录
        with database.connect() as conn:
            repo = SyncRecordRepository(conn)
            rid = repo.start("financial", source="tushare")
            repo.finish(
                rid,
                status="failed",
                records_count=0,
                error_code="TUSHARE_NO_PERMISSION",
                error_message=NO_PERMISSION_MSG,
            )

        orchestrator = SyncOrchestrator.from_settings(
            settings=self._settings(tmp_path),
            database=database,
            transport=_make_transport(recorder, trade_dates=[D1]),
        )

        outcome = asyncio.run(orchestrator._run_one_guarded("financial"))  # noqa: SLF001

        assert recorder.count("fina_indicator") == 0, "已知无权限就不该再发请求"
        assert outcome.status == SyncStatus.UNAVAILABLE
        assert outcome.error_code == "TUSHARE_NO_PERMISSION"

    def test_skip_does_not_flip_sync_state_to_success(self, tmp_path: Path) -> None:
        """跳过时不能把 sync_state 写成 success —— 那会让前端以为财务数据已经好了。"""
        database = _database(tmp_path)
        recorder = Recorder()
        with database.connect() as conn:
            SyncStream = SyncStateRepository(conn)  # noqa: N806 — 仅局部别名，便于阅读
            SyncStream.upsert(
                [
                    {
                        "data_type": "financial",
                        "latest_trade_date": None,
                        "last_synced_at": "2026-09-23T00:00:00",
                        "sync_status": "failed",
                        "records_synced": 0,
                        "notes": NO_PERMISSION_MSG,
                    }
                ]
            )
            repo = SyncRecordRepository(conn)
            rid = repo.start("financial", source="tushare")
            repo.finish(
                rid,
                status="failed",
                records_count=0,
                error_code="TUSHARE_NO_PERMISSION",
                error_message=NO_PERMISSION_MSG,
            )

        orchestrator = SyncOrchestrator.from_settings(
            settings=self._settings(tmp_path),
            database=database,
            transport=_make_transport(recorder, trade_dates=[D1]),
        )
        asyncio.run(orchestrator._run_one_guarded("financial"))  # noqa: SLF001

        state = _sync_state(database, "financial")
        assert state["sync_status"] == "failed", "跳过不该掩盖「不可用」这个事实"

    def test_explicit_single_type_sync_still_tries(self, tmp_path: Path) -> None:
        """显式 `sync --type=financial` 不受跳过规则约束（人为意图优先）。"""
        database = _database(tmp_path)
        recorder = Recorder()
        with database.connect() as conn:
            repo = SyncRecordRepository(conn)
            rid = repo.start("financial", source="tushare")
            repo.finish(
                rid,
                status="failed",
                records_count=0,
                error_code="TUSHARE_NO_PERMISSION",
                error_message=NO_PERMISSION_MSG,
            )

        orchestrator = SyncOrchestrator.from_settings(
            settings=self._settings(tmp_path),
            database=database,
            transport=_make_transport(recorder, trade_dates=[D1]),
        )
        asyncio.run(orchestrator.sync_one("financial"))

        assert recorder.count("fina_indicator") == 1, "显式指定时必须真的去试"
