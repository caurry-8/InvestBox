"""股票索引仓库。

职责：从 Provider 装载股票列表 → 补全派生字段 → 构建搜索引擎快照。

API 层只依赖本仓库，不直接接触数据源，便于替换数据源与单元测试。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from app.datasource.base import DataSourceInfo, StockDataError, StockProvider
from app.datasource.enrich import enrich_stocks
from app.domain.stock import Stock
from app.search.engine import SearchHit, StockSearchEngine

logger = logging.getLogger(__name__)

NOT_LOADED_MESSAGE = "股票数据尚未装载完成。"
UNAVAILABLE_MESSAGE = "股票数据源当前不可用，搜索暂时无法提供服务。"


class StockRepository:
    """股票数据的进程内快照。"""

    def __init__(
        self,
        provider: StockProvider,
        fallback: StockProvider | None = None,
    ) -> None:
        self._provider = provider
        self._fallback = fallback
        self._engine: StockSearchEngine | None = None
        self._info: DataSourceInfo | None = None

    # ---------------------------------------------------------------- 状态

    @property
    def info(self) -> DataSourceInfo:
        """当前数据源状态。"""
        if self._info is not None:
            return self._info
        return DataSourceInfo(
            provider=self._provider.name,
            is_live=False,
            message=NOT_LOADED_MESSAGE,
        )

    @property
    def size(self) -> int:
        """索引中的股票数量。"""
        return self._engine.size if self._engine is not None else 0

    @property
    def is_ready(self) -> bool:
        """索引是否可用（已装载且非空）。"""
        return self._engine is not None and self._engine.size > 0

    @property
    def stocks(self) -> Sequence[Stock]:
        """索引中的完整股票列表（只读）。

        返回元组而不是列表：这是进程级共享快照，任何原地修改都会影响
        之后所有请求。`universe=a_share` 需要遍历全量标的，因此必须暴露出来，
        但仍然以只读的形式给出。
        """
        return self._engine.stocks if self._engine is not None else ()

    # ---------------------------------------------------------------- 装载

    async def load(self) -> None:
        """装载数据。

        首选数据源失败时按配置降级到本地样本数据；
        全部失败也只会得到一个空的索引与可读的说明，不会抛出异常中断启动。
        """
        try:
            stocks = await self._provider.fetch_stocks()
            info = self._provider.describe()
        except StockDataError as error:
            logger.warning("数据源 %s 装载失败：%s", self._provider.name, error)
            stocks, info = await self._load_fallback(error)

        self._engine = StockSearchEngine(enrich_stocks(stocks))
        self._info = info
        logger.info(
            "股票索引装载完成：provider=%s is_live=%s 数量=%d",
            info.provider,
            info.is_live,
            len(stocks),
        )

    async def _load_fallback(self, cause: StockDataError) -> tuple[list[Stock], DataSourceInfo]:
        if self._fallback is None:
            return [], DataSourceInfo(
                provider=self._provider.name,
                is_live=False,
                message=f"{UNAVAILABLE_MESSAGE}（{cause}）",
            )

        try:
            stocks = await self._fallback.fetch_stocks()
        except StockDataError as fallback_error:
            logger.error("降级数据源 %s 同样失败：%s", self._fallback.name, fallback_error)
            return [], DataSourceInfo(
                provider=self._provider.name,
                is_live=False,
                message=(
                    f"{UNAVAILABLE_MESSAGE}（真实数据源：{cause}；降级数据源：{fallback_error}）"
                ),
            )

        fallback_info = self._fallback.describe()
        return stocks, DataSourceInfo(
            provider=self._fallback.name,
            is_live=self._fallback.is_live,
            message=(
                f"真实数据源 {self._provider.name} 不可用（{cause}），"
                f"已降级为本地样本数据：{fallback_info.message}"
            ),
        )

    # ---------------------------------------------------------------- 查询

    def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """搜索股票；索引不可用时返回空列表，由 API 层决定如何响应。"""
        if self._engine is None:
            return []
        return self._engine.search(query, limit=limit)

    def get(self, symbol: str) -> Stock | None:
        """按代码取单只股票。"""
        if self._engine is None:
            return None
        return self._engine.get(symbol)
