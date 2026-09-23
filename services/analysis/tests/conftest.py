"""共用测试夹具。"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.datasource.local import LocalSeedProvider
from app.datasource.local_quotes import LocalSeedQuoteProvider
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.main import create_app
from app.repository import StockRepository
from app.screening.engine import ScreeningEngine
from app.screening.models import ScreeningTarget
from app.screening.parser.mock import MockScreeningParser
from app.screening.universe import load_mock_universe
from app.screening.validator import ScreeningValidator
from app.search.engine import StockSearchEngine
from tests.fakes import FailingProvider, FailingQuoteProvider
from tests.helpers import load_stocks, load_technical_fixture

#: 测试期强制固定的配置。取的是「全默认」的那一套，与本机真实运行配置无关。
_PINNED_ENV: dict[str, str] = {
    "STOCK_PROVIDER": "local",
    "STOCK_ENABLE_FALLBACK": "true",
    "TUSHARE_TOKEN": "",
    "SCREENING_PARSER": "mock",
}

#: 测试期必须清掉的环境变量（本机可能为了跑真实数据而设置）
_CLEARED_ENV: tuple[str, ...] = (
    "SQLITE_PATH",
    "INVESTBOX_DB_PATH",
    "LLM_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolate_settings_from_local_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """把测试与开发者本机的 `services/analysis/.env` 隔离开。

    为什么必须这么做：`create_app()` 默认走 `get_settings()`，而它会读
    `services/analysis/.env`。本机为了跑真实数据常把 `.env` 改成
    `STOCK_PROVIDER=sqlite` —— 于是所有依赖默认装配的用例会突然去读本地
    SQLite（通常是空的），结果随「开发机配置」而变，看起来像代码坏了。

    `tests/test_deps.make_settings` 早就用 `_env_file=None` 处理了同一件事，
    这里把它扩展到整个测试套件。需要真实配置的用例自己用
    `monkeypatch.setenv` + `get_settings.cache_clear()` 覆盖即可。
    """
    for key, value in _PINNED_ENV.items():
        monkeypatch.setenv(key, value)
    for key in _CLEARED_ENV:
        monkeypatch.delenv(key, raising=False)

    # Settings 是 lru_cache 单例：不清缓存的话第一个用例的取值会一直粘住
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


@pytest.fixture
def tmp_dir() -> Iterator[Path]:
    """自管理的临时目录。

    刻意不使用 pytest 的 `tmp_path`：受限环境下 pytest 会在会话开始与结束时
    批量清理历史临时目录，触发目录批量删除保护。这里只创建 / 删除单个小目录。
    """
    with tempfile.TemporaryDirectory(prefix="investbox-test-") as path:
        yield Path(path)


@pytest.fixture(scope="session")
def seed_stocks() -> list[Stock]:
    """本地样本数据（已补全拼音 / 首字母 / 别名）。"""
    return load_stocks(LocalSeedProvider())


@pytest.fixture(scope="session")
def engine(seed_stocks: list[Stock]) -> StockSearchEngine:
    """基于本地样本数据的搜索引擎。"""
    return StockSearchEngine(seed_stocks)


@pytest.fixture
def client() -> Iterator[TestClient]:
    """指向本地样本数据源的 API 客户端。"""
    app = create_app(StockRepository(LocalSeedProvider()))
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def fallback_client() -> Iterator[TestClient]:
    """真实数据源故障、已降级到本地样本的 API 客户端。"""
    app = create_app(StockRepository(FailingProvider(), LocalSeedProvider()))
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def broken_client() -> Iterator[TestClient]:
    """所有数据源都不可用的 API 客户端。"""
    app = create_app(StockRepository(FailingProvider()))
    with TestClient(app) as test_client:
        yield test_client


# ------------------------------------------------------------------ 日线行情


@pytest.fixture
def quotes_client() -> Iterator[TestClient]:
    """股票数据与行情**都**走本地样本的 API 客户端。"""
    app = create_app(StockRepository(LocalSeedProvider()), LocalSeedQuoteProvider())
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def broken_quotes_client() -> Iterator[TestClient]:
    """股票数据正常、但行情源不可用的 API 客户端。

    用于验证：行情源故障时返回 503，而**不会**回落到样本行情。
    """
    app = create_app(StockRepository(LocalSeedProvider()), FailingQuoteProvider())
    with TestClient(app) as test_client:
        yield test_client


# ------------------------------------------------------------------ 筛选


@pytest.fixture(scope="session")
def screening_engine() -> ScreeningEngine:
    """基于模拟股票池的筛选引擎。"""
    targets, _ = load_mock_universe()
    return ScreeningEngine(targets)


@pytest.fixture(scope="session")
def screening_targets() -> tuple[ScreeningTarget, ...]:
    """模拟股票池。"""
    targets, _ = load_mock_universe()
    return tuple(targets)


@pytest.fixture
def screening_validator() -> ScreeningValidator:
    return ScreeningValidator()


@pytest.fixture
def mock_parser() -> MockScreeningParser:
    return MockScreeningParser()


# ------------------------------------------------------------------ 技术指标


@pytest.fixture(scope="session")
def technical_quotes() -> list[DailyQuote]:
    """技术指标 fixture：1 只股票 × 100 个交易日（人工构造，非真实行情）。"""
    return load_technical_fixture()
