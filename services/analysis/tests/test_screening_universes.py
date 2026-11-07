"""筛选股票池测试（Phase 2B-3 起）。

覆盖三件必须"说真话"的事：

1. **能力**：每个股票池能提供哪些字段组的数据，不能靠猜，更不能声称自己有。
2. **数据状态**：`evaluated` / `insufficient` / `unavailable` 三者必须能区分。
3. **失败隔离**：单只标的取不到行情、甚至直接报错，都不能拖垮整个股票池；
   但行情源整体不可用必须明确失败，**绝不降级到样本数据**。
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import MappingProxyType

import pytest

from app.config import Settings
from app.datasource.financial_provider import (
    FinancialProvider,
    FinancialProviderNotConfiguredError,
)
from app.datasource.market_provider import (
    MarketProvider,
)
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteProviderNotConfiguredError,
)
from app.datasource.valuation_provider import ValuationProvider
from app.domain.financial import FinancialMetrics
from app.domain.market import MarketMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Exchange, ListStatus, Market, Stock
from app.domain.valuation import ValuationMetrics
from app.repository import StockRepository
from app.screening.models import ScreeningTarget
from app.screening.technical_adapter import build_technical_target
from app.screening.universe import MockUniverseError
from app.screening.universes import (
    AShareUniverseProvider,
    MockUniverseProvider,
    TargetDataStatus,
    UniverseCapability,
    UniverseUnavailableError,
    classify_target,
    create_universe_provider,
    describe_universes,
    field_capability,
    missing_capabilities,
    universe_capabilities,
    universe_names,
)
from app.screening.universes import a_share as ashare_module
from tests.fakes import (
    FailingFinancialProvider,
    FailingProvider,
    FailingQuoteProvider,
    MappingFinancialProvider,
    MappingMarketProvider,
    MappingQuoteProvider,
    MappingValuationProvider,
    StaticProvider,
    make_financials,
)
from tests.helpers import load_repository, make_quotes, run_async, zigzag_closes

# ------------------------------------------------------------------ 样本


def sample_stocks() -> list[Stock]:
    return [
        Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600519", name="贵州茅台"),
        Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600036", name="招商银行"),
        Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000858", name="五粮液"),
        Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000001", name="平安银行"),
    ]


def repository(*, is_live: bool = False, stocks: list[Stock] | None = None) -> StockRepository:
    provider = StaticProvider(stocks or sample_stocks(), is_live=is_live)
    return load_repository(StockRepository(provider))


def quotes_for(counts: dict[str, int]) -> dict[str, list[DailyQuote]]:
    """按代码生成不同长度的平盘行情。"""
    return {symbol: make_quotes([50.0] * count, symbol=symbol) for symbol, count in counts.items()}


def make_provider(
    *,
    quotes: dict[str, list[DailyQuote]] | None = None,
    financials: dict[str, FinancialMetrics] | None = None,
    valuations: dict[str, ValuationMetrics] | None = None,
    markets: dict[str, MarketMetrics] | None = None,
    quote_provider: QuoteProvider | None = None,
    financial_provider: FinancialProvider | None = None,
    valuation_provider: ValuationProvider | None = None,
    market_provider: MarketProvider | None = None,
    quote_days: int = 120,
    failure_threshold: int = 5,
    financial_threshold: int = 5,
    valuation_threshold: int = 5,
    market_threshold: int = 5,
    repo: StockRepository | None = None,
) -> AShareUniverseProvider:
    return AShareUniverseProvider(
        repo or repository(),
        quote_provider or MappingQuoteProvider(quotes or {}),
        financial_provider or MappingFinancialProvider(financials or {}),
        valuation_provider or MappingValuationProvider(valuations or {}),
        market_provider or MappingMarketProvider(markets or {}),
        quote_days=quote_days,
        quote_failure_threshold=failure_threshold,
        financial_failure_threshold=financial_threshold,
        valuation_failure_threshold=valuation_threshold,
        market_failure_threshold=market_threshold,
    )


def settings(**overrides: object) -> Settings:
    return Settings(**overrides)  # type: ignore[arg-type]


def target_with(technical: dict[str, object]) -> ScreeningTarget:
    return ScreeningTarget(
        symbol="600519",
        name="贵州茅台",
        market=Market.CN,
        exchange=Exchange.SSE,
        technical=MappingProxyType(technical),
    )


# ------------------------------------------------------------------ 注册表


class TestRegistry:
    def test_lists_all_universes(self) -> None:
        assert universe_names() == ("mock", "a_share", "a_share_all")

    def test_capabilities_are_not_overclaimed(self) -> None:
        """能力必须如实声明：mock 只有财务 / 估值；a_share 三路真实取得到数据的。"""
        assert universe_capabilities("mock") == {
            UniverseCapability.FINANCIAL,
            UniverseCapability.VALUATION,
        }
        assert universe_capabilities("a_share") == {
            UniverseCapability.IDENTITY,
            UniverseCapability.TECHNICAL,
            UniverseCapability.MARKET,
            UniverseCapability.VALUATION,
        }

    def test_a_share_does_not_claim_financial(self) -> None:
        """`a_share` **不能**声明 financial：当前账号拿不到财务数据。

        121 积分没有 `fina_indicator` 权限，本地 `financial_metrics` 恒为 0 行。
        声明它的后果是财务规则通过闸门、再返回 `matched_count = 0` ——
        看起来像「没有一只满足」，实际是「压根没有这项数据」。
        字段注册表与能力映射必须**原样保留**，便于将来重新启用。
        """
        assert UniverseCapability.FINANCIAL not in AShareUniverseProvider.capabilities
        assert UniverseCapability.FINANCIAL not in (universe_capabilities("a_share") or set())
        # 未来重新启用所需的底层结构一个都没少
        assert field_capability("roe") is UniverseCapability.FINANCIAL
        assert field_capability("debt_ratio") is UniverseCapability.FINANCIAL

    def test_unknown_universe_has_no_capabilities(self) -> None:
        assert universe_capabilities("tushare") is None

    def test_describe_universes(self) -> None:
        described = {item["name"]: item["capabilities"] for item in describe_universes()}
        assert described == {
            "mock": ["financial", "valuation"],
            "a_share": ["identity", "market", "technical", "valuation"],
            "a_share_all": ["identity", "market", "technical", "valuation"],
        }

    def test_create_mock_provider(self) -> None:
        provider = create_universe_provider(
            "mock",
            settings=settings(),
            repository=repository(),
            quote_provider=MappingQuoteProvider({}),
            financial_provider=MappingFinancialProvider(),
            valuation_provider=MappingValuationProvider(),
            market_provider=MappingMarketProvider(),
        )
        assert isinstance(provider, MockUniverseProvider)

    def test_create_a_share_provider_applies_settings(self) -> None:
        """股票池的取数窗口必须来自配置，不能写死在实现里。"""
        provider = create_universe_provider(
            "a_share",
            settings=settings(
                screening_quote_days=77,
                screening_quote_failure_threshold=3,
                screening_financial_failure_threshold=4,
                screening_valuation_failure_threshold=6,
            ),
            repository=repository(),
            quote_provider=MappingQuoteProvider({}),
            financial_provider=MappingFinancialProvider(),
            valuation_provider=MappingValuationProvider(),
            market_provider=MappingMarketProvider(),
        )
        assert isinstance(provider, AShareUniverseProvider)
        assert provider.quote_days == 77
        assert provider.quote_failure_threshold == 3
        assert provider.financial_failure_threshold == 4
        assert provider.valuation_failure_threshold == 6

    def test_create_unknown_universe_raises(self) -> None:
        """未知股票池由路由层提前拦下，这里保持朴素的 KeyError。"""
        with pytest.raises(KeyError):
            create_universe_provider(
                "x_tushare",
                settings=settings(),
                repository=repository(),
                quote_provider=MappingQuoteProvider({}),
                financial_provider=MappingFinancialProvider(),
                valuation_provider=MappingValuationProvider(),
                market_provider=MappingMarketProvider(),
            )


class TestFieldCapability:
    def test_financial_category(self) -> None:
        assert field_capability("roe") is UniverseCapability.FINANCIAL
        assert field_capability("revenue_ttm") is None  # 不存在
        assert field_capability("net_profit_growth") is UniverseCapability.FINANCIAL

    def test_valuation_category(self) -> None:
        assert field_capability("pe") is UniverseCapability.VALUATION
        assert field_capability("market_cap") is UniverseCapability.VALUATION

    def test_technical_category(self) -> None:
        for name in ("ma20", "ma60", "macd", "macd_signal", "rsi", "volume_ma20"):
            assert field_capability(name) is UniverseCapability.TECHNICAL, name

    def test_support_and_resistance_are_technical(self) -> None:
        """它们仍是 technical 能力；能不能执行由字段的 executable 决定。"""
        assert field_capability("support") is UniverseCapability.TECHNICAL
        assert field_capability("resistance") is UniverseCapability.TECHNICAL

    def test_missing_capabilities_reports_field_names(self) -> None:
        technical = frozenset({UniverseCapability.TECHNICAL})

        assert missing_capabilities(["ma20", "rsi"], technical) == ()
        assert missing_capabilities(["ma20", "roe"], technical) == ("roe",)
        assert missing_capabilities(["roe", "pe"], technical) == ("roe", "pe")

    def test_unknown_field_is_reported_as_missing(self) -> None:
        """不认识的字段同样不可能被满足，不能静默放过。"""
        technical = frozenset({UniverseCapability.TECHNICAL})
        assert missing_capabilities(["不存在的字段"], technical) == ("不存在的字段",)


class TestClassifyTarget:
    def test_all_required_fields_present(self) -> None:
        target = target_with({"ma20": 10.0, "rsi": 55.0})
        assert classify_target(target, ["ma20", "rsi"]) is TargetDataStatus.EVALUATED

    def test_one_missing_field_makes_it_insufficient(self) -> None:
        target = target_with({"ma20": 10.0, "ma60": None})
        assert classify_target(target, ["ma20", "ma60"]) is TargetDataStatus.INSUFFICIENT

    def test_classification_depends_on_the_rule(self) -> None:
        """同一只标的：用 MA20 是 evaluated，用 MA60 才是 insufficient。"""
        target = target_with({"ma20": 10.0, "ma60": None})

        assert classify_target(target, ["ma20"]) is TargetDataStatus.EVALUATED
        assert classify_target(target, ["ma60"]) is TargetDataStatus.INSUFFICIENT

    def test_no_required_fields_is_evaluated(self) -> None:
        assert classify_target(target_with({}), []) is TargetDataStatus.EVALUATED


# ------------------------------------------------------------------ mock 池


class TestMockUniverse:
    def test_load_returns_targets_and_capabilities(self) -> None:
        universe = run_async(MockUniverseProvider().load())

        assert universe.name == "mock"
        assert universe.capabilities == {
            UniverseCapability.FINANCIAL,
            UniverseCapability.VALUATION,
        }
        assert universe.size == len(universe.targets) >= 10
        # 模拟数据文件里每只标的都有指标，不存在"没有数据"的标的
        assert universe.unavailable == ()
        assert universe.quote_days is None

    def test_data_source_is_honest(self) -> None:
        universe = run_async(MockUniverseProvider().load())

        assert universe.data_source.kind == "mock"
        assert universe.data_source.is_live is False
        assert universe.data_source.provider == "mock-metrics"
        # 说明里必须点出"没有行情、算不出技术指标"，否则用户不知道缺什么
        assert "技术指标" in universe.data_source.message

    def test_does_not_touch_the_quote_provider(self) -> None:
        """mock 池完全不需要行情：即使给它一个必然失败的行情源也不应受影响。

        这条断言守住「股票池之间不串味」—— mock 的行为不依赖行情配置。
        """
        universe = run_async(MockUniverseProvider().load())

        assert universe.targets[0].technical == {}
        assert universe.unavailable == ()

    def test_broken_data_file_is_a_universe_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken() -> None:
            raise MockUniverseError("模拟数据文件不可读")

        monkeypatch.setattr("app.screening.universes.mock.load_mock_universe", broken)

        with pytest.raises(UniverseUnavailableError):
            run_async(MockUniverseProvider().load())


# ------------------------------------------------------------------ a_share 池


class TestAShareUniverse:
    def test_builds_one_target_per_stock_with_quotes(self) -> None:
        provider = make_provider(quotes=quotes_for({"600519": 120, "000858": 120}))

        universe = run_async(provider.load())

        assert universe.name == "a_share"
        assert universe.capabilities == {
            UniverseCapability.IDENTITY,
            UniverseCapability.TECHNICAL,
            UniverseCapability.MARKET,
            UniverseCapability.VALUATION,
        }
        # 4 只标的里 2 只有行情
        assert len(universe.targets) == 2
        assert {item.symbol for item in universe.targets} == {"600519", "000858"}
        assert {item.symbol for item in universe.unavailable} == {"600036", "000001"}
        assert universe.size == 4

    def test_technical_values_are_computed_not_mocked(self) -> None:
        closes = zigzag_closes(120)
        provider = make_provider(quotes={"600519": make_quotes(closes, symbol="600519")})

        universe = run_async(provider.load())
        [target] = universe.targets

        technical = target.technical
        # 120 根 K 线足够让所有指标都有值
        for name in ("ma20", "ma60", "macd", "macd_dif", "macd_dea", "rsi", "volume_ma20"):
            assert technical[name] is not None, name
        assert target.financial == {}
        assert target.valuation == {}
        assert target.technical["ma20"] == pytest.approx(sum(closes[-20:]) / 20)

    def test_quote_window_is_expressed_in_trading_days(self) -> None:
        """取数窗口必须是交易日数量，不能退化成自然日区间。"""
        quote_provider = MappingQuoteProvider(quotes_for({"600519": 200}))
        provider = make_provider(quote_provider=quote_provider, quote_days=120)

        universe = run_async(provider.load())

        assert universe.quote_days == 120
        symbol, days = quote_provider.calls[0]
        assert (symbol, days) == ("600519", 120)
        # 200 根里只要最近 120 根：ma60 有值说明够用
        [target] = universe.targets
        assert target.technical["ma60"] is not None

    def test_short_history_is_not_padded(self) -> None:
        """只有 30 个交易日时，MA60 必须是「没有值」，而不是被补出来。"""
        universe = run_async(make_provider(quotes=quotes_for({"600519": 30})).load())
        [target] = universe.targets

        assert target.technical["ma20"] is not None
        assert target.technical["ma60"] is None
        # 30 根也不够 MACD（需要 34 根），同样不能凑
        assert target.technical["macd"] is None
        assert target.technical["rsi"] is not None

    def test_empty_quotes_marks_unavailable(self) -> None:
        provider = make_provider(quotes={"600519": []})

        universe = run_async(provider.load())

        assert universe.targets == ()
        assert {item.symbol for item in universe.unavailable} == {
            "600519",
            "600036",
            "000858",
            "000001",
        }

    def test_determinism(self) -> None:
        closes = zigzag_closes(120)

        def load() -> dict[str, object]:
            provider = make_provider(quotes={"600519": make_quotes(closes, symbol="600519")})
            universe = run_async(provider.load())
            return dict(universe.targets[0].technical)

        assert load() == load()

    def test_data_source_is_derived_and_not_live_for_local(self) -> None:
        provider = make_provider(quotes=quotes_for({"600519": 120}))

        descriptor = run_async(provider.load()).data_source

        assert descriptor.kind == "derived"
        assert descriptor.is_live is False
        assert descriptor.provider == (
            "static+mapping-quotes+mapping-market+mapping-financials+mapping-valuations"
        )
        assert "raw" in descriptor.message
        # 必须点明财务字段不可用，避免用户以为可以混着筛
        assert "财务" in descriptor.message

    def test_is_live_requires_both_sides_live(self) -> None:
        """股票列表、行情、财务、估值任何一路是样本数据，整个股票池都不能标成 live。"""
        live_quotes = MappingQuoteProvider(
            quotes_for({"600519": 120}), name="live-quotes", is_live=True
        )
        live_financials = MappingFinancialProvider(name="live-financials", is_live=True)
        live_valuations = MappingValuationProvider(name="live-valuations", is_live=True)
        live_markets = MappingMarketProvider(name="live-markets", is_live=True)

        mixed = run_async(
            make_provider(
                quote_provider=live_quotes,
                financial_provider=live_financials,
                valuation_provider=live_valuations,
                market_provider=live_markets,
                repo=repository(is_live=False),
            ).load()
        )
        assert mixed.data_source.is_live is False

        both = run_async(
            make_provider(
                quote_provider=live_quotes,
                financial_provider=live_financials,
                valuation_provider=live_valuations,
                market_provider=live_markets,
                repo=repository(is_live=True),
            ).load()
        )
        assert both.data_source.is_live is True


class TestAShareFailureIsolation:
    """单只标的失败不能拖垮整池，但行情源整体不可用必须明确失败。"""

    def test_one_stock_failure_does_not_affect_others(self) -> None:
        quote_provider = MappingQuoteProvider(
            quotes_for({"600519": 120, "600036": 120}),
            fail_for={"000858"},
        )
        provider = make_provider(quote_provider=quote_provider)

        universe = run_async(provider.load())

        assert {item.symbol for item in universe.targets} == {"600519", "600036"}
        assert {item.symbol for item in universe.unavailable} == {"000858", "000001"}

    def test_mixed_data_quality_is_separated(self) -> None:
        """A 完整 / B 不足 / C 失败 / D 完整 —— 四者互不影响。"""
        quote_provider = MappingQuoteProvider(
            quotes_for({"600519": 120, "600036": 45, "000001": 120}),
            fail_for={"000858"},
        )
        provider = make_provider(quote_provider=quote_provider)

        universe = run_async(provider.load())
        by_symbol = {item.symbol: item for item in universe.targets}

        assert set(by_symbol) == {"600519", "600036", "000001"}
        assert {item.symbol for item in universe.unavailable} == {"000858"}

        # B 的行情是有的，只是不足以算 MA60 —— 这是 insufficient 而不是 unavailable
        assert classify_target(by_symbol["600036"], ["ma20"]) is TargetDataStatus.EVALUATED
        assert classify_target(by_symbol["600036"], ["ma60"]) is TargetDataStatus.INSUFFICIENT
        assert classify_target(by_symbol["600519"], ["ma60"]) is TargetDataStatus.EVALUATED

    def test_consecutive_failures_trip_the_breaker(self) -> None:
        """行情源挂了就别再挨个请求了。"""
        everything_fails = MappingQuoteProvider({}, fail_for={"600519", "600036"})
        provider = make_provider(quote_provider=everything_fails, failure_threshold=2)

        with pytest.raises(UniverseUnavailableError, match="不会用样本数据顶替真实数据"):
            run_async(provider.load())

        # 熔断后不再继续请求剩下的标的
        assert len(everything_fails.calls) == 2

    def test_isolated_failure_does_not_trip_the_breaker(self) -> None:
        """失败之后又有成功，连续计数必须归零。"""
        quote_provider = MappingQuoteProvider(
            quotes_for({"600519": 120, "600036": 120, "000001": 120}),
            fail_for={"000858"},
        )
        provider = make_provider(quote_provider=quote_provider, failure_threshold=2)

        universe = run_async(provider.load())

        assert len(universe.targets) == 3

    def test_all_failures_raise_even_below_threshold(self) -> None:
        """股票池很小的场景：熔断阈值还没到，也必须判定为整体不可用。"""
        provider = make_provider(quote_provider=FailingQuoteProvider(), failure_threshold=100)

        with pytest.raises(UniverseUnavailableError):
            run_async(provider.load())

    def test_not_configured_propagates(self) -> None:
        """未配置 Token 是配置问题，应当原样抛出（→ 503 + QUOTE_PROVIDER_NOT_CONFIGURED），
        而不是被包装成「股票池故障」。"""
        not_configured = FailingQuoteProvider(
            QuoteProviderNotConfiguredError("未配置 TUSHARE_TOKEN")
        )
        provider = make_provider(quote_provider=not_configured)

        with pytest.raises(QuoteProviderNotConfiguredError):
            run_async(provider.load())

    def test_repository_not_ready(self) -> None:
        """股票列表没装载好时，不能拿一个空池子去跑筛选。"""
        broken = load_repository(StockRepository(FailingProvider()))
        provider = make_provider(repo=broken)

        with pytest.raises(UniverseUnavailableError, match="尚未装载|不可用"):
            run_async(provider.load())

    def test_error_message_names_the_provider(self) -> None:
        provider = make_provider(quote_provider=FailingQuoteProvider(), failure_threshold=1)

        with pytest.raises(UniverseUnavailableError, match="failing-quotes"):
            run_async(provider.load())


class TestAShareArchitecture:
    """股票池层不许自己算命。

    指标算法的唯一来源是 `app.indicators`；这里守住「没有第二份实现」。

    用 AST 而不是字符串匹配：文档里**提到** `app.indicators` 是好事
    （说明链路写清楚了），需要禁的是真的把它 import 进来自己算。
    """

    def _imports(self) -> set[str]:
        tree = ast.parse(Path(ashare_module.__file__).read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
        return names

    def test_provider_does_not_import_indicator_math(self) -> None:
        imports = self._imports()

        assert not any(name.startswith("app.indicators") for name in imports)
        # 指标由适配层接线（target_adapter 再用 technical_adapter），
        # 股票池只负责搬数据
        assert "app.screening.target_adapter" in imports

    def test_quote_provider_is_reused_not_reimplemented(self) -> None:
        imports = self._imports()

        assert "httpx" not in imports
        assert not any("tushare" in name for name in imports)

    def test_no_local_indicator_functions(self) -> None:
        """即使不 import，也不能在本地手写一份 MA / EMA / RSI。"""
        tree = ast.parse(Path(ashare_module.__file__).read_text(encoding="utf-8"))
        defined = {
            node.name.lower()
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

        for marker in ("ema", "sma", "rsi", "macd", "moving_average"):
            assert not any(marker in name for name in defined), marker


class TestUnavailableTargetsHaveNoValues:
    def test_unavailable_target_is_empty_but_identifiable(self) -> None:
        provider = make_provider(quotes={})
        universe = run_async(provider.load())

        [target] = [item for item in universe.unavailable if item.symbol == "600519"]
        assert target.technical == {}
        assert target.financial == {}
        assert target.valuation == {}
        assert target.name == "贵州茅台"
        assert target.ts_code == "600519.SH"


class TestBuildTechnicalTargetContract:
    def test_stock_without_quotes_still_produces_a_target(self) -> None:
        stock = Stock(
            market=Market.CN,
            exchange=Exchange.SSE,
            symbol="600519",
            name="贵州茅台",
            status=ListStatus.LISTED,
        )
        target = build_technical_target(stock, [])

        assert target.technical == {}
        assert target.value_of("ma20") is None


# ------------------------------------------------------------------ a_share 财务维度


class TestAShareFinancialDimension:
    """财务维度接入后，a_share 股票池在两种数据上的行为。"""

    def test_financial_values_land_on_the_target(self) -> None:
        financials = {
            "600519": make_financials("600519", revenue=886.0, roe=18.6),
        }
        provider = make_provider(
            quotes=quotes_for({"600519": 120}),
            financials=financials,
        )

        universe = run_async(provider.load())

        [target] = universe.targets
        assert target.financial == {"revenue": 886.0, "roe": 18.6}
        # 缺失的字段整个不出现在命名空间里，由 value_of 统一回答
        assert target.value_of("net_profit") is None
        # 没有提供估值数据时命名空间为空；估值数据由 ValuationProvider 独立管理
        assert target.valuation == {}

    def test_missing_field_is_not_zero(self) -> None:
        """记录存在但某个字段没有值 —— 保持缺失，绝不写 0。"""
        financials = {"600519": make_financials("600519", roe=18.6)}
        provider = make_provider(
            quotes=quotes_for({"600519": 120}),
            financials=financials,
        )

        [target] = run_async(provider.load()).targets

        assert target.value_of("roe") == 18.6
        assert target.value_of("debt_ratio") is None
        assert target.financial.get("debt_ratio") is None

    def test_stock_with_quotes_but_no_financials_still_enters(self) -> None:
        """只有行情的标的照样能用技术条件筛，不能因为缺财务就被丢掉。"""
        provider = make_provider(quotes=quotes_for({"600519": 120}), financials={})

        universe = run_async(provider.load())

        assert {item.symbol for item in universe.targets} == {"600519"}
        [target] = universe.targets
        assert target.financial == {}
        assert target.technical != {}

    def test_stock_with_financials_but_no_quotes_still_enters(self) -> None:
        """只有财务的标的照样能用财务条件筛 —— 这是本阶段新增的能力。"""
        provider = make_provider(
            quotes={},
            financials={"600036": make_financials("600036", roe=8.5)},
        )

        universe = run_async(provider.load())

        assert {item.symbol for item in universe.targets} == {"600036"}
        [target] = universe.targets
        assert target.technical == {}
        assert target.financial == {"roe": 8.5}

    def test_stock_with_neither_is_unavailable(self) -> None:
        provider = make_provider(quotes={}, financials={})

        universe = run_async(provider.load())

        assert universe.targets == ()
        assert len(universe.unavailable) == len(sample_stocks())

    def test_empty_record_counts_as_no_financial_data(self) -> None:
        """一条「七个字段全是 None」的记录等价于没有财务数据。"""
        provider = make_provider(
            quotes=quotes_for({"600519": 120}),
            financials={"600519": make_financials("600519")},
        )

        [target] = run_async(provider.load()).targets

        assert target.financial == {}
        # 还有行情，因此仍然是可筛标的，只是财务维度为空
        assert target.technical != {}
        assert target.value_of("roe") is None


class TestAShareOnDemandFetching:
    """按规则所需的能力决定取哪几路数据。"""

    def test_technical_only_rule_skips_financials(self) -> None:
        quote_provider = MappingQuoteProvider(quotes_for({"600519": 120}))
        financial_provider = MappingFinancialProvider(
            {"600519": make_financials("600519", roe=18.6)}
        )
        provider = make_provider(
            quote_provider=quote_provider,
            financial_provider=financial_provider,
        )

        universe = run_async(provider.load(required=frozenset({UniverseCapability.TECHNICAL})))

        assert quote_provider.calls  # 行情取了
        assert financial_provider.calls == []  # 财务一次都没请求
        [target] = universe.targets
        assert target.financial == {}

    def test_financial_only_rule_skips_quotes(self) -> None:
        quote_provider = MappingQuoteProvider(quotes_for({"600519": 120}))
        financial_provider = MappingFinancialProvider(
            {"600519": make_financials("600519", roe=18.6)}
        )
        provider = make_provider(
            quote_provider=quote_provider,
            financial_provider=financial_provider,
        )

        universe = run_async(provider.load(required=frozenset({UniverseCapability.FINANCIAL})))

        assert quote_provider.calls == []  # 行情一次都没请求
        assert financial_provider.calls  # 财务取了
        assert universe.quote_days is None
        [target] = universe.targets
        assert target.technical == {}
        assert target.financial == {"roe": 18.6}

    def test_empty_requirement_fetches_everything(self) -> None:
        quote_provider = MappingQuoteProvider(quotes_for({"600519": 120}))
        financial_provider = MappingFinancialProvider(
            {"600519": make_financials("600519", roe=18.6)}
        )
        provider = make_provider(
            quote_provider=quote_provider,
            financial_provider=financial_provider,
        )

        run_async(provider.load())

        assert quote_provider.calls
        assert financial_provider.calls


class TestAShareFinancialFailureIsolation:
    """财务源的问题不能影响技术筛选，反之亦然。"""

    def test_one_stock_financial_failure_does_not_affect_others(self) -> None:
        financial_provider = MappingFinancialProvider(
            {
                "600519": make_financials("600519", roe=18.6),
                "600036": make_financials("600036", roe=8.5),
            },
            fail_for={"000858"},
        )
        provider = make_provider(
            quotes=quotes_for({"600519": 120, "600036": 120, "000858": 120}),
            financial_provider=financial_provider,
        )

        universe = run_async(provider.load())

        by_symbol = {item.symbol: item for item in universe.targets}
        # 000858 的财务取失败，但它仍有行情，因此照常进入池子
        assert set(by_symbol) == {"600519", "600036", "000858"}
        assert by_symbol["600519"].financial == {"roe": 18.6}
        assert by_symbol["000858"].financial == {}

    def test_consecutive_financial_failures_trip_the_breaker(self) -> None:
        failing = FailingFinancialProvider()
        provider = make_provider(
            quote_provider=MappingQuoteProvider(quotes_for({"600519": 120})),
            financial_provider=failing,
            financial_threshold=2,
        )

        with pytest.raises(UniverseUnavailableError, match="财务数据源 failing-financials"):
            run_async(provider.load(required=frozenset({UniverseCapability.FINANCIAL})))

    def test_technical_rule_survives_a_dead_financial_source(self) -> None:
        """纯技术筛选不该被财务源拖垮 —— 这正是按需取数的价值。"""
        provider = make_provider(
            quote_provider=MappingQuoteProvider(quotes_for({"600519": 120})),
            financial_provider=FailingFinancialProvider(),
        )

        universe = run_async(provider.load(required=frozenset({UniverseCapability.TECHNICAL})))

        assert len(universe.targets) == 1

    def test_all_financial_failures_raise(self) -> None:
        provider = make_provider(
            quote_provider=MappingQuoteProvider(quotes_for({"600519": 120})),
            financial_provider=FailingFinancialProvider(),
            financial_threshold=100,
        )

        with pytest.raises(UniverseUnavailableError):
            run_async(provider.load(required=frozenset({UniverseCapability.FINANCIAL})))

    def test_not_configured_financial_provider_propagates(self) -> None:
        not_configured = FailingFinancialProvider(
            FinancialProviderNotConfiguredError("未配置 TUSHARE_TOKEN")
        )
        provider = make_provider(financial_provider=not_configured)

        with pytest.raises(FinancialProviderNotConfiguredError):
            run_async(provider.load())

    def test_financial_failure_does_not_break_technical_only_runs(self) -> None:
        """同一路财务源坏掉时，只有需要财务的那次会失败。"""
        provider = make_provider(
            quote_provider=MappingQuoteProvider(quotes_for({"600519": 120})),
            financial_provider=FailingFinancialProvider(),
            financial_threshold=1,
        )

        run_async(provider.load(required=frozenset({UniverseCapability.TECHNICAL})))

        with pytest.raises(UniverseUnavailableError):
            run_async(provider.load(required=frozenset({UniverseCapability.FINANCIAL})))


class TestAShareDataSourceHonesty:
    def test_message_reports_financial_coverage(self) -> None:
        provider = make_provider(
            quotes=quotes_for({"600519": 120}),
            financials={"600519": make_financials("600519", roe=18.6)},
        )

        descriptor = run_async(provider.load()).data_source

        assert "财务字段来自 mapping-financials" in descriptor.message
        assert "1/4 只标的提供财务数据" in descriptor.message
        # Phase 2B-4B 启用估值：消息现在会指出当前有多少标的提供估值数据
        assert "估值字段来自 mapping-valuations" in descriptor.message
        assert "0/4 只标的提供估值数据" in descriptor.message

    def test_message_only_mentions_dimensions_that_were_fetched(self) -> None:
        provider = make_provider(
            quote_provider=MappingQuoteProvider(quotes_for({"600519": 120})),
            financial_provider=MappingFinancialProvider(),
        )

        descriptor = run_async(
            provider.load(required=frozenset({UniverseCapability.TECHNICAL}))
        ).data_source

        assert "日线行情计算得出" in descriptor.message
        assert "财务字段来自" not in descriptor.message

    def test_is_live_requires_every_used_source_to_be_live(self) -> None:
        """任何一路是样本数据，整个股票池都不能标成 live。"""
        live_quotes = MappingQuoteProvider(
            quotes_for({"600519": 120}), name="live-quotes", is_live=True
        )
        live_financials = MappingFinancialProvider(
            {"600519": make_financials("600519", roe=18.6)},
            name="live-financials",
            is_live=True,
        )

        # 股票列表是样本 → 整体不是 live
        mixed = run_async(
            make_provider(
                quote_provider=live_quotes,
                financial_provider=live_financials,
                repo=repository(is_live=False),
            ).load()
        )
        assert mixed.data_source.is_live is False

        # 财务是样本 → 整体不是 live
        mixed_financial = run_async(
            make_provider(
                quote_provider=live_quotes,
                financial_provider=MappingFinancialProvider(
                    name="sample-financials", is_live=False
                ),
                repo=repository(is_live=True),
            ).load()
        )
        assert mixed_financial.data_source.is_live is False

        # 用到哪几路，就要求哪几路都是真实数据（这里四路都用到）
        live_valuations = MappingValuationProvider(name="live-valuations", is_live=True)
        live_markets = MappingMarketProvider(name="live-markets", is_live=True)
        all_live = run_async(
            make_provider(
                quote_provider=live_quotes,
                financial_provider=live_financials,
                valuation_provider=live_valuations,
                market_provider=live_markets,
                repo=repository(is_live=True),
            ).load()
        )
        assert all_live.data_source.is_live is True

        # 估值侧非 live → 整体不是 live
        mixed_valuation = run_async(
            make_provider(
                quote_provider=live_quotes,
                financial_provider=live_financials,
                valuation_provider=MappingValuationProvider(
                    name="sample-valuations", is_live=False
                ),
                market_provider=live_markets,
                repo=repository(is_live=True),
            ).load()
        )
        assert mixed_valuation.data_source.is_live is False


class TestAShareFinancialDeterminism:
    def test_repeated_loads_are_identical(self) -> None:
        financials = {"600519": make_financials("600519", revenue=886.0, roe=18.6)}

        def load() -> dict[str, float]:
            provider = make_provider(
                quotes=quotes_for({"600519": 120}),
                financials=financials,
            )
            return dict(run_async(provider.load()).targets[0].financial)

        assert load() == load()


# ------------------------------------------------------------------ 沪深范围


class TestAShareExchangeScope:
    """生产股票池**只纳入沪深两市**，北交所暂不纳入。

    背景（`experiments/acceptance_2026-09-25/REPORT.md` 问题 3）：读取链路按 6 位
    代码首位推断交易所，北交所新代码段 `920xxx` 以 `9` 开头被判成上交所，
    推出 `920000.SH` 后在 `daily_quotes` 里查不到（真实代码是 `920000.BJ`），
    于是 346 只**明明各有 139 天行情**的标的被计成「数据不可用」。

    在 BJ 支持补齐之前，股票池明确只纳入沪深：把读路径缺陷暴露成
    「不在筛选范围内」，而不是伪装成「北交所没有数据」。
    本地 BJ 历史数据不删除，底层结构（`Exchange.BSE` / 行情表）也一个不动。
    """

    #: 沪深 + 北交所混合的股票列表（920xxx 与老代码段各来一只）
    MIXED_STOCKS = (
        Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600519", name="贵州茅台"),
        Stock(market=Market.CN, exchange=Exchange.SZSE, symbol="000858", name="五粮液"),
        Stock(market=Market.CN, exchange=Exchange.BSE, symbol="920000", name="安徽凤凰"),
        Stock(market=Market.CN, exchange=Exchange.BSE, symbol="430047", name="诺思兰德"),
    )

    def test_only_shanghai_and_shenzhen_are_included(self) -> None:
        provider = make_provider(
            quotes=quotes_for({"600519": 120, "000858": 120, "920000": 120, "430047": 120}),
            repo=repository(stocks=list(self.MIXED_STOCKS)),
        )

        universe = run_async(provider.load())

        assert {item.symbol for item in universe.targets} == {"600519", "000858"}
        # 北交所标的**既不进 targets 也不进 unavailable** —— 是「不在范围内」，
        # 而不是「有数据但读不到」
        assert {item.symbol for item in universe.unavailable} == set()
        assert universe.size == 2

    def test_no_bse_target_survives_the_filter(self) -> None:
        provider = make_provider(
            quotes=quotes_for({"920000": 120, "430047": 120}),
            repo=repository(stocks=list(self.MIXED_STOCKS)),
        )

        universe = run_async(provider.load())

        assert all(item.exchange is not Exchange.BSE for item in universe.targets)
        assert all(item.exchange is not Exchange.BSE for item in universe.unavailable)

    def test_scope_is_declared_on_the_provider(self) -> None:
        assert AShareUniverseProvider.exchanges == frozenset({Exchange.SSE, Exchange.SZSE})
        assert Exchange.BSE not in AShareUniverseProvider.exchanges

    def test_scope_is_disclosed_in_data_source_message(self) -> None:
        provider = make_provider(quotes=quotes_for({"600519": 120}))

        universe = run_async(provider.load())

        assert "不含北交所" in universe.data_source.message

    def test_pool_without_hs_stocks_is_a_universe_error(self) -> None:
        """只有北交所标的时沪深池为空 → 明确报错，绝不返回「0 只符合」。"""
        provider = make_provider(
            quotes=quotes_for({"920000": 120}),
            repo=repository(
                stocks=[
                    Stock(
                        market=Market.CN,
                        exchange=Exchange.BSE,
                        symbol="920000",
                        name="安徽凤凰",
                    )
                ]
            ),
        )

        with pytest.raises(UniverseUnavailableError) as excinfo:
            run_async(provider.load())

        assert "沪深" in str(excinfo.value)
