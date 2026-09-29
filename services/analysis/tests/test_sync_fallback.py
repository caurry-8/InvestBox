"""`trade_cal` 不可用时的「自然日探测」回退路径。

背景（真实故障，见 `experiments/diag_sync_2026-09-29/REPORT.md`）：

- 库里最新行情停在 2026-09-24，今天已经是 2026-09-29；
- 2026-09-27 / 28 / 29 **根本没有跑过同步**（没有任何自动调度）；
- 而 `daily` 对 09-28 实际返回 5557 行、对 09-29 返回 5559 行 —— 数据源没问题。

旧行为在 `trade_cal` 失败时直接 `FAILED` 并且**一个 `daily` 都不发**，
于是一旦日历（辅助数据源）挂掉，当日行情就永远进不来。

本轮改成：**判据交给 `daily` 的实际返回**。这里钉住的就是这条新契约：

1. 候选窗口只覆盖「本地最新行情之后 → 今天」，且封顶 `window_days` 个自然日；
2. `daily` 有行 → 写（幂等）；0 行 → 不写，**且继续检查后面的日期**；
3. 周末 / 节假日因为只会返回 0 行而天然不被写入；
4. 有数据写进来 → 状态就是 `success`（不是 `failed`、也不是 `waiting_for_source`），
   并在 notes 里注明「日历不可用 + 用了回退」；
5. 一行都没写进来 → `waiting_for_source`，且**不覆盖**「最近成功同步时间」。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.storage.connection import Database
from app.storage.repository import DailyQuoteRepository, SyncStateRepository
from app.sync.base import SyncStatus
from app.sync.datasource import TushareBulkClient
from app.sync.date_loop import (
    DEFAULT_FALLBACK_WINDOW_DAYS,
    build_fallback_plan,
    fallback_candidate_dates,
)
from app.sync.sync_quotes import DailyQuoteSync

# ---------------------------------------------------------------- 夹具


class FakeClock:
    """假时钟：节流等待必须确定，否则测试会真的睡 60 秒。"""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += max(0.0, seconds)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.daily_dates: list[str] = []

    def bump(self, api: str, params: dict[str, object] | None) -> None:
        self.calls.append(api)
        if api == "daily" and params:
            self.daily_dates.append(str(params.get("trade_date") or ""))

    def count(self, api: str) -> int:
        return sum(1 for name in self.calls if name == api)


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


def _ok(fields: list[str], items: list[list[object]]) -> httpx.Response:
    return httpx.Response(
        200, text=json.dumps({"code": 0, "msg": "", "data": {"fields": fields, "items": items}})
    )


def _rate_limited_trade_cal() -> httpx.Response:
    """真实的 40203 报文（trade_cal 实测出现过 1 次/分钟与 1 次/小时）。"""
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


def _quote_row(symbol: str, compact: str) -> list[object]:
    return [symbol, compact, 10.0, 11.0, 9.0, 10.5, 10.0, 1000.0, 10000.0]


def _client(
    handler: Callable[[httpx.Request], httpx.Response], clock: FakeClock
) -> TushareBulkClient:
    return TushareBulkClient(
        token="t",
        timeout=5,
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    )


def _database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "invest.db")
    database.initialize()
    return database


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


def _written_dates(database: Database) -> set[str]:
    with database.connect() as conn:
        return {
            str(row["trade_date"])
            for row in conn.query_all("SELECT DISTINCT trade_date FROM daily_quotes")
        }


def _state(database: Database, data_type: str = "daily_quote") -> dict[str, object]:
    with database.connect() as conn:
        row = SyncStateRepository(conn).get(data_type)
    assert row is not None
    return {
        "latest_trade_date": row.latest_trade_date,
        "last_synced_at": row.last_synced_at,
        "last_attempted_at": row.last_attempted_at,
        "last_successful_sync_at": row.last_successful_sync_at,
        "sync_status": row.sync_status,
        "notes": row.notes or "",
    }


def _handler(
    recorder: Recorder,
    *,
    trading_days: set[str],
    daily_error: httpx.Response | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    """`trade_cal` 永远 40203；`daily` 只对 `trading_days` 返回数据。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        api = str(payload.get("api_name"))
        params = payload.get("params") or {}
        recorder.bump(api, params)
        if api == "trade_cal":
            return _rate_limited_trade_cal()
        if api == "daily":
            if daily_error is not None:
                return daily_error
            compact = str(params.get("trade_date") or "")
            if compact not in trading_days:
                return _ok(["ts_code", "trade_date"], [])
            return _ok(_QUOTE_FIELDS, [_quote_row("600519.SH", compact)])
        return _ok([], [])

    return handler


