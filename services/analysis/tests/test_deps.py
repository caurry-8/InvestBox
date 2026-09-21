"""依赖装配与配置测试。

`deps.create_repository` / `create_provider` 决定了「用哪个数据源、是否降级」，
属于配置正确性的一部分 —— 配错了会静默用错数据源，比报错更难发现。
日线行情（Phase 2B-1）同样如此：它**不做降级**，必须验证配置不会偷偷挂上样本行情。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.datasource.base import StockProvider
from app.datasource.local import LocalSeedProvider
from app.datasource.local_quotes import LocalSeedQuoteProvider
from app.datasource.quote_provider import QuoteProvider, QuoteProviderNotConfiguredError
from app.datasource.tushare import TushareProvider
from app.datasource.tushare_quotes import TushareDailyQuoteProvider
from app.deps import (
    create_provider,
    create_quote_provider,
    create_repository,
    create_screening_parser,
    get_quote_provider,
    get_repository,
)
from app.screening.parser.mock import MockScreeningParser
from tests.helpers import run_async


def make_settings(**overrides: object) -> Settings:
    """构造 Settings，不受本机 .env 影响。

    `_env_file=None` 是关键：否则本机 services/analysis/.env 的取值会漏进测试，
    导致测试结果随开发机配置而变。
    """
    base: dict[str, object] = {"_env_file": None}
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class TestProviderFactory:
    def test_local_provider(self) -> None:
        provider = create_provider("local", make_settings())
        assert isinstance(provider, LocalSeedProvider)
        assert provider.is_live is False

    def test_tushare_provider_receives_token(self) -> None:
        settings = make_settings(stock_provider="tushare", tushare_token="from-env")
        provider = create_provider("tushare", settings)

        assert isinstance(provider, TushareProvider)
        assert provider.is_configured is True
        # 只是配置好了，还没拉过数据，不能声称已连通
        assert provider.describe().is_live is False

    def test_tushare_provider_timeout_is_wired(self) -> None:
        settings = make_settings(stock_provider="tushare", stock_request_timeout=3.5)
        provider = create_provider("tushare", settings)
        assert provider._timeout == 3.5  # noqa: SLF001


class TestRepositoryFactory:
    def test_local_provider_has_no_fallback(self) -> None:
        """首选就是本地样本时，没必要再挂一个降级源。"""
        repository = create_repository(make_settings(stock_provider="local"))
        assert repository is not None

    def test_tushare_gets_local_fallback(self) -> None:
        settings = make_settings(stock_provider="tushare", stock_enable_fallback=True)
        assert settings.fallback_provider == "local"
        assert create_repository(settings) is not None

    def test_fallback_can_be_disabled(self) -> None:
        settings = make_settings(stock_provider="tushare", stock_enable_fallback=False)
        assert settings.fallback_provider is None


class TestScreeningParserFactory:
    def test_defaults_to_mock_parser(self) -> None:
        """默认（未显式配置）必须是 mock：没配 LLM 的环境照常运行。"""
        settings = make_settings()
        assert settings.screening_parser == "mock"

        parser = create_screening_parser(settings)
        assert isinstance(parser, MockScreeningParser)
        assert parser.name == "mock"

    def test_explicit_mock(self) -> None:
        parser = create_screening_parser(make_settings(screening_parser="mock"))
        assert isinstance(parser, MockScreeningParser)

    def test_llm_mode_builds_the_llm_parser(self) -> None:
        """选了 llm 就真的走 LLM 解析器 —— 绝不静默退回 mock。"""
        from app.screening.parser.llm import LLMScreeningParser

        parser = create_screening_parser(
            make_settings(
                screening_parser="llm",
                llm_api_key="test-key",
                llm_model="test-model",
            )
        )

        assert isinstance(parser, LLMScreeningParser)
        assert parser.name == "llm"

    def test_llm_mode_without_key_still_constructs(self) -> None:
        """缺 Key 时不在启动期报错 —— 否则整个服务都起不来。"""
        from app.screening.parser.llm import LLMScreeningParser

        parser = create_screening_parser(make_settings(screening_parser="llm"))
        assert isinstance(parser, LLMScreeningParser)

    def test_unknown_parser_name_rejected_by_config(self) -> None:
        with pytest.raises(ValidationError):
            make_settings(screening_parser="gpt")

    def test_llm_settings_defaults(self) -> None:
        settings = make_settings()
        assert settings.llm_api_key == ""
        assert settings.llm_base_url.startswith("https://")
        assert settings.llm_model
        assert settings.llm_timeout > 0


class TestQuoteProviderFactory:
    """行情数据源的装配。"""

    def test_local_provider(self) -> None:
        provider = create_quote_provider(make_settings(stock_provider="local"))

        assert isinstance(provider, LocalSeedQuoteProvider)
        assert provider.name == "local-seed-quotes"
        assert provider.is_live is False

    def test_quotes_follow_stock_provider(self) -> None:
        """行情数据源跟随股票数据源，避免出现半真半假的组合。"""
        provider = create_quote_provider(
            make_settings(stock_provider="tushare", tushare_token="from-env")
        )

        assert isinstance(provider, TushareDailyQuoteProvider)
        assert provider.is_configured is True
        # 只配了 Token 不代表已连通
        assert provider.describe().is_live is False

    def test_tushare_quote_timeout_is_wired(self) -> None:
        settings = make_settings(stock_provider="tushare", stock_request_timeout=3.5)
        provider = create_quote_provider(settings)
        assert provider._timeout == 3.5  # noqa: SLF001

    def test_no_silent_fallback_when_token_missing(self) -> None:
        """没有 Token 时必须明确报未配置，**不能**偷偷回落到样本行情。"""
        settings = make_settings(stock_provider="tushare", tushare_token="")
        provider = create_quote_provider(settings)

        assert isinstance(provider, TushareDailyQuoteProvider)
        with pytest.raises(QuoteProviderNotConfiguredError):
            run_async(provider.fetch_daily_quotes("600519"))

    def test_fallback_setting_does_not_apply_to_quotes(self) -> None:
        """`STOCK_ENABLE_FALLBACK` 只影响股票列表，不影响行情。"""
        settings = make_settings(
            stock_provider="tushare", stock_enable_fallback=True, tushare_token=""
        )

        assert settings.fallback_provider == "local"
        assert isinstance(create_quote_provider(settings), TushareDailyQuoteProvider)


class TestQuoteProviderDependency:
    def test_raises_when_state_missing(self) -> None:
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

        with pytest.raises(RuntimeError, match="尚未初始化"):
            get_quote_provider(request)

    def test_raises_when_state_holds_wrong_type(self) -> None:
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(quote_provider="not-a-provider"))
        )

        with pytest.raises(RuntimeError, match="尚未初始化"):
            get_quote_provider(request)


class TestRepositoryDependency:
    def test_raises_when_state_missing(self) -> None:
        """lifespan 没跑时给出明确错误，而不是让请求以一个 None 崩掉。"""
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

        with pytest.raises(RuntimeError, match="尚未初始化"):
            get_repository(request)

    def test_raises_when_state_holds_wrong_type(self) -> None:
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(stock_repository="not-a-repository"))
        )

        with pytest.raises(RuntimeError, match="尚未初始化"):
            get_repository(request)


class TestSettingsDefaults:
    def test_safe_defaults_without_env(self) -> None:
        settings = make_settings()

        assert settings.stock_provider == "local"
        assert settings.stock_enable_fallback is True
        # Token 默认留空 —— 未配置真实数据源
        assert settings.tushare_token == ""
        assert settings.stock_search_limit > 0

    def test_quote_window_defaults(self) -> None:
        settings = make_settings()

        assert settings.quote_default_days > 0
        assert settings.quote_max_days >= settings.quote_default_days

    def test_stock_fields_typed_as_provider_names(self) -> None:
        # 数据源名称是枚举型，拼错时应当立刻报错而不是静默回落到本地
        with pytest.raises(ValidationError):
            make_settings(stock_provider="nonexistent")


class TestProviderContract:
    def test_provider_is_abstract(self) -> None:
        with pytest.raises(TypeError):
            StockProvider()  # type: ignore[abstract]

    def test_quote_provider_is_abstract(self) -> None:
        with pytest.raises(TypeError):
            QuoteProvider()  # type: ignore[abstract]
