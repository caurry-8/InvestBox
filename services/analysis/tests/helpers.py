"""测试辅助函数。"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

from app.datasource.base import StockProvider
from app.datasource.enrich import enrich_stocks
from app.domain.stock import Stock
from app.repository import StockRepository

T = TypeVar("T")

#: 用于表示「这个条件不应该带 value」
MISSING = object()


def run_async(coroutine: Coroutine[Any, Any, T]) -> T:
    """在同步测试中执行协程，避免引入异步测试插件。"""
    return asyncio.run(coroutine)


def load_stocks(provider: StockProvider) -> list[Stock]:
    """同步拉取并补全某个数据源的股票列表。"""
    return enrich_stocks(run_async(provider.fetch_stocks()))


def load_repository(repository: StockRepository) -> StockRepository:
    """同步执行仓库装载。"""
    run_async(repository.load())
    return repository


# ------------------------------------------------------------------ 筛选 DSL


def cond(field: str, operator: str, value: object = MISSING) -> dict[str, object]:
    """构造一个叶子条件；不传 value 时不会带上 value 键。"""
    node: dict[str, object] = {"field": field, "operator": operator}
    if value is not MISSING:
        node["value"] = value
    return node


def group(*children: dict[str, object], logic: str = "and") -> dict[str, object]:
    """构造一个逻辑组。"""
    return {"logic": logic, "conditions": list(children)}


def field_ref(name: str) -> dict[str, str]:
    """构造字段引用取值，表示「与另一个字段的值比较」，例如 MA20 > MA60。"""
    return {"field_ref": name}


def rule(*children: dict[str, object], logic: str = "and") -> dict[str, object]:
    """构造顶层规则（顶层 logic 可省略，这里显式写出便于阅读）。"""
    return group(*children, logic=logic)
