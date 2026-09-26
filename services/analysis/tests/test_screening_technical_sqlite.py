"""技术筛选在**真实 SQLite 数据源**上跑通，且行情只取一次（端到端）。

钉住两件事：

1. **行情序列一次取回全池**：本地 SQLite 的瓶颈是「每只标的各开一个连接」
   （实测沪深 5222 只：逐只 16.6s，一个连接 1.0s），不是查询本身。
   `/screening/run` 的 5 秒超时首先被这条路径打爆（实测 22.75s → API 503）。
2. **批量化不改变任何结果**：`evaluated / skipped / unavailable` 三段计数口径、
   指标数值、入选判定都与逐只调用一致 —— 这里用「独立算一遍 MA20」来钉。

数据库是 `tmp_path` 下临时构造的，不碰生产库。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.datasource.sqlite import SqliteQuoteProvider, SqliteStockProvider
from app.domain.quote import DailyQuote
from app.main import create_app
from app.repository import StockRepository
from app.storage import DailyQuoteRepository, Database, StockTableRepository

#: 股票数：够大以覆盖「批量 vs 逐只」的差异，又不至于让测试变慢。
STOCK_COUNT = 200

#: 每只标的的交易日数（= `screening_quote_days` 默认值）。
BAR_COUNT = 120

#: 最后一个交易日。
LAST_TRADE_DATE = date(2026, 9, 24)


def _trade_dates(count: int) -> list[str]:
    """从 `LAST_TRADE_DATE` 往回取 `count` 个工作日，升序返回。"""
    days: list[str] = []
    cursor = LAST_TRADE_DATE
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor.isoformat())
        cursor -= timedelta(days=1)
    return list(reversed(days))


def _symbol(index: int) -> str:
    return f"{600000 + index:06d}"


def _close(index: int, day: int) -> float:
    """严格递增的收盘价 —— 每只标的的 MA20 都必然 > 0。"""
    return round(10.0 + index * 0.01 + day * 0.01, 4)


class CountingQuoteProvider(SqliteQuoteProvider):
    """记录批量 / 逐只各被调用了几次。"""

    def __init__(self, database: Database) -> None:
        super().__init__(database)
        self.bulk_calls = 0
        self.bulk_symbols = 0
        self.single_calls = 0

    async def fetch_daily_quotes_many(
        self,
        symbols: Sequence[str],
        **kwargs: object,
    ) -> dict[str, list[DailyQuote]]:
        self.bulk_calls += 1
        self.bulk_symbols = len(symbols)
        return await super().fetch_daily_quotes_many(symbols, **kwargs)  # type: ignore[arg-type]

    async def fetch_daily_quotes(self, symbol: str, **kwargs: object) -> list[DailyQuote]:
        self.single_calls += 1
        return await super().fetch_daily_quotes(symbol, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def tech_db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "tech.db")
    database.initialize()

    dates = _trade_dates(BAR_COUNT)
    stocks: list[dict[str, object]] = []
    quotes: list[dict[str, object]] = []

    for index in range(STOCK_COUNT):
        symbol = _symbol(index)
        ts_code = f"{symbol}.SH"
        stocks.append(
            {
                "ts_code": ts_code,
                "symbol": symbol,
                "name": f"技术测试{index}",
                "exchange": "SSE",
                "market": "CN",
                "list_status": "L",
            }
        )
        for day, trade_date in enumerate(dates):
            close = _close(index, day)
            quotes.append(
                {
                    "ts_code": ts_code,
                    "trade_date": trade_date,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000.0,
                }
            )

    with database.connect() as conn:
        StockTableRepository(conn).upsert(stocks)
        DailyQuoteRepository(conn).upsert(quotes)

    yield database
    database.close()


@pytest.fixture
def tech_provider(tech_db: Database) -> CountingQuoteProvider:
    return CountingQuoteProvider(tech_db)


@pytest.fixture
def connect_calls(tech_db: Database, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """记录 `Database.connect()` 被调了几次（确定性地钉住「与股票数解耦」）。"""
    original = tech_db.connect
    calls: list[int] = []

    def counting():  # type: ignore[no-untyped-def]
        calls.append(1)
        return original()

    monkeypatch.setattr(tech_db, "connect", counting)
    return calls


@pytest.fixture
def tech_client(tech_db: Database, tech_provider: CountingQuoteProvider) -> Iterator[TestClient]:
    app = create_app(StockRepository(SqliteStockProvider(tech_db)), tech_provider)
    with TestClient(app) as client:
        yield client


def _run(client: TestClient, field: str, operator: str, value: float, limit: int = 5) -> dict:
    response = client.post(
        "/screening/run",
        json={
            "universe": "a_share",
            "logic": "and",
            "limit": limit,
            "conditions": [{"field": field, "operator": operator, "value": value}],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _expected_ma20(index: int) -> float:
    return sum(_close(index, day) for day in range(BAR_COUNT - 20, BAR_COUNT)) / 20


class TestTechnicalScreeningOnSqlite:
    def test_quotes_are_fetched_in_one_batch(
        self, tech_client: TestClient, tech_provider: CountingQuoteProvider
    ) -> None:
        """**性能回归**：全池只调一次批量取行情，不再逐只开连接。"""
        _run(tech_client, "ma20", ">", 0)

        assert tech_provider.bulk_calls == 1
        assert tech_provider.bulk_symbols == STOCK_COUNT
        assert tech_provider.single_calls == 0

    def test_full_market_screening_does_not_open_one_connection_per_stock(
        self, tech_client: TestClient, connect_calls: list[int]
    ) -> None:
        """**性能回归（与股票数解耦）**：技术筛选的连接数必须是常量级。

        旧实现每只标的各开一个连接（实测沪深 5222 只：16.6s），
        这是 `/screening/run` 5 秒预算被打爆的直接原因。
        """
        _run(tech_client, "ma20", ">", 0)

        assert len(connect_calls) <= 5, (
            f"全池只该开常数个连接，实际开了 {len(connect_calls)} 次（股票数 {STOCK_COUNT}）"
        )

    def test_every_stock_is_really_evaluated(self, tech_client: TestClient) -> None:
        """`ma20 > 0` 在递增序列上必然全部满足：全池进执行器、全部命中。"""
        body = _run(tech_client, "ma20", ">", 0)

        assert body["universe_size"] == STOCK_COUNT
        assert body["evaluated_count"] == STOCK_COUNT
        assert body["skipped_count"] == 0
        assert body["data_unavailable_count"] == 0
        assert body["matched_count"] == STOCK_COUNT

    def test_ma20_value_equals_an_independent_recomputation(self, tech_client: TestClient) -> None:
        """指标数值必须与「自己用收盘价算一遍」完全一致 —— 批量没换掉数据。"""
        body = _run(tech_client, "ma20", ">", 0, limit=1)

        item = body["matched_stocks"][0]
        index = int(item["symbol"]) - 600000
        assert item["conditions"][0]["field"] == "ma20"
        assert item["conditions"][0]["actual"] == pytest.approx(_expected_ma20(index), rel=1e-9)

    def test_threshold_above_every_value_matches_nothing(self, tech_client: TestClient) -> None:
        """阈值抬到没人满足：0 命中，但数据仍然齐（不是「数据不可用」）。"""
        body = _run(tech_client, "ma20", ">", 1e9)

        assert body["matched_count"] == 0
        assert body["evaluated_count"] == STOCK_COUNT
        assert body["skipped_count"] == 0

    def test_counts_still_add_up(self, tech_client: TestClient) -> None:
        body = _run(tech_client, "ma20", ">", 0)

        assert (
            body["evaluated_count"] + body["skipped_count"] + body["data_unavailable_count"]
            == body["universe_size"]
        )

    def test_latest_bar_is_the_last_seeded_day(self, tech_client: TestClient) -> None:
        """指标用的是最新交易日那一根 —— `ma20` 只可能由最后 20 根算出。"""
        body = _run(tech_client, "ma20", ">", 0, limit=1)
        item = body["matched_stocks"][0]
        index = int(item["symbol"]) - 600000

        # 若误用更早的窗口，均值会明显偏小
        assert item["conditions"][0]["actual"] > _expected_ma20(index) - 1e-6
        assert item["conditions"][0]["actual"] == pytest.approx(_expected_ma20(index), rel=1e-9)
