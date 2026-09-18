"""依赖装配。

根据配置创建数据源 Provider 与仓库，并向路由层暴露取用入口。
所有依赖都通过这里集中构造，便于在测试中替换成假数据源。
"""

from __future__ import annotations

from fastapi import Request

from app.config import Settings, StockProviderName
from app.datasource.base import StockProvider
from app.datasource.local import LocalSeedProvider
from app.datasource.tushare import TushareProvider
from app.repository import StockRepository

REPOSITORY_STATE_KEY = "stock_repository"


def create_provider(name: StockProviderName, settings: Settings) -> StockProvider:
    """按名称创建数据源。"""
    if name == "tushare":
        return TushareProvider(
            settings.tushare_token,
            timeout=settings.stock_request_timeout,
        )
    return LocalSeedProvider()


def create_repository(settings: Settings) -> StockRepository:
    """按配置创建股票仓库，包含可选的降级数据源。"""
    provider = create_provider(settings.stock_provider, settings)
    fallback_name = settings.fallback_provider
    fallback = create_provider(fallback_name, settings) if fallback_name else None
    return StockRepository(provider, fallback)


def get_repository(request: Request) -> StockRepository:
    """从应用状态取出股票仓库（由 lifespan 装载）。"""
    repository = getattr(request.app.state, REPOSITORY_STATE_KEY, None)
    if not isinstance(repository, StockRepository):
        raise RuntimeError("股票仓库尚未初始化，请检查应用 lifespan 是否执行。")
    return repository
