"""数据源层单元测试。

覆盖：本地样本数据源、Tushare 数据源的配置判定与字段映射、
以及仓库在数据源故障时的降级行为。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.datasource.base import ProviderNotConfiguredError, ProviderRequestError
from app.datasource.local import LocalSeedProvider
from app.datasource.tushare import STOCK_BASIC_FIELDS, TushareProvider
from app.domain.stock import (
    Exchange,
    ListStatus,
    Market,
    Stock,
    infer_exchange,
)
from app.repository import StockRepository
from app.search.engine import StockSearchEngine
from tests.fakes import TUSHARE_STOCK_BASIC_BODY, FailingProvider
from tests.helpers import load_repository, load_stocks


class TestLocalSeedProvider:
    """本地样本数据源。"""

    def test_returns_stocks(self) -> None:
        stocks = load_stocks(LocalSeedProvider())
        assert len(stocks) > 0
        assert all(stock.market is Market.CN for stock in stocks)

    def test_is_not_live(self) -> None:
        info = LocalSeedProvider().describe()
        assert info.is_live is False
        assert info.provider == "local-seed"

    def test_metadata_is_exposed_after_load(self) -> None:
        provider = LocalSeedProvider()
        load_stocks(provider)
        # 样本文件里的 warning 会被透出，避免被误认为真实全量数据
        message = provider.describe().message
        assert "尚未连接" in message or "样本" in message

    def test_pinyin_is_computed(self) -> None:
        stocks = {stock.symbol: stock for stock in load_stocks(LocalSeedProvider())}
        maotai = stocks["600519"]
        assert maotai.pinyin == "guizhoumaotai"
        assert maotai.pinyin_initials == "gzmt"

    def test_aliases_are_applied(self) -> None:
        stocks = {stock.symbol: stock for stock in load_stocks(LocalSeedProvider())}
        assert "招行" in stocks["600036"].aliases

    def test_missing_file_raises(self, tmp_dir: Path) -> None:
        with pytest.raises(ProviderRequestError):
            load_stocks(LocalSeedProvider(tmp_dir / "not-exist.json"))

    def test_broken_json_raises(self, tmp_dir: Path) -> None:
        broken = tmp_dir / "broken.json"
        broken.write_text("{ not json", encoding="utf-8")
        with pytest.raises(ProviderRequestError):
            load_stocks(LocalSeedProvider(broken))

    def test_missing_stocks_key_raises(self, tmp_dir: Path) -> None:
        payload = tmp_dir / "empty.json"
        payload.write_text('{"_meta": {}}', encoding="utf-8")
        with pytest.raises(ProviderRequestError):
            load_stocks(LocalSeedProvider(payload))

    def test_listed_date_is_optional(self) -> None:
        """`listed_date` 是可选字段：有的标的有、有的没有，都不影响装载。"""
        stocks = {stock.symbol: stock for stock in load_stocks(LocalSeedProvider())}

        assert stocks["600519"].listed_date == date(2001, 8, 27)
        assert stocks["600000"].listed_date is None

    def test_illegal_listed_date_is_ignored(self, tmp_dir: Path) -> None:
        """上市日期格式非法时降级为 None，而不是让整批样本装载失败。"""
        payload = tmp_dir / "seed.json"
        payload.write_text(
            json.dumps(
                {
                    "_meta": {},
                    "stocks": [
                        {
                            "symbol": "600519",
                            "exchange": "SSE",
                            "name": "贵州茅台",
                            "listed_date": "2001/08/27",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        stocks = load_stocks(LocalSeedProvider(payload))
        assert stocks[0].listed_date is None


class TestTushareProvider:
    """Tushare 数据源（测试中不发起真实网络请求）。"""

    def test_not_configured_without_token(self) -> None:
        provider = TushareProvider("")
        assert provider.is_configured is False
        assert provider.describe().is_live is False

        with pytest.raises(ProviderNotConfiguredError):
            load_stocks(provider)

    def test_configured_but_unverified_is_not_live(self) -> None:
        # 只配置了 Token 不代表已连通，必须明确报告「未验证」
        provider = TushareProvider("dummy-token")
        assert provider.is_configured is True

        info = provider.describe()
        assert info.is_live is False
        assert "尚未成功拉取" in info.message

    def test_parse_rows_maps_fields(self) -> None:
        provider = TushareProvider("dummy-token")
        stocks = provider._parse_rows(TUSHARE_STOCK_BASIC_BODY)  # noqa: SLF001

        by_symbol = {stock.symbol: stock for stock in stocks}

        # 未收录的交易所会被跳过，而不是让整批装载失败
        assert "999999" not in by_symbol

        maotai = by_symbol["600519"]
        assert maotai.exchange is Exchange.SSE
        assert maotai.market is Market.CN
        assert maotai.full_name == "贵州茅台酒股份有限公司"
        # 采用 Tushare 提供的 cnspell，而不是本地推导
        assert maotai.pinyin_initials == "gzmt"
        assert maotai.currency == "CNY"
        assert maotai.status is ListStatus.LISTED

        assert by_symbol["000003"].status is ListStatus.DELISTED

    def test_parse_rows_maps_listed_date(self) -> None:
        provider = TushareProvider("dummy-token")
        stocks = provider._parse_rows(TUSHARE_STOCK_BASIC_BODY)  # noqa: SLF001

        by_symbol = {stock.symbol: stock for stock in stocks}
        assert by_symbol["600519"].listed_date == date(2001, 8, 27)
        # 非法值降级为 None，不影响该行其它字段
        assert by_symbol["000001"].listed_date is None

    def test_request_asks_for_list_date(self) -> None:
        """上市日期要靠 `list_date` 字段拿到，请求里必须带上。"""
        assert "list_date" in STOCK_BASIC_FIELDS


class TestRepositoryDegradation:
    """仓库的降级行为。"""

    def test_falls_back_to_local_when_primary_fails(self) -> None:
        repository = load_repository(StockRepository(FailingProvider(), LocalSeedProvider()))

        assert repository.is_ready is True
        assert repository.size > 0

        info = repository.info
        assert info.provider == "local-seed"
        assert info.is_live is False
        assert "降级" in info.message

    def test_ready_when_primary_succeeds(self) -> None:
        repository = load_repository(StockRepository(LocalSeedProvider()))
        assert repository.is_ready is True
        assert repository.info.provider == "local-seed"

    def test_not_ready_when_everything_fails(self) -> None:
        repository = load_repository(StockRepository(FailingProvider()))

        assert repository.is_ready is False
        assert repository.size == 0
        assert repository.search("茅台") == []
        assert repository.get("600519") is None

    def test_engine_handles_empty_universe(self) -> None:
        engine = StockSearchEngine([])
        assert engine.size == 0
        assert engine.search("茅台") == []


class TestDomainModel:
    """领域模型与交易所推断。"""

    def test_ts_code(self) -> None:
        by_symbol = {stock.symbol: stock for stock in load_stocks(LocalSeedProvider())}
        assert by_symbol["600519"].ts_code == "600519.SH"
        assert by_symbol["300750"].ts_code == "300750.SZ"

    def test_resolved_currency_defaults_by_market(self) -> None:
        stocks = load_stocks(LocalSeedProvider())
        assert all(stock.resolved_currency == "CNY" for stock in stocks)

    def test_exchange_market_mismatch_rejected(self) -> None:
        with pytest.raises(ValueError):
            Stock(
                market=Market.US,
                exchange=Exchange.SSE,
                symbol="600519",
                name="贵州茅台",
            )

    def test_empty_symbol_or_name_rejected(self) -> None:
        with pytest.raises(ValueError):
            Stock(market=Market.CN, exchange=Exchange.SSE, symbol="", name="x")
        with pytest.raises(ValueError):
            Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600519", name="")

    def test_infer_exchange(self) -> None:
        assert infer_exchange("600519") is Exchange.SSE
        assert infer_exchange("300750") is Exchange.SZSE
        assert infer_exchange("000001") is Exchange.SZSE
        assert infer_exchange("830799") is Exchange.BSE
        # 非 CN 市场不做推断
        assert infer_exchange("600519", Market.US) is None

    def test_listed_date_only_appears_in_detail(self) -> None:
        """摘要（搜索结果）的结构保持不变，上市日期只进详情。"""
        stock = Stock(
            market=Market.CN,
            exchange=Exchange.SSE,
            symbol="600519",
            name="贵州茅台",
            listed_date=date(2001, 8, 27),
        )

        assert "listed_date" not in stock.to_summary()
        assert stock.to_detail()["listed_date"] == "2001-08-27"

    def test_listed_date_none_serializes_as_null(self) -> None:
        stock = Stock(market=Market.CN, exchange=Exchange.SSE, symbol="600000", name="浦发银行")
        assert stock.to_detail()["listed_date"] is None