def _run(
    database: Database,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    clock: FakeClock | None = None,
    fallback_window_days: int = DEFAULT_FALLBACK_WINDOW_DAYS,
) -> object:
    fake = clock or FakeClock()
    bulk = _client(handler, fake)
    sync = DailyQuoteSync(
        database,
        bulk,
        bootstrap_lookback_days=30,
        fallback_window_days=fallback_window_days,
        sleep=fake.sleep,
        rate_limit_wait_seconds=0.0,
    )
    return asyncio.run(sync.sync())


@pytest.fixture
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> date:
    """把 `date.today()` 固定在 2026-09-29（真实故障当天）。"""
    anchor = date(2026, 9, 29)

    class _FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return anchor

    monkeypatch.setattr("app.sync.sync_quotes.date", _FixedDate)
    return anchor


# ===================================================================== 候选窗口


class TestFallbackCandidateDates:
    def test_window_starts_after_local_latest(self) -> None:
        """本地到 09-24、今天 09-29 → 只探测 09-25..09-29（5 天）。"""
        days = fallback_candidate_dates(local_latest="2026-09-24", today=date(2026, 9, 29))
        assert days == [
            "2026-09-25",
            "2026-09-26",
            "2026-09-27",
            "2026-09-28",
            "2026-09-29",
        ]

    def test_window_is_capped_when_local_lags_far_behind(self) -> None:
        """本地停在 03-09、今天 12-01 → 只取最近 `window_days` 天，不回溯几个月。"""
        days = fallback_candidate_dates(
            local_latest="2026-03-09", today=date(2026, 12, 1), window_days=10
        )
        assert len(days) == 10
        assert days[0] == "2026-11-22"
        assert days[-1] == "2026-12-01"

    def test_cold_start_uses_the_recent_window(self) -> None:
        """本地一条行情都没有 → 候选就是最近 `window_days` 天。"""
        days = fallback_candidate_dates(local_latest=None, today=date(2026, 9, 29), window_days=3)
        assert days == ["2026-09-27", "2026-09-28", "2026-09-29"]

    def test_nothing_to_do_when_local_is_today(self) -> None:
        days = fallback_candidate_dates(local_latest="2026-09-29", today=date(2026, 9, 29))
        assert days == []

    def test_window_days_is_clamped_to_at_least_one(self) -> None:
        days = fallback_candidate_dates(
            local_latest="2026-09-28", today=date(2026, 9, 29), window_days=0
        )
        assert days == ["2026-09-29"]

    def test_plan_skips_dates_already_in_the_database(self) -> None:
        """已经同步过的候选日不进 `pending` —— 回退路径同样不重复请求。"""
        plan = build_fallback_plan(
            candidates=["2026-09-27", "2026-09-28", "2026-09-29"],
            present=frozenset({"2026-09-28"}),
            local_latest="2026-09-24",
            today=date(2026, 9, 29),
        )
        assert plan.pending == ["2026-09-27", "2026-09-29"]
        assert plan.start == "2026-09-27"
        assert plan.end == "2026-09-29"


# ===================================================================== 回退同步


