"""交易日历（`trade_cal`）的限流与失败语义。

要钉住的三件事，全部来自 `experiments/acceptance_2026-09-25` 的真实故障：

1. `trade_cal` 的真实配额是 **1 次/分钟**（40203 原文：
   `访问接口(trade_cal)频率超限(1次/分钟)`）。节流器状态是**进程内**的，
   连续两次 `sync`（两个 CLI 进程）之间只隔几十秒时它完全不起作用 ——
   必须靠「撞限频后等待一个窗口再重试」兜住；
2. 交易日历最终拿不到时**不得**回退到「自然日 − 周末」：那会把法定节假日
   当成交易日去请求，既白耗配额，又让 `daily_quote` 被误标 `waiting_for_source`；
3. 因此「哪些天是交易日」只能来自交易日历 —— 工作日里的法定休市日
   永远进不了待同步列表。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.storage.connection import Database
from app.storage.repository import DailyQuoteRepository
from app.sync.base import SyncStatus
from app.sync.datasource import TushareBulkClient
from app.sync.date_loop import (
    TRADE_CAL_UNAVAILABLE_CODE,
    TradeCalendarUnavailable,
    fetch_window_trade_dates,
)
from app.sync.sync_quotes import DailyQuoteSync

# ---------------------------------------------------------------- 夹具


class FakeClock:
    """可注入的假时钟：`sleep` 推进它，于是等待是确定性的、不真的睡。"""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += max(0.0, seconds)


class Recorder:
    """记录每个接口被调用了几次、以及 `daily` 请求了哪些交易日。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.daily_dates: list[str] = []

    def bump(self, api: str, params: dict[str, object] | None) -> None:
        self.calls.append(api)
        if api == "daily" and params:
            self.daily_dates.append(str(params.get("trade_date") or ""))

    def count(self, api: str) -> int:
        return sum(1 for name in self.calls if name == api)


def _ok(fields: list[str], items: list[list[object]]) -> httpx.Response:
    return httpx.Response(
        200,
        text=json.dumps({"code": 0, "msg": "", "data": {"fields": fields, "items": items}}),
    )


def _rate_limited() -> httpx.Response:
    """真实的 40203 限频报文（trade_cal 是 1 次/分钟）。"""
    return httpx.Response(
        402,
        text=json.dumps(
            {
                "code": 40203,
                "msg": (
                    "抱歉，您访问接口(trade_cal)频率超限(1次/分钟)，"
                    "具体频次详情：https://tushare.pro/document/1?doc_id=108。"
                ),
                "data": None,
            }
        ),
    )


def _client(
    handler: object,
    clock: FakeClock,
) -> TushareBulkClient:
    return TushareBulkClient(
        token="t",
        timeout=5,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        clock=clock,
        sleep=clock.sleep,
    )


def _database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "invest.db")
    database.initialize()
    return database


# ---------------------------------------------------------------- 限频重试


class TestTradeCalRateLimit:
    def test_rate_limit_is_not_retried_inside_the_run(self) -> None:
        """撞 40203 **不重试**：按 1 次/小时的窗口算，等 60s 再打必然还是超限。

        依据是 2026-09-26 的真实报文（见 `experiments/fix_verify_2026-09-26/`）：
        连打两次重试都被拒，只是白等 2 分钟 + 白打 2 次请求。
        """
        clock = FakeClock()
        recorder = Recorder()

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            recorder.bump(str(payload.get("api_name")), payload.get("params"))
            return _rate_limited()

        bulk = _client(handler, clock)

        with pytest.raises(TradeCalendarUnavailable):
            asyncio.run(fetch_window_trade_dates(bulk, start="2026-09-01", end="2026-09-30"))

        assert recorder.count("trade_cal") == 1, "小时级窗口内重试没有意义"
        assert clock.slept == []

    def test_persistent_failure_raises_with_the_original_reason(self) -> None:
        """始终拿不到日历时：抛 `TradeCalendarUnavailable`，且**带原始报文**。"""
        clock = FakeClock()
        bulk = _client(lambda request: _rate_limited(), clock)

        with pytest.raises(TradeCalendarUnavailable) as excinfo:
            asyncio.run(fetch_window_trade_dates(bulk, start="2026-09-01", end="2026-09-30"))

        message = str(excinfo.value)
        assert "trade_cal" in message
        assert "40203" in message
        assert "频率超限" in message
        assert excinfo.value.code == TRADE_CAL_UNAVAILABLE_CODE

    def test_no_weekday_fallback_any_more(self) -> None:
        """**回归**：模块里不再有「自然日 − 周末」的兜底函数。"""
        import app.sync.date_loop as date_loop

        assert not hasattr(date_loop, "fallback_trade_dates")

    def test_calendar_is_used_verbatim(self) -> None:
        """日历给什么就同步什么：工作日里的休市日不会被偷偷补上。"""
        clock = FakeClock()
        bulk = _client(lambda request: _ok(["cal_date", "is_open"], [["20260924", 1]]), clock)

        days = asyncio.run(fetch_window_trade_dates(bulk, start="2026-09-21", end="2026-09-26"))

        # 09-21 / 09-22 / 09-23 / 09-25 都是工作日，但日历没给 → 一个都不出现
        assert days == ["2026-09-24"]


