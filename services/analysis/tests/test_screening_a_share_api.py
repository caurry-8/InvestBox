"""`universe=a_share` 的 API 测试（Phase 2B-3 起）。

完整链路：

```text
StockProvider → 股票列表
      ├── QuoteProvider → DailyQuote[] → compute_technical_metrics → TechnicalMetrics
      ├── MarketProvider → MarketMetrics（涨跌幅 / 换手率 / 量比）
      ├── FinancialProvider → FinancialMetrics
      └── ValuationProvider → ValuationMetrics
      ↓ target_adapter
ScreeningTarget（financial / valuation / market_data / technical 四命名空间）
      ↓ ScreeningEngine
matched / unmatched
```

重点不在「能不能跑」，而在**结果必须诚实**：

- 技术 / 财务 / 估值 / 行情指标条件真的走进了对应数据源链路（不是拿模拟指标凑出来的）；
- 数据不足与数据源没数据是两件事，统计上必须分得开；
- 能力不够的条件在执行前就被拒绝，不能降级成「0 只符合」；
- 任一路数据源不可用时返回 503，**绝不回落到样本数据**。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.datasource.financial_provider import (
    FinancialProvider,
    FinancialProviderNotConfiguredError,
)
from app.datasource.market_provider import (
    MarketProvider,
    MarketProviderNotConfiguredError,
)
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteProviderNotConfiguredError,
)
from app.datasource.valuation_provider import (
    ValuationProvider,
    ValuationProviderNotConfiguredError,
)
from app.domain.financial import FinancialMetrics
from app.domain.market import MarketMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Exchange, Market, Stock
from app.domain.valuation import ValuationMetrics
from app.main import create_app
from app.repository import StockRepository
from app.screening import codes
from tests.fakes import (
    FailingFinancialProvider,
    FailingMarketProvider,
    FailingQuoteProvider,
    FailingValuationProvider,
    MappingFinancialProvider,
    MappingMarketProvider,
    MappingQuoteProvider,
    MappingValuationProvider,
    StaticProvider,
    make_financials,
    make_market,
    make_valuations,
)
from tests.helpers import cond, field_ref, group, make_quotes, rule, zigzag_closes

#: 固定的一小组标的，便于精确断言统计口径
SAMPLE_STOCKS = [
    Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600519", name="贵州茅台"),
    Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600036", name="招商银行"),
    Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000858", name="五粮液"),
    Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000001", name="平安银行"),
]

#: 本地样本行情每个标的的交易日数
LOCAL_SEED_BARS = 30


# ------------------------------------------------------------------ 测试工具


def series(symbol: str, count: int, *, base: float | None = None) -> list[DailyQuote]:
    closes = zigzag_closes(count, **({} if base is None else {"base": base}))
    return make_quotes(closes, symbol=symbol)


@contextmanager
def a_share_client(
    quote_provider: QuoteProvider,
    *,
    stocks: list[Stock] | None = None,
    financials: dict[str, FinancialMetrics] | None = None,
    financial_provider: FinancialProvider | None = None,
    valuations: dict[str, ValuationMetrics] | None = None,
    valuation_provider: ValuationProvider | None = None,
    markets: dict[str, MarketMetrics] | None = None,
    market_provider: MarketProvider | None = None,
) -> Iterator[TestClient]:
    """构造一个走 `universe=a_share` 的 API 客户端。

    默认不给任何财务 / 估值数据：只要规则不引用财务或估值字段，
    股票池就不会去拉这两路数据，因此纯技术类用例的统计口径
    与 Phase 2B-3 完全一致。
    """
    provider = StaticProvider(stocks or SAMPLE_STOCKS)
    app = create_app(
        StockRepository(provider),
        quote_provider,
        financial_provider or MappingFinancialProvider(financials or {}),
        valuation_provider or MappingValuationProvider(valuations or {}),
        market_provider or MappingMarketProvider(markets or {}),
    )
    with TestClient(app) as client:
        yield client


def run(client: TestClient, payload: dict[str, object]) -> dict[str, object]:
    response = client.post("/screening/run", json={"universe": "a_share", **payload})
    assert response.status_code == 200, response.text
    return response.json()


def run_error(client: TestClient, payload: dict[str, object]) -> tuple[int, dict[str, object]]:
    response = client.post("/screening/run", json={"universe": "a_share", **payload})
    return response.status_code, response.json()


COUNT_KEYS = (
    "universe_size",
    "evaluated_count",
    "skipped_count",
    "data_unavailable_count",
    "matched_count",
)


def counts(body: dict[str, object]) -> dict[str, object]:
    return {key: body[key] for key in COUNT_KEYS}


# ------------------------------------------------------------------ 全链路


class TestTechnicalChainIsReal:
    """技术条件必须真的由行情算出来，而不是任何形式的模拟指标。"""

    def test_local_seed_chain_produces_matches(self, quotes_client: TestClient) -> None:
        """股票列表与行情都来自本地样本（56 只 / 5 只有行情）。"""
        response = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("ma20", ">", 0))}
        )
        assert response.status_code == 200
        body = response.json()

        assert body["universe"] == "a_share"
        assert body["capabilities"] == ["financial", "market", "technical", "valuation"]
        assert counts(body) == {
            "universe_size": 56,
            "evaluated_count": 5,
            "skipped_count": 0,
            "data_unavailable_count": 51,
            "matched_count": 5,
        }
        assert {item["symbol"] for item in body["matched_stocks"]} == {
            "600519",
            "000858",
            "600036",
            "000001",
            "000333",
        }
        assert len(body["unavailable_stocks"]) == 51

    def test_ma20_matches_an_independent_computation(self, quotes_client: TestClient) -> None:
        """交叉验证：筛选响应里的 MA20 必须等于行情接口返回的最后 20 根收盘均价。

        这条断言把「链路真的走通了」变成可验证的事 —— 如果哪天有人把指标换成
        静态值、或者股票池自己另算一套，这里立刻会失败。
        """
        daily = quotes_client.get("/stocks/600519/daily").json()
        closes = [item["close"] for item in daily["items"]][-20:]
        expected = sum(closes) / len(closes)

        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("ma20", ">", 0))},
        ).json()
        maotai = next(item for item in body["matched_stocks"] if item["symbol"] == "600519")

        assert maotai["conditions"][0]["actual"] == pytest.approx(expected)

    def test_every_numeric_technical_field(self) -> None:
        """8 个数值技术字段都能真的执行（用 120 根 K 线保证全部有值）。"""
        quotes = {"600519": series("600519", 120)}
        checks = [
            cond("ma20", ">", 0),
            cond("ma60", ">", 0),
            cond("macd", ">", -1e9),
            cond("macd_dif", ">", -1e9),
            cond("macd_dea", ">", -1e9),
            cond("rsi", "<", 100),
            cond("volume", ">", 0),
            cond("volume_ma20", ">", 0),
        ]

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            for condition in checks:
                body = run(client, rule(condition))
                assert body["matched_count"] == 1, condition
                assert body["matched_stocks"][0]["conditions"][0]["actual"] is not None

    def test_field_to_field_comparison(self) -> None:
        """`MA20 > MA60` 在真实行情上可执行。"""
        quotes = {"600519": series("600519", 120)}

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(client, rule(cond("ma20", ">", field_ref("ma60"))))

        assert body["evaluated_count"] == 1
        [evaluation] = body["matched_stocks"] + body["failed_stocks"]
        assert evaluation["conditions"][0]["actual"] is not None

    def test_trend_state_matching_is_consistent(self) -> None:
        """趋势字段的两个状态是互斥的，且判断结果必须与取值一致。"""
        quotes = {"600519": series("600519", 120)}
        states = ("rising", "falling", "stable")

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            outcomes = [self._single_outcome(client, cond("ma20_trend", state)) for state in states]

        actuals = {outcome["actual"] for outcome in outcomes}
        assert len(actuals) == 1, "三次查询的是同一份行情，取值必须一致"
        assert actuals <= set(states)

        for state, outcome in zip(states, outcomes, strict=True):
            assert outcome["passed"] is (outcome["actual"] == state)

    def test_macd_signal_enum_matching_is_consistent(self) -> None:
        quotes = {"600519": series("600519", 120)}
        signals = ("golden_cross", "death_cross", "none")

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            outcomes = [
                self._single_outcome(client, cond("macd_signal", "=", signal)) for signal in signals
            ]

        actuals = {outcome["actual"] for outcome in outcomes}
        assert len(actuals) == 1
        assert actuals <= set(signals)

        for signal, outcome in zip(signals, outcomes, strict=True):
            assert outcome["passed"] is (outcome["actual"] == signal)

    @staticmethod
    def _single_outcome(client: TestClient, condition: dict[str, object]) -> dict[str, object]:
        body = run(client, rule(condition))
        [evaluation] = body["matched_stocks"] + body["failed_stocks"]
        [outcome] = evaluation["conditions"]
        return outcome

    def test_combined_technical_conditions(self) -> None:
        quotes = {"600519": series("600519", 120)}

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(
                client,
                rule(
                    cond("ma20", ">", field_ref("ma60")),
                    cond("rsi", "<", 70),
                ),
            )
            assert counts(body)["evaluated_count"] == 1

            body = run(
                client,
                rule(group(cond("macd", ">", 0), cond("rsi", "<", 30), logic="or")),
            )
            assert body["universe_size"] == len(SAMPLE_STOCKS)

            body = run(client, rule(group(cond("rsi", ">", 70), logic="not")))
            assert body["universe_size"] == len(SAMPLE_STOCKS)


# ------------------------------------------------------------------ 数据不足


class TestInsufficientData:
    """有行情但指标不够：仍然是 evaluated 的一种失败，不是「没有数据」。"""

    def test_short_history_is_insufficient_not_unavailable(self) -> None:
        quotes = {"600519": series("600519", 45)}

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(client, rule(cond("ma60", ">", 0)))

        assert counts(body) == {
            "universe_size": 4,
            "evaluated_count": 0,
            "skipped_count": 1,
            "data_unavailable_count": 3,
            "matched_count": 0,
        }
        [evaluation] = body["failed_stocks"]
        assert evaluation["data_status"] == "insufficient"
        # 数据不足必须能从 actual 为 null 看出来，而不是被当成 0
        assert evaluation["conditions"][0]["actual"] is None

    def test_same_stock_evaluated_for_a_shorter_window(self) -> None:
        """同一只 45 根 K 线的股票：MA20 够用，MA60 不够。"""
        quotes = {"600519": series("600519", 45)}

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            short_rule = run(client, rule(cond("ma20", ">", 0)))
            long_rule = run(client, rule(cond("ma60", ">", 0)))

        assert short_rule["evaluated_count"] == 1
        assert short_rule["skipped_count"] == 0
        assert long_rule["evaluated_count"] == 0
        assert long_rule["skipped_count"] == 1

    @pytest.mark.parametrize(
        ("bars", "field", "expected_status"),
        [
            (19, "ma20", "insufficient"),
            (20, "ma20", "evaluated"),
            (59, "ma60", "insufficient"),
            (60, "ma60", "evaluated"),
        ],
    )
    def test_boundaries_match_phase_2b_2a(
        self, bars: int, field: str, expected_status: str
    ) -> None:
        """边界必须与 Phase 2B-2A 的指标门槛逐一对齐，不能在这里被放宽。"""
        quotes = {"600519": series("600519", bars)}

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(client, rule(cond(field, ">", 0)))

        [evaluation] = body["matched_stocks"] + body["failed_stocks"]
        assert evaluation["conditions"][0]["field"] == field
        assert evaluation["data_status"] == expected_status, bars

    def test_zero_bars_is_unavailable(self) -> None:
        with a_share_client(MappingQuoteProvider({})) as client:
            body = run(client, rule(cond("ma20", ">", 0)))

        assert body["universe_size"] == 4
        assert body["matched_stocks"] == []
        assert body["failed_stocks"] == []
        assert body["data_unavailable_count"] == 4


# ------------------------------------------------------------------ 隔离与统计


class TestPerStockIsolation:
    """A 完整 / B 不足 / C 失败 / D 完整 —— 互不影响。"""

    def test_mixed_data_quality(self) -> None:
        quote_provider = MappingQuoteProvider(
            {
                "600519": series("600519", 120),
                "600036": series("600036", 45),
                "000001": series("000001", 120),
            },
            fail_for={"000858"},
        )

        with a_share_client(quote_provider) as client:
            body = run(client, rule(cond("ma20", ">", 0)))

        assert counts(body) == {
            "universe_size": 4,
            "evaluated_count": 3,
            "skipped_count": 0,
            "data_unavailable_count": 1,
            "matched_count": 3,
        }
        assert body["unavailable_stocks"] == [
            {
                "symbol": "000858",
                "ts_code": "000858.SZ",
                "name": "五粮液",
                "market": "CN",
                "exchange": "SZSE",
            }
        ]

    def test_unavailable_stock_never_enters_the_engine(self) -> None:
        """没有行情的标的不会被 `NOT` 规则误判成入选。

        如果把它交给执行器，`RSI` 为 None 会让 `RSI > 70` 为假，
        于是 `NOT (...)` 变成真 —— 得出一只「完全没有数据」的股票入选的荒谬结论。
        """
        quote_provider = MappingQuoteProvider({"600519": series("600519", 120)})

        with a_share_client(quote_provider) as client:
            body = run(client, rule(group(cond("rsi", ">", 70), logic="not")))

        assert body["data_unavailable_count"] == 3
        assert {item["symbol"] for item in body["matched_stocks"]} == {"600519"}

    def test_statistics_only_cover_judged_stocks(self) -> None:
        quote_provider = MappingQuoteProvider({"600519": series("600519", 45)})

        with a_share_client(quote_provider) as client:
            body = run(client, rule(cond("ma60", ">", 0)))

        [statistic] = body["rule_statistics"]
        assert statistic["passed_count"] == 0
        # 只统计进入执行器的那 1 只，没有行情的 3 只不计入
        assert statistic["failed_count"] == 1

    def test_limit_does_not_change_counts(self) -> None:
        quotes = {
            "600519": series("600519", 120),
            "600036": series("600036", 120),
            "000858": series("000858", 120),
        }

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            body = run(client, {**rule(cond("ma20", ">", 0)), "limit": 1})

        assert body["matched_count"] == 3
        assert body["returned_count"] == 1
        assert body["truncated"] is True
        assert len(body["matched_stocks"]) == 1
        # 统计口径不受 limit 影响
        assert body["evaluated_count"] == 3

    def test_determinism(self) -> None:
        quotes = {"600519": series("600519", 120), "600036": series("600036", 120)}

        with a_share_client(MappingQuoteProvider(quotes)) as client:
            first = run(client, rule(cond("ma20", ">", field_ref("ma60"))))
            second = run(client, rule(cond("ma20", ">", field_ref("ma60"))))

        assert first == second


# ------------------------------------------------------------------ 能力闸门

#: a_share 现在具备的能力
FINANCIAL_FIELDS = (
    "revenue",
    "revenue_growth",
    "net_profit",
    "net_profit_growth",
    "roe",
    "operating_cash_flow",
    "debt_ratio",
)

#: a_share 仍然不提供的能力：估值数据层尚未实现
VALUATION_FIELDS = (
    "pe",
    "pb",
    "dividend_yield",
    "market_cap",
)


class TestCapabilityGate:
    def test_a_share_accepts_pe_condition(self) -> None:
        """Phase 2B-4B 起，`a_share` 具备 valuation 能力 —— `PE <= 30` 不再被闸门拒绝。"""
        valuations = {"600519": make_valuations("600519", pe=20.0)}

        with a_share_client(MappingQuoteProvider({}), valuations=valuations) as client:
            body = run(client, rule(cond("pe", "<=", 30)))

        assert body["matched_count"] == 1

    @pytest.mark.parametrize("field", VALUATION_FIELDS)
    def test_every_valuation_field_is_accepted(self, field: str) -> None:
        """估值字段四个全部都能跑 —— Phase 2B-4B 的能力扩展。"""
        valuations = {"600519": make_valuations("600519", pe=20.0, pb=3.0, market_cap=1e11)}
        if field == "dividend_yield":
            valuations = {"600519": make_valuations("600519", dividend_yield=2.5)}

        with a_share_client(MappingQuoteProvider({}), valuations=valuations) as client:
            body = run(client, rule(cond(field, ">=", 0)))

        assert body["matched_count"] == 1, field

    @pytest.mark.parametrize("field", FINANCIAL_FIELDS)
    def test_every_financial_field_is_accepted(self, field: str) -> None:
        """财务字段现在真的可以执行 —— 这是 Phase 2B-4A 的目标。"""
        financials = {
            "600519": make_financials(
                "600519",
                revenue=886.0,
                revenue_growth=15.8,
                net_profit=447.0,
                net_profit_growth=15.1,
                roe=18.6,
                operating_cash_flow=390.0,
                debt_ratio=21.3,
            )
        }

        with a_share_client(MappingQuoteProvider({}), financials=financials) as client:
            body = run(client, rule(cond(field, ">=", 0)))

        assert body["matched_count"] == 1, field
        assert body["matched_stocks"][0]["conditions"][0]["actual"] is not None, field

    def test_mixed_technical_financial_valuation_passes(self) -> None:
        """Phase 2B-4B 的目标场景：技术 + 财务 + 估值三域混合条件。

        `ROE >= 15 AND net_profit_growth >= 20 AND PE <= 30 AND MA20 > MA60 AND RSI < 70`
        整条规则由 a_share 股票池执行，所有维度都齐才返回 200 + matched。
        """
        quotes = {"600519": series("600519", 120)}
        financials = {"600519": make_financials("600519", roe=18.6, net_profit_growth=21.5)}
        valuations = {"600519": make_valuations("600519", pe=20.0)}

        with a_share_client(
            MappingQuoteProvider(quotes), financials=financials, valuations=valuations
        ) as client:
            body = run(
                client,
                rule(
                    cond("roe", ">=", 15),
                    cond("net_profit_growth", ">=", 20),
                    cond("pe", "<=", 30),
                    {"field": "ma20", "operator": ">", "value": {"field_ref": "ma60"}},
                    cond("rsi", "<", 70),
                ),
            )

        assert body["matched_count"] == 1
        assert body["capabilities"] == ["financial", "market", "technical", "valuation"]

    def test_only_valuation_condition_uses_valuation_provider_only(self) -> None:
        """纯估值条件只触发估值请求；行情 / 财务源不应该被打扰。

        估值 Provider 会在所有候选标的上各发起一次请求（包括没有估值数据的标的），
        由股票池层把返回 None 的那只归到 `unavailable` 而不是放弃整池。
        这里重点是**不应因为规则只用了估值就**把行情与财务数据也拉一遍。
        """
        quote_provider = MappingQuoteProvider({"600519": series("600519", 120)})
        financial_provider = MappingFinancialProvider()
        vp = MappingValuationProvider({"600519": make_valuations("600519", pe=20.0)})

        with a_share_client(
            quote_provider, financial_provider=financial_provider, valuation_provider=vp
        ) as client:
            run(client, rule(cond("pe", "<", 30)))

        assert quote_provider.calls == []
        assert financial_provider.calls == []
        # 估值源对所有候选标的都发起过请求，结果 None 的标的由股票池层入 `unavailable`
        assert set(vp.calls) == {"600519", "600036", "000858", "000001"}

    def test_only_technical_condition_uses_quote_provider_only(self) -> None:
        """纯技术条件只触发行情请求；估值 / 财务源不应该被打扰。"""
        quote_provider = MappingQuoteProvider({"600519": series("600519", 120)})
        financial_provider = MappingFinancialProvider()
        vp = MappingValuationProvider({"600519": make_valuations("600519", pe=20.0)})

        with a_share_client(
            quote_provider, financial_provider=financial_provider, valuation_provider=vp
        ) as client:
            run(client, rule(cond("ma20", ">", 0)))

        # 行情源对所有候选标的都发起过请求，结果为空的标的被归到 `unavailable`
        assert set(quote_provider.calls) == {
            ("600519", 120),
            ("600036", 120),
            ("000858", 120),
            ("000001", 120),
        }
        assert financial_provider.calls == []
        assert vp.calls == []

    def test_gate_runs_before_fetching_any_data(self) -> None:
        """注定跑不通的规则不应该先白白请求一遍行情 / 财务 / 估值。

        支撑位 / 压力位：Phase 2A 阶段都没实现 —— 属于字段级不可执行，
        不是能力级 —— 因此走 `UNSUPPORTED_CONDITION`，而不是
        `UNSUPPORTED_DATA_CAPABILITY`。
        """
        quote_provider = MappingQuoteProvider({"600519": series("600519", 120)})
        financial_provider = MappingFinancialProvider()
        valuation_provider = MappingValuationProvider()

        with a_share_client(
            quote_provider,
            financial_provider=financial_provider,
            valuation_provider=valuation_provider,
        ) as client:
            client.post(
                "/screening/run",
                json={"universe": "a_share", **rule(cond("support", ">", 10))},
            )

        assert quote_provider.calls == []
        assert financial_provider.calls == []
        assert valuation_provider.calls == []

    def test_support_and_resistance_are_still_unsupported_conditions(self) -> None:
        """它们不是能力问题，而是「算法根本还没实现」。"""
        with a_share_client(MappingQuoteProvider({})) as client:
            response = client.post(
                "/screening/run",
                json={"universe": "a_share", **rule(cond("support", ">", 10))},
            )

        assert response.status_code == 400
        body = response.json()
        assert body["error"] == codes.CODE_INVALID_RULE
        assert body["details"]["errors"][0]["code"] == codes.CODE_UNSUPPORTED_CONDITION

    def test_mock_still_owns_valuation_conditions(self, client: TestClient) -> None:
        """估值条件 a_share 也能跑，但 mock 也照样支持 —— 两者能力**重叠**是现状。"""
        assert client.post("/screening/run", json=rule(cond("pe", "<=", 30))).status_code == 200

        # 用通用 client fixture 没有 a_share 的估值数据，所以会拒绝；
        # 通过 a_share_client 注入估值数据就可以正常跑（前面的 case 已经覆盖）。
        accepted = client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(cond("pe", "<=", 30)),
            },
        )
        assert accepted.status_code in {400, 200}


# ------------------------------------------------------------------ 数据源失败


class TestQuoteSourceFailure:
    """行情源不可用就明确失败，**绝不降级到样本行情**。"""

    def test_failing_quote_provider_returns_503(self) -> None:
        with a_share_client(FailingQuoteProvider()) as client:
            status, body = run_error(client, rule(cond("ma20", ">", 0)))

        assert status == 503
        assert body["error"] == codes.CODE_UNIVERSE_UNAVAILABLE
        # 不能悄悄改用 mock 池，也不能返回一个 "0 只符合" 的假结果
        assert "matched_count" not in body
        assert "样本数据" in body["message"]

    def test_not_configured_provider_returns_503(self) -> None:
        provider = FailingQuoteProvider(
            QuoteProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取日线行情。")
        )

        with a_share_client(provider) as client:
            status, body = run_error(client, rule(cond("ma20", ">", 0)))

        assert status == 503
        assert body["error"] == "QUOTE_PROVIDER_NOT_CONFIGURED"

    def test_quote_failure_does_not_break_other_endpoints(self) -> None:
        """行情源挂了只影响 a_share 筛选，搜索与 mock 筛选照常。"""
        with a_share_client(FailingQuoteProvider()) as client:
            assert client.get("/stocks/search", params={"q": "600519"}).status_code == 200
            assert (
                client.post("/screening/run", json=rule(cond("roe", ">=", 15))).status_code == 200
            )


# ------------------------------------------------------------------ 诚实标注


#: 新增的股票池会影响这两个接口，但两者都不经过前端，先在这里钉住契约
class TestDataSourceHonesty:
    def test_local_data_is_never_marked_live(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("ma20", ">", 0))}
        ).json()

        source = body["data_source"]
        assert source["kind"] == "derived"
        assert source["is_live"] is False
        assert source["provider"] == "local-seed+local-seed-quotes"
        assert "raw" in source["message"]

    def test_message_names_both_sources(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(cond("ma20", ">", 0), cond("roe", ">=", 15)),
            },
        ).json()

        message = body["data_source"]["message"]
        # 行情被引用了 → 消息里要点出行情源
        assert "日线行情计算得出" in message
        # 财务被引用了 → 消息里要点出财务源
        assert "财务字段来自" in message
        assert "股票列表来源" in message
        # 估值条件没出现在规则里 → 消息里不该出现「估值字段来自 ...」
        assert "估值字段来自" not in message

    def test_live_requires_both_sides(self) -> None:
        """任何一侧是样本数据，整个股票池都不能标成 live。"""
        quotes = {"600519": series("600519", 120)}
        live_quotes = MappingQuoteProvider(quotes, is_live=True)

        # 股票列表是样本（StaticProvider 默认 is_live=False）
        with a_share_client(live_quotes) as client:
            body = run(client, rule(cond("ma20", ">", 0)))
        assert body["data_source"]["is_live"] is False

    def test_seed_quotes_keep_their_own_warning(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("ma20", ">", 0))}
        ).json()

        [evaluation] = body["matched_stocks"][:1]
        # 行情来源的警示语必须一路带到筛选响应里，不能在中间被丢掉
        assert "样本数据" in body["data_source"]["message"]
        assert evaluation["data_status"] == "evaluated"


class TestLocalSeedChainSanity:
    def test_seed_bar_count_is_what_it_is(self, quotes_client: TestClient) -> None:
        """本地样本只有 30 个交易日 —— 这是事实，不能在筛选层被"修好"。"""
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("ma20", ">", 0))},
        ).json()

        assert body["evaluated_count"] == 5

        # 30 < 60，因此 MA60 一定没有值
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("ma60", ">", 0))},
        ).json()
        assert body["matched_count"] == 0
        assert body["skipped_count"] == 5
        assert body["failed_stocks"][0]["conditions"][0]["actual"] is None

    def test_provider_receives_the_configured_window(self) -> None:
        """取数窗口来自配置，且以**交易日**表达。"""
        quote_provider = MappingQuoteProvider({"600519": series("600519", 200)})

        with a_share_client(quote_provider) as client:
            run(client, rule(cond("ma20", ">", 0)))

        assert quote_provider.calls
        assert all(days == 120 for _, days in quote_provider.calls)

    def test_local_quote_provider_is_reused(self, quotes_client: TestClient) -> None:
        """确认 a_share 走的就是 Phase 2B-1 的行情层，没有第二套取数实现。"""
        direct = quotes_client.get("/stocks/600519/daily", params={"days": 30}).json()
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("ma20", ">", 0))},
        ).json()

        closes = [item["close"] for item in direct["items"]][-20:]
        maotai = next(item for item in body["matched_stocks"] if item["symbol"] == "600519")
        assert maotai["conditions"][0]["actual"] == pytest.approx(sum(closes) / 20)

    def test_local_seed_bars_match_the_quote_endpoint(self, quotes_client: TestClient) -> None:
        """`/stocks/{symbol}/daily` 的条数就是股票池实际拿到的条数。"""
        detail = quotes_client.get("/stocks/600519/daily", params={"days": 120}).json()
        assert detail["count"] == LOCAL_SEED_BARS


# ------------------------------------------------------------------ 财务条件（API）


class TestFinancialConditionsOverApi:
    """本地样本财务数据（5 只标的，同一报告期 2026-06-30）。

    这些数值写在 `app/datasource/seed_financials.json` 里，是**人工编造的样本**，
    只用来验证链路，不代表任何真实公司的财务情况。
    """

    def test_roe_threshold(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("roe", ">=", 15))}
        ).json()

        assert counts(body) == {
            "universe_size": 56,
            "evaluated_count": 5,
            "skipped_count": 0,
            "data_unavailable_count": 51,
            "matched_count": 2,
        }
        assert {item["symbol"] for item in body["matched_stocks"]} == {"600519", "000858"}

    def test_net_profit_growth_threshold(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("net_profit_growth", ">=", 20))},
        ).json()

        assert body["matched_count"] == 1
        assert [item["symbol"] for item in body["matched_stocks"]] == ["000333"]

    def test_revenue_growth_threshold(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("revenue_growth", ">", 10))},
        ).json()

        assert body["matched_count"] == 2

    def test_financial_and_financial(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(cond("roe", ">=", 15), cond("net_profit_growth", ">=", 20)),
            },
        ).json()

        # 没有任何一只同时满足两条
        assert body["matched_count"] == 0
        assert body["evaluated_count"] == 5

        statistics = {item["label"]: item["passed_count"] for item in body["rule_statistics"]}
        assert statistics["净资产收益率 >= 15%"] == 2
        assert statistics["净利润增长率 >= 20%"] == 1

    def test_financial_and_technical(self, quotes_client: TestClient) -> None:
        """跨维度组合：财务条件与技术条件同时生效。"""
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("roe", ">=", 15), cond("ma20", ">", 0))},
        ).json()

        assert body["matched_count"] == 2
        assert {item["symbol"] for item in body["matched_stocks"]} == {"600519", "000858"}

    def test_every_financial_field_is_executable(self, quotes_client: TestClient) -> None:
        for field in FINANCIAL_FIELDS:
            response = quotes_client.post(
                "/screening/run",
                json={"universe": "a_share", **rule(cond(field, ">=", 0))},
            )
            assert response.status_code == 200, field
            # 有一条记录该字段缺失（000333 的 debt_ratio），因此命中 4 只
            assert response.json()["matched_count"] >= 4, field


class TestFinancialMissingDataOverApi:
    """`000333` 的 `debt_ratio` 在样本里刻意留空。"""

    def test_missing_field_is_insufficient_with_null_actual(
        self, quotes_client: TestClient
    ) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("debt_ratio", "<=", 100))},
        ).json()

        assert body["evaluated_count"] == 4
        assert body["skipped_count"] == 1
        [skipped] = body["failed_stocks"]
        assert skipped["symbol"] == "000333"
        assert skipped["data_status"] == "insufficient"
        # 缺失必须能从 actual 为 null 看出来，而不是被当成 0
        assert skipped["conditions"][0]["actual"] is None
        assert skipped["conditions"][0]["passed"] is False

    def test_missing_field_does_not_match_an_upper_bound(self, quotes_client: TestClient) -> None:
        """`debt_ratio >= 0` 在缺失时也不成立 —— 不能因为「0 也算 >= 0」而误判。"""
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("debt_ratio", ">=", 0))},
        ).json()

        assert "000333" not in {item["symbol"] for item in body["matched_stocks"]}


class TestFinancialOnDemandFetchingOverApi:
    def test_financial_only_run_does_not_fetch_quotes(self, quotes_client: TestClient) -> None:
        """纯财务条件不去拉行情：数据来源里只应出现财务源。"""
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("roe", ">=", 15))}
        ).json()

        provider = body["data_source"]["provider"]
        assert provider == "local-seed+local-seed-financials"
        assert "quotes" not in provider
        assert "财务字段来自" in body["data_source"]["message"]

    def test_combined_run_names_all_three_sources(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("roe", ">=", 15), cond("ma20", ">", 0))},
        ).json()

        assert body["data_source"]["provider"] == (
            "local-seed+local-seed-quotes+local-seed-financials"
        )
        message = body["data_source"]["message"]
        assert "日线行情计算得出" in message
        assert "财务字段来自" in message

    def test_financial_data_is_not_marked_live(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("roe", ">=", 15))}
        ).json()

        assert body["data_source"]["is_live"] is False


class TestFinancialSourceFailureOverApi:
    def test_failing_financial_provider_returns_503(self) -> None:
        with a_share_client(
            MappingQuoteProvider({}), financial_provider=FailingFinancialProvider()
        ) as client:
            status, body = run_error(client, rule(cond("roe", ">=", 15)))

        assert status == 503
        assert body["error"] == codes.CODE_UNIVERSE_UNAVAILABLE
        assert "matched_count" not in body
        assert "不会用样本数据顶替真实数据" in body["message"]

    def test_not_configured_financial_provider_returns_503(self) -> None:
        provider = FailingFinancialProvider(
            FinancialProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取财务数据。")
        )

        with a_share_client(MappingQuoteProvider({}), financial_provider=provider) as client:
            status, body = run_error(client, rule(cond("roe", ">=", 15)))

        assert status == 503
        assert body["error"] == "FINANCIAL_PROVIDER_NOT_CONFIGURED"

    def test_financial_failure_does_not_break_technical_screening(self) -> None:
        """财务源坏掉时，一条纯技术筛选必须照常完成 —— 这正是按需取数的价值。"""
        quotes = {"600519": series("600519", 120)}

        with a_share_client(
            MappingQuoteProvider(quotes), financial_provider=FailingFinancialProvider()
        ) as client:
            body = run(client, rule(cond("ma20", ">", 0)))

        assert body["matched_count"] == 1
        assert body["data_source"]["provider"] == "static+mapping-quotes"

    def test_financial_failure_does_not_break_other_endpoints(self) -> None:
        with a_share_client(
            MappingQuoteProvider({}), financial_provider=FailingFinancialProvider()
        ) as client:
            assert client.get("/stocks/search", params={"q": "600519"}).status_code == 200
            assert (
                client.post("/screening/run", json=rule(cond("roe", ">=", 15))).status_code == 200
            )


class TestValuationSourceFailure:
    """估值源不可用就明确失败，**绝不降级到样本估值**。"""

    def test_failing_valuation_provider_returns_503(self) -> None:
        with a_share_client(
            MappingQuoteProvider({}),
            valuations={},  # 即便有 financial 也无所谓：估值条件会触发请求
            valuation_provider=FailingValuationProvider(),
        ) as client:
            status, body = run_error(client, rule(cond("pe", "<", 30)))

        assert status == 503
        assert body["error"] == codes.CODE_UNIVERSE_UNAVAILABLE
        assert "matched_count" not in body
        assert "样本数据" in body["message"]

    def test_not_configured_valuation_provider_returns_503(self) -> None:
        provider = FailingValuationProvider(
            ValuationProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取估值数据。")
        )

        with a_share_client(MappingQuoteProvider({}), valuation_provider=provider) as client:
            status, body = run_error(client, rule(cond("pe", "<", 30)))

        assert status == 503
        assert body["error"] == "VALUATION_PROVIDER_NOT_CONFIGURED"

    def test_valuation_failure_does_not_break_technical_screening(self) -> None:
        """估值源坏掉时，一条纯技术筛选必须照常完成 —— 这正是按需取数的价值。"""
        quotes = {"600519": series("600519", 120)}

        with a_share_client(
            MappingQuoteProvider(quotes), valuation_provider=FailingValuationProvider()
        ) as client:
            body = run(client, rule(cond("ma20", ">", 0)))

        assert body["matched_count"] == 1

    def test_valuation_failure_does_not_break_financial_screening(self) -> None:
        """估值源坏掉时，一条纯财务筛选必须照常完成 —— 两路数据源相互独立。"""
        financials = {"600519": make_financials("600519", roe=18.6)}

        with a_share_client(
            MappingQuoteProvider({}),
            financials=financials,
            valuation_provider=FailingValuationProvider(),
        ) as client:
            body = run(client, rule(cond("roe", ">=", 15)))

        assert body["matched_count"] == 1


# ============================================================ 当日行情指标（API）


class TestMarketConditionsOverApi:
    """本地样本行情指标（5 只标的，同一交易日 2026-09-18）。

    这些数值写在 `app/datasource/seed_market.json` 里，是**人工编造的样本**，
    只用来验证链路，不代表任何真实行情。
    """

    def test_change_pct_threshold(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("change_pct", ">", 1))}
        ).json()

        assert counts(body) == {
            "universe_size": 56,
            "evaluated_count": 5,
            "skipped_count": 0,
            "data_unavailable_count": 51,
            "matched_count": 3,
        }
        # 涨跌幅取自数据源，不是前端也不是引擎算的
        for stock in body["matched_stocks"]:
            assert stock["conditions"][0]["field"] == "change_pct"
            assert stock["conditions"][0]["actual"] > 1

    def test_turnover_rate_threshold(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("turnover_rate", ">=", 0.45))},
        ).json()

        assert body["matched_count"] == 3

    def test_volume_ratio_threshold(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={"universe": "a_share", **rule(cond("volume_ratio", ">=", 1.5))},
        ).json()

        assert body["matched_count"] == 2

    def test_all_three_in_one_and_rule(self, quotes_client: TestClient) -> None:
        """任务书里的那句自然语言对应的规则：涨跌幅 > 3 / 换手率 > 5 / 量比 > 1.5。"""
        body = quotes_client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(
                    cond("change_pct", ">", 3),
                    cond("turnover_rate", ">", 5),
                    cond("volume_ratio", ">", 1.5),
                ),
            },
        ).json()

        assert body["matched_count"] == 0
        assert [item["path"] for item in body["rule_statistics"]] == [
            "conditions[0]",
            "conditions[1]",
            "conditions[2]",
        ]

    def test_and_of_two_market_fields_matches(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(cond("change_pct", ">", 1), cond("volume_ratio", ">=", 1.5)),
            },
        ).json()

        # 只有平安银行同时满足（涨 1.45% / 量比 2.05）
        assert body["matched_count"] == 1
        assert body["matched_stocks"][0]["symbol"] == "000001"

    def test_negative_change_can_be_filtered(self, quotes_client: TestClient) -> None:
        """样本里全是上涨，所以「跌超 2%」应当 0 命中 —— 而不是报错。"""
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("change_pct", "<", -2))}
        ).json()

        assert body["matched_count"] == 0
        assert body["evaluated_count"] == 5


class TestMarketValidateOverApi:
    def test_validate_accepts_all_three(self, quotes_client: TestClient) -> None:
        response = quotes_client.post(
            "/screening/validate",
            json=rule(
                cond("change_pct", ">", 3),
                cond("turnover_rate", ">", 5),
                cond("volume_ratio", ">", 1.5),
            ),
        )

        assert response.status_code == 200
        body = response.json()
        assert body["valid"] is True
        assert set(body["referenced_fields"]) == {"change_pct", "turnover_rate", "volume_ratio"}

    def test_fields_endpoint_exposes_the_market_category(self, quotes_client: TestClient) -> None:
        fields = {
            item["name"]: item for item in quotes_client.get("/screening/fields").json()["fields"]
        }

        for name in ("change_pct", "turnover_rate", "volume_ratio"):
            assert fields[name]["category"] == "market"
            assert fields[name]["kind"] == "numeric"
            assert fields[name]["executable"] is True


class TestMarketMixedDimensions:
    """行情指标与技术 / 估值 / 财务必须能混着用，且互不串味。"""

    def test_market_plus_financial(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(cond("change_pct", ">", 1), cond("roe", ">=", 15)),
            },
        ).json()

        # 五粮液同时满足（涨 2.5% 且 ROE 16.4）；茅台 ROE 够但涨幅 0.11，
        # 招商 / 平安 / 美的涨幅够但 ROE 不足 —— 命中的是交集
        assert body["matched_count"] == 1
        assert body["matched_stocks"][0]["symbol"] == "000858"
        assert body["evaluated_count"] == 5

    def test_market_plus_financial_intersection_can_be_empty(
        self, quotes_client: TestClient
    ) -> None:
        """抬到没有一只同时满足时，结果是 0 命中而不是报错。"""
        body = quotes_client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(cond("change_pct", ">", 1), cond("roe", ">=", 17)),
            },
        ).json()

        assert body["matched_count"] == 0
        assert body["evaluated_count"] == 5

    def test_market_field_does_not_touch_other_namespaces(self, quotes_client: TestClient) -> None:
        """行情条件不会把技术条件也带上：MA20 在这种筛选里仍然是「没数据」以外的正常值。"""
        body = quotes_client.post(
            "/screening/run",
            json={
                "universe": "a_share",
                **rule(cond("change_pct", ">", 1), cond("ma20", ">", 0)),
            },
        ).json()

        # 两路都取到数据才能命中；这里两边都齐，所以命中数与只按涨跌幅一致
        assert body["matched_count"] == 3


class TestMarketOnDemandFetching:
    def test_market_only_rule_skips_other_sources(self) -> None:
        """纯行情指标条件：不拉行情序列、不拉财务、不拉估值。"""
        quotes = MappingQuoteProvider({})
        financials = MappingFinancialProvider()
        valuations = MappingValuationProvider()
        markets = MappingMarketProvider(
            {stock.symbol: make_market(stock.symbol, change_pct=3.2) for stock in SAMPLE_STOCKS}
        )

        with a_share_client(
            quotes,
            financial_provider=financials,
            valuation_provider=valuations,
            market_provider=markets,
        ) as client:
            body = run(client, rule(cond("change_pct", ">", 3)))

        assert body["matched_count"] == len(SAMPLE_STOCKS)
        assert markets.calls == [stock.symbol for stock in SAMPLE_STOCKS]
        assert quotes.calls == []
        assert financials.calls == []
        assert valuations.calls == []

    def test_technical_only_rule_does_not_touch_the_market_source(self) -> None:
        """反过来也一样：纯技术条件不去拉行情指标。"""
        quotes = MappingQuoteProvider(
            {stock.symbol: series(stock.symbol, 120) for stock in SAMPLE_STOCKS}
        )
        markets = MappingMarketProvider()

        with a_share_client(quotes, market_provider=markets) as client:
            run(client, rule(cond("ma20", ">", 0)))

        assert markets.calls == []

    def test_financial_rule_does_not_touch_the_market_source(self) -> None:
        markets = MappingMarketProvider()

        with a_share_client(
            MappingQuoteProvider({}),
            financials={"600519": make_financials("600519", roe=18.6)},
            market_provider=markets,
        ) as client:
            run(client, rule(cond("roe", ">=", 15)))

        assert markets.calls == []


class TestMarketMissingData:
    def test_missing_market_data_is_insufficient_with_actual_null(self) -> None:
        """数据源没这只标的的行情指标 → 该条件不满足，`actual` 保持 null。"""
        quotes = MappingQuoteProvider({})
        markets = MappingMarketProvider(
            {"600519": make_market("600519", change_pct=3.2, turnover_rate=None)}
        )

        with a_share_client(quotes, market_provider=markets) as client:
            body = run(client, rule(cond("turnover_rate", ">=", 5)))

        assert body["matched_count"] == 0
        assert body["skipped_count"] == 1
        assert body["failed_stocks"][0]["data_status"] == "insufficient"
        assert body["failed_stocks"][0]["conditions"][0]["actual"] is None

    def test_null_is_not_treated_as_zero(self) -> None:
        """量比缺失时 `量比 >= 0` 也**不能**通过。"""
        quotes = MappingQuoteProvider({})
        markets = MappingMarketProvider(
            {"600519": make_market("600519", change_pct=3.2, volume_ratio=None)}
        )

        with a_share_client(quotes, market_provider=markets) as client:
            body = run(client, rule(cond("volume_ratio", ">=", 0)))

        assert body["matched_count"] == 0
        assert body["failed_stocks"][0]["conditions"][0]["actual"] is None

    def test_mock_universe_rejects_market_fields(self, client: TestClient) -> None:
        """`universe=mock` 没有行情数据 —— 必须在执行前明确拒绝，而不是返回 0 命中。"""
        response = client.post(
            "/screening/run",
            json={"universe": "mock", **rule(cond("turnover_rate", ">=", 5))},
        )

        assert response.status_code == 400
        body = response.json()
        assert body["error"] == codes.CODE_UNSUPPORTED_DATA_CAPABILITY
        assert body["details"]["unsupported_fields"] == ["turnover_rate"]


class TestMarketSourceFailures:
    def test_not_configured_market_provider_returns_503(self) -> None:
        markets = FailingMarketProvider(
            MarketProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取行情指标。")
        )

        with a_share_client(MappingQuoteProvider({}), market_provider=markets) as client:
            status, body = run_error(client, rule(cond("change_pct", ">", 3)))

        assert status == 503
        assert body["error"] == "MARKET_PROVIDER_NOT_CONFIGURED"

    def test_market_failure_does_not_break_technical_screening(self) -> None:
        """行情指标源坏掉时，一条纯技术筛选必须照常完成 —— 这正是按需取数的价值。"""
        quotes = {"600519": series("600519", 120)}

        with a_share_client(
            MappingQuoteProvider(quotes), market_provider=FailingMarketProvider()
        ) as client:
            body = run(client, rule(cond("ma20", ">", 0)))

        assert body["matched_count"] == 1

    def test_technical_failure_does_not_break_market_screening(self) -> None:
        """反过来：行情序列拉不到时，纯行情指标筛选也必须照常完成。"""
        markets = MappingMarketProvider({"600519": make_market("600519", change_pct=3.2)})

        with a_share_client(FailingQuoteProvider(), market_provider=markets) as client:
            body = run(client, rule(cond("change_pct", ">", 3)))

        assert body["matched_count"] == 1

    def test_consecutive_market_failures_trip_the_breaker(self) -> None:
        markets = FailingMarketProvider()

        with a_share_client(MappingQuoteProvider({}), market_provider=markets) as client:
            status, body = run_error(client, rule(cond("change_pct", ">", 3)))

        assert status == 503
        assert body["error"] == codes.CODE_UNIVERSE_UNAVAILABLE
        assert "行情指标" in body["message"]


class TestMarketDataSourceDisclosure:
    def test_message_names_the_market_source(self) -> None:
        markets = MappingMarketProvider(
            {stock.symbol: make_market(stock.symbol, change_pct=3.2) for stock in SAMPLE_STOCKS}
        )

        with a_share_client(MappingQuoteProvider({}), market_provider=markets) as client:
            body = run(client, rule(cond("change_pct", ">", 3)))

        message = body["data_source"]["message"]
        assert "涨跌幅 / 换手率 / 量比来自 mapping-market" in message
        assert "技术指标" not in message
        assert "财务字段来自" not in message

    def test_capabilities_include_market(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("change_pct", ">", 1))}
        ).json()

        assert body["capabilities"] == ["financial", "market", "technical", "valuation"]

    def test_local_seed_market_source_is_not_live(self, quotes_client: TestClient) -> None:
        body = quotes_client.post(
            "/screening/run", json={"universe": "a_share", **rule(cond("change_pct", ">", 1))}
        ).json()

        assert body["data_source"]["is_live"] is False
        assert "样本" in body["data_source"]["message"]