class TestFallbackSync:
    def test_probes_natural_days_and_writes_only_real_trading_days(
        self, tmp_path: Path, fixed_today: date
    ) -> None:
        """09-25 休市 / 26、27 周末 → 只写 09-28 与 09-29。"""
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")
        recorder = Recorder()

        outcome = _run(
            database,
            _handler(recorder, trading_days={"20260928", "20260929"}),
        )

        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert outcome.records_count == 2  # type: ignore[attr-defined]
        assert outcome.latest_trade_date == "2026-09-29"  # type: ignore[attr-defined]
        assert _written_dates(database) == {"2026-09-24", "2026-09-28", "2026-09-29"}
        # 五个自然日全部探测过，但只有两天有数据
        assert recorder.daily_dates == [
            "20260925",
            "20260926",
            "20260927",
            "20260928",
            "20260929",
        ]

    def test_middle_day_without_data_does_not_stop_the_scan(
        self, tmp_path: Path, fixed_today: date
    ) -> None:
        """中间某天没数据不能中止 —— 否则「周日空、周一有」就永远同步不上。"""
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")
        recorder = Recorder()

        outcome = _run(
            database,
            _handler(recorder, trading_days={"20260929"}),  # 只有最后一天有数据
        )

        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert _written_dates(database) == {"2026-09-24", "2026-09-29"}
        assert "20260929" in recorder.daily_dates

    def test_weekend_and_holiday_are_never_written(self, tmp_path: Path, fixed_today: date) -> None:
        """`daily` 对周末/节假日返回 0 行 → 一行都不写（也绝不拿「今天」顶替）。"""
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")

        outcome = _run(database, _handler(Recorder(), trading_days=set()))

        assert _written_dates(database) == {"2026-09-24"}
        assert outcome.records_count == 0  # type: ignore[attr-defined]
        assert outcome.status == SyncStatus.WAITING_FOR_SOURCE  # type: ignore[attr-defined]
        assert outcome.is_source_fault is False  # type: ignore[attr-defined]

    def test_second_run_does_not_re_request_synced_dates(
        self, tmp_path: Path, fixed_today: date
    ) -> None:
        """幂等：重复运行不会重复请求也不会重复插入。"""
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")

        first_recorder = Recorder()
        _run(database, _handler(first_recorder, trading_days={"20260928", "20260929"}))
        assert first_recorder.count("daily") == 5

        second_recorder = Recorder()
        second = _run(database, _handler(second_recorder, trading_days={"20260928", "20260929"}))

        assert second_recorder.count("daily") == 0, "本地已有的日期不该再请求"
        assert second.records_count == 0  # type: ignore[attr-defined]
        assert second.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert _written_dates(database) == {"2026-09-24", "2026-09-28", "2026-09-29"}
        # 幂等：重复写入不会产生重复行
        with database.connect() as conn:
            total = conn.query_one("SELECT COUNT(*) AS n FROM daily_quotes")
            assert total is not None and total["n"] == 3

    def test_rate_limit_reports_throttled_and_writes_nothing(
        self, tmp_path: Path, fixed_today: date
    ) -> None:
        """回退路径撞限频 → `throttled`（**不是**数据源故障），且不写任何数据。"""
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")
        recorder = Recorder()
        limited = httpx.Response(
            200,
            text=json.dumps(
                {
                    "code": 40203,
                    "msg": "抱歉，您每分钟最多访问该接口1次，权限的具体详情访问：https://x",
                    "data": None,
                }
            ),
        )

        outcome = _run(database, _handler(recorder, trading_days=set(), daily_error=limited))

        assert outcome.status == SyncStatus.THROTTLED  # type: ignore[attr-defined]
        assert outcome.is_source_fault is False  # type: ignore[attr-defined]
        assert _written_dates(database) == {"2026-09-24"}

    def test_per_run_cap_defers_the_rest(self, tmp_path: Path, fixed_today: date) -> None:
        """每轮上限在回退路径同样生效（不会一口气打几十次 daily）。

        这里刻意让**每个**候选日都有数据 —— 只为把「上限」这一件事单独隔离出来。
        """
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")
        fake = FakeClock()
        recorder = Recorder()
        bulk = _client(
            _handler(
                recorder,
                trading_days={
                    "20260925",
                    "20260926",
                    "20260927",
                    "20260928",
                    "20260929",
                },
            ),
            fake,
        )
        sync = DailyQuoteSync(
            database,
            bulk,
            bootstrap_lookback_days=30,
            max_dates_per_run=2,
            sleep=fake.sleep,
            rate_limit_wait_seconds=0.0,
        )

        outcome = asyncio.run(sync.sync())

        assert recorder.daily_dates == ["20260925", "20260926"], "只请求前两天"
        assert outcome.status == SyncStatus.PARTIAL  # type: ignore[attr-defined]
        assert "推迟 3 天" in (outcome.notes or "")  # type: ignore[attr-defined]


