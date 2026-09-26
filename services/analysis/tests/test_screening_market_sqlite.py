"""全市场「涨跌幅 > 3%」在**真实 SQLite 数据源**上跑通（端到端）。

这一组用例钉住三件在真实故障里出现过的事：

1. **涨跌幅来自 `daily_quotes.pct_chg`**，不是 `daily_basic.pct_chg`
   —— 以前取错了表，于是 5222 只全部 `change_pct = NULL`，
   结果是 `evaluated_count = 0 / skipped_count = 5222 / matched_count = 0`；
2. **行情指标一次取回全池**，不再「每只标的各开一次连接」
   （实测 5222 次连接 ≈ 9.7 s，是 `/screening/run` 5 秒超时的直接原因）；
3. 股票池仍**只含沪深**（北交所不参与），且计数口径
   `evaluated + skipped + unavailable == universe_size` 不变。

这里的数据库是**临时构造**的（`tmp_path`），不碰生产库。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.datasource.sqlite import (
    SqliteMarketProvider,
    SqliteQuoteProvider,
    SqliteStockProvider,
)
from app.main import create_app
from app.repository import StockRepository
from app.storage import (
    DailyBasicRepository,
    DailyQuoteRepository,
    Database,
    StockTableRepository,
)
from tests.helpers import run_async

#: 沪深标的数量（与生产库一致的量级）
SSE_COUNT = 3000
SZSE_COUNT = 2222

#: 北交所标的数量（必须被排除在股票池之外）
BSE_COUNT = 30

#: 三个维度共同的交易日
TRADE_DATE = "2026-09-24"

#: 涨跌幅取值：`(index % 100) / 10 - 4` → -4.0 .. 5.9
#: 其中 > 3 的是 3.1 .. 5.9，共 29 个取值
PCT_CHG_STEP = 100
PCT_CHG_ABOVE_THREE_PER_STEP = 29


def _sse_symbol(index: int) -> str:
    return f"{600000 + index:06d}"


def _szse_symbol(index: int) -> str:
    return f"{index + 1:06d}"


def _bse_symbol(index: int) -> str:
    return f"{920001 + index:06d}"


def _pct_chg(index: int) -> float:
    return round((index % PCT_CHG_STEP) / 10 - 4, 1)


class CountingMarketProvider(SqliteMarketProvider):
    """记录批量 / 逐只各被调用了几次 —— 用来断言「不再逐只开连接」。"""

    def __init__(self, database: Database) -> None:
        super().__init__(database)
        self.bulk_calls = 0
        self.bulk_symbols = 0
        self.single_calls = 0

    async def fetch_market_metrics_many(self, symbols):  # type: ignore[no-untyped-def]
        self.bulk_calls += 1
        self.bulk_symbols = len(symbols)
        return await super().fetch_market_metrics_many(symbols)

    async def fetch_market_metrics(self, symbol: str):  # type: ignore[no-untyped-def]
        self.single_calls += 1
        return await super().fetch_market_metrics(symbol)


@pytest.fixture
def market_db(tmp_path: Path) -> Iterator[Database]:
    """临时库：沪深 + 北交所，行情与每日指标都带真实的涨跌幅。"""
    database = Database(tmp_path / "market.db")
    database.initialize()

    stocks: list[dict[str, object]] = []
    quotes: list[dict[str, object]] = []
    basics: list[dict[str, object]] = []

    def add(index: int, symbol: str, exchange: str, suffix: str) -> None:
        ts_code = f"{symbol}.{suffix}"
        stocks.append(
            {
                "ts_code": ts_code,
                "symbol": symbol,
                "name": f"测试{exchange}{index}",
                "exchange": exchange,
                "market": "CN",
                "list_status": "L",
            }
        )
        quotes.append(
            {
                "ts_code": ts_code,
                "trade_date": TRADE_DATE,
                "open": 10.0,
                "high": 11.0,
                "low": 9.5,
                "close": 10.5,
                "pre_close": 10.0,
                "pct_chg": _pct_chg(index),
                "volume": 1000.0,
            }
        )
        basics.append(
            {
                "ts_code": ts_code,
                "trade_date": TRADE_DATE,
                "turnover_rate": 1.0,
                "volume_ratio": 1.1,
            }
        )

    for index in range(SSE_COUNT):
        add(index, _sse_symbol(index), "SSE", "SH")
    for index in range(SZSE_COUNT):
        add(SSE_COUNT + index, _szse_symbol(index), "SZSE", "SZ")
    for index in range(BSE_COUNT):
        add(SSE_COUNT + SZSE_COUNT + index, _bse_symbol(index), "BSE", "BJ")

    with database.connect() as conn:
        StockTableRepository(conn).upsert(stocks)
        DailyQuoteRepository(conn).upsert(quotes)
        DailyBasicRepository(conn).upsert(basics)

    yield database
    database.close()


def _expected_matched() -> int:
    """按构造方式算出的期望命中数（沪深 5222 只里 `pct_chg > 3` 的只数）。"""
    total = 0
    for index in range(SSE_COUNT + SZSE_COUNT):
        if _pct_chg(index) > 3:
            total += 1
    return total


@pytest.fixture
def market_provider(market_db: Database) -> CountingMarketProvider:
    return CountingMarketProvider(market_db)


@pytest.fixture
def connect_calls(market_db: Database, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """记录 `Database.connect()` 被调了几次。

    用它代替「计时断言」：连接数与股票数是否解耦，是**确定性**的，
    而耗时受机器负载影响。旧实现每只标的各开一个连接，5222 只就是 5222 次。
    """
    original = market_db.connect
    calls: list[int] = []

    def counting():  # type: ignore[no-untyped-def]
        calls.append(1)
        return original()

    monkeypatch.setattr(market_db, "connect", counting)
    return calls


@pytest.fixture
def market_client(
    market_db: Database, market_provider: CountingMarketProvider
) -> Iterator[TestClient]:
    app = create_app(
        StockRepository(SqliteStockProvider(market_db)),
        SqliteQuoteProvider(market_db),
        None,
        None,
        market_provider,
    )
    with TestClient(app) as client:
        yield client


def _run_change_pct(client: TestClient, threshold: float) -> dict[str, object]:
    response = client.post(
        "/screening/run",
        json={
            "universe": "a_share",
            "logic": "and",
            "conditions": [{"field": "change_pct", "operator": ">", "value": threshold}],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


class TestFullMarketChangePct:
    def test_change_pct_above_three_is_really_evaluated(self, market_client: TestClient) -> None:
        """**核心回归**：`evaluated > 0`、`skipped != 5222`、命中数是真实计算结果。"""
        body = _run_change_pct(market_client, 3)

        assert body["universe_size"] == SSE_COUNT + SZSE_COUNT
        assert body["evaluated_count"] == SSE_COUNT + SZSE_COUNT
        assert body["skipped_count"] == 0
        assert body["data_unavailable_count"] == 0
        assert body["matched_count"] == _expected_matched()
        assert body["matched_count"] > 0

    def test_matched_symbols_really_above_threshold(self, market_client: TestClient) -> None:
        """逐只回算：入选标的的 `actual` 必须真的 > 3。"""
        body = _run_change_pct(market_client, 3)

        matched = body["matched_stocks"]
        assert isinstance(matched, list)
        assert len(matched) == body["returned_count"]
        for item in matched:
            condition = item["conditions"][0]
            assert condition["field"] == "change_pct"
            assert condition["actual"] > 3

    def test_threshold_above_every_value_matches_nothing(self, market_client: TestClient) -> None:
        """阈值抬到没人满足时：0 命中，但数据仍然是齐的（不是「数据不可用」）。"""
        body = _run_change_pct(market_client, 100)

        assert body["matched_count"] == 0
        assert body["evaluated_count"] == SSE_COUNT + SZSE_COUNT
        assert body["skipped_count"] == 0
        assert body["data_unavailable_count"] == 0

    def test_bse_is_not_part_of_the_universe(self, market_client: TestClient) -> None:
        """北交所不进股票池：既不在 `universe_size` 里，也不可能入选。"""
        body = _run_change_pct(market_client, -100)

        assert body["universe_size"] == SSE_COUNT + SZSE_COUNT
        assert body["evaluated_count"] == SSE_COUNT + SZSE_COUNT
        symbols = {item["symbol"] for item in body["matched_stocks"]}
        assert not any(symbol.startswith("920") for symbol in symbols)
        assert "不含北交所" in body["data_source"]["message"]

    def test_market_metrics_are_fetched_in_one_batch(
        self, market_client: TestClient, market_provider: CountingMarketProvider
    ) -> None:
        """**性能回归**：全池只调一次批量取数，不再逐只开连接。"""
        _run_change_pct(market_client, 3)

        assert market_provider.bulk_calls == 1
        assert market_provider.bulk_symbols == SSE_COUNT + SZSE_COUNT
        assert market_provider.single_calls == 0

    def test_full_market_screening_does_not_open_one_connection_per_stock(
        self, market_client: TestClient, connect_calls: list[int]
    ) -> None:
        """**性能回归（与股票数解耦）**：全市场筛选的连接数必须是常量级。

        旧实现每只标的各开一个连接（5222 次，实测 9.7s），
        而这正是 `/screening/run` 5 秒预算被打爆的直接原因（API 侧 503）。
        这里数连接次数而不是计时 —— 确定性、不受机器负载影响。
        """
        _run_change_pct(market_client, 3)

        assert len(connect_calls) <= 5, (
            f"全池只该开常数个连接，实际开了 {len(connect_calls)} 次"
            f"（股票数 {SSE_COUNT + SZSE_COUNT}）"
        )

    def test_counts_still_add_up(self, market_client: TestClient) -> None:
        """三段计数口径不变：evaluated + skipped + unavailable == universe_size。"""
        body = _run_change_pct(market_client, 3)

        assert (
            body["evaluated_count"] + body["skipped_count"] + body["data_unavailable_count"]
            == body["universe_size"]
        )

    def test_latest_trade_date_is_the_shared_one(self, market_client: TestClient) -> None:
        """三个字段来自同一个交易日：`trade_date` 就是构造时写的那天。"""
        body = _run_change_pct(market_client, -100)
        item = body["matched_stocks"][0]
        assert item["conditions"][0]["actual"] is not None
        # 日期本身不直接出现在响应里，用「所有标的都进了执行器」间接确认
        assert body["evaluated_count"] == SSE_COUNT + SZSE_COUNT


class TestStaleDailyBasicFallsBackToChangePctOnly:
    """`daily_basic` 落后一天时，只有涨跌幅可用 —— 换手率 / 量比保持缺失。"""

    @pytest.fixture
    def stale_db(self, tmp_path: Path) -> Iterator[Database]:
        database = Database(tmp_path / "stale.db")
        database.initialize()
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
            DailyBasicRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": "2026-09-23",  # 落后一天
                        "turnover_rate": 1.0,
                        "volume_ratio": 1.0,
                    }
                ]
            )
            DailyQuoteRepository(conn).upsert(
                [
                    {
                        "ts_code": "600519.SH",
                        "trade_date": TRADE_DATE,
                        "open": 100.0,
                        "high": 110.0,
                        "low": 95.0,
                        "close": 105.0,
                        "volume": 1000.0,
                        "pct_chg": 5.0,
                    }
                ]
            )
        yield database
        database.close()

    def test_turnover_needs_its_own_trading_day(self, stale_db: Database) -> None:
        market = SqliteMarketProvider(stale_db)
        metrics = run_async(market.fetch_market_metrics("600519"))

        assert metrics is not None
        assert metrics.trade_date == date(2026, 9, 24)
        assert metrics.change_pct == pytest.approx(5.0)
        assert metrics.turnover_rate is None
        assert metrics.volume_ratio is None
