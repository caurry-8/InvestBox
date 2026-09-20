"""本地样本财务数据源测试。

样本文件是随代码提交的产物，因此这里**严格校验**：结构或数值不合法就直接报错，
而不是静默跳过 —— 静默跳过会让「数据文件坏了」表现成「这只股票没有财务数据」，
非常难排查。同时确认它始终声明 `is_live = False`，不会被当成真实财务数据。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.datasource.financial_provider import FinancialRequestError
from app.datasource.local_financials import (
    DEFAULT_FINANCIALS_PATH,
    LocalSeedFinancialProvider,
)
from tests.helpers import run_async


def write_seed(tmp_dir: Path, payload: object, name: str = "financials.json") -> Path:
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
        "report_period": "2026-06-30",
        "ann_date": "2026-08-15",
        "metrics": {"revenue": 886.0, "roe": 18.6},
    }
    item.update(overrides)
    return item


def seed(*items: dict[str, object]) -> dict[str, object]:
    return {
        "_meta": {
            "kind": "mock",
            "is_live": False,
            "warning": "这是测试用的样本财务数据，不是真实财务数据。",
        },
        "stocks": list(items) or [entry()],
    }


def load(path: Path, symbol: str = "600519"):
    return run_async(LocalSeedFinancialProvider(path).fetch_financials(symbol))


# ------------------------------------------------------------------ 官方样本


class TestOfficialSeed:
    def test_shipped_file_is_loadable(self) -> None:
        assert DEFAULT_FINANCIALS_PATH.exists()

        metrics = load(DEFAULT_FINANCIALS_PATH)

        assert metrics is not None
        assert metrics.symbol == "600519"
        # 全部记录同属一个报告期：不存在跨报告期拼接
        assert metrics.report_period == date(2026, 6, 30)
        assert metrics.available_fields() == {
            "revenue",
            "revenue_growth",
            "net_profit",
            "net_profit_growth",
            "roe",
            "operating_cash_flow",
            "debt_ratio",
        }

    def test_shipped_file_covers_five_stocks_same_period(self) -> None:
        payload = json.loads(DEFAULT_FINANCIALS_PATH.read_text(encoding="utf-8"))
        stocks = payload["stocks"]

        assert len(stocks) == 5
        periods = {str(item["report_period"]) for item in stocks}
        assert periods == {"2026-06-30"}

    def test_shipped_file_has_one_deliberate_gap(self) -> None:
        """样本里有且只有一个字段刻意留空，用于在默认配置下就能验证缺失行为。"""
        metrics = load(DEFAULT_FINANCIALS_PATH, "000333")

        assert metrics is not None
        assert metrics.debt_ratio is None
        assert metrics.roe is not None

    def test_provider_is_never_live(self) -> None:
        provider = LocalSeedFinancialProvider()

        assert provider.is_live is False
        assert provider.describe().is_live is False
        assert provider.describe().provider == "local-seed-financials"

    def test_warning_from_file_is_surfaced(self) -> None:
        provider = LocalSeedFinancialProvider()
        run_async(provider.fetch_financials("600519"))

        message = provider.describe().message
        assert "样本" in message
        assert "不是真实财务数据" in message

    def test_unknown_symbol_returns_none(self) -> None:
        assert load(DEFAULT_FINANCIALS_PATH, "601318") is None

    def test_suffix_and_prefix_forms_resolve(self) -> None:
        for symbol in ("600519", "600519.SH", "sh600519"):
            metrics = load(DEFAULT_FINANCIALS_PATH, symbol)
            assert metrics is not None, symbol
            assert metrics.symbol == "600519"

    def test_wrong_exchange_suffix_returns_none(self) -> None:
        """后缀与样本数据不一致时视为「没有这只标的的财务数据」。"""
        assert load(DEFAULT_FINANCIALS_PATH, "600519.SZ") is None

    def test_unrecognizable_symbol_returns_none(self) -> None:
        assert load(DEFAULT_FINANCIALS_PATH, "不是代码") is None

    def test_determinism(self) -> None:
        first = load(DEFAULT_FINANCIALS_PATH)
        second = load(DEFAULT_FINANCIALS_PATH)

        assert first == second


# ------------------------------------------------------------------ 加载失败


class TestLoadFailures:
    def test_missing_file(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="不可读"):
            load(tmp_dir / "not-exist.json")

    def test_broken_json(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="不是合法 JSON"):
            load(write_seed(tmp_dir, "{ not json"))

    def test_top_level_not_object(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="顶层结构必须是对象"):
            load(write_seed(tmp_dir, [1, 2, 3]))

    def test_missing_stocks(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="缺少非空的 stocks"):
            load(write_seed(tmp_dir, {"_meta": {}}))

    def test_empty_stocks(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="缺少非空的 stocks"):
            load(write_seed(tmp_dir, {"stocks": []}))

    def test_item_not_object(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="条目必须是对象"):
            load(write_seed(tmp_dir, {"stocks": ["600519"]}))

    def test_item_missing_field(self, tmp_dir: Path) -> None:
        item = entry()
        del item["report_period"]
        with pytest.raises(FinancialRequestError, match="report_period 非法"):
            load(write_seed(tmp_dir, seed(item)))

    def test_unknown_exchange(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="交易所非法"):
            load(write_seed(tmp_dir, seed(entry(exchange="NOT_A_MARKET"))))

    def test_empty_symbol(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="symbol 不能为空"):
            load(write_seed(tmp_dir, seed(entry(symbol=""))))

    def test_duplicate_symbol(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="重复的 symbol"):
            load(write_seed(tmp_dir, seed(entry(), entry())))

    def test_missing_metrics(self, tmp_dir: Path) -> None:
        item = entry()
        del item["metrics"]
        with pytest.raises(FinancialRequestError, match="缺少 metrics"):
            load(write_seed(tmp_dir, seed(item)))

    def test_bad_report_period(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="report_period 非法"):
            load(write_seed(tmp_dir, seed(entry(report_period="2026/06/30"))))

    def test_ann_date_before_period(self, tmp_dir: Path) -> None:
        """公告日期早于报告期 —— 一定是数据串了行，不能静默接受。"""
        with pytest.raises(FinancialRequestError, match="早于报告期"):
            load(write_seed(tmp_dir, seed(entry(ann_date="2026-05-01"))))

    def test_unknown_metric_name(self, tmp_dir: Path) -> None:
        """拼错字段名会被静默忽略，最后表现成「这个字段永远是 null」。"""
        with pytest.raises(FinancialRequestError, match="含未知字段"):
            load(write_seed(tmp_dir, seed(entry(metrics={"roe": 18.6, "pe": 28.0}))))

    def test_non_numeric_metric(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="必须是数值或 null"):
            load(write_seed(tmp_dir, seed(entry(metrics={"roe": "很高"}))))

    def test_boolean_metric(self, tmp_dir: Path) -> None:
        with pytest.raises(FinancialRequestError, match="必须是数值或 null"):
            load(write_seed(tmp_dir, seed(entry(metrics={"roe": True}))))


class TestNullAndPartial:
    def test_null_metric_stays_none(self, tmp_dir: Path) -> None:
        metrics = load(write_seed(tmp_dir, seed(entry(metrics={"roe": None, "revenue": 886.0}))))

        assert metrics is not None
        assert metrics.roe is None
        assert metrics.revenue == 886.0

    def test_empty_metrics_object_is_allowed_and_empty(self, tmp_dir: Path) -> None:
        metrics = load(write_seed(tmp_dir, seed(entry(metrics={}))))

        assert metrics is not None
        assert metrics.is_empty is True
        assert metrics.available_fields() == frozenset()

    def test_missing_ann_date_is_allowed(self, tmp_dir: Path) -> None:
        item = entry()
        del item["ann_date"]
        metrics = load(write_seed(tmp_dir, seed(item)))

        assert metrics is not None
        assert metrics.ann_date is None


class TestCaching:
    def test_seed_is_loaded_once(self, tmp_dir: Path) -> None:
        """进程级缓存：每次请求重新解析 JSON 是纯浪费。"""
        path = write_seed(tmp_dir, seed())
        provider = LocalSeedFinancialProvider(path)

        first = run_async(provider.fetch_financials("600519"))
        second = run_async(provider.fetch_financials("600519"))

        assert first is second
