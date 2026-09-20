"""日线行情接口测试。

覆盖：

- 正常返回（字段、排序、数据来源标注）
- `days` / `start_date` / `end_date` 三种时间窗语义，尤其是
  「给了日期区间就不再套用默认天数」——防止静默少给一段数据
- 参数校验、未知代码 404、区间非法 400
- 行情源不可用时 503，且**不回落到样本行情**
- 既有接口（搜索 / 详情）行为不变
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.datasource.base import DataSourceInfo
from app.datasource.local import LocalSeedProvider
from app.datasource.local_quotes import LOCAL_QUOTE_PROVIDER_NAME
from app.datasource.quote_provider import QuoteProvider
from app.domain.quote import DailyQuote
from app.main import SERVICE_PHASE, create_app
from app.repository import StockRepository
from tests.fakes import StubQuoteProvider


class RecordingQuoteProvider(QuoteProvider):
    """记录调用参数、返回空结果的行情源，用于验证时间窗语义。"""

    name = "recording-quotes"
    is_live = False

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        self.calls.append(
            {
                "symbol": symbol,
                "days": days,
                "start_date": start_date,
                "end_date": end_date,
            }
        )
        return []

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(provider=self.name, is_live=False, message="记录用行情源")


@contextmanager
def client_with(quote_provider: QuoteProvider) -> Iterator[TestClient]:
    app = create_app(StockRepository(LocalSeedProvider()), quote_provider)
    with TestClient(app) as test_client:
        yield test_client


class TestDailyEndpoint:
    """GET /stocks/{symbol}/daily"""

    def test_returns_quotes_with_source_info(self, quotes_client: TestClient) -> None:
        response = quotes_client.get("/stocks/600519/daily")
        assert response.status_code == 200

        body = response.json()
        assert body["symbol"] == "600519"
        assert body["ts_code"] == "600519.SH"
        assert body["name"] == "贵州茅台"
        assert body["count"] == len(body["items"]) == 30

        info = body["data_source"]
        assert info["provider"] == LOCAL_QUOTE_PROVIDER_NAME
        assert info["is_live"] is False
        assert "不是真实行情" in info["message"]

    def test_items_are_sorted_ascending_with_full_fields(self, quotes_client: TestClient) -> None:
        items = quotes_client.get("/stocks/600519/daily").json()["items"]

        dates = [item["trade_date"] for item in items]
        assert dates == sorted(dates)

        for item in items:
            assert set(item) == {
                "symbol",
                "trade_date",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
                "pre_close",
            }
            assert item["low"] <= item["open"] <= item["high"]
            assert item["low"] <= item["close"] <= item["high"]

    def test_is_live_is_not_repeated_on_every_record(self, quotes_client: TestClient) -> None:
        """数据来源只在 data_source 里说明一次，不写进每条行情。"""
        body = quotes_client.get("/stocks/600519/daily").json()

        assert all("is_live" not in item for item in body["items"])
        assert "is_live" in body["data_source"]

    def test_no_technical_indicators_leak_into_response(self, quotes_client: TestClient) -> None:
        """本阶段只有原始行情，任何技术指标字段出现都是越界。"""
        body = quotes_client.get("/stocks/600519/daily").json()

        for item in body["items"]:
            for forbidden in ("ma20", "ma60", "macd", "rsi", "kdj", "trend", "score"):
                assert forbidden not in item

    def test_days_limits_the_window(self, quotes_client: TestClient) -> None:
        body = quotes_client.get("/stocks/600519/daily", params={"days": 5}).json()

        assert body["count"] == 5
        assert body["items"][-1]["trade_date"] == "2026-09-18"

    def test_days_larger_than_available_returns_all(self, quotes_client: TestClient) -> None:
        body = quotes_client.get("/stocks/600519/daily", params={"days": 500}).json()
        assert body["count"] == 30

    def test_explicit_range(self, quotes_client: TestClient) -> None:
        body = quotes_client.get(
            "/stocks/600519/daily",
            params={"start_date": "2026-08-10", "end_date": "2026-08-12"},
        ).json()

        assert [item["trade_date"] for item in body["items"]] == [
            "2026-08-10",
            "2026-08-11",
            "2026-08-12",
        ]

    def test_suffixed_and_prefixed_symbols(self, quotes_client: TestClient) -> None:
        for symbol in ("600519.SH", "sh600519", "600519-SH"):
            response = quotes_client.get(f"/stocks/{symbol}/daily")
            assert response.status_code == 200, symbol
            assert response.json()["symbol"] == "600519"

    def test_stock_without_quotes_returns_empty(self, quotes_client: TestClient) -> None:
        """样本里有这只股票、但没有它的行情：如实返回空列表，而不是报错或填空数据。"""
        response = quotes_client.get("/stocks/600000/daily")
        assert response.status_code == 200

        body = response.json()
        assert body["count"] == 0
        assert body["items"] == []
        assert body["data_source"]["is_live"] is False

    def test_unknown_symbol_returns_404(self, quotes_client: TestClient) -> None:
        response = quotes_client.get("/stocks/999999/daily")
        assert response.status_code == 404

        body = response.json()
        assert body["error"] == "NOT_FOUND"
        assert "message" in body

    def test_wrong_exchange_suffix_returns_404(self, quotes_client: TestClient) -> None:
        assert quotes_client.get("/stocks/600519.SZ/daily").status_code == 404


class TestParameterValidation:
    """参数校验在分析服务侧完成（Node 代理只做同样的格式前置判断）。"""

    def test_days_out_of_range_rejected(self, quotes_client: TestClient) -> None:
        for days in (0, -1, 1001):
            response = quotes_client.get("/stocks/600519/daily", params={"days": days})
            assert response.status_code == 422, days
            assert response.json()["error"] == "VALIDATION_ERROR"

    def test_days_must_be_integer(self, quotes_client: TestClient) -> None:
        for days in ("abc", "1.5"):
            response = quotes_client.get("/stocks/600519/daily", params={"days": days})
            assert response.status_code == 422, days

    def test_invalid_date_format_rejected(self, quotes_client: TestClient) -> None:
        for params in (
            {"start_date": "20260810"},
            {"end_date": "2026/08/10"},
            {"start_date": "2026-13-01"},
        ):
            response = quotes_client.get("/stocks/600519/daily", params=params)
            assert response.status_code == 422, params

    def test_start_after_end_rejected(self, quotes_client: TestClient) -> None:
        response = quotes_client.get(
            "/stocks/600519/daily",
            params={"start_date": "2026-09-01", "end_date": "2026-08-01"},
        )
        assert response.status_code == 400

        body = response.json()
        assert body["error"] == "VALIDATION_ERROR"
        assert "不能晚于" in body["message"]


class TestWindowSemantics:
    """时间窗如何落到 Provider 参数上 —— 这里是「静默少给数据」的高发区。"""

    def test_no_params_uses_default_days(self) -> None:
        provider = RecordingQuoteProvider()
        with client_with(provider) as client:
            client.get("/stocks/600519/daily")

        assert provider.calls[0]["days"] == get_settings().quote_default_days
        assert provider.calls[0]["start_date"] is None

    def test_explicit_days_is_passed_through(self) -> None:
        provider = RecordingQuoteProvider()
        with client_with(provider) as client:
            client.get("/stocks/600519/daily", params={"days": 30})

        assert provider.calls[0]["days"] == 30

    @pytest.mark.parametrize(
        "params",
        [
            {"start_date": "2026-01-01"},
            {"end_date": "2026-09-18"},
            {"start_date": "2026-01-01", "end_date": "2026-09-18"},
        ],
    )
    def test_explicit_range_does_not_apply_default_days(self, params: dict[str, str]) -> None:
        """要了半年却因为默认 120 天被砍掉一段，是典型的静默错误。"""
        provider = RecordingQuoteProvider()
        with client_with(provider) as client:
            client.get("/stocks/600519/daily", params=params)

        assert provider.calls[0]["days"] is None

    def test_range_with_explicit_days_keeps_days(self) -> None:
        provider = RecordingQuoteProvider()
        with client_with(provider) as client:
            client.get(
                "/stocks/600519/daily",
                params={"start_date": "2026-01-01", "days": 3},
            )

        assert provider.calls[0]["days"] == 3

    def test_dates_are_parsed_into_date_objects(self) -> None:
        provider = RecordingQuoteProvider()
        with client_with(provider) as client:
            client.get(
                "/stocks/600519/daily",
                params={"start_date": "2026-01-01", "end_date": "2026-09-18"},
            )

        assert provider.calls[0]["start_date"] == date(2026, 1, 1)
        assert provider.calls[0]["end_date"] == date(2026, 9, 18)

    def test_provider_receives_bare_symbol(self) -> None:
        """Provider 收到的是标准 6 位代码，而不是带后缀的原始输入。"""
        provider = RecordingQuoteProvider()
        with client_with(provider) as client:
            client.get("/stocks/600519.SH/daily")

        assert provider.calls[0]["symbol"] == "600519"


class TestQuoteSourceFailures:
    """行情源异常时的行为 —— 绝不伪造行情。"""

    def test_unavailable_source_returns_503(self, broken_quotes_client: TestClient) -> None:
        response = broken_quotes_client.get("/stocks/600519/daily")
        assert response.status_code == 503

        body = response.json()
        assert body["error"] == "QUOTE_PROVIDER_REQUEST_FAILED"
        assert body["message"]
        # 不能退回样本行情
        assert "items" not in body

    def test_stock_data_unavailable_also_blocks_quotes(self, broken_client: TestClient) -> None:
        response = broken_client.get("/stocks/600519/daily")
        assert response.status_code == 503
        assert response.json()["error"] == "STOCK_DATA_UNAVAILABLE"

    def test_quote_failure_does_not_affect_search(self, broken_quotes_client: TestClient) -> None:
        assert broken_quotes_client.get("/stocks/search", params={"q": "茅台"}).status_code == 200

    def test_live_source_is_reported_as_live(self) -> None:
        """真实行情源成功时 is_live 必须透出为 true（这里用桩模拟真实源）。"""
        quotes = [
            DailyQuote(
                symbol="600519",
                trade_date=date(2026, 9, 18),
                open=10.0,
                high=11.0,
                low=9.5,
                close=10.5,
                volume=100.0,
            )
        ]
        provider = StubQuoteProvider(quotes, name="live-quotes", is_live=True)

        with client_with(provider) as client:
            body = client.get("/stocks/600519/daily").json()

        assert body["data_source"]["is_live"] is True
        assert body["count"] == 1
        assert body["items"][0]["amount"] is None


class TestExistingEndpointsUnchanged:
    """确认既有接口没有被破坏。"""

    def test_search_still_works(self, quotes_client: TestClient) -> None:
        body = quotes_client.get("/stocks/search", params={"q": "茅台"}).json()
        assert body["items"][0]["name"] == "贵州茅台"

    def test_search_summary_has_no_listed_date(self, quotes_client: TestClient) -> None:
        """上市日期只进详情，不进搜索摘要 —— 搜索响应契约保持不变。"""
        item = quotes_client.get("/stocks/search", params={"q": "茅台"}).json()["items"][0]
        assert "listed_date" not in item

    def test_detail_exposes_listed_date(self, quotes_client: TestClient) -> None:
        item = quotes_client.get("/stocks/600519").json()["item"]
        assert item["listed_date"] == "2001-08-27"

    def test_detail_listed_date_is_null_when_absent(self, quotes_client: TestClient) -> None:
        """样本里未提供上市日期的标的返回 null，而不是编一个日期。"""
        item = quotes_client.get("/stocks/600000").json()["item"]
        assert item["listed_date"] is None

    def test_detail_route_not_shadowed_by_daily(self, quotes_client: TestClient) -> None:
        body = quotes_client.get("/stocks/600519").json()
        assert "item" in body
        assert "items" not in body

    def test_root_advertises_daily_endpoint(self, quotes_client: TestClient) -> None:
        body = quotes_client.get("/").json()
        assert "/stocks/{symbol}/daily" in body["endpoints"]
        # 与常量比较，不硬编码阶段字符串 —— 阶段推进会改变它的值
        assert body["phase"] == SERVICE_PHASE

    def test_health_unaffected(self, quotes_client: TestClient) -> None:
        assert quotes_client.get("/health").status_code == 200
