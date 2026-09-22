"""Tushare 当日行情指标数据源测试（用 httpx MockTransport，不发起真实网络请求）。

这个数据源有一条**很容易写错、错了却看不出来**的规则：
三个指标来自两个接口，而两个接口的「最新一天」可能不是同一天。
如果直接把各自的最后一个值拼在一起，就会出现「涨跌幅是今天的、换手率是昨天的」
——「涨跌幅 3% 且换手率 8%」这样的条件会把两天的数据放在一起比较。

所以这里重点钉三件事：

1. **同一天**：`trade_date` 取两边较新的日期，落后一侧的字段保持 `None`。
2. **缺失不填 0**：某一侧没给值就是 `None`，绝不用 0 顶替。
3. **失败要说出来**：未配置 Token / HTTP 异常 / JSON 异常 / 结构异常 / 业务错误码
   都必须抛错，绝不返回「看起来正常」的空值。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date

import httpx
import pytest

from app.datasource.market_provider import (
    MarketProviderNotConfiguredError,
    MarketRequestError,
)
from app.datasource.tushare_market import (
    DAILY_API_NAME,
    DAILY_BASIC_API_NAME,
    DAILY_BASIC_MARKET_FIELDS,
    DAILY_MARKET_FIELDS,
    TushareMarketProvider,
)
from tests.helpers import run_async

DAILY: list[str] = DAILY_MARKET_FIELDS.split(",")
DAILY_BASIC: list[str] = DAILY_BASIC_MARKET_FIELDS.split(",")


# ------------------------------------------------------------------ 造数据


def daily_row(
    trade_date: str = "20260918",
    *,
    ts_code: str = "600519.SH",
    pct_chg: object = 3.2,
) -> list[object]:
    """按 `daily` 的字段顺序造一行。"""
    return [ts_code, trade_date, pct_chg]


def basic_row(
    trade_date: str = "20260918",
    *,
    ts_code: str = "600519.SH",
    turnover_rate: object = 5.1,
    volume_ratio: object = 1.5,
) -> list[object]:
    """按 `daily_basic` 的字段顺序造一行。"""
    return [ts_code, trade_date, turnover_rate, volume_ratio]


def api_body(fields: list[str], rows: list[object]) -> dict[str, object]:
    return {"code": 0, "msg": None, "data": {"fields": list(fields), "items": rows}}


def responses(
    *,
    daily: list[object] | None = None,
    basic: list[object] | None = None,
) -> dict[str, dict[str, object]]:
    """默认两边都没有记录 —— 那是「数据源确实没有这只标的的数据」，不是故障。"""
    return {
        DAILY_API_NAME: api_body(DAILY, daily or []),
        DAILY_BASIC_API_NAME: api_body(DAILY_BASIC, basic or []),
    }


def provider_with(
    payloads: dict[str, dict[str, object]] | Callable[[str], dict[str, object]],
    *,
    token: str = "dummy-token",
    capture: list[dict] | None = None,
) -> TushareMarketProvider:
    """按 `api_name` 分发的 MockTransport 行情指标源。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode())
        if capture is not None:
            capture.append(payload)
        api_name = str(payload["api_name"])
        body = payloads(api_name) if callable(payloads) else payloads[api_name]
        return httpx.Response(200, json=body)

    return TushareMarketProvider(token, transport=httpx.MockTransport(handler))


def fetch(payloads: dict[str, dict[str, object]], symbol: str = "600519"):
    return run_async(provider_with(payloads).fetch_market_metrics(symbol))


# ------------------------------------------------------------------ 请求


