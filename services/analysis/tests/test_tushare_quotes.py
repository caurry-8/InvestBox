"""Tushare 日线行情数据源测试（用 httpx MockTransport，不发起真实网络请求）。

行情是最容易「悄悄用假数据糊过去」的地方，因此这里的重点不是成功路径，
而是**失败路径**：未配置 Token、HTTP 错误、网络错误、非 JSON、业务错误码、
返回结构异常、单行数据损坏。每一条都必须明确报错，绝不能返回编造的行情。
"""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from app.datasource.quote_provider import (
    QuoteProviderNotConfiguredError,
    QuoteRequestError,
)
from app.datasource.tushare import TUSHARE_ENDPOINT
from app.datasource.tushare_quotes import DAILY_FIELDS, TushareDailyQuoteProvider
from tests.helpers import run_async

#: Tushare `daily` 的字段顺序，与 DAILY_FIELDS 对应
FIELDS: list[str] = DAILY_FIELDS.split(",")


def row(
    trade_date: str = "20260918",
    *,
    ts_code: str = "600519.SH",
    open_: object = 10.0,
    high: object = 11.0,
    low: object = 9.5,
    close: object = 10.5,
    pre_close: object = 10.0,
    vol: object = 1000.0,
    amount: object = 10000.0,
) -> list[object]:
    """按 Tushare 的「字段顺序 + 行数组」结构造一行数据。"""
    return [ts_code, trade_date, open_, high, low, close, pre_close, vol, amount]


def body(rows: list[object]) -> dict[str, object]:
    return {"code": 0, "msg": None, "data": {"fields": list(FIELDS), "items": rows}}


def provider_with(
    handler: httpx.MockTransportHandler, token: str = "dummy-token"
) -> TushareDailyQuoteProvider:
    return TushareDailyQuoteProvider(token, transport=httpx.MockTransport(handler))


def json_ok(payload: dict) -> httpx.MockTransportHandler:
    return lambda _request: httpx.Response(200, json=payload)


def recording_provider() -> tuple[TushareDailyQuoteProvider, list[dict]]:
    """返回一个记录请求体的 provider，以及承载记录结果的列表。"""
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.read().decode()))
        return httpx.Response(200, json=body([]))

    return provider_with(handler), payloads


class TestRequestShape:
    """请求本身的正确性。"""

    def test_posts_daily_with_token_and_ts_code(self) -> None:
        provider, payloads = recording_provider()

        run_async(provider.fetch_daily_quotes("600519"))

        payload = payloads[0]
        assert payload["api_name"] == "daily"
        assert payload["token"] == "dummy-token"
        # 不带后缀的代码必须被补全成 ts_code，否则 Tushare 查不到
        assert payload["params"]["ts_code"] == "600519.SH"
        # 只取日线行情字段
        assert "vol" in payload["fields"]
        assert "amount" in payload["fields"]

    def test_posts_to_official_endpoint(self) -> None:
        captured: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            return httpx.Response(200, json=body([]))

        run_async(provider_with(handler).fetch_daily_quotes("600519"))

        assert captured["url"] == TUSHARE_ENDPOINT

    def test_suffixed_and_prefixed_symbols_resolve(self) -> None:
        provider, payloads = recording_provider()

        for symbol in ("600519", "600519.SH", "sh600519"):
            run_async(provider.fetch_daily_quotes(symbol))

        assert [payload["params"]["ts_code"] for payload in payloads] == [
            "600519.SH",
            "600519.SH",
            "600519.SH",
        ]

    def test_days_window_is_translated_to_start_date(self) -> None:
        """只给 days 时要换成 Tushare 的 start_date（YYYYMMDD）。"""
        provider, payloads = recording_provider()

        # 固定 end_date，让推算结果可断言（5 个交易日 → 往前 5*2+10 = 20 个自然日）
        run_async(provider.fetch_daily_quotes("600519", days=5, end_date=date(2026, 9, 18)))

        assert payloads[0]["params"]["start_date"] == "20260829"
        assert payloads[0]["params"]["end_date"] == "20260918"

    def test_explicit_range_is_passed_through(self) -> None:
        provider, payloads = recording_provider()

        run_async(
            provider.fetch_daily_quotes(
                "600519",
                start_date=date(2026, 8, 1),
                end_date=date(2026, 8, 31),
            )
        )

        assert payloads[0]["params"]["start_date"] == "20260801"
        assert payloads[0]["params"]["end_date"] == "20260831"

    def test_no_days_no_range_sends_no_date_filter(self) -> None:
        provider, payloads = recording_provider()

        run_async(provider.fetch_daily_quotes("600519"))

        assert "start_date" not in payloads[0]["params"]
        assert "end_date" not in payloads[0]["params"]


class TestSuccessPath:
    """正常返回。"""

    def test_parses_rows_sorted_ascending(self) -> None:
        # 故意乱序，验证返回结果一定按交易日升序
        rows = [row("20260918"), row("20260916"), row("20260917")]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert [item.trade_date for item in quotes] == [
            date(2026, 9, 16),
            date(2026, 9, 17),
            date(2026, 9, 18),
        ]
        first = quotes[0]
        assert first.symbol == "600519"  # 不带后缀
        assert first.open == 10.0
        assert first.high == 11.0
        assert first.low == 9.5
        assert first.close == 10.5
        assert first.pre_close == 10.0
        assert first.volume == 1000.0
        assert first.amount == 10000.0

    def test_days_keeps_only_most_recent(self) -> None:
        rows = [row(f"2026091{day}") for day in (5, 6, 7, 8)]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519", days=2))

        assert [item.trade_date for item in quotes] == [
            date(2026, 9, 17),
            date(2026, 9, 18),
        ]

    def test_missing_optional_fields_become_none(self) -> None:
        """amount / pre_close 缺失时不编造，直接为 None。"""
        rows = [row(pre_close=None, amount=None)]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert quotes[0].pre_close is None
        assert quotes[0].amount is None

    def test_empty_items_returns_empty_list(self) -> None:
        quotes = run_async(provider_with(json_ok(body([]))).fetch_daily_quotes("600519"))
        assert quotes == []

    def test_marks_authenticated_after_success(self) -> None:
        provider = provider_with(json_ok(body([])))
        assert provider.describe().is_live is False

        run_async(provider.fetch_daily_quotes("600519"))

        info = provider.describe()
        assert info.is_live is True
        assert info.provider == "tushare-daily"
        assert "已连接" in info.message


