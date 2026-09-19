"""Tushare 数据源测试（用 httpx MockTransport，不发起真实网络请求）。

Phase 1 时这条路径完全没被覆盖 —— 它需要联网，所以只测到了「未配置 Token」。
但真实数据源一旦接入，最先出问题的就是这里：HTTP 错误、限流、Token 失效、
返回结构变动。这些都必须有测试兜住。
"""

from __future__ import annotations

import httpx
import pytest

from app.datasource.base import ProviderNotConfiguredError, ProviderRequestError
from app.datasource.tushare import TUSHARE_ENDPOINT, TushareProvider
from app.domain.stock import Exchange
from tests.helpers import run_async


def provider_with(
    handler: httpx.MockTransportHandler, token: str = "dummy-token"
) -> TushareProvider:
    return TushareProvider(token, transport=httpx.MockTransport(handler))


def json_ok(body: dict) -> httpx.MockTransportHandler:
    return lambda _request: httpx.Response(200, json=body)


def empty_basic_body(items: list[list[object]] | None = None) -> dict:
    from tests.fakes import TUSHARE_STOCK_BASIC_BODY

    data = dict(TUSHARE_STOCK_BASIC_BODY["data"])  # type: ignore[arg-type]
    if items is not None:
        data["items"] = items
    return {"code": 0, "msg": None, "data": data}


class TestRequestShape:
    """请求本身的正确性。"""

    def test_posts_to_official_endpoint_with_token(self) -> None:
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["payload"] = request.read().decode()
            return httpx.Response(200, json=empty_basic_body())

        run_async(provider_with(handler).fetch_stocks())

        assert captured["url"] == TUSHARE_ENDPOINT
        payload = captured["payload"]
        assert "stock_basic" in payload
        assert "dummy-token" in payload
        # 只取基础信息字段，不拉无关数据
        assert "fullname" in payload
        assert "list_status" in payload

    def test_empty_items_returns_empty_list(self) -> None:
        stocks = run_async(provider_with(json_ok(empty_basic_body(items=[]))).fetch_stocks())
        assert stocks == []


class TestSuccessPath:
    """正常返回。"""

    def test_parses_rows(self) -> None:
        from tests.fakes import TUSHARE_STOCK_BASIC_BODY

        provider = provider_with(json_ok(TUSHARE_STOCK_BASIC_BODY))
        stocks = run_async(provider.fetch_stocks())

        by_symbol = {stock.symbol: stock for stock in stocks}
        assert by_symbol["600519"].exchange is Exchange.SSE
        assert by_symbol["600519"].name == "贵州茅台"

    def test_marks_authenticated_after_success(self) -> None:
        provider = provider_with(json_ok(empty_basic_body()))
        assert provider.describe().is_live is False

        run_async(provider.fetch_stocks())

        info = provider.describe()
        assert info.is_live is True
        assert "已连接" in info.message


class TestFailurePaths:
    """异常返回 —— 真实数据源最常出问题的地方。"""

    def test_http_error_status(self) -> None:
        provider = provider_with(lambda _r: httpx.Response(500, text="boom"))

        with pytest.raises(ProviderRequestError, match="Tushare 请求失败"):
            run_async(provider.fetch_stocks())
        assert provider.describe().is_live is False

    def test_connection_error(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        with pytest.raises(ProviderRequestError, match="Tushare 请求失败"):
            run_async(provider_with(handler).fetch_stocks())

    def test_non_json_body(self) -> None:
        provider = provider_with(lambda _r: httpx.Response(200, text="<html>502</html>"))

        with pytest.raises(ProviderRequestError, match="不是合法 JSON"):
            run_async(provider.fetch_stocks())

    def test_business_error_code(self) -> None:
        """Token 失效 / 权限不足走的是业务错误码，而不是 HTTP 状态码。"""
        provider = provider_with(json_ok({"code": 40101, "msg": "您上传Token！", "data": None}))

        with pytest.raises(ProviderRequestError, match="40101"):
            run_async(provider.fetch_stocks())

        # 失败原因要能被 describe() 报出来，供降级提示使用
        assert "40101" in provider.describe().message

    def test_missing_data_key(self) -> None:
        provider = provider_with(json_ok({"code": 0, "msg": None}))

        with pytest.raises(ProviderRequestError, match="缺少 data"):
            run_async(provider.fetch_stocks())

    def test_missing_fields_or_items(self) -> None:
        provider = provider_with(json_ok({"code": 0, "data": {"fields": []}}))
        with pytest.raises(ProviderRequestError, match="缺少 fields / items"):
            run_async(provider.fetch_stocks())

    def test_top_level_not_object(self) -> None:
        provider = provider_with(lambda _r: httpx.Response(200, json=[1, 2, 3]))
        with pytest.raises(ProviderRequestError, match="顶层不是对象"):
            run_async(provider.fetch_stocks())

    def test_not_configured_short_circuits(self) -> None:
        """没有 Token 时不应该发起任何请求。"""

        def handler(_request: httpx.Request) -> httpx.Response:
            raise AssertionError("未配置 Token 时不应发起请求")

        with pytest.raises(ProviderNotConfiguredError):
            run_async(TushareProvider("", transport=httpx.MockTransport(handler)).fetch_stocks())


class TestRowTolerance:
    """单行数据异常不应让整批装载失败。"""

    def test_unknown_exchange_row_is_skipped(self) -> None:
        items = [
            [
                "600519.SH",
                "600519",
                "贵州茅台",
                "贵州茅台酒股份有限公司",
                "gzmt",
                "SSE",
                "主板",
                "CNY",
                "L",
            ],
            ["999999.XX", "999999", "未知标的", None, None, "UNKNOWN", "其他", "CNY", "L"],
        ]
        stocks = run_async(provider_with(json_ok(empty_basic_body(items=items))).fetch_stocks())

        assert [stock.symbol for stock in stocks] == ["600519"]

    def test_row_missing_symbol_or_name_is_skipped(self) -> None:
        items = [
            ["600519.SH", "", "贵州茅台", None, "gzmt", "SSE", "主板", "CNY", "L"],
            ["600520.SH", "600520", "", None, None, "SSE", "主板", "CNY", "L"],
        ]
        assert run_async(provider_with(json_ok(empty_basic_body(items=items))).fetch_stocks()) == []

    def test_non_list_row_is_skipped(self) -> None:
        items: list[object] = ["not-a-row"]  # type: ignore[list-item]
        stocks = run_async(
            provider_with(json_ok(empty_basic_body(items=items))).fetch_stocks()  # type: ignore[arg-type]
        )
        assert stocks == []

    def test_row_shorter_than_fields_does_not_crash(self) -> None:
        """字段与数据长度不一致时不该抛异常。"""
        items = [["600519.SH", "600519"]]
        stocks = run_async(provider_with(json_ok(empty_basic_body(items=items))).fetch_stocks())
        # symbol/name 都缺，按跳过处理
        assert stocks == []