class TestRequestShape:
    def test_calls_both_interfaces_with_token_and_ts_code(self) -> None:
        capture: list[dict] = []
        provider = provider_with(responses(), capture=capture)

        run_async(provider.fetch_market_metrics("600519"))

        assert [item["api_name"] for item in capture] == [DAILY_API_NAME, DAILY_BASIC_API_NAME]
        for payload in capture:
            assert payload["token"] == "dummy-token"
            assert payload["params"] == {"ts_code": "600519.SH"}

    def test_daily_does_not_ask_for_prices(self) -> None:
        """只取涨跌幅：不复权、不取价格、不重复计算。"""
        assert DAILY == ["ts_code", "trade_date", "pct_chg"]

    def test_daily_basic_only_asks_for_the_two_market_fields(self) -> None:
        assert DAILY_BASIC == ["ts_code", "trade_date", "turnover_rate", "volume_ratio"]


# ------------------------------------------------------------------ 正常路径


class TestHappyPath:
    def test_all_three_fields_on_the_same_day(self) -> None:
        metrics = fetch(responses(daily=[daily_row()], basic=[basic_row()]))

        assert metrics is not None
        assert metrics.symbol == "600519"
        assert metrics.trade_date == date(2026, 9, 18)
        assert metrics.change_pct == 3.2
        assert metrics.turnover_rate == 5.1
        assert metrics.volume_ratio == 1.5

    def test_picks_the_latest_row_from_each_interface(self) -> None:
        metrics = fetch(
            responses(
                daily=[daily_row("20260917", pct_chg=1.0), daily_row("20260918", pct_chg=2.0)],
                basic=[
                    basic_row("20260916", turnover_rate=1.0, volume_ratio=1.0),
                    basic_row("20260918", turnover_rate=9.9, volume_ratio=2.2),
                ],
            )
        )

        assert metrics is not None
        assert metrics.trade_date == date(2026, 9, 18)
        assert metrics.change_pct == 2.0
        assert metrics.turnover_rate == 9.9
        assert metrics.volume_ratio == 2.2

    def test_missing_field_stays_none(self) -> None:
        """接口给了行但某个字段是空的 —— 保持 None，不填 0。"""
        metrics = fetch(
            responses(
                daily=[daily_row(pct_chg=None)],
                basic=[basic_row(volume_ratio=None)],
            )
        )

        assert metrics is not None
        assert metrics.change_pct is None
        assert metrics.volume_ratio is None
        assert metrics.turnover_rate == 5.1

    def test_null_change_pct_is_not_zero(self) -> None:
        metrics = fetch(responses(daily=[daily_row(pct_chg=None)], basic=[basic_row()]))

        assert metrics is not None
        assert metrics.change_pct is None
        assert metrics.change_pct != 0

    def test_both_interfaces_empty_returns_none(self) -> None:
        """两边都没有这只标的的记录 —— 正常结果，不是故障。"""
        assert fetch(responses()) is None


class TestSameTradeDate:
    """两个接口的日期不一致时，三个指标绝不能来自两天。"""

    def test_daily_basic_lags_behind(self) -> None:
        metrics = fetch(
            responses(
                daily=[daily_row("20260918")],
                basic=[basic_row("20260917")],
            )
        )

        assert metrics is not None
        assert metrics.trade_date == date(2026, 9, 18)
        # 涨跌幅是 09-18 的
        assert metrics.change_pct == 3.2
        # 换手率 / 量比只有 09-17 的 → 保持 None，而不是把昨天的值当今天的
        assert metrics.turnover_rate is None
        assert metrics.volume_ratio is None

    def test_daily_lags_behind(self) -> None:
        metrics = fetch(
            responses(
                daily=[daily_row("20260917", pct_chg=1.1)],
                basic=[basic_row("20260918")],
            )
        )

        assert metrics is not None
        assert metrics.trade_date == date(2026, 9, 18)
        assert metrics.change_pct is None
        assert metrics.turnover_rate == 5.1
        assert metrics.volume_ratio == 1.5

    def test_one_side_missing_entirely(self) -> None:
        only_basic = fetch(responses(basic=[basic_row()]))

        assert only_basic is not None
        assert only_basic.trade_date == date(2026, 9, 18)
        assert only_basic.change_pct is None
        assert only_basic.turnover_rate == 5.1

        only_daily = fetch(responses(daily=[daily_row()]))

        assert only_daily is not None
        assert only_daily.change_pct == 3.2
        assert only_daily.turnover_rate is None


