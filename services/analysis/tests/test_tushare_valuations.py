"""Tushare 估值数据源测试（用 httpx MockTransport，不发起真实网络请求）。

估值数据有两个「看起来很正常、错了很难发现」的坑：

1. **PE 缺失时不能填 `0`** —— 亏损公司的 PE 不可用是正常情况，
   把 None 写成 0 会让 `pe < 30` 把所有亏损公司错误塞进候选名单。
2. **market_cap 单位是万元，不是元也不是亿元** —— 必须 `×1e4` 换算到
   内部单位（人民币元），否则所有市值都会偏小四个数量级。

测试同时覆盖：

- 失败路径（未配置 Token、HTTP 错误、JSON 错误、业务错误码、返回结构异常）
- 正常路径（字段映射、最新交易日选择、单位换算、缺失字段处理）
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date

import httpx
import pytest

from app.datasource.tushare import TUSHARE_ENDPOINT
from app.datasource.tushare_valuations import (
    DAILY_BASIC_API_NAME,
    DAILY_BASIC_FIELDS,
    TushareValuationProvider,
)
from app.datasource.valuation_provider import (
    ValuationProviderNotConfiguredError,
    ValuationRequestError,
)
from tests.helpers import run_async

DAILY_BASIC: list[str] = DAILY_BASIC_FIELDS.split(",")


# ------------------------------------------------------------------ 造数据


def daily_basic_row(
    trade_date: str = "20260919",
    *,
    ts_code: str = "600519.SH",
    pe_ttm: object = 24.5,
    pb: object = 8.1,
    dv_ratio: object = 1.6,
    total_mv: object = 2200.0,  # 万元
) -> list[object]:
    """按 `daily_basic` 的字段顺序造一行。`total_mv` 单位是**万元**。"""
    return [ts_code, trade_date, pe_ttm, pb, dv_ratio, total_mv]


def api_body(fields: list[str], rows: list[object]) -> dict[str, object]:
    return {"code": 0, "msg": None, "data": {"fields": list(fields), "items": rows}}


def responses(
    rows: list[object] | None = None,
) -> dict[str, dict[str, object]]:
    """`daily_basic` 的默认返回：不传就是「该接口没有任何数据」。"""
    return {DAILY_BASIC_API_NAME: api_body(DAILY_BASIC, rows or [])}


def provider_with(
    payloads: dict[str, dict[str, object]] | Callable[[str], dict[str, object]],
    *,
    token: str = "dummy-token",
    capture: list[dict] | None = None,
) -> TushareValuationProvider:
    """按 `api_name` 分发的 MockTransport 估值源。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode())
        if capture is not None:
            capture.append(payload)
        api_name = str(payload["api_name"])
        body = payloads(api_name) if callable(payloads) else payloads[api_name]
        return httpx.Response(200, json=body)

    return TushareValuationProvider(token, transport=httpx.MockTransport(handler))


def json_ok(body: dict[str, object]) -> Callable[[str], dict[str, object]]:
    return lambda _api_name: body


def fetch(
    payloads: dict[str, dict[str, object]] | Callable[[str], dict[str, object]],
    symbol: str = "600519",
):
    return run_async(provider_with(payloads).fetch_valuations(symbol))


# ------------------------------------------------------------------ 请求


