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
