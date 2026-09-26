"""`stock_basic`（universe）同步策略测试。

要修的问题：原来每次 `sync` 都会先请求一次 `stock_basic`，而
`stock_basic` 在 Tushare 121 积分下限制 **1 次/小时** ——
于是第二次 sync 必然撞 40203，并把**完好的本地股票池**标成 `failed`。
状态是红的，数据却是好的，这就是「误报」。

本文件钉住三件事：

1. 本地 `stocks` 非空时，普通增量 sync **不发请求**，且状态不是 failed；
2. 只有 bootstrap / 显式 `--type=universe` / `SYNC_UNIVERSE_REFRESH=true`
   才真的请求；
3. 请求失败时按原因分类（限频 → throttled、无权限 → unavailable），
   并且**不抹掉本地已有的股票池**。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.datasource.base import ProviderRequestError
from app.datasource.tushare import TushareProvider
from app.domain.stock import Exchange, ListStatus, Market, Stock
from app.storage.connection import Database
from app.storage.repository import StockTableRepository, SyncRecordRepository, SyncStateRepository
from app.sync.base import SyncStatus
from app.sync.errors import UNAUTHORIZED_APIS
from app.sync.orchestrator import SyncOrchestrator
from app.sync.sync_universe import UniverseSync

RATE_LIMIT_1_HOUR = (
    "抱歉，您每小时最多访问该接口1次，权限的具体详情访问："
    "https://tushare.pro/document/1?doc_id=108。"
)
NO_PERMISSION_FINA = (
    "抱歉，您没有接口(fina_indicator)访问权限，权限的具体详情访问："
    "https://tushare.pro/document/1?doc_id=108。"
)

LOCAL_STOCKS = [
    ("600519.SH", "600519", "贵州茅台", Exchange.SSE),
    ("000001.SZ", "000001", "平安银行", Exchange.SZSE),
]


@pytest.fixture(autouse=True)
def _clean_unauthorized_registry() -> Iterator[None]:
    UNAUTHORIZED_APIS.clear()
    try:
        yield
    finally:
        UNAUTHORIZED_APIS.clear()


# ---------------------------------------------------------------- 夹具


def _database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "inv.db")
    database.initialize()
    return database


def _seed_stocks(database: Database) -> None:
    rows = [
        {
            "ts_code": ts_code,
            "symbol": symbol,
            "name": name,
            "exchange": exchange.value,
            "market": "CN",
            "list_status": "listed",
            "pinyin_initials": "",
        }
        for ts_code, symbol, name, exchange in LOCAL_STOCKS
    ]
    with database.connect() as conn:
        StockTableRepository(conn).upsert(rows)


def _stock(symbol: str, name: str, exchange: Exchange) -> Stock:
    return Stock(
        market=Market.CN,
        exchange=exchange,
        symbol=symbol,
        name=name,
        status=ListStatus.LISTED,
    )


class CountingProvider:
    """只数被调用了几次的最小 Provider。"""

    name = "tushare"
    is_live = True

    def __init__(self, stocks: list[Stock] | None = None, error: Exception | None = None) -> None:
        self.calls = 0
        self._stocks = stocks if stocks is not None else []
        self._error = error

    async def fetch_stocks(self) -> list[Stock]:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return list(self._stocks)

    def describe(self):  # pragma: no cover — 本测试不用
        raise NotImplementedError


def _provider_error(code: int, message: str) -> ProviderRequestError:
    return ProviderRequestError(
        f"Tushare 返回错误码 {code}：{message}", tushare_code=code, http_status=200
    )


def _state(database: Database) -> dict:
    with database.connect() as conn:
        row = SyncStateRepository(conn).get("universe")
    assert row is not None
    return {
        "latest_trade_date": row.latest_trade_date,
        "sync_status": row.sync_status,
        "records_synced": row.records_synced,
        "notes": row.notes or "",
    }


def _last_record(database: Database) -> dict:
    with database.connect() as conn:
        record = SyncRecordRepository(conn).latest_for_type("universe")
    assert record is not None
    return {
        "status": record.status,
        "error_code": record.error_code,
        "records_count": record.records_count,
    }


def _pool_size(database: Database) -> int:
    with database.connect() as conn:
        return StockTableRepository(conn).count()


# ===================================================================== 跳过


class TestLocalPoolIsReused:
    def test_incremental_sync_does_not_request_stock_basic(self, tmp_path: Path) -> None:
        """本地已有股票池 → 普通 sync 一个请求都不发，且**不是** failed。"""
        database = _database(tmp_path)
        _seed_stocks(database)
        provider = CountingProvider()

        outcome = asyncio.run(UniverseSync(database, provider).sync(force=False))  # type: ignore[arg-type]

        assert provider.calls == 0, "本地已有股票池就不该请求 stock_basic"
        assert outcome.status == SyncStatus.SKIPPED
        assert outcome.records_count == len(LOCAL_STOCKS)

        state = _state(database)
        assert state["sync_status"] == "success", "未重新请求不能标成 failed"
        assert state["records_synced"] == len(LOCAL_STOCKS)
        assert "跳过 stock_basic" in state["notes"]

        record = _last_record(database)
        assert record["status"] == "success"
        assert record["error_code"] is None

    def test_pool_is_not_modified_by_skip(self, tmp_path: Path) -> None:
        """跳过不改变现有股票池（用户要求：不改变现有 5568 只）。"""
        database = _database(tmp_path)
        _seed_stocks(database)
        before = _pool_size(database)

        asyncio.run(UniverseSync(database, CountingProvider()).sync())  # type: ignore[arg-type]

        assert _pool_size(database) == before

    def test_force_actually_requests(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_stocks(database)
        provider = CountingProvider([_stock("601398", "工商银行", Exchange.SSE)])

        outcome = asyncio.run(UniverseSync(database, provider).sync(force=True))  # type: ignore[arg-type]

        assert provider.calls == 1
        assert outcome.status == SyncStatus.SUCCESS
        assert _state(database)["sync_status"] == "success"

    def test_empty_pool_always_requests_even_without_force(self, tmp_path: Path) -> None:
        """本地为空时必须请求 —— 否则永远拿不到股票池。"""
        database = _database(tmp_path)
        provider = CountingProvider([_stock("600519", "贵州茅台", Exchange.SSE)])

        outcome = asyncio.run(UniverseSync(database, provider).sync(force=False))  # type: ignore[arg-type]

        assert provider.calls == 1
        assert outcome.status == SyncStatus.SUCCESS
        assert _pool_size(database) == 1


# ===================================================================== 失败分类


class TestFailureClassificationKeepsThePool:
    def test_rate_limited_is_throttled_not_failed(self, tmp_path: Path) -> None:
        """撞上「1 次/小时」不能标成 failed —— 本地池子还是好的。"""
        database = _database(tmp_path)
        _seed_stocks(database)
        provider = CountingProvider(error=_provider_error(40203, RATE_LIMIT_1_HOUR))

        outcome = asyncio.run(UniverseSync(database, provider).sync(force=True))  # type: ignore[arg-type]

        assert outcome.status == SyncStatus.THROTTLED
        assert outcome.is_source_fault is False
        assert outcome.error_code == "TUSHARE_RATE_LIMITED"
        assert outcome.records_count == len(LOCAL_STOCKS), "本地池子不能被写成 0"

        state = _state(database)
        assert state["sync_status"] == "waiting_for_source", "限频不能写成 failed"
        assert state["records_synced"] == len(LOCAL_STOCKS)
        assert state["latest_trade_date"] is not None, "本地仍有池子，不该清空日期"
        assert "1 次/小时" in state["notes"]
        assert _pool_size(database) == len(LOCAL_STOCKS)

    def test_no_permission_is_unavailable_with_right_code(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_stocks(database)
        provider = CountingProvider(error=_provider_error(40203, NO_PERMISSION_FINA))

        outcome = asyncio.run(UniverseSync(database, provider).sync(force=True))  # type: ignore[arg-type]

        assert outcome.status == SyncStatus.UNAVAILABLE
        assert outcome.error_code == "TUSHARE_NO_PERMISSION"
        assert _last_record(database)["error_code"] == "TUSHARE_NO_PERMISSION"

    def test_other_errors_are_still_failed(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_stocks(database)
        provider = CountingProvider(error=ProviderRequestError("boom"))

        outcome = asyncio.run(UniverseSync(database, provider).sync(force=True))  # type: ignore[arg-type]

        assert outcome.status == SyncStatus.FAILED
        assert _pool_size(database) == len(LOCAL_STOCKS)


# ===================================================================== 编排


def _settings() -> Settings:
    return Settings(_env_file=None, tushare_token="t", sync_lookback_days=10)


def _ok(fields: list[str], items: list[list]) -> httpx.Response:
    return httpx.Response(
        200, text=json.dumps({"code": 0, "msg": "", "data": {"fields": fields, "items": items}})
    )


class _FakeClock:
    """假时钟 —— 限频等待必须是确定性的，否则测试会真的睡满 60 秒。

    `trade_cal` 实测配额是 **1 次/分钟**：一个全链路 `sync` 里
    `daily_quote` 与 `daily_basic`（冷启动）各调一次，第二次必须等满窗口。
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += max(0.0, seconds)


