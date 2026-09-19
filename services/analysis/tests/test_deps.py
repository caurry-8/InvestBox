"""依赖装配与配置测试。

`deps.create_repository` / `create_provider` 决定了「用哪个数据源、是否降级」，
属于配置正确性的一部分 —— 配错了会静默用错数据源，比报错更难发现。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.datasource.base import StockProvider
from app.datasource.local import LocalSeedProvider
from app.datasource.tushare import TushareProvider
from app.deps import (
    create_provider,
    create_repository,
    create_screening_parser,
    get_repository,
)
from app.screening.parser.mock import MockScreeningParser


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
    def test_returns_mock_parser_and_declares_itself(self) -> None:
        parser = create_screening_parser()
        assert isinstance(parser, MockScreeningParser)
        assert parser.name == "mock"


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

    def test_stock_fields_typed_as_provider_names(self) -> None:
        # 数据源名称是枚举型，拼错时应当立刻报错而不是静默回落到本地
        with pytest.raises(ValidationError):
            make_settings(stock_provider="nonexistent")


class TestProviderContract:
    def test_provider_is_abstract(self) -> None:
        with pytest.raises(TypeError):
            StockProvider()  # type: ignore[abstract]