# ------------------------------------------------------------------ 失败路径


class TestFailures:
    def test_not_configured_raises_without_any_request(self) -> None:
        called = False

        def handler(_request: httpx.Request) -> httpx.Response:  # pragma: no cover
            nonlocal called
            called = True
            return httpx.Response(200, json={})

        provider = TushareMarketProvider("", transport=httpx.MockTransport(handler))

        with pytest.raises(MarketProviderNotConfiguredError):
            run_async(provider.fetch_market_metrics("600519"))
        assert called is False

    def test_http_error_raises(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        provider = TushareMarketProvider("dummy-token", transport=httpx.MockTransport(handler))

        with pytest.raises(MarketRequestError):
            run_async(provider.fetch_market_metrics("600519"))

    def test_invalid_json_raises(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        provider = TushareMarketProvider("dummy-token", transport=httpx.MockTransport(handler))

        with pytest.raises(MarketRequestError):
            run_async(provider.fetch_market_metrics("600519"))

    def test_business_error_code_raises(self) -> None:
        body = {"code": -2001, "msg": "积分不足", "data": None}

        with pytest.raises(MarketRequestError):
            fetch({DAILY_API_NAME: body, DAILY_BASIC_API_NAME: body})

    def test_missing_data_section_raises(self) -> None:
        with pytest.raises(MarketRequestError, match="缺少 data"):
            fetch(
                {
                    DAILY_API_NAME: {"code": 0},
                    DAILY_BASIC_API_NAME: responses()[DAILY_BASIC_API_NAME],
                }
            )

    def test_missing_fields_or_items_raises(self) -> None:
        bad = {"code": 0, "data": {"fields": ["ts_code"]}}

        with pytest.raises(MarketRequestError, match="缺少 fields / items"):
            fetch({DAILY_API_NAME: bad, DAILY_BASIC_API_NAME: responses()[DAILY_BASIC_API_NAME]})

    def test_rows_that_cannot_be_parsed_raise(self) -> None:
        """有原始行却一行都用不了 → 接口结构与预期不符，不能当成「没有数据」。"""
        with pytest.raises(MarketRequestError, match="全部无法解析"):
            fetch(
                {
                    DAILY_API_NAME: api_body(DAILY, [daily_row(trade_date="not-a-date")]),
                    DAILY_BASIC_API_NAME: responses()[DAILY_BASIC_API_NAME],
                }
            )

    def test_non_numeric_row_is_skipped_not_guessed(self) -> None:
        """单行数值不可解析时跳过该行；还有能用的行就不报错。"""
        metrics = fetch(
            responses(
                daily=[daily_row("bad-date"), daily_row("20260918", pct_chg=2.5)],
                basic=[basic_row()],
            )
        )

        assert metrics is not None
        assert metrics.change_pct == 2.5

    def test_non_numeric_pct_chg_becomes_none(self) -> None:
        """`pct_chg` 是字符串时按缺失处理，不尝试解析成数字。"""
        metrics = fetch(responses(daily=[daily_row(pct_chg="3.2%")], basic=[basic_row()]))

        assert metrics is not None
        assert metrics.change_pct is None


class TestDescribe:
    def test_not_configured(self) -> None:
        info = TushareMarketProvider("").describe()

        assert info.is_live is False
        assert "TUSHARE_TOKEN" in info.message

    def test_authenticated_after_a_successful_fetch(self) -> None:
        provider = provider_with(responses(daily=[daily_row()], basic=[basic_row()]))

        run_async(provider.fetch_market_metrics("600519"))

        info = provider.describe()
        assert info.is_live is True
        assert "换手率" in info.message

    def test_last_error_is_reported(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        provider = TushareMarketProvider("dummy-token", transport=httpx.MockTransport(handler))

        with pytest.raises(MarketRequestError):
            run_async(provider.fetch_market_metrics("600519"))

        assert provider.describe().is_live is False