def _orchestrator(database: Database, handler) -> SyncOrchestrator:
    clock = _FakeClock()
    return SyncOrchestrator.from_settings(
        settings=_settings(),
        database=database,
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    )


class TestOrchestratorUniversePolicy:
    def test_incremental_never_touches_stock_basic(self, tmp_path: Path) -> None:
        """全链路增量 sync：本地有股票池 → `stock_basic` 一次都不请求。"""
        database = _database(tmp_path)
        _seed_stocks(database)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            api = str(json.loads(request.content).get("api_name"))
            seen.append(api)
            if api == "stock_basic":
                raise AssertionError("增量 sync 不该请求 stock_basic")
            if api == "trade_cal":
                return _ok(["cal_date", "is_open"], [])
            return _ok([], [])

        report = asyncio.run(_orchestrator(database, handler).incremental_sync())

        assert "stock_basic" not in seen
        assert report.failed_count == 0
        universe = next(o for o in report.outcomes if o.sync_type == "universe")
        assert universe.status == SyncStatus.SKIPPED

    def test_bootstrap_requests_stock_basic_once(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_stocks(database)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            api = str(json.loads(request.content).get("api_name"))
            seen.append(api)
            if api == "stock_basic":
                return _ok(
                    ["ts_code", "symbol", "name", "exchange", "market", "list_status"],
                    [["600519.SH", "600519", "贵州茅台", "SSE", "CN", "L"]],
                )
            if api == "trade_cal":
                return _ok(["cal_date", "is_open"], [])
            return _ok([], [])

        asyncio.run(_orchestrator(database, handler).bootstrap_all())

        assert seen.count("stock_basic") == 1, "bootstrap 必须真的刷一次股票池"

    def test_refresh_flag_forces_incremental_request(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_stocks(database)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            api = str(json.loads(request.content).get("api_name"))
            seen.append(api)
            if api == "stock_basic":
                return _ok(
                    ["ts_code", "symbol", "name", "exchange", "market", "list_status"],
                    [["600519.SH", "600519", "贵州茅台", "SSE", "CN", "L"]],
                )
            if api == "trade_cal":
                return _ok(["cal_date", "is_open"], [])
            return _ok([], [])

        settings = Settings(
            _env_file=None, tushare_token="t", sync_lookback_days=10, sync_universe_refresh=True
        )
        clock = _FakeClock()
        orchestrator = SyncOrchestrator.from_settings(
            settings=settings,
            database=database,
            transport=httpx.MockTransport(handler),
            clock=clock,
            sleep=clock.sleep,
        )
        asyncio.run(orchestrator.incremental_sync())

        assert seen.count("stock_basic") == 1

    def test_explicit_universe_sync_forces_request(self, tmp_path: Path) -> None:
        database = _database(tmp_path)
        _seed_stocks(database)
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            api = str(json.loads(request.content).get("api_name"))
            seen.append(api)
            return _ok(
                ["ts_code", "symbol", "name", "exchange", "market", "list_status"],
                [["600519.SH", "600519", "贵州茅台", "SSE", "CN", "L"]],
            )

        orchestrator = _orchestrator(database, handler)
        outcome = asyncio.run(orchestrator.sync_one("universe"))

        assert seen.count("stock_basic") == 1
        assert outcome.status == SyncStatus.SUCCESS

    def test_real_provider_maps_1_per_hour_to_throttled(self, tmp_path: Path) -> None:
        """用真的 `TushareProvider` + MockTransport 跑一次，确认端到端分类正确。"""
        database = _database(tmp_path)
        _seed_stocks(database)

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                text=json.dumps({"code": 40203, "msg": RATE_LIMIT_1_HOUR, "data": None}),
            )

        provider = TushareProvider("t", transport=httpx.MockTransport(handler))
        outcome = asyncio.run(UniverseSync(database, provider).sync(force=True))

        assert outcome.status == SyncStatus.THROTTLED
        assert outcome.error_code == "TUSHARE_RATE_LIMITED"
        assert _state(database)["sync_status"] == "waiting_for_source"
        assert _pool_size(database) == len(LOCAL_STOCKS)
