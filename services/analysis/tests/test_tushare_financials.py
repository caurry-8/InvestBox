"""Tushare 财务数据源测试（用 httpx MockTransport，不发起真实网络请求）。

财务数据是「看起来很像真的、错了却很难发现」的典型：一个串了报告期的
ROE 会一路带到筛选结果和用户眼前。因此这里的重点有两块：

1. **失败路径**：未配置 Token、HTTP 错误、网络错误、非 JSON、业务错误码、
   返回结构异常、数据行损坏 —— 每一条都必须明确报错，绝不返回编造的财务数据。
2. **报告期选择**：三个接口必须拼在**同一个报告期**上；某个接口没有这一期时
   对应字段保持 `None`，绝不用 `0` 顶替、也不从上个报告期借一个值。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date

import httpx
import pytest

from app.datasource.financial_provider import (
    FinancialProviderNotConfiguredError,
    FinancialRequestError,
)
from app.datasource.tushare import TUSHARE_ENDPOINT
from app.datasource.tushare_financials import (
    CASHFLOW_API_NAME,
    CASHFLOW_FIELDS,
    FINA_INDICATOR_API_NAME,
    FINA_INDICATOR_FIELDS,
    INCOME_API_NAME,
    INCOME_FIELDS,
    TushareFinancialProvider,
)
from tests.helpers import run_async

INCOME: list[str] = INCOME_FIELDS.split(",")
FINA: list[str] = FINA_INDICATOR_FIELDS.split(",")
CASHFLOW: list[str] = CASHFLOW_FIELDS.split(",")


# ------------------------------------------------------------------ 造数据


def income_row(
    end_date: str = "20260630",
    *,
    ts_code: str = "600519.SH",
    ann_date: str | None = "20260815",
    report_type: object = "1",
    revenue: object = 8.86e10,
    n_income_attr_p: object = 4.47e10,
) -> list[object]:
    """按 `income` 的字段顺序造一行。金额单位是**元**。"""
    return [ts_code, end_date, ann_date, report_type, revenue, n_income_attr_p]


def fina_row(
    end_date: str = "20260630",
    *,
    ts_code: str = "600519.SH",
    ann_date: str | None = "20260815",
    roe: object = 20.1,
    roe_waa: object = 18.6,
    debt_to_assets: object = 21.3,
    netprofit_yoy: object = 15.1,
    or_yoy: object = 15.8,
) -> list[object]:
    """按 `fina_indicator` 的字段顺序造一行。比率单位是**百分数**。"""
    return [ts_code, end_date, ann_date, roe, roe_waa, debt_to_assets, netprofit_yoy, or_yoy]


def cashflow_row(
    end_date: str = "20260630",
    *,
    ts_code: str = "600519.SH",
    ann_date: str | None = "20260815",
    report_type: object = "1",
    n_cashflow_act: object = 3.9e10,
) -> list[object]:
    """按 `cashflow` 的字段顺序造一行。金额单位是**元**。"""
    return [ts_code, end_date, ann_date, report_type, n_cashflow_act]


def api_body(fields: list[str], rows: list[object]) -> dict[str, object]:
    return {"code": 0, "msg": None, "data": {"fields": list(fields), "items": rows}}


def responses(
    *,
    income: list[object] | None = None,
    fina: list[object] | None = None,
    cashflow: list[object] | None = None,
) -> dict[str, dict[str, object]]:
    """三个接口的默认返回：不传就是「该接口没有任何数据」。"""
    return {
        INCOME_API_NAME: api_body(INCOME, income or []),
        FINA_INDICATOR_API_NAME: api_body(FINA, fina or []),
        CASHFLOW_API_NAME: api_body(CASHFLOW, cashflow or []),
    }


def provider_with(
    payloads: dict[str, dict[str, object]] | Callable[[str], dict[str, object]],
    *,
    token: str = "dummy-token",
    capture: list[dict] | None = None,
) -> TushareFinancialProvider:
    """按 `api_name` 分发的 MockTransport 财务源。"""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read().decode())
        if capture is not None:
            capture.append(payload)
        api_name = str(payload["api_name"])
        body = payloads(api_name) if callable(payloads) else payloads[api_name]
        return httpx.Response(200, json=body)

    return TushareFinancialProvider(token, transport=httpx.MockTransport(handler))


def json_ok(body: dict[str, object]) -> Callable[[str], dict[str, object]]:
    """所有接口返回同一个响应体（用于结构异常类用例）。"""
    return lambda _api_name: body


def fetch(
    payloads: dict[str, dict[str, object]] | Callable[[str], dict[str, object]], symbol="600519"
):
    return run_async(provider_with(payloads).fetch_financials(symbol))


# ------------------------------------------------------------------ 请求


class TestRequestShape:
    def test_calls_three_interfaces_with_token_and_ts_code(self) -> None:
        capture: list[dict] = []
        provider = provider_with(responses(), capture=capture)

        run_async(provider.fetch_financials("600519"))

        assert [payload["api_name"] for payload in capture] == [
            INCOME_API_NAME,
            FINA_INDICATOR_API_NAME,
            CASHFLOW_API_NAME,
        ]
        for payload in capture:
            assert payload["token"] == "dummy-token"
            # 不带后缀的代码必须补全成 ts_code，否则 Tushare 查不到
            assert payload["params"]["ts_code"] == "600519.SH"

    def test_requests_only_the_fields_it_needs(self) -> None:
        capture: list[dict] = []
        provider = provider_with(responses(), capture=capture)

        run_async(provider.fetch_financials("600519"))

        by_api = {payload["api_name"]: payload["fields"] for payload in capture}
        assert "revenue" in by_api[INCOME_API_NAME]
        assert "n_income_attr_p" in by_api[INCOME_API_NAME]
        assert "roe_waa" in by_api[FINA_INDICATOR_API_NAME]
        assert "debt_to_assets" in by_api[FINA_INDICATOR_API_NAME]
        assert "n_cashflow_act" in by_api[CASHFLOW_API_NAME]
        # 估值字段一律不取：那属于后续阶段
        for fields in by_api.values():
            requested = fields.split(",")
            assert "pe" not in requested
            assert "pb" not in requested
            assert "dividend_yield" not in requested

    def test_does_not_filter_by_period_param(self) -> None:
        """刻意不传 period / 日期过滤：猜错会静默少取一期数据。

        报告期怎么选由本模块自己负责，因此只传 ts_code。
        """
        capture: list[dict] = []
        provider = provider_with(responses(), capture=capture)

        run_async(provider.fetch_financials("600519"))

        for payload in capture:
            assert payload["params"] == {"ts_code": "600519.SH"}

    def test_posts_to_official_endpoint(self) -> None:
        captured: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            return httpx.Response(200, json=api_body(INCOME, []))

        provider = TushareFinancialProvider("dummy-token", transport=httpx.MockTransport(handler))
        run_async(provider.fetch_financials("600519"))

        assert captured["url"] == TUSHARE_ENDPOINT


# ------------------------------------------------------------------ 正常路径


class TestSuccessfulParse:
    def test_maps_all_seven_fields(self) -> None:
        metrics = fetch(
            responses(
                income=[income_row()],
                fina=[fina_row()],
                cashflow=[cashflow_row()],
            )
        )

        assert metrics is not None
        assert metrics.symbol == "600519"
        assert metrics.report_period == date(2026, 6, 30)
        assert metrics.ann_date == date(2026, 8, 15)
        assert metrics.revenue == pytest.approx(886.0)
        assert metrics.net_profit == pytest.approx(447.0)
        assert metrics.operating_cash_flow == pytest.approx(390.0)
        assert metrics.revenue_growth == pytest.approx(15.8)
        assert metrics.net_profit_growth == pytest.approx(15.1)
        assert metrics.roe == pytest.approx(18.6)
        assert metrics.debt_ratio == pytest.approx(21.3)
        assert metrics.available_fields() == {
            "revenue",
            "revenue_growth",
            "net_profit",
            "net_profit_growth",
            "roe",
            "operating_cash_flow",
            "debt_ratio",
        }

    def test_amounts_are_converted_from_yuan_to_yi(self) -> None:
        """Tushare 给的是元，本项目统一用亿元，换算只在本层发生一次。"""
        metrics = fetch(responses(income=[income_row(revenue=1.23e11)]))

        assert metrics is not None
        assert metrics.revenue == pytest.approx(1230.0)

    def test_ratios_are_not_converted(self) -> None:
        """增长率 / ROE / 资产负债率 Tushare 本身就是百分数，原样使用。"""
        metrics = fetch(responses(fina=[fina_row(or_yoy=15.8, roe_waa=18.6)]))

        assert metrics is not None
        assert metrics.revenue_growth == pytest.approx(15.8)
        assert metrics.roe == pytest.approx(18.6)

    def test_prefers_weighted_average_roe(self) -> None:
        """`roe_waa`（加权平均）与注册表描述一致，优先于口径不同的 `roe`。"""
        metrics = fetch(responses(fina=[fina_row(roe=20.1, roe_waa=18.6)]))

        assert metrics is not None
        assert metrics.roe == pytest.approx(18.6)

    def test_falls_back_to_roe_when_weighted_missing(self) -> None:
        metrics = fetch(responses(fina=[fina_row(roe=20.1, roe_waa=None)]))

        assert metrics is not None
        assert metrics.roe == pytest.approx(20.1)

    def test_ann_date_falls_back_across_statements(self) -> None:
        """利润表没给公告日时依次回落到其它两张表；全都缺失则为 None。"""
        metrics = fetch(
            responses(
                income=[income_row(ann_date=None)],
                cashflow=[cashflow_row(ann_date="20260818")],
            )
        )

        assert metrics is not None
        assert metrics.ann_date == date(2026, 8, 18)

        without_ann = fetch(responses(income=[income_row(ann_date=None)]))
        assert without_ann is not None
        assert without_ann.ann_date is None

    def test_no_data_at_all_returns_none(self) -> None:
        """三个接口都没有数据 —— 数据源确实没有这只标的的报表，不是故障。"""
        assert fetch(responses()) is None


# ------------------------------------------------------------------ 报告期


class TestReportPeriodSelection:
    """本模块最关键的一条规则：先定报告期，再取数。"""

    def test_picks_the_latest_period_seen_anywhere(self) -> None:
        metrics = fetch(
            responses(
                income=[income_row("20260331"), income_row("20260630")],
                fina=[fina_row("20260331"), fina_row("20260630")],
            )
        )

        assert metrics is not None
        assert metrics.report_period == date(2026, 6, 30)

    def test_never_mixes_values_from_different_periods(self) -> None:
        """某个接口还没更新到最新报告期时，对应字段就是 None。

        这是刻意的：把 Q1 的 ROE 与 Q2 的营收拼在一起，会得出一份
        现实中不存在的「最新财报」，而且从数值上完全看不出来。
        """
        metrics = fetch(
            responses(
                income=[income_row("20260630", revenue=8.86e10)],
                fina=[fina_row("20260331", roe_waa=9.1)],
            )
        )

        assert metrics is not None
        assert metrics.report_period == date(2026, 6, 30)
        # Q2 有营收
        assert metrics.revenue == pytest.approx(886.0)
        # Q1 的 ROE **不会**被借过来用
        assert metrics.roe is None
        assert "roe" not in metrics.available_fields()

    def test_missing_field_is_none_not_zero(self) -> None:
        metrics = fetch(responses(income=[income_row()]))

        assert metrics is not None
        assert metrics.net_profit_growth is None
        assert metrics.debt_ratio is None
        assert metrics.roe is None
        # 明确不是 0
        assert metrics.roe != 0

    def test_prefers_consolidated_report_type(self) -> None:
        """同一个报告期有多行时优先取合并报表（母公司报表会差一个数量级）。"""
        metrics = fetch(
            responses(
                income=[
                    income_row(report_type="6", revenue=1.0e9),
                    income_row(report_type="1", revenue=8.86e10),
                ]
            )
        )

        assert metrics is not None
        assert metrics.revenue == pytest.approx(886.0)

    def test_keeps_the_first_row_when_neither_is_consolidated(self) -> None:
        """没有合并报表时保留先出现的那一行，保证结果可复现。"""
        metrics = fetch(
            responses(
                income=[
                    income_row(report_type="6", revenue=1.0e9),
                    income_row(report_type="2", revenue=2.0e9),
                ]
            )
        )

        assert metrics is not None
        assert metrics.revenue == pytest.approx(10.0)

    def test_rows_with_unparseable_period_are_skipped(self) -> None:
        metrics = fetch(
            responses(
                income=[
                    income_row("not-a-date", revenue=1.0e9),
                    income_row("20260630", revenue=8.86e10),
                ]
            )
        )

        assert metrics is not None
        assert metrics.report_period == date(2026, 6, 30)

    def test_all_periods_unparseable_is_an_error(self) -> None:
        """有数据行却一行都用不了：不能当成「没有财务数据」。"""
        with pytest.raises(FinancialRequestError, match="全部无法解析"):
            fetch(responses(income=[income_row("nope")]))


# ------------------------------------------------------------------ 失败路径


class TestFailures:
    def test_not_configured_raises_without_any_request(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("未配置 Token 时不应发起任何请求")

        provider = TushareFinancialProvider("", transport=httpx.MockTransport(handler))
        with pytest.raises(FinancialProviderNotConfiguredError):
            run_async(provider.fetch_financials("600519"))

    def test_http_error(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500)

        provider = TushareFinancialProvider("t", transport=httpx.MockTransport(handler))
        with pytest.raises(FinancialRequestError, match="请求失败"):
            run_async(provider.fetch_financials("600519"))

    def test_network_error(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("network down")

        provider = TushareFinancialProvider("t", transport=httpx.MockTransport(handler))
        with pytest.raises(FinancialRequestError):
            run_async(provider.fetch_financials("600519"))

    def test_non_json(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>gateway</html>")

        provider = TushareFinancialProvider("t", transport=httpx.MockTransport(handler))
        with pytest.raises(FinancialRequestError, match="不是合法 JSON"):
            run_async(provider.fetch_financials("600519"))

    def test_business_error_code(self) -> None:
        with pytest.raises(FinancialRequestError, match="错误码 40203"):
            fetch(json_ok({"code": 40203, "msg": "抱歉，您没有访问该接口的权限"}))

    def test_top_level_not_object(self) -> None:
        with pytest.raises(FinancialRequestError, match="顶层不是对象"):
            fetch(json_ok(["not", "an", "object"]))  # type: ignore[arg-type]

    def test_missing_data_block(self) -> None:
        with pytest.raises(FinancialRequestError, match="缺少 data"):
            fetch(json_ok({"code": 0, "msg": None}))

    def test_missing_fields_or_items(self) -> None:
        with pytest.raises(FinancialRequestError, match="缺少 fields / items"):
            fetch(json_ok({"code": 0, "msg": None, "data": {"fields": []}}))

    def test_failure_does_not_return_partial_data(self) -> None:
        """任何一个接口失败都必须整体失败 —— 不能拿「剩下两个接口」凑一份报表。"""
        payloads = responses(income=[income_row()])

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.read().decode())
            if payload["api_name"] == FINA_INDICATOR_API_NAME:
                return httpx.Response(200, json={"code": 40203, "msg": "无权限"})
            return httpx.Response(200, json=payloads[str(payload["api_name"])])

        provider = TushareFinancialProvider("t", transport=httpx.MockTransport(handler))
        with pytest.raises(FinancialRequestError):
            run_async(provider.fetch_financials("600519"))


class TestDescribe:
    def test_not_configured(self) -> None:
        info = TushareFinancialProvider("").describe()

        assert info.is_live is False
        assert "TUSHARE_TOKEN" in info.message

    def test_after_success(self) -> None:
        provider = provider_with(responses(income=[income_row()]))
        run_async(provider.fetch_financials("600519"))

        info = provider.describe()
        assert info.is_live is True
        assert "income" in info.message and "fina_indicator" in info.message

    def test_after_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"code": 40203, "msg": "无权限"})

        provider = TushareFinancialProvider("t", transport=httpx.MockTransport(handler))
        with pytest.raises(FinancialRequestError):
            run_async(provider.fetch_financials("600519"))

        info = provider.describe()
        assert info.is_live is False
        assert "失败" in info.message

    def test_configured_but_unused(self) -> None:
        info = TushareFinancialProvider("t").describe()

        assert info.is_live is False
        assert "尚未成功拉取" in info.message
