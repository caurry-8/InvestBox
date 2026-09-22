"""本地样本当日行情指标数据源测试。

样本文件是随代码提交的产物，因此这里**严格校验**：结构或数值不合法就直接报错，
而不是静默跳过 —— 静默跳过会让「数据文件坏了」表现成「这只股票没有行情指标」，
非常难排查。同时确认它始终声明 `is_live = False`，不会被当成真实行情。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.datasource.local_market import (
    DEFAULT_MARKET_PATH,
    LocalSeedMarketProvider,
)
from app.datasource.market_provider import MarketRequestError
from tests.helpers import run_async


def write_seed(tmp_dir: Path, payload: object, name: str = "market.json") -> Path:
    path = tmp_dir / name
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def entry(symbol: str = "600519", **overrides: object) -> dict[str, object]:
    item: dict[str, object] = {
        "symbol": symbol,
        "exchange": "SSE",
        "trade_date": "2026-09-18",
        "metrics": {"change_pct": 3.2, "turnover_rate": 5.1, "volume_ratio": 1.5},
    }
    item.update(overrides)
    return item


def seed(*items: dict[str, object]) -> dict[str, object]:
    return {
        "_meta": {
            "kind": "mock",
            "is_live": False,
            "warning": "这是测试用的样本行情指标，不是真实行情指标。",
        },
        "stocks": list(items) or [entry()],
    }


def load(path: Path, symbol: str = "600519"):
    return run_async(LocalSeedMarketProvider(path).fetch_market_metrics(symbol))


# ------------------------------------------------------------------ 官方样本


class TestOfficialSeed:
    def test_shipped_file_is_loadable(self) -> None:
        assert DEFAULT_MARKET_PATH.exists()

        metrics = load(DEFAULT_MARKET_PATH)

        assert metrics is not None
        assert metrics.symbol == "600519"
        assert metrics.trade_date == date(2026, 9, 18)

    def test_shipped_file_covers_five_stocks_on_one_date(self) -> None:
        payload = json.loads(DEFAULT_MARKET_PATH.read_text(encoding="utf-8"))

        rows = payload["stocks"]
        assert len(rows) == 5
        assert {row["trade_date"] for row in rows} == {"2026-09-18"}

    def test_shipped_file_fills_all_three_fields(self) -> None:
        """样本文件三列都填了 —— 缺列会让本地链路静默变成「数据不足」。"""
        payload = json.loads(DEFAULT_MARKET_PATH.read_text(encoding="utf-8"))

        for row in payload["stocks"]:
            assert set(row["metrics"]) == {"change_pct", "turnover_rate", "volume_ratio"}

    def test_provider_is_never_live(self) -> None:
        provider = LocalSeedMarketProvider()

        assert provider.is_live is False
        assert provider.describe().is_live is False
        assert provider.describe().provider == "local-seed-market"

    def test_warning_from_file_is_surfaced(self) -> None:
        """警示语必须原样透出：样本数据绝不能被当成真实行情。"""
        provider = LocalSeedMarketProvider()
        run_async(provider.fetch_market_metrics("600519"))

        message = provider.describe().message
        assert "人工编造" in message
        assert "不是真实行情指标" in message

    def test_determinism(self) -> None:
        first = load(DEFAULT_MARKET_PATH)
        second = load(DEFAULT_MARKET_PATH)

        assert first == second


class TestSymbolResolution:
    def test_unknown_symbol_returns_none(self) -> None:
        assert load(DEFAULT_MARKET_PATH, "999999") is None

    def test_suffix_and_prefix_forms_resolve(self) -> None:
        plain = load(DEFAULT_MARKET_PATH, "600519")
        suffixed = load(DEFAULT_MARKET_PATH, "600519.SH")

        assert plain is not None and suffixed is not None
        assert plain.symbol == suffixed.symbol == "600519"

    def test_wrong_exchange_suffix_returns_none(self) -> None:
        """后缀与样本不一致时视为「没有这只标的的数据」，不返回另一只的值。"""
        assert load(DEFAULT_MARKET_PATH, "600519.SZ") is None

    def test_unrecognizable_symbol_returns_none(self) -> None:
        assert load(DEFAULT_MARKET_PATH, "not-a-code") is None


# ------------------------------------------------------------------ 文件损坏


class TestFileErrors:
    def test_missing_file(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="不可读"):
            load(tmp_dir / "nope.json")

    def test_broken_json(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="合法 JSON"):
            load(write_seed(tmp_dir, "{ not json"))

    def test_top_level_not_object(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="顶层结构"):
            load(write_seed(tmp_dir, [1, 2, 3]))

    def test_missing_stocks(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="stocks"):
            load(write_seed(tmp_dir, {"_meta": {}}))

    def test_empty_stocks(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="stocks"):
            load(write_seed(tmp_dir, {"stocks": []}))

    def test_item_not_object(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="必须是对象"):
            load(write_seed(tmp_dir, {"stocks": ["600519"]}))

    def test_item_missing_symbol(self, tmp_dir: Path) -> None:
        item = entry()
        del item["symbol"]

        with pytest.raises(MarketRequestError, match="缺少字段"):
            load(write_seed(tmp_dir, seed(item)))

    def test_unknown_exchange(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="交易所非法"):
            load(write_seed(tmp_dir, seed(entry(exchange="NOT_A_MARKET"))))

    def test_empty_symbol(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="symbol 不能为空"):
            load(write_seed(tmp_dir, seed(entry(symbol=""))))

    def test_duplicate_symbol(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="重复"):
            load(write_seed(tmp_dir, seed(entry("600519"), entry("600519"))))


class TestMetricValidation:
    def test_bad_trade_date(self, tmp_dir: Path) -> None:
        with pytest.raises(MarketRequestError, match="trade_date"):
            load(write_seed(tmp_dir, seed(entry(trade_date="2026/09/18"))))

    def test_missing_metrics_object(self, tmp_dir: Path) -> None:
        item = entry()
        del item["metrics"]

        with pytest.raises(MarketRequestError, match="缺少 metrics"):
            load(write_seed(tmp_dir, seed(item)))

    def test_unknown_metric_key_is_rejected(self, tmp_dir: Path) -> None:
        """拼错字段名会被静默忽略，最后表现成「这个字段永远是 null」，必须报错。"""
        item = entry()
        item["metrics"] = {"change_pct": 3.2, "turn_over_rate": 5.1}  # type: ignore[assignment]

        with pytest.raises(MarketRequestError, match="未知字段"):
            load(write_seed(tmp_dir, seed(item)))

    def test_boolean_metric_rejected(self, tmp_dir: Path) -> None:
        item = entry()
        item["metrics"] = {"change_pct": True}  # type: ignore[assignment]

        with pytest.raises(MarketRequestError, match="必须是数值"):
            load(write_seed(tmp_dir, seed(item)))

    def test_string_metric_rejected(self, tmp_dir: Path) -> None:
        item = entry()
        item["metrics"] = {"volume_ratio": "1.5"}  # type: ignore[assignment]

        with pytest.raises(MarketRequestError, match="必须是数值"):
            load(write_seed(tmp_dir, seed(item)))

    def test_null_metric_is_allowed_and_kept(self, tmp_dir: Path) -> None:
        """缺失是合法的：它必须保持 None，绝不用 0 顶替。"""
        item = entry()
        item["metrics"] = {"change_pct": None, "turnover_rate": 5.1}  # type: ignore[assignment]

        metrics = load(write_seed(tmp_dir, seed(item)))

        assert metrics is not None
        assert metrics.change_pct is None
        assert metrics.turnover_rate == 5.1

    def test_all_null_means_empty(self, tmp_dir: Path) -> None:
        item = entry()
        item["metrics"] = {"change_pct": None, "turnover_rate": None}  # type: ignore[assignment]

        metrics = load(write_seed(tmp_dir, seed(item)))

        assert metrics is not None
        assert metrics.is_empty is True
