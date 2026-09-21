"""本地样本估值数据源测试。

样本文件是随代码提交的产物，因此这里**严格校验**：结构或数值不合法就直接报错，
而不是静默跳过 —— 静默跳过会让「数据文件坏了」表现成「这只股票没有估值数据」，
非常难排查。同时确认它始终声明 `is_live = False`，不会被当成真实估值数据。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.datasource.local_valuations import (
    DEFAULT_VALUATIONS_PATH,
    LocalSeedValuationProvider,
)
from app.datasource.valuation_provider import ValuationRequestError
from tests.helpers import run_async


def write_seed(tmp_dir: Path, payload: object, name: str = "valuations.json") -> Path:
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
        "as_of_date": "2026-09-19",
        "metrics": {"pe": 24.5, "pb": 8.1},
    }
    item.update(overrides)
    return item


def seed(*items: dict[str, object]) -> dict[str, object]:
    return {
        "_meta": {
            "kind": "mock",
            "is_live": False,
            "warning": "这是测试用的样本估值数据，不是真实估值数据。",
        },
        "stocks": list(items) or [entry()],
    }


def load(path: Path, symbol: str = "600519"):
    return run_async(LocalSeedValuationProvider(path).fetch_valuations(symbol))


# ------------------------------------------------------------------ 官方样本


class TestOfficialSeed:
    def test_shipped_file_is_loadable(self) -> None:
        assert DEFAULT_VALUATIONS_PATH.exists()

        metrics = load(DEFAULT_VALUATIONS_PATH)

        assert metrics is not None
        assert metrics.symbol == "600519"
        # 全部记录同属一个交易日：不存在跨交易日拼接
        assert metrics.as_of_date == date(2026, 9, 19)

    def test_shipped_file_covers_five_stocks_same_date(self) -> None:
        payload = json.loads(DEFAULT_VALUATIONS_PATH.read_text(encoding="utf-8"))
        stocks = payload["stocks"]

        assert len(stocks) == 5
        dates = {str(item["as_of_date"]) for item in stocks}
        assert dates == {"2026-09-19"}

    def test_shipped_file_has_one_deliberate_gap(self) -> None:
        """样本里有且只有一个字段刻意留空，用于在默认配置下就能验证缺失行为。"""
        metrics = load(DEFAULT_VALUATIONS_PATH, "000333")

        assert metrics is not None
        assert metrics.dividend_yield is None
        assert metrics.pe is not None
        assert metrics.pb is not None
        assert metrics.market_cap is not None

    def test_market_cap_is_stored_in_yuan(self) -> None:
        """样本文件里 market_cap 单位是亿元；Provider 负责换算为人民币元。"""
        metrics = load(DEFAULT_VALUATIONS_PATH, "600519")

        assert metrics is not None
        # 600519 样本里写的是 2200 亿元 → 内部必须是 2.2e11 元
        assert metrics.market_cap == pytest.approx(2.2e11)

    def test_provider_is_never_live(self) -> None:
        provider = LocalSeedValuationProvider()

        assert provider.is_live is False
        assert provider.describe().is_live is False
        assert provider.describe().provider == "local-seed-valuations"

    def test_warning_from_file_is_surfaced(self) -> None:
        provider = LocalSeedValuationProvider()
        run_async(provider.fetch_valuations("600519"))

        message = provider.describe().message
        assert "样本" in message
        assert "不是真实估值数据" in message

    def test_unknown_symbol_returns_none(self) -> None:
        assert load(DEFAULT_VALUATIONS_PATH, "601318") is None

    def test_suffix_and_prefix_forms_resolve(self) -> None:
        for symbol in ("600519", "600519.SH", "sh600519"):
            metrics = load(DEFAULT_VALUATIONS_PATH, symbol)
            assert metrics is not None, symbol
            assert metrics.symbol == "600519"

    def test_wrong_exchange_suffix_returns_none(self) -> None:
        """后缀与样本数据不一致时视为「没有这只标的的估值数据」。"""
        assert load(DEFAULT_VALUATIONS_PATH, "600519.SZ") is None

    def test_unrecognizable_symbol_returns_none(self) -> None:
        assert load(DEFAULT_VALUATIONS_PATH, "不是代码") is None

    def test_determinism(self) -> None:
        first = load(DEFAULT_VALUATIONS_PATH)
        second = load(DEFAULT_VALUATIONS_PATH)

        assert first == second


# ------------------------------------------------------------------ 加载失败


class TestLoadFailures:
    def test_missing_file(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="不可读"):
            load(tmp_dir / "not-exist.json")

    def test_broken_json(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="不是合法 JSON"):
            load(write_seed(tmp_dir, "{ not json"))

    def test_top_level_not_object(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="顶层结构必须是对象"):
            load(write_seed(tmp_dir, [1, 2, 3]))

    def test_missing_stocks(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="缺少非空的 stocks"):
            load(write_seed(tmp_dir, {"_meta": {}}))

    def test_empty_stocks(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="缺少非空的 stocks"):
            load(write_seed(tmp_dir, {"stocks": []}))

    def test_item_not_object(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="条目必须是对象"):
            load(write_seed(tmp_dir, {"stocks": ["600519"]}))

    def test_item_missing_field(self, tmp_dir: Path) -> None:
        item = entry()
        del item["as_of_date"]
        with pytest.raises(ValuationRequestError, match="as_of_date"):
            load(write_seed(tmp_dir, seed(item)))

    def test_unknown_exchange(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="交易所非法"):
            load(write_seed(tmp_dir, seed(entry(exchange="NOT_A_MARKET"))))

    def test_empty_symbol(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="symbol 不能为空"):
            load(write_seed(tmp_dir, seed(entry(symbol=""))))

    def test_duplicate_symbol(self, tmp_dir: Path) -> None:
        with pytest.raises(ValuationRequestError, match="重复的 symbol"):
            load(write_seed(tmp_dir, seed(entry("600519"), entry("600519"))))

    def test_unknown_metric_key(self, tmp_dir: Path) -> None:
        """拼错字段名会被静默忽略，最后表现成「这个字段永远是 null」 —— 必须拒收。"""
        item = entry()
        item["metrics"] = {"pe": 20.0, "invented_field": 0.5}
        with pytest.raises(ValuationRequestError, match="未知字段"):
            load(write_seed(tmp_dir, seed(item)))

    def test_boolean_metric_rejected(self, tmp_dir: Path) -> None:
        """`True` 是 `int` 的实例，不显式拦下会被当成 1 参与筛选。"""
        item = entry()
        item["metrics"] = {"pe": True}
        with pytest.raises(ValuationRequestError, match="数值或 null"):
            load(write_seed(tmp_dir, seed(item)))

    def test_null_is_preserved(self, tmp_dir: Path) -> None:
        """缺失字段保持 None —— 不被解释为 0，也不被丢掉。"""
        item = entry(metrics={"pe": 20.0, "pb": None, "dividend_yield": None, "market_cap": None})
        metrics = load(write_seed(tmp_dir, seed(item)))

        assert metrics is not None
        assert metrics.pe == 20.0
        assert metrics.pb is None
        assert metrics.dividend_yield is None
        assert metrics.market_cap is None