# ===================================================================== 状态语义


class TestFallbackStatusSemantics:
    def test_trade_cal_failure_plus_fallback_success_is_not_a_fault(
        self, tmp_path: Path, fixed_today: date
    ) -> None:
        """**本轮最关键的一条**：日历挂了但行情补上了 → `success`，不是 `failed`。

        前端依据 `sync_status` 决定要不要显示「部分数据源异常」——
        这里写 `success` 才能让已经同步好的行情不被误报成异常。
        """
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")

        outcome = _run(database, _handler(Recorder(), trading_days={"20260928", "20260929"}))

        assert outcome.status == SyncStatus.SUCCESS  # type: ignore[attr-defined]
        assert outcome.error_code is None  # type: ignore[attr-defined]
        state = _state(database)
        assert state["sync_status"] == "success"
        assert state["latest_trade_date"] == "2026-09-29"
        # details（notes）必须说明「日历不可用 + 走了 daily 回退」
        notes = str(state["notes"])
        assert "trade_cal" in notes
        assert "自然日" in notes
        assert "2026-09-25..2026-09-29" in notes

    def test_failed_attempt_does_not_overwrite_last_successful_sync(
        self, tmp_path: Path, fixed_today: date
    ) -> None:
        """一行都没同步到时：`last_attempted_at` 前移，但**成功时间保持不变**。"""
        database = _database(tmp_path)
        with database.connect() as conn:
            SyncStateRepository(conn).upsert(
                [
                    {
                        "data_type": "daily_quote",
                        "latest_trade_date": "2026-09-24",
                        "last_synced_at": "2026-09-26T13:59:09",
                        "sync_status": "success",
                        "records_synced": 5557,
                        "notes": "上一轮成功",
                    }
                ]
            )

        outcome = _run(database, _handler(Recorder(), trading_days=set()))

        assert outcome.status == SyncStatus.WAITING_FOR_SOURCE  # type: ignore[attr-defined]
        state = _state(database)
        assert state["sync_status"] == "waiting_for_source"
        # 失败/等待的收尾只动「尝试时间」，绝不用失败时间冒充成功时间
        assert state["last_successful_sync_at"] == "2026-09-26T13:59:09"
        assert state["last_attempted_at"] != "2026-09-26T13:59:09"
        assert state["last_attempted_at"] == state["last_synced_at"]

    def test_successful_fallback_advances_both_timestamps(
        self, tmp_path: Path, fixed_today: date
    ) -> None:
        database = _database(tmp_path)
        _seed_quote(database, "2026-09-24")
        _run(database, _handler(Recorder(), trading_days={"20260928", "20260929"}))

        state = _state(database)
        assert state["last_successful_sync_at"] is not None
        assert state["last_successful_sync_at"] == state["last_attempted_at"]


# ===================================================================== Repository


