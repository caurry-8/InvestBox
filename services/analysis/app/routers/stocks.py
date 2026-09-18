"""股票相关接口。

对外只暴露「股票基础信息 + 搜索」，不包含行情、财务、指标等后续阶段能力。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.config import get_settings
from app.deps import get_repository
from app.errors import CODE_NOT_FOUND, CODE_VALIDATION_ERROR, ApiError
from app.repository import StockRepository

router = APIRouter(prefix="/stocks", tags=["stocks"])

CODE_DATA_UNAVAILABLE = "STOCK_DATA_UNAVAILABLE"

#: 股票仓库依赖（由 lifespan 装载后挂在 app.state 上）
RepositoryDep = Annotated[StockRepository, Depends(get_repository)]


@router.get("/search", summary="搜索股票")
async def search_stocks(
    repository: RepositoryDep,
    q: Annotated[
        str,
        Query(description="搜索关键词：代码 / 简称 / 全称 / 常用简称 / 拼音 / 拼音首字母"),
    ] = "",
    limit: Annotated[
        int,
        Query(ge=0, le=50, description="返回条数上限，0 表示使用服务端默认值"),
    ] = 0,
) -> dict[str, object]:
    """确定性搜索，不使用任何大模型。

    空查询返回 400；索引完全不可用时返回 503，而不是误导性的空列表。
    """
    query = q.strip()
    if not query:
        raise ApiError(400, CODE_VALIDATION_ERROR, "查询关键词 q 不能为空")

    info = repository.info
    if not repository.is_ready:
        raise ApiError(503, CODE_DATA_UNAVAILABLE, info.message)

    effective_limit = limit or get_settings().stock_search_limit
    hits = repository.search(query, limit=effective_limit)

    return {
        "query": query,
        "count": len(hits),
        "items": [hit.to_dict() for hit in hits],
        "data_source": info.to_dict(),
    }


@router.get("/{symbol}", summary="按代码查询股票")
async def get_stock(symbol: str, repository: RepositoryDep) -> dict[str, object]:
    """支持 600519、600519.SH、SH600519 等写法。"""
    info = repository.info
    if not repository.is_ready:
        raise ApiError(503, CODE_DATA_UNAVAILABLE, info.message)

    stock = repository.get(symbol)
    if stock is None:
        raise ApiError(404, CODE_NOT_FOUND, f"未找到股票：{symbol}")

    return {"item": stock.to_detail(), "data_source": info.to_dict()}