# ---------------------------------------------------------------- 同步行为


def _seed_quote(database: Database, trade_date: str) -> None:
    with database.connect() as conn:
        DailyQuoteRepository(conn).upsert(
            [
                {
                    "ts_code": "600519.SH",
                    "trade_date": trade_date,
                    "open": 10.0,
                    "high": 11.0,
                    "low": 9.0,
                    "close": 10.5,
                    "volume": 1000.0,
                }
            ]
        )


class TestDailyQuoteSyncWithoutCalendar:
    def test_no_daily_request_when_calendar_is_unavailable(self, tmp_path: Path) -> None:
        """日历拿不到时，`daily` 一个请求都不发 —— 绝不猜交易日。"""
        clock = FakeClock()
        recorder = Recorder()

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            recorder.bump(str(payload.get("api_name")), payload.get("params"))
            return _rate_limited()

        database = _database(tmp_path)
        bulk = _client(handler, clock)

        outcome = asyncio.run(DailyQuoteSync(database, bulk, sleep=clock.sleep).sync())

        assert outcome.status == SyncStatus.FAILED
        assert outcome.error_code == TRADE_CAL_UNAVAILABLE_CODE
        assert outcome.records_count == 0
        assert recorder.count("daily") == 0
        # 不重试：小时级窗口内再打只会白等 + 白打一次请求
        assert recorder.count("trade_cal") == 1
        assert "trade_cal" in (outcome.error_message or "")
        assert "不猜交易日" in (outcome.notes or "")


