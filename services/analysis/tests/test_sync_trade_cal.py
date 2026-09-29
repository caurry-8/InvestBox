"""交易日历（`trade_cal`）的限流与失败语义。

要钉住的三件事，全部来自 `experiments/acceptance_2026-09-25` 的真实故障：

1. `trade_cal` 的真实配额是 **1 次/分钟**（40203 原文：
   `访问接口(trade_cal)频率超限(1次/分钟)`）。节流器状态是**进程内**的，
   连续两次 `sync`（两个 CLI 进程）之间只隔几十秒时它完全不起作用 ——
   必须靠「撞限频后等待一个窗口再重试」兜住；
2. 交易日历最终拿不到时**不得**回退到「自然日 − 周末」—— 那只是**猜**，
   会把法定节假日当成交易日去请求，并把 `daily_quote` 误标 `waiting_for_source`；
3. 因此「哪些天是交易日」只能来自**真实数据**：要么交易日历，要么
   `daily` 自己的返回（2026-09-29 新增的「自然日探测」回退路径）。

第 3 条是这里最容易被误读的地方，展开说：

- 「不猜交易日」这条硬约束**始终成立** —— 我们从不根据「是不是工作日」
  假设某天开市；
- 但「拿不到日历就什么都不做」会让当日行情**永远进不来**
  （真实故障：09-27/28/29 三天没跑同步，库里停在 09-24；
  而 `daily` 对 09-28 / 09-29 其实都能返回 5千+ 行）。
- 所以现在的语义是：日历拿不到 → **逐日去问 `daily`** →
  **有返回才算这一天有行情**。周末与节假日因为只会返回 0 行而天然被排除，
  依旧没有任何「猜」的成分。细节见 `tests/test_sync_fallback.py`。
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
    """日历拿不到时的兜底语义：**不猜交易日，但也不放弃 daily**。"""

    def test_no_fabricated_rows_when_daily_has_nothing(self, tmp_path: Path) -> None:
        """日历不可用 + `daily` 对候选自然日全部返回 0 行。

        此时既可能是非交易日、也可能是尚未发布 —— 无日历可依赖时这两种情形
        本来就无法区分。**唯一正确的反应是：一行都不写**，
        状态记 `waiting_for_source`（不是成功，也没有任何假数据）。
        """
        clock = FakeClock()
        recorder = Recorder()

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            api = str(payload.get("api_name"))
            recorder.bump(api, payload.get("params"))
            if api == "trade_cal":
                return _rate_limited()
            # daily：所有候选日都空
            return _ok(["ts_code", "trade_date"], [])

        database = _database(tmp_path)
        bulk = _client(handler, clock)

        outcome = asyncio.run(
            DailyQuoteSync(database, bulk, bootstrap_lookback_days=30, sleep=clock.sleep).sync()
        )

        # 不是成功，也没有任何写入
        assert outcome.status == SyncStatus.WAITING_FOR_SOURCE
        assert outcome.records_count == 0
        with database.connect() as conn:
            assert DailyQuoteRepository(conn).count() == 0, "绝不能凭空造出任何一天的数据"
        # 日历只尝试一次（小时级窗口内重试没有意义）
        assert recorder.count("trade_cal") == 1
        assert "trade_cal" in (outcome.notes or "")
        assert "自然日" in (outcome.notes or "")

    def test_fallback_writes_only_days_daily_actually_returns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """日历不可用时，真交易日仍然能进来；0 行的候选日一行都不写。"""
        fixed_today = date(2026, 9, 29)

        class _FixedDate(date):
            @classmethod
            def today(cls) -> date:
                return fixed_today

        monkeypatch.setattr("app.sync.sync_quotes.date", _FixedDate)

        clock = FakeClock()
        recorder = Recorder()
        # 真实的 2026-09-25 是中秋休市、26/27 是周末 —— daily 只对 28/29 有数据
        trading_days = {"20260928", "20260929"}

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            api = str(payload.get("api_name"))
            recorder.bump(api, payload.get("params"))
            if api == "trade_cal":
                return _rate_limited()
            compact = str((payload.get("params") or {}).get("trade_date") or "")
            if compact not in trading_days:
                return _ok(["ts_code", "trade_date"], [])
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

        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")
        bulk = _client(handler, clock)

        outcome = asyncio.run(
            DailyQuoteSync(database, bulk, bootstrap_lookback_days=30, sleep=clock.sleep).sync()
        )

        assert outcome.status == SyncStatus.SUCCESS
        assert outcome.records_count == 2
        # 只有真交易日被写入
        with database.connect() as conn:
            days = {
                str(row["trade_date"])
                for row in conn.query_all("SELECT DISTINCT trade_date FROM daily_quotes")
            }
        assert days == {"2026-09-24", "2026-09-28", "2026-09-29"}
        assert outcome.latest_trade_date == "2026-09-29"
        # 只探测「本地最新之后 → 今天」这一小段自然日（09-25..09-29），不无限回溯
        assert recorder.daily_dates == [
            "20260925",
            "20260926",
            "20260927",
            "20260928",
            "20260929",
        ]


class TestHolidayIsNeverTreatedAsTradingDay:
    """工作日里的法定休市日（例如 2026-09-25 中秋节）绝不被写成交易日。"""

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
        """**验收场景复现**：连续两次 sync，第二次的 `trade_cal` 撞 40203。

        旧实现会静默退化成「自然日 − 周末」，把 2026-09-25（中秋休市）
        当成待同步日**并写入**。现在第二次会走「自然日探测」回退：
        09-25 / 09-26 / 09-27 因为 `daily` 返回 0 行而**一行都不写**，
        而真正开市的 09-28 照常同步进来 —— 既没有猜交易日，也没有丢数据。
        """
        fixed_today = date(2026, 9, 28)

        class _FixedDate(date):
            @classmethod
            def today(cls) -> date:
                return fixed_today

        monkeypatch.setattr("app.sync.sync_quotes.date", _FixedDate)

        calendar = [["20260923", 1], ["20260924", 1]]
        #: 真实世界里有行情的那几天（09-25 中秋休市，26/27 周末）
        trading_days = {"20260921", "20260922", "20260923", "20260924", "20260928"}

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
                    if compact not in trading_days:
                        return _ok(["ts_code", "trade_date"], [])  # 休市 / 周末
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

        # --- 第二次：日历撞限频 → 回退为自然日探测
        clock2 = FakeClock()
        recorder2 = Recorder()
        bulk2 = _client(make_handler(recorder2, rate_limited=True), clock2)
        second = asyncio.run(
            DailyQuoteSync(database, bulk2, bootstrap_lookback_days=30, sleep=clock2.sleep).sync()
        )

        assert first.status == SyncStatus.SUCCESS
        assert recorder1.daily_dates == ["20260923", "20260924"]

        # 日历只尝试一次（`SINGLE_ATTEMPT`），daily 确实被请求了（本轮的核心修复）
        assert recorder2.count("trade_cal") == 1
        assert recorder2.count("daily") > 0, "日历不可用不该让 daily 完全停摆"
        # 唯一出现的等待是 `daily` 自身的 45 次/分钟节流（60/45 ≈ 1.33s），
        # 没有 60s 级别的「撞限频后等待一个窗口」—— 说明日历的 40203 没有被重试
        assert all(wait < 5.0 for wait in clock2.slept), clock2.slept

        # 第二次把 09-28 补了进来，状态是 success（不是 failed）
        assert second.status == SyncStatus.SUCCESS
        assert second.latest_trade_date == "2026-09-28"

        with database.connect() as conn:
            written = {
                str(row["trade_date"])
                for row in conn.query_all("SELECT DISTINCT trade_date FROM daily_quotes")
            }
        # 两次运行都**没有**把 09-25（中秋休市）/ 09-26 / 09-27（周末）写成交易日
        assert "2026-09-25" not in written
        assert "2026-09-26" not in written
        assert "2026-09-27" not in written
        # 回退路径只负责「本地最新之后」那一段（09-25..09-28），
        # 更早的历史缺口由 `trade_cal` 主路径的固定回看窗口负责 —— 这是有意的分工
        assert written == {"2026-09-20", "2026-09-23", "2026-09-24", "2026-09-28"}