class TestRequestShape:
    def test_calls_daily_basic_with_token_and_ts_code(self) -> None:
        capture: list[dict] = []
        provider = provider_with(responses(), capture=capture)

        run_async(provider.fetch_valuations("600519"))

        assert len(capture) == 1
        payload = capture[0]
        assert payload["api_name"] == DAILY_BASIC_API_NAME
        assert payload["token"] == "dummy-token"
        # 不带后缀的代码必须补全成 ts_code，否则 Tushare 查不到
        assert payload["params"]["ts_code"] == "600519.SH"

    def test_requests_only_the_fields_it_needs(self) -> None:
        capture: list[dict] = []
        provider = provider_with(responses(), capture=capture)

        run_async(provider.fetch_valuations("600519"))

        requested = capture[0]["fields"].split(",")
        assert "pe_ttm" in requested
        assert "pb" in requested
        assert "dv_ratio" in requested
        assert "total_mv" in requested

    def test_does_not_filter_by_trade_date(self) -> None:
        """刻意不传 trade_date：取数逻辑由本模块自己负责（在内存里取最新一日）。"""
        capture: list[dict] = []
        provider = provider_with(responses(), capture=capture)

        run_async(provider.fetch_valuations("600519"))

        assert capture[0]["params"] == {"ts_code": "600519.SH"}

    def test_posts_to_official_endpoint(self) -> None:
        captured: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            return httpx.Response(200, json=api_body(DAILY_BASIC, []))

        provider = TushareValuationProvider("dummy-token", transport=httpx.MockTransport(handler))
        run_async(provider.fetch_valuations("600519"))

        assert captured["url"] == TUSHARE_ENDPOINT


# ------------------------------------------------------------------ 正常路径


class TestSuccessfulParse:
    def test_maps_all_four_fields(self) -> None:
        metrics = fetch(responses(rows=[daily_basic_row()]))

        assert metrics is not None
        assert metrics.symbol == "600519"
        assert metrics.pe == 24.5
        assert metrics.pb == 8.1
        assert metrics.dividend_yield == 1.6
        # total_mv 在原始数据里是 2200 万元 → 内部必须是 2.2e7 元（×1e4）
        assert metrics.market_cap == pytest.approx(2.2e7)
        assert metrics.as_of_date == date(2026, 9, 19)
        assert metrics.available_fields() == {"pe", "pb", "dividend_yield", "market_cap"}

    def test_picks_latest_trade_date(self) -> None:
        """Tushare 默认按日期倒序；本模块要在内存里取最大日期那一条。"""
        rows = [
            daily_basic_row("20260917"),
            daily_basic_row("20260919"),
            daily_basic_row("20260918"),
        ]

        metrics = fetch(responses(rows=rows))

        assert metrics is not None
        assert metrics.as_of_date == date(2026, 9, 19)

    def test_negative_pe_is_kept(self) -> None:
        """亏损公司 PE 可能为负 —— 不能被映射成 0 或 None。"""
        metrics = fetch(responses(rows=[daily_basic_row(pe_ttm=-12.3)]))

        assert metrics is not None
        assert metrics.pe == -12.3

    def test_zero_pe_is_kept(self) -> None:
        """显式的 0 是有效值，不能因为 falsy 被丢失。"""
        metrics = fetch(responses(rows=[daily_basic_row(pe_ttm=0.0)]))

        assert metrics is not None
        assert metrics.pe == 0.0
        assert "pe" in metrics.available_fields()

    def test_pe_unavailable_becomes_none(self) -> None:
        """亏损 / 新股 PE 不可用是正常情况 —— 保持 None，绝不填 0。"""
        metrics = fetch(responses(rows=[daily_basic_row(pe_ttm=None)]))

        assert metrics is not None
        assert metrics.pe is None
        assert "pe" not in metrics.available_fields()

    def test_dividend_yield_unavailable_becomes_none(self) -> None:
        metrics = fetch(responses(rows=[daily_basic_row(dv_ratio=None)]))

        assert metrics is not None
        assert metrics.dividend_yield is None

    def test_market_cap_zero_is_kept(self) -> None:
        """市值 0（极端退市情况）是有意义的，不能被当作「无数据」。"""
        metrics = fetch(responses(rows=[daily_basic_row(total_mv=0.0)]))

        assert metrics is not None
        assert metrics.market_cap == 0.0

    def test_market_cap_unavailable_becomes_none(self) -> None:
        metrics = fetch(responses(rows=[daily_basic_row(total_mv=None)]))

        assert metrics is not None
        assert metrics.market_cap is None