class TestHolidayIsNeverTreatedAsTradingDay:
    """工作日里的法定休市日（例如 2026-09-25 中秋节）绝不被请求。"""

    def test_weekday_holiday_is_not_requested(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fixed_today = date(2026, 9, 26)

        class _FixedDate(date):
            @classmethod
            def today(cls) -> date:
                return fixed_today

        monkeypatch.setattr("app.sync.sync_quotes.date", _FixedDate)

        clock = FakeClock()
        recorder = Recorder()

        # 交易日历只给出真正的交易日：09-25 是中秋休市，不在其中
        calendar = [["20260923", 1], ["20260924", 1]]

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            api = str(payload.get("api_name"))
            recorder.bump(api, payload.get("params"))
            if api == "trade_cal":
                return _ok(["cal_date", "is_open"], calendar)
            if api == "daily":
                compact = str((payload.get("params") or {}).get("trade_date") or "")
                return _ok(
                    [
                        "ts_code",
                        "trade_date",
                        "open",
                        "high",
                        "low",
                        "close",
                        "pre_close",
                        "vol",
                        "amount",
                    ],
                    [["600519.SH", compact, 10.0, 11.0, 9.0, 10.5, 10.0, 1000.0, 10000.0]],
                )
            return _ok([], [])

        database = _database(tmp_path)
        _seed_quote(database, "2026-09-22")  # 让窗口起点确定
        bulk = _client(handler, clock)

        outcome = asyncio.run(
            DailyQuoteSync(database, bulk, bootstrap_lookback_days=30, sleep=clock.sleep).sync()
        )

        assert outcome.status == SyncStatus.SUCCESS
        # 只请求日历给出的那两天
        assert recorder.daily_dates == ["20260923", "20260924"]
        # 2026-09-25（周五、中秋休市）从未被请求
        assert "20260925" not in recorder.daily_dates
        # 水位推进到 2026-09-24，而不是被休市日卡住
        assert outcome.latest_trade_date == "2026-09-24"

    def test_consecutive_syncs_do_not_degrade_to_a_weekday_calendar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """**验收场景复现**：连续两次 sync，第二次的 `trade_cal` 撞 40203 ——

        旧实现会静默退化成「自然日 − 周末」，把 2026-09-25（中秋休市）当成
        待同步日发出请求，并把 `daily_quote` 误标成 `waiting_for_source`。
        现在第二次会**明确失败**（`TUSHARE_TRADE_CAL_UNAVAILABLE` + 原始报文），
        而且**一个 `daily` 请求都不发** —— 休市日永远不会被请求。
        """
        fixed_today = date(2026, 9, 26)

        class _FixedDate(date):
            @classmethod
            def today(cls) -> date:
                return fixed_today

        monkeypatch.setattr("app.sync.sync_quotes.date", _FixedDate)

        calendar = [["20260923", 1], ["20260924", 1]]

        def make_handler(recorder: Recorder, *, rate_limited: bool) -> object:
            def handler(request: httpx.Request) -> httpx.Response:
                payload = json.loads(request.content)
                api = str(payload.get("api_name"))
                recorder.bump(api, payload.get("params"))
                if api == "trade_cal":
                    if rate_limited:
                        # 第二次 sync 的日历请求撞上 1 次/分钟的窗口
                        return _rate_limited()
                    return _ok(["cal_date", "is_open"], calendar)
                if api == "daily":
                    compact = str((payload.get("params") or {}).get("trade_date") or "")
                    return _ok(
                        [
                            "ts_code",
                            "trade_date",
                            "open",
                            "high",
                            "low",
                            "close",
                            "pre_close",
                            "vol",
                            "amount",
                        ],
                        [["600519.SH", compact, 10.0, 11.0, 9.0, 10.5, 10.0, 1000.0, 10000.0]],
                    )
                return _ok([], [])

            return handler

        database = _database(tmp_path)
        _seed_quote(database, "2026-09-20")

        # --- 第一次：日历正常 → 正常同步
        clock1 = FakeClock()
        recorder1 = Recorder()
        bulk1 = _client(make_handler(recorder1, rate_limited=False), clock1)
        first = asyncio.run(
            DailyQuoteSync(database, bulk1, bootstrap_lookback_days=30, sleep=clock1.sleep).sync()
        )

        # --- 第二次：日历撞限频 → 明确失败，绝不猜交易日
        clock2 = FakeClock()
        recorder2 = Recorder()
        bulk2 = _client(make_handler(recorder2, rate_limited=True), clock2)
        second = asyncio.run(
            DailyQuoteSync(database, bulk2, bootstrap_lookback_days=30, sleep=clock2.sleep).sync()
        )

        assert first.status == SyncStatus.SUCCESS
        assert recorder1.daily_dates == ["20260923", "20260924"]

        assert second.status == SyncStatus.FAILED
        assert second.error_code == TRADE_CAL_UNAVAILABLE_CODE
        assert recorder2.daily_dates == [], "日历不可用时一个 daily 请求都不能发"
        assert recorder2.count("trade_cal") == 1, "小时级窗口内不重试"
        assert clock2.slept == []

        # 两次都没有把 09-25（中秋休市）当交易日
        for recorder in (recorder1, recorder2):
            assert "20260925" not in recorder.daily_dates
            assert all(day in {"20260923", "20260924"} for day in recorder.daily_dates)
        assert first.latest_trade_date == "2026-09-24"
        # 拿不到日历时水位保持不变，既不清空也不推进
        assert second.latest_trade_date == "2026-09-24"
