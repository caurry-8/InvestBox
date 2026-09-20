"""模拟股票池加载测试。

筛选指标是「数据」，数据加载的容错与来源标注同样是契约的一部分：
文件损坏、字段缺失、指标不是数字，都必须以明确异常暴露，
而不是悄悄加载出一个残缺的股票池。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.screening.universe import MockUniverseError, load_mock_universe


def write_stock_pool(tmp_dir: Path, payload: object, name: str = "pool.json") -> Path:
    path = tmp_dir / name
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def valid_pool() -> dict:
    return {
        "_meta": {
            "kind": "mock",
            "is_live": False,
            "warning": "这是测试用的模拟数据，不是真实财务数据。",
        },
        "stocks": [
            {
                "symbol": "600519",
                "exchange": "SSE",
                "name": "贵州茅台",
                "metrics": {"roe": 34.2, "pe": 28.0},
            }
        ],
    }


class TestSuccessfulLoad:
    def test_loads_targets_and_descriptor(self, tmp_dir: Path) -> None:
        targets, descriptor = load_mock_universe(write_stock_pool(tmp_dir, valid_pool()))

        assert len(targets) == 1
        [target] = targets
        assert target.symbol == "600519"
        assert target.name == "贵州茅台"
        assert target.ts_code == "600519.SH"
        assert target.value_of("roe") == 34.2
        assert target.value_of("不存在") is None

        # 数据来源必须被明确标注
        assert descriptor.kind == "mock"
        assert descriptor.is_live is False
        assert descriptor.provider == "mock-metrics"
        assert "模拟" in descriptor.message

    def test_default_descriptor_without_meta(self, tmp_dir: Path) -> None:
        pool = valid_pool()
        del pool["_meta"]
        _targets, descriptor = load_mock_universe(write_stock_pool(tmp_dir, pool))

        assert descriptor.kind == "mock"
        assert descriptor.is_live is False
        # 没有 _meta 时也要给出兜底警示，不能变成「无来源说明」
        assert descriptor.message

    def test_int_metrics_are_coerced_to_float(self, tmp_dir: Path) -> None:
        pool = valid_pool()
        pool["stocks"][0]["metrics"] = {"roe": 34}  # type: ignore[index]
        targets, _ = load_mock_universe(write_stock_pool(tmp_dir, pool))
        assert isinstance(targets[0].financial["roe"], float)

    def test_metrics_are_split_by_field_category(self, tmp_dir: Path) -> None:
        """数据文件里的扁平 metrics 按字段注册表的业务分类拆进两个命名空间。

        分类口径只有一处定义（`domain/fields.py`），数据文件不重复声明，
        因此不会出现「文件里算财务、注册表里算估值」这种分歧。
        """
        targets, _ = load_mock_universe(write_stock_pool(tmp_dir, valid_pool()))
        [target] = targets

        assert target.financial == {"roe": 34.2}
        assert target.valuation == {"pe": 28.0}
        # 两个命名空间都不接受技术字段
        assert target.technical == {}

    def test_official_dataset_splits_financial_and_valuation(self) -> None:
        targets, _ = load_mock_universe()
        first = targets[0]

        assert set(first.financial) == {
            "revenue",
            "revenue_growth",
            "net_profit",
            "net_profit_growth",
            "roe",
            "operating_cash_flow",
            "debt_ratio",
        }
        assert set(first.valuation) == {"pe", "pb", "dividend_yield", "market_cap"}

    def test_official_dataset_loads(self) -> None:
        targets, descriptor = load_mock_universe()
        assert len(targets) >= 10
        assert descriptor.is_live is False
        assert all(target.financial for target in targets)
        assert all(target.valuation for target in targets)

    def test_metrics_are_read_only(self, tmp_dir: Path) -> None:
        """股票池是进程级缓存的，取值必须是只读映射。

        否则任何一个调用方原地改一下取值，就会污染之后所有请求的数据，
        而且这种 bug 极难复现（只在特定请求顺序下出现）。
        """
        targets, _ = load_mock_universe(write_stock_pool(tmp_dir, valid_pool()))
        [target] = targets

        with pytest.raises(TypeError):
            target.financial["roe"] = 0.0  # type: ignore[index]
        with pytest.raises(TypeError):
            target.valuation["pe"] = 0.0  # type: ignore[index]

    def test_repeated_loads_share_the_same_targets(self) -> None:
        """确认缓存生效（每次请求重新解析 JSON 会成为不必要的开销）。"""
        first, _ = load_mock_universe()
        second, _ = load_mock_universe()
        # 列表本身是新的，但内部对象复用
        assert first is not second
        assert first[0] is second[0]


class TestLoadFailures:
    """任何一种数据损坏都必须抛 MockUniverseError，而不是静默降级。"""

    def test_missing_file(self, tmp_dir: Path) -> None:
        with pytest.raises(MockUniverseError, match="不可读"):
            load_mock_universe(tmp_dir / "not-exist.json")

    def test_broken_json(self, tmp_dir: Path) -> None:
        path = write_stock_pool(tmp_dir, "{ not json")
        with pytest.raises(MockUniverseError, match="不是合法 JSON"):
            load_mock_universe(path)

    def test_top_level_not_object(self, tmp_dir: Path) -> None:
        path = write_stock_pool(tmp_dir, [1, 2, 3])
        with pytest.raises(MockUniverseError, match="顶层结构必须是对象"):
            load_mock_universe(path)

    def test_missing_stocks(self, tmp_dir: Path) -> None:
        path = write_stock_pool(tmp_dir, {"_meta": {}})
        with pytest.raises(MockUniverseError, match="缺少非空的 stocks"):
            load_mock_universe(path)

    def test_empty_stocks(self, tmp_dir: Path) -> None:
        path = write_stock_pool(tmp_dir, {"stocks": []})
        with pytest.raises(MockUniverseError, match="缺少非空的 stocks"):
            load_mock_universe(path)

    def test_item_not_object(self, tmp_dir: Path) -> None:
        path = write_stock_pool(tmp_dir, {"stocks": ["600519"]})
        with pytest.raises(MockUniverseError, match="条目必须是对象"):
            load_mock_universe(path)

    def test_item_missing_field(self, tmp_dir: Path) -> None:
        pool = valid_pool()
        del pool["stocks"][0]["name"]  # type: ignore[index]
        with pytest.raises(MockUniverseError, match="缺少字段"):
            load_mock_universe(write_stock_pool(tmp_dir, pool))

    def test_unknown_exchange(self, tmp_dir: Path) -> None:
        pool = valid_pool()
        pool["stocks"][0]["exchange"] = "NOT_A_MARKET"  # type: ignore[index]
        with pytest.raises(MockUniverseError, match="交易所非法"):
            load_mock_universe(write_stock_pool(tmp_dir, pool))

    def test_missing_metrics(self, tmp_dir: Path) -> None:
        pool = valid_pool()
        del pool["stocks"][0]["metrics"]  # type: ignore[index]
        with pytest.raises(MockUniverseError, match="缺少 metrics"):
            load_mock_universe(write_stock_pool(tmp_dir, pool))

    def test_non_numeric_metric(self, tmp_dir: Path) -> None:
        pool = valid_pool()
        pool["stocks"][0]["metrics"] = {"roe": "很高"}  # type: ignore[index]
        with pytest.raises(MockUniverseError, match="必须是数值"):
            load_mock_universe(write_stock_pool(tmp_dir, pool))

    def test_boolean_metric_rejected(self, tmp_dir: Path) -> None:
        """Python 里 True 是 int 的实例，不能被当成 1 混进指标。"""
        pool = valid_pool()
        pool["stocks"][0]["metrics"] = {"roe": True}  # type: ignore[index]
        with pytest.raises(MockUniverseError, match="必须是数值"):
            load_mock_universe(write_stock_pool(tmp_dir, pool))
