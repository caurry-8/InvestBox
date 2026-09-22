"""单股研究接口测试（Phase 4.1）。

覆盖：

- 正常返回：股票 / 行情 / 技术 / 财务 / 估值 五块都在，且**技术指标与
  `compute_technical_metrics` 独立算出的结果逐字段一致**（复用而非另算一套）
- 未知代码 404
- **单个数据域不可用不影响整体**：财务源挂掉时接口仍返回 200，
  只有财务那一域标成 `unavailable`，数值为 `null`
- 缺失字段保持 `null`（`000333` 的 `debt_ratio` 在样本里刻意留空），**不得填 0**
- 数据不够时技术指标是 `partial` 而不是 `unavailable`
- `days` 参数真的改变取数窗口
- `is_live` 要求四路数据源全部是真实在线数据
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.datasource.base import ProviderRequestError
from app.datasource.local import LocalSeedProvider
from app.datasource.local_financials import LocalSeedFinancialProvider
from app.datasource.local_quotes import LocalSeedQuoteProvider
from app.datasource.local_valuations import LocalSeedValuationProvider
from app.datasource.quote_provider import QuoteProvider
from app.domain.quote import DailyQuote
from app.indicators import compute_technical_metrics
from app.main import SERVICE_PHASE, create_app
from app.repository import StockRepository
from tests.fakes import (
    FailingFinancialProvider,
    FailingValuationProvider,
    MappingFinancialProvider,
    MappingQuoteProvider,
    MappingValuationProvider,
    make_financials,
    make_valuations,
)
from tests.helpers import make_quotes, zigzag_closes

#: 本地样本里有完整四路数据的标的
SAMPLE_SYMBOL = "600519"
#: 本地样本里财务 `debt_ratio` 刻意留空的标的
MISSING_FIELD_SYMBOL = "000333"
#: 本地样本里完全没有行情 / 财务 / 估值的标的
NO_DATA_SYMBOL = "000725"


@contextmanager
def research_client(
    *,
    quote_provider: QuoteProvider | None = None,
    financial_provider: object | None = None,
    valuation_provider: object | None = None,
) -> Iterator[TestClient]:
    """装配一个可注入三路数据源的 API 客户端。

    股票列表固定用本地样本（56 只），保证 404 与「有股票但没数据」两种情况
    都能构造出来。
    """
    app = create_app(
        StockRepository(LocalSeedProvider()),
        quote_provider or LocalSeedQuoteProvider(),
        financial_provider or LocalSeedFinancialProvider(),  # type: ignore[arg-type]
        valuation_provider or LocalSeedValuationProvider(),  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        yield client


def fetch(client: TestClient, symbol: str, **params: object) -> dict[str, object]:
    response = client.get(f"/stocks/{symbol}/research", params=params or None)
    assert response.status_code == 200, response.text
    return response.json()


def domain(body: dict[str, object], key: str) -> dict[str, object]:
    status = body["data_status"]  # type: ignore[index]
    for item in status["domains"]:  # type: ignore[index]
        if item["key"] == key:
            return item
    raise AssertionError(f"响应里没有数据域 {key}")


def _all_keys(payload: object) -> set[str]:
    """递归收集响应里的全部字段名。"""
    keys: set[str] = set()
    if isinstance(payload, dict):
        for key, value in payload.items():
            keys.add(str(key))
            keys |= _all_keys(value)
    elif isinstance(payload, list):
        for item in payload:
            keys |= _all_keys(item)
    return keys


# ------------------------------------------------------------------ 正常返回


class TestResearchHappyPath:
    def test_returns_every_block(self, client: TestClient) -> None:
        body = fetch(client, SAMPLE_SYMBOL)

        assert set(body) == {
            "stock",
            "quote",
            "technical",
            "financial",
            "valuation",
            "data_status",
            "data_source",
        }

    def test_stock_header_fields(self, client: TestClient) -> None:
        stock = fetch(client, SAMPLE_SYMBOL)["stock"]

        assert stock["symbol"] == SAMPLE_SYMBOL  # type: ignore[index]
        assert stock["ts_code"] == "600519.SH"  # type: ignore[index]
        assert stock["name"] == "贵州茅台"  # type: ignore[index]
        assert stock["market"] == "CN"  # type: ignore[index]
        # 当前数据源不提供行业 —— 响应里**不会**出现一个编造的行业字段
        assert "industry" not in stock  # type: ignore[operator]

    def test_quote_series_is_ascending_and_has_latest(self, client: TestClient) -> None:
        quote = fetch(client, SAMPLE_SYMBOL)["quote"]

        assert quote["count"] > 0  # type: ignore[index]
        assert quote["count"] == len(quote["items"])  # type: ignore[index]

        dates = [item["trade_date"] for item in quote["items"]]  # type: ignore[index]
        assert dates == sorted(dates)

        latest = quote["latest"]  # type: ignore[index]
        assert latest == quote["items"][-1]  # type: ignore[index]

    def test_all_domains_available_for_seeded_stock(self, client: TestClient) -> None:
        body = fetch(client, SAMPLE_SYMBOL)

        for key in ("stock", "quote", "financial", "valuation"):
            assert domain(body, key)["status"] == "available", key

        # 样本行情只有 30 根 K 线：MA60 / MACD 算不出来，属「数据不足」而非「没有数据」
        assert domain(body, "technical")["status"] == "partial"

    def test_financial_fields_are_present(self, client: TestClient) -> None:
        financial = fetch(client, SAMPLE_SYMBOL)["financial"]

        assert financial["report_period"] == "2026-06-30"  # type: ignore[index]
        assert financial["roe"] == 18.6  # type: ignore[index]
        assert financial["revenue"] == 886.0  # type: ignore[index]

    def test_valuation_fields_are_present(self, client: TestClient) -> None:
        valuation = fetch(client, SAMPLE_SYMBOL)["valuation"]

        assert valuation["pe"] == 24.5  # type: ignore[index]
        assert valuation["pb"] == 8.1  # type: ignore[index]
        assert valuation["dividend_yield"] == 1.6  # type: ignore[index]
        assert valuation["as_of_date"] == "2026-09-19"  # type: ignore[index]

    def test_days_parameter_changes_the_window(self, client: TestClient) -> None:
        short = fetch(client, SAMPLE_SYMBOL, days=10)
        long = fetch(client, SAMPLE_SYMBOL, days=30)

        assert short["quote"]["count"] == 10  # type: ignore[index]
        assert long["quote"]["count"] == 30  # type: ignore[index]

    def test_days_out_of_range_is_rejected(self, client: TestClient) -> None:
        for days in (0, -1, 99999):
            response = client.get(f"/stocks/{SAMPLE_SYMBOL}/research", params={"days": days})
            assert response.status_code == 422, days


class TestTechnicalMatchesTheIndicatorLayer:
    """技术指标必须**复用** `compute_technical_metrics`，不能另算一套。

    这条断言把「没复制计算逻辑」变成可验证的事：接口返回的每个技术字段
    都必须等于直接调用指标层算出来的值。哪天有人在研究模块里
    「顺手」重写一份 MA，这里立刻会失败。
    """

    def test_field_by_field_equality(self, client: TestClient) -> None:
        daily = client.get(f"/stocks/{SAMPLE_SYMBOL}/daily", params={"days": 30}).json()
        quotes = [
            DailyQuote(
                symbol=item["symbol"],
                trade_date=date.fromisoformat(item["trade_date"]),
                open=item["open"],
                high=item["high"],
                low=item["low"],
                close=item["close"],
                volume=item["volume"],
                amount=item["amount"],
                pre_close=item["pre_close"],
            )
            for item in daily["items"]
        ]
        expected = compute_technical_metrics(quotes).to_dict()

        actual = fetch(client, SAMPLE_SYMBOL, days=30)["technical"]

        assert actual == expected

    def test_short_history_is_partial_not_unavailable(self) -> None:
        """只有 30 根 K 线：MA20 / RSI 有值，MA60 / MACD 没有 —— 这是「部分」。"""
        quotes = make_quotes(zigzag_closes(30), symbol="600519")

        with research_client(quote_provider=MappingQuoteProvider({"600519": quotes})) as client:
            body = fetch(client, "600519")

        technical = domain(body, "technical")
        assert technical["status"] == "partial"
        assert body["technical"]["ma20"] is not None  # type: ignore[index]
        assert body["technical"]["ma60"] is None  # type: ignore[index]
        assert "数据不足" in technical["message"]

    def test_full_history_is_available(self) -> None:
        quotes = make_quotes(zigzag_closes(120), symbol="600519")

        with research_client(quote_provider=MappingQuoteProvider({"600519": quotes})) as client:
            body = fetch(client, "600519")

        assert domain(body, "technical")["status"] == "available"


# ------------------------------------------------------------------ 未知代码


class TestUnknownSymbol:
    def test_returns_404(self, client: TestClient) -> None:
        response = client.get("/stocks/999999/research")

        assert response.status_code == 404
        assert response.json()["error"] == "NOT_FOUND"
        assert "999999" in response.json()["message"]

    def test_suffix_forms_are_accepted(self, client: TestClient) -> None:
        assert client.get("/stocks/600519.SH/research").status_code == 200
        assert client.get("/stocks/SH600519/research").status_code == 200


# ------------------------------------------------------------------ 局部不可用


class TestPartialUnavailability:
    """任何一路数据源出问题，都只影响它自己那一块。"""

    def test_financial_failure_keeps_the_page_alive(self) -> None:
        with research_client(financial_provider=FailingFinancialProvider()) as client:
            response = client.get(f"/stocks/{SAMPLE_SYMBOL}/research")

        assert response.status_code == 200, "财务源挂了不应该让整页打不开"
        body = response.json()

        assert body["financial"] is None
        assert domain(body, "financial")["status"] == "unavailable"
        assert "财务数据不可用" in domain(body, "financial")["message"]

        # 其余三块照常
        assert body["quote"]["count"] > 0
        assert body["technical"] is not None
        assert body["valuation"] is not None
        assert body["data_status"]["overall"] == "partial"

    def test_valuation_failure_keeps_the_page_alive(self) -> None:
        with research_client(valuation_provider=FailingValuationProvider()) as client:
            body = fetch(client, SAMPLE_SYMBOL)

        assert body["valuation"] is None
        assert domain(body, "valuation")["status"] == "unavailable"
        assert body["financial"] is not None

    def test_quote_failure_also_disables_technical(self) -> None:
        """指标是行情算出来的：行情没了，指标必然是「没有数据」而不是「数据不足」。"""
        failing = MappingQuoteProvider({}, fail_for={SAMPLE_SYMBOL})

        with research_client(quote_provider=failing) as client:
            body = fetch(client, SAMPLE_SYMBOL)

        assert body["quote"]["count"] == 0  # type: ignore[index]
        assert body["quote"]["latest"] is None  # type: ignore[index]
        assert body["technical"] is None
        assert domain(body, "quote")["status"] == "unavailable"
        assert domain(body, "technical")["status"] == "unavailable"
        assert "没有行情数据" in domain(body, "technical")["message"]

    def test_stock_without_any_data_reports_all_domains(self) -> None:
        body = fetch_with_local_seed(NO_DATA_SYMBOL)

        for key in ("quote", "technical", "financial", "valuation"):
            assert domain(body, key)["status"] == "unavailable", key

        assert body["technical"] is None
        assert body["financial"] is None
        assert body["valuation"] is None
        # 一域都没有 → 整体不可用；「股票基础信息」不参与整体汇总
        assert body["data_status"]["overall"] == "unavailable"

    def test_unknown_data_error_message_is_surfaced(self) -> None:
        """请求失败的原文要带给用户，不能吞掉换成一句笼统的「不可用」。"""
        with research_client(
            financial_provider=FailingFinancialProvider(ProviderRequestError("模拟财务源故障"))
        ) as client:
            body = fetch(client, SAMPLE_SYMBOL)

        assert "模拟财务源故障" in domain(body, "financial")["message"]


def fetch_with_local_seed(symbol: str) -> dict[str, object]:
    """用默认的四路本地样本数据源取一次研究数据。"""
    with research_client() as client:
        return fetch(client, symbol)


# ------------------------------------------------------------------ 缺失值


class TestMissingValuesStayNull:
    def test_missing_financial_field_is_null_not_zero(self, client: TestClient) -> None:
        """`000333` 的 `debt_ratio` 在样本里刻意留空。

        返回 0 会告诉用户「这家公司负债率 0%」—— 那不是缺数据，是编数据。
        """
        body = fetch(client, MISSING_FIELD_SYMBOL)

        assert body["financial"]["debt_ratio"] is None  # type: ignore[index]
        assert body["financial"]["roe"] is not None  # type: ignore[index]

        report = domain(body, "financial")
        assert report["status"] == "partial"
        assert "资产负债率" in report["message"]

    def test_missing_technical_field_is_null_not_zero(self) -> None:
        quotes = make_quotes(zigzag_closes(30), symbol="600519")

        with research_client(quote_provider=MappingQuoteProvider({"600519": quotes})) as client:
            technical = fetch(client, "600519")["technical"]

        assert technical["ma60"] is None  # type: ignore[index]
        assert technical["macd"] is None  # type: ignore[index]
        assert technical["macd_signal"] is None  # type: ignore[index]

    def test_empty_financial_record_counts_as_unavailable(self) -> None:
        """一条「七个字段全是 None」的记录等价于没有财务数据。"""
        provider = MappingFinancialProvider({"600519": make_financials("600519")})

        with research_client(financial_provider=provider) as client:
            body = fetch(client, SAMPLE_SYMBOL)

        assert body["financial"] is None
        assert domain(body, "financial")["status"] == "unavailable"

    def test_empty_valuation_record_counts_as_unavailable(self) -> None:
        provider = MappingValuationProvider({"600519": make_valuations("600519")})

        with research_client(valuation_provider=provider) as client:
            body = fetch(client, SAMPLE_SYMBOL)

        assert body["valuation"] is None
        assert domain(body, "valuation")["status"] == "unavailable"

    def test_partial_valuation_marks_only_the_missing_field(self) -> None:
        """亏损公司 PE 缺失是正常情况：其余字段照常展示，只有 PE 是 null。"""
        provider = MappingValuationProvider(
            {"600519": make_valuations("600519", pe=None, pb=8.1, market_cap=2.2e11)}
        )

        with research_client(valuation_provider=provider) as client:
            body = fetch(client, SAMPLE_SYMBOL)

        assert body["valuation"]["pe"] is None  # type: ignore[index]
        assert body["valuation"]["pb"] == 8.1  # type: ignore[index]
        assert domain(body, "valuation")["status"] == "partial"


# ------------------------------------------------------------------ 数据来源


class TestDataSourceHonesty:
    def test_local_seed_is_never_marked_live(self, client: TestClient) -> None:
        source = fetch(client, SAMPLE_SYMBOL)["data_source"]

        assert source["is_live"] is False  # type: ignore[index]
        # 只列实际提供了数据的源
        assert source["provider"] == (  # type: ignore[index]
            "local-seed+local-seed-quotes+local-seed-financials+local-seed-valuations"
        )

    def test_message_names_every_available_domain(self, client: TestClient) -> None:
        message = fetch(client, SAMPLE_SYMBOL)["data_source"]["message"]  # type: ignore[index]

        assert "日线行情来自" in message
        assert "财务字段来自" in message
        assert "估值字段来自" in message
        assert "未复权" in message

    def test_message_mentions_unavailable_domains(self) -> None:
        with research_client(financial_provider=FailingFinancialProvider()) as client:
            body = fetch(client, SAMPLE_SYMBOL)

        message = body["data_source"]["message"]  # type: ignore[index]
        assert "财务数据不可用" in message
        # 失败的源不该被写进 provider（那会让「数据来自哪里」不准确）
        assert "financials" not in body["data_source"]["provider"]  # type: ignore[index]

    def test_live_requires_every_source_to_be_live(self) -> None:
        quotes = make_quotes(zigzag_closes(120), symbol="600519")

        live_all = research_client(
            quote_provider=MappingQuoteProvider({"600519": quotes}, name="live-q", is_live=True),
            financial_provider=MappingFinancialProvider(
                {"600519": make_financials("600519", roe=18.6)},
                name="live-f",
                is_live=True,
            ),
            valuation_provider=MappingValuationProvider(
                {"600519": make_valuations("600519", pe=20.0)},
                name="live-v",
                is_live=True,
            ),
        )
        with live_all as client:
            body = fetch(client, "600519")

        # 股票列表仍是本地样本（is_live=False）→ 整页不能标成 live
        assert body["data_source"]["is_live"] is False  # type: ignore[index]

    def test_uses_the_stock_repository_message(self, client: TestClient) -> None:
        body = fetch(client, SAMPLE_SYMBOL)
        detail = client.get(f"/stocks/{SAMPLE_SYMBOL}").json()

        assert body["data_status"]["domains"][0]["message"] == detail["data_source"]["message"]  # type: ignore[index]


# ------------------------------------------------------------------ 回归


class TestExistingEndpointsUnchanged:
    def test_search_still_works(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "茅台"}).json()
        assert body["items"][0]["name"] == "贵州茅台"

    def test_detail_still_works(self, client: TestClient) -> None:
        assert client.get(f"/stocks/{SAMPLE_SYMBOL}").status_code == 200

    def test_daily_still_works(self, client: TestClient) -> None:
        response = client.get(f"/stocks/{SAMPLE_SYMBOL}/daily", params={"days": 5})
        assert response.status_code == 200
        assert response.json()["count"] == 5

    def test_no_advice_fields_leak_into_the_response(self, client: TestClient) -> None:
        """研究页只呈现数据，不含评分 / 推荐 / 买卖建议。

        按**字段名的词元**判断，而不是子串：`operating_cash_flow` 里含有
        `rating` 这几个字母（ope-rating-cash-flow），对整串做子串匹配会误报。

        刻意不看 `signal`：`macd_signal` 是「当日是否发生交叉」这个事实，
        不是买卖信号 —— 把它也算进来等于把技术指标本身当成建议。
        """
        tokens = {
            token
            for key in _all_keys(fetch(client, SAMPLE_SYMBOL))
            for token in key.lower().split("_")
        }

        for forbidden in ("score", "rating", "recommend", "buy", "sell", "target"):
            leaked = sorted(token for token in tokens if token.startswith(forbidden))
            assert not leaked, f"疑似投资建议字段：{leaked}"

    def test_phase_is_current_stage(self) -> None:
        """阶段标识随阶段推进，这里刻意钉住当前值。

        它的用处不是「防止 4.2 变成 4.3」，而是**强制每次升级阶段时都必须
        显式改这一行** —— 免得 stage 变了却没人注意到。
        注意 Phase 4.2 只改前端，所以断言的是「后端阶段标识已同步，
        但研究接口本身一个字没动」，下面几条用例才是真正的不变式。
        """
        assert SERVICE_PHASE == "phase-real-data-v1"

    def test_root_lists_the_research_endpoint(self, client: TestClient) -> None:
        endpoints = client.get("/").json()["endpoints"]
        assert "/stocks/{symbol}/research" in endpoints

    def test_local_providers_are_reused_not_reimplemented(self) -> None:
        """研究模块不得自己发 HTTP、不得自己算指标。

        用 AST 守住「复用」这件事：文档里**提到** `app.indicators` 是好事
        （说明链路写清楚了），需要禁的是绕开 Provider 直接取数。
        """
        import ast
        from pathlib import Path

        from app.research import service as research_service

        tree = ast.parse(Path(research_service.__file__).read_text(encoding="utf-8"))
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)

        assert "httpx" not in imports
        assert not any("tushare" in name for name in imports)
        # 技术指标的唯一来源
        assert "app.indicators.technical" in imports


@pytest.mark.parametrize("symbol", [SAMPLE_SYMBOL, MISSING_FIELD_SYMBOL, NO_DATA_SYMBOL])
def test_response_shape_is_stable(symbol: str) -> None:
    """三个形态完全不同的标的，响应结构必须一模一样。"""
    body = fetch_with_local_seed(symbol)

    assert set(body) == {
        "stock",
        "quote",
        "technical",
        "financial",
        "valuation",
        "data_status",
        "data_source",
    }
    assert [item["key"] for item in body["data_status"]["domains"]] == [  # type: ignore[index]
        "stock",
        "quote",
        "technical",
        "financial",
        "valuation",
    ]