class TestSyncStateTimestamps:
    """时间语义集中在 `SyncStateRepository` 一处维护 —— 这里直接钉死它。"""

    def _repo(self, database: Database) -> SyncStateRepository:
        with database.connect() as conn:
            return SyncStateRepository(conn)

    def test_first_ever_row_is_not_a_success_when_it_failed(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        with database.connect() as conn:
            SyncStateRepository(conn).upsert(
                [
                    {
                        "data_type": "daily_quote",
                        "latest_trade_date": None,
                        "last_synced_at": "2026-09-26T13:59:09",
                        "sync_status": "failed",
                        "records_synced": 0,
                        "notes": "交易日历不可用",
                    }
                ]
            )

        state = _state(database)
        assert state["last_attempted_at"] == "2026-09-26T13:59:09"
        assert state["last_successful_sync_at"] is None, "从未成功过就不能有成功时间"

    def test_success_then_failure_keeps_the_success_time(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        with database.connect() as conn:
            repo = SyncStateRepository(conn)
            repo.upsert(
                [
                    {
                        "data_type": "daily_quote",
                        "latest_trade_date": "2026-09-24",
                        "last_synced_at": "2026-09-26T13:59:09",
                        "sync_status": "success",
                        "records_synced": 5557,
                        "notes": None,
                    }
                ]
            )
            repo.upsert(
                [
                    {
                        "data_type": "daily_quote",
                        "latest_trade_date": "2026-09-24",
                        "last_synced_at": "2026-09-28T01:00:00",
                        "sync_status": "failed",
                        "records_synced": 0,
                        "notes": "boom",
                    }
                ]
            )

        state = _state(database)
        assert state["last_successful_sync_at"] == "2026-09-26T13:59:09"
        assert state["last_attempted_at"] == "2026-09-28T01:00:00"
        assert state["sync_status"] == "failed"

    def test_waiting_for_source_keeps_the_success_time(self, tmp_path: Path) -> None:
        """`waiting_for_source` 也不是成功 —— 不能前移成功时间。"""
        database = _database(tmp_path)
        with database.connect() as conn:
            repo = SyncStateRepository(conn)
            repo.upsert(
                [
                    {
                        "data_type": "daily_basic",
                        "latest_trade_date": "2026-09-24",
                        "last_synced_at": "2026-09-26T13:59:09",
                        "sync_status": "success",
                        "records_synced": 5000,
                        "notes": None,
                    }
                ]
            )
            repo.upsert(
                [
                    {
                        "data_type": "daily_basic",
                        "latest_trade_date": "2026-09-24",
                        "last_synced_at": "2026-09-29T09:00:00",
                        "sync_status": "waiting_for_source",
                        "records_synced": 0,
                        "notes": "尚未发布",
                    }
                ]
            )

        state = _state(database, "daily_basic")
        assert state["last_successful_sync_at"] == "2026-09-26T13:59:09"
        assert state["last_attempted_at"] == "2026-09-29T09:00:00"

    def test_existing_rows_are_backfilled_from_last_synced_at(self, tmp_path: Path) -> None:
        """历史库迁移：`last_attempted_at` 继承 `last_synced_at`；
        只有 `sync_status = 'success'` 的行才继承成「成功时间」。"""
        database = _database(tmp_path)

        # 模拟「升级前就存在的旧行」：两个新列显式为 NULL
        with database.connect() as conn:
            conn.executemany(
                "INSERT INTO sync_state("
                "data_type, latest_trade_date, last_synced_at, sync_status, records_synced, notes"
                ") VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("daily_quote", "2026-09-24", "2026-09-26T13:59:09", "failed", 0, "旧行"),
                    ("technical", "2026-09-24", "2026-09-26T13:59:09", "success", 5557, "旧行"),
                ],
            )

        # 新开一个 Database 触发 initialize → 迁移 + 回填
        upgraded = Database(database.path)
        upgraded.initialize()

        quotes = _state(upgraded, "daily_quote")
        assert quotes["last_attempted_at"] == "2026-09-26T13:59:09"
        assert quotes["last_successful_sync_at"] is None, "失败的行不能被回填成成功"

        technical = _state(upgraded, "technical")
        assert technical["last_attempted_at"] == "2026-09-26T13:59:09"
        assert technical["last_successful_sync_at"] == "2026-09-26T13:59:09"