class TestWeirdValues:
    @pytest.mark.parametrize("value", ["", "N/A", "—", "null"])
    def test_non_numeric_pe_becomes_none(self, value: object) -> None:
        """Tushare 偶发会用字符串占位 —— 不能让 None 静默成 0。"""
        metrics = fetch(responses(rows=[daily_basic_row(pe_ttm=value)]))

        assert metrics is not None
        assert metrics.pe is None

    @pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
    def test_string_nan_becomes_none(self, value: str) -> None:
        """字符串形式的 NaN / Infinity —— 不接受，转 None。"""
        metrics = fetch(responses(rows=[daily_basic_row(pe_ttm=value)]))

        assert metrics is not None
        assert metrics.pe is None

    def test_boolean_is_rejected_by_construction(self) -> None:
        """`True` 是 `int` 的实例，估值字段不接受它（避免误当成 1）。"""
        # 我们的 `_optional_float` 在 `True` / `False` 上会直接返回 None
        metrics = fetch(responses(rows=[daily_basic_row(pe_ttm=True)]))

        assert metrics is not None
        assert metrics.pe is None


# ------------------------------------------------------------------ 失败路径


class TestFailures:
    def test_missing_token(self) -> None:
        provider = TushareValuationProvider(None)
        with pytest.raises(ValuationProviderNotConfiguredError, match="TUSHARE_TOKEN"):
            run_async(provider.fetch_valuations("600519"))

    def test_http_error(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="server error")

        provider = TushareValuationProvider("dummy-token", transport=httpx.MockTransport(handler))
        with pytest.raises(ValuationRequestError, match="Tushare 请求失败"):
            run_async(provider.fetch_valuations("600519"))

    def test_business_error_code(self) -> None:
        body = {"code": 40201, "msg": "积分不足"}
        with pytest.raises(ValuationRequestError, match="积分不足"):
            fetch(json_ok(body))

    def test_non_json_response(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        provider = TushareValuationProvider("dummy-token", transport=httpx.MockTransport(handler))
        with pytest.raises(ValuationRequestError, match="不是合法 JSON"):
            run_async(provider.fetch_valuations("600519"))

    def test_top_level_not_object(self) -> None:
        with pytest.raises(ValuationRequestError, match="顶层不是对象"):
            fetch(json_ok([1, 2, 3]))

    def test_missing_data_field(self) -> None:
        with pytest.raises(ValuationRequestError, match="缺少 data"):
            fetch(json_ok({"code": 0, "msg": None}))

    def test_missing_fields_items(self) -> None:
        with pytest.raises(ValuationRequestError, match="缺少 fields / items"):
            fetch(json_ok({"code": 0, "msg": None, "data": {"fields": [], "items": "not-list"}}))

    def test_no_rows_returns_none(self) -> None:
        """数据源确实没有这只标的的估值数据 —— 正常结果，不是故障。"""
        metrics = fetch(responses(rows=[]))

        assert metrics is None

    def test_all_rows_have_invalid_dates(self) -> None:
        """有原始行但全部无法解析 —— 必须明确报错，不能当成「没有数据」。"""
        rows = [
            daily_basic_row(trade_date=""),
            daily_basic_row(trade_date="not-a-date"),
            daily_basic_row(trade_date="99999999"),  # 月日越界
        ]

        with pytest.raises(ValuationRequestError, match="全部无法解析"):
            fetch(responses(rows=rows))

    def test_describe_marks_unconfigured(self) -> None:
        provider = TushareValuationProvider(None)
        info = provider.describe()

        assert info.is_live is False
        assert "TUSHARE_TOKEN" in info.message

    def test_describe_marks_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="err")

        provider = TushareValuationProvider("dummy-token", transport=httpx.MockTransport(handler))
        with pytest.raises(ValuationRequestError):
            run_async(provider.fetch_valuations("600519"))

        info = provider.describe()
        assert info.is_live is False
        assert "请求失败" in info.message

    def test_describe_marks_live_after_success(self) -> None:
        provider = provider_with(responses(rows=[daily_basic_row()]))

        run_async(provider.fetch_valuations("600519"))
        info = provider.describe()

        assert info.is_live is True
        assert "daily_basic" in info.message
