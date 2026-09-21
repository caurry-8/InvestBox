"""股票相关接口。

对外暴露「股票基础信息 + 搜索 + 日线行情 + 单股研究」。
行情与技术指标都不含任何主观判断：没有评分、没有买卖建议。
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.config import get_settings
from app.datasource.financial_provider import FinancialProvider
from app.datasource.quote_provider import QuoteProvider
from app.datasource.valuation_provider import ValuationProvider
from app.deps import (
    get_financial_provider,
    get_quote_provider,
    get_repository,
    get_valuation_provider,
)
from app.errors import CODE_NOT_FOUND, CODE_VALIDATION_ERROR, ApiError
from app.repository import StockRepository
from app.research import collect_research

router = APIRouter(prefix="/stocks", tags=["stocks"])

CODE_DATA_UNAVAILABLE = "STOCK_DATA_UNAVAILABLE"

#: 股票仓库依赖（由 lifespan 装载后挂在 app.state 上）
RepositoryDep = Annotated[StockRepository, Depends(get_repository)]

#: 日线行情数据源依赖（同样由 lifespan 装配）
QuoteProviderDep = Annotated[QuoteProvider, Depends(get_quote_provider)]

#: 财务 / 估值数据源依赖（单股研究页需要）
FinancialProviderDep = Annotated[FinancialProvider, Depends(get_financial_provider)]
ValuationProviderDep = Annotated[ValuationProvider, Depends(get_valuation_provider)]

#: 默认返回的交易日数量 / 单次上限。
#: 在校验层就拦住过大的时间窗，避免一次请求拉取多年数据。
_DEFAULT_DAYS = get_settings().quote_default_days
_MAX_DAYS = get_settings().quote_max_days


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


@router.get("/{symbol}/daily", summary="查询股票日线行情")
async def get_stock_daily(
    symbol: str,
    repository: RepositoryDep,
    quote_provider: QuoteProviderDep,
    days: Annotated[
        int | None,
        Query(
            ge=1,
            le=_MAX_DAYS,
            description=f"只返回最近 N 个交易日（1-{_MAX_DAYS}）",
        ),
    ] = None,
    start_date: Annotated[
        date | None,
        Query(description="起始交易日（含），格式 YYYY-MM-DD"),
    ] = None,
    end_date: Annotated[
        date | None,
        Query(description="结束交易日（含），格式 YYYY-MM-DD"),
    ] = None,
) -> dict[str, object]:
    """返回某只股票的日线行情（开高低收 + 成交量），按交易日升序。

    时间窗语义（三者可组合）：

    - 都不给：返回最近 `quote_default_days` 个交易日。
    - 只给 `days`：返回最近 N 个交易日。
    - 给了 `start_date` / `end_date`：返回该区间内的**全部**数据 ——
      不会套用默认天数，避免「要了半年却只给 120 天」这种静默截断。
    - 区间 + `days`：在区间内取最近 N 个交易日。

    行情**不含任何技术指标**（MA / MACD / RSI 等属于后续阶段），
    也不做复权。数据来源与是否为真实行情由 `data_source` 说明。

    未收录的代码返回 404；行情源不可用返回 503 —— 绝不用其它数据顶替。
    """
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ApiError(
            400,
            CODE_VALIDATION_ERROR,
            f"start_date（{start_date.isoformat()}）不能晚于 end_date（{end_date.isoformat()}）。",
        )

    info = repository.info
    if not repository.is_ready:
        raise ApiError(503, CODE_DATA_UNAVAILABLE, info.message)

    # 先确认标的本身存在，再谈行情：未知代码应当是 404，而不是「没有行情」
    stock = repository.get(symbol)
    if stock is None:
        raise ApiError(404, CODE_NOT_FOUND, f"未找到股票：{symbol}")

    # 明确给了日期区间时不再套用默认天数，否则会静默少给一段数据
    has_explicit_range = start_date is not None or end_date is not None
    effective_days = days if days is not None else (None if has_explicit_range else _DEFAULT_DAYS)

    quotes = await quote_provider.fetch_daily_quotes(
        stock.symbol,
        days=effective_days,
        start_date=start_date,
        end_date=end_date,
    )

    return {
        "symbol": stock.symbol,
        "ts_code": stock.ts_code,
        "name": stock.name,
        "count": len(quotes),
        "items": [quote.to_dict() for quote in quotes],
        "data_source": quote_provider.describe().to_dict(),
    }


@router.get("/{symbol}/research", summary="单股研究数据")
async def get_stock_research(
    symbol: str,
    repository: RepositoryDep,
    quote_provider: QuoteProviderDep,
    financial_provider: FinancialProviderDep,
    valuation_provider: ValuationProviderDep,
    days: Annotated[
        int | None,
        Query(
            ge=1,
            le=_MAX_DAYS,
            description=f"用于走势图与技术指标的交易日数量（1-{_MAX_DAYS}）",
        ),
    ] = None,
) -> dict[str, object]:
    """把某只股票**已有的**数据装配成一页研究结果。

    包含股票基础信息、日线行情（含最新一根）、技术指标、财务、估值，
    以及逐域的 `data_status`。

    数据来源与口径：

    - 技术指标复用 `app.indicators.compute_technical_metrics`，
      **不在本接口里另算一套**；窗口固定 20 / 60 / 12-26-9 / 14，不受 `days` 影响。
    - 财务 / 估值分别走 `FinancialProvider` / `ValuationProvider`。
    - 价格口径 raw（未复权）。

    **局部不可用不影响整体**：某个数据域拿不到数据时，该域在 `data_status` 里
    标成 `unavailable`，对应数值为 `null`，接口本身仍然返回 200 ——
    「财务源没配置」不该表现成「这只股票打不开」。

    未收录的代码返回 404；股票列表本身不可用返回 503。
    """
    info = repository.info
    if not repository.is_ready:
        raise ApiError(503, CODE_DATA_UNAVAILABLE, info.message)

    stock = repository.get(symbol)
    if stock is None:
        raise ApiError(404, CODE_NOT_FOUND, f"未找到股票：{symbol}")

    research = await collect_research(
        stock,
        stock_info=info,
        quote_provider=quote_provider,
        financial_provider=financial_provider,
        valuation_provider=valuation_provider,
        quote_days=days if days is not None else _DEFAULT_DAYS,
    )

    return research.to_dict()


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