class TestFailurePaths:
    """异常返回 —— 真实行情源最常出问题的地方。"""

    def test_http_error_status(self) -> None:
        provider = provider_with(lambda _r: httpx.Response(500, text="boom"))

        with pytest.raises(QuoteRequestError, match="Tushare 请求失败"):
            run_async(provider.fetch_daily_quotes("600519"))
        assert provider.describe().is_live is False

    def test_connection_error(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        with pytest.raises(QuoteRequestError, match="Tushare 请求失败"):
            run_async(provider_with(handler).fetch_daily_quotes("600519"))

    def test_timeout_is_reported_as_request_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out")

        with pytest.raises(QuoteRequestError, match="Tushare 请求失败"):
            run_async(provider_with(handler).fetch_daily_quotes("600519"))

    def test_non_json_body(self) -> None:
        provider = provider_with(lambda _r: httpx.Response(200, text="<html>502</html>"))

        with pytest.raises(QuoteRequestError, match="不是合法 JSON"):
            run_async(provider.fetch_daily_quotes("600519"))

    def test_business_error_code(self) -> None:
        """Token 失效 / 权限不足 / 限流走的是业务错误码，而不是 HTTP 状态码。"""
        provider = provider_with(
            json_ok({"code": 40101, "msg": "您没有访问该接口的权限", "data": None})
        )

        with pytest.raises(QuoteRequestError, match="40101"):
            run_async(provider.fetch_daily_quotes("600519"))

        # 失败原因要能被 describe() 报出来
        assert "40101" in provider.describe().message
        assert provider.describe().is_live is False

    def test_top_level_not_object(self) -> None:
        provider = provider_with(lambda _r: httpx.Response(200, json=[1, 2, 3]))

        with pytest.raises(QuoteRequestError, match="顶层不是对象"):
            run_async(provider.fetch_daily_quotes("600519"))

    def test_missing_data_key(self) -> None:
        provider = provider_with(json_ok({"code": 0, "msg": None}))

        with pytest.raises(QuoteRequestError, match="缺少 data"):
            run_async(provider.fetch_daily_quotes("600519"))

    def test_missing_fields_or_items(self) -> None:
        provider = provider_with(json_ok({"code": 0, "data": {"fields": []}}))

        with pytest.raises(QuoteRequestError, match="缺少 fields / items"):
            run_async(provider.fetch_daily_quotes("600519"))

    def test_not_configured_short_circuits_without_request(self) -> None:
        """没有 Token 时不应该发起任何请求，也不能退回样本行情。"""

        def handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("未配置 Token 时不应发起请求")

        provider = TushareDailyQuoteProvider("", transport=httpx.MockTransport(handler))
        assert provider.is_configured is False

        with pytest.raises(QuoteProviderNotConfiguredError):
            run_async(provider.fetch_daily_quotes("600519"))

        info = provider.describe()
        assert info.is_live is False
        assert "未配置" in info.message

    def test_unrecognized_symbol_raises_before_request(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("代码无法解析时不应发起请求")

        with pytest.raises(QuoteRequestError, match="无法识别"):
            run_async(provider_with(handler).fetch_daily_quotes("茅台"))


class TestRowTolerance:
    """单行数据异常不应让整批行情失败，但全部异常必须报错。"""

    def test_short_row_is_skipped(self) -> None:
        rows = [row("20260917"), ["600519.SH", "20260918", 10.0, 11.0]]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert [item.trade_date.day for item in quotes] == [17]

    def test_non_numeric_price_is_skipped(self) -> None:
        rows = [row("20260917"), row("20260918", close="--")]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert [item.trade_date.day for item in quotes] == [17]

    def test_inconsistent_ohlc_is_skipped(self) -> None:
        """收盘价高于最高价，属于坏数据，不能进入后续计算。"""
        rows = [row("20260917"), row("20260918", high=10.0, close=12.0)]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert [item.trade_date.day for item in quotes] == [17]

    def test_invalid_trade_date_is_skipped(self) -> None:
        rows = [row("20260917"), row("2026-09-18")]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert [item.trade_date.day for item in quotes] == [17]

    def test_negative_volume_is_skipped(self) -> None:
        rows = [row("20260917"), row("20260918", vol=-5.0)]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert [item.trade_date.day for item in quotes] == [17]

    def test_non_list_row_is_skipped(self) -> None:
        rows: list[object] = [row("20260917"), "not-a-row"]
        quotes = run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))

        assert [item.trade_date.day for item in quotes] == [17]

    def test_all_rows_unparsable_raises(self) -> None:
        """有数据行却一行都用不了，说明返回结构与预期不符 —— 不能当成「没有行情」。"""
        rows = [["600519.SH", "坏日期", "x", "y", "z", "w", None, None, None]]

        with pytest.raises(QuoteRequestError, match="全部无法解析"):
            run_async(provider_with(json_ok(body(rows))).fetch_daily_quotes("600519"))
