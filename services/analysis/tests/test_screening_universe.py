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
        assert isinstance(targets[0].metrics["roe"], float)

    def test_official_dataset_loads(self) -> None:
        targets, descriptor = load_mock_universe()
        assert len(targets) >= 10
        assert descriptor.is_live is False
        assert all(target.metrics for target in targets)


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
