"""`universe=a_share`：真实 A 股股票池。

数据链路（每一段都复用已有组件，不重写任何请求或指标算法）：

```text
StockProvider → StockRepository            股票列表（symbol / name / market / exchange / status）
      ↓
QuoteProvider                              逐只取日线行情（复用 Phase 2B-1 的行情层）
      ↓
DailyQuote[]
      ↓  app.indicators.compute_technical_metrics      ← 指标算法唯一来源
TechnicalMetrics
      ↓  app.screening.technical_adapter               ← 只做字段映射
ScreeningTarget
      ↓
ScreeningEngine                            只做「取值 → operator 判断」
```

## 诚实性约束（本模块最重要的部分）

- **不做降级**。行情源不可用就返回 503，绝不回落到样本行情 ——
  否则用户会把基于人造价格的筛选结果当成真实 A 股结论。
- **不补交易日**。默认取 120 个**交易日**，直接把 `days=120` 交给 `QuoteProvider`，
  由它按交易日切片；不会用「最近 120 个自然日」硬凑，也不会给周末 / 节假日补一根
  成交量 0 的假 K 线（那会污染 `volume_ma20`）。
- **单只失败不拖垮整池**。某只标的取不到行情只标记 `unavailable`，
  其余标的照常判断；但连续多次请求失败会熔断，直接判定行情源整体不可用。

## 性能

本阶段刻意用最直白的顺序 `await`，以正确、可测试、可扩展为先。
`ScreeningUniverseProvider` 这个接缝就是留给后续加批量拉取 / 缓存 / 落库的位置；
爬并发反而容易触发数据源限流，本阶段不做。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from app.datasource.base import StockDataError
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteProviderNotConfiguredError,
)
from app.domain.stock import Stock
from app.repository import StockRepository
from app.screening.models import DataSourceDescriptor, ScreeningTarget
from app.screening.technical_adapter import QuoteInput, build_technical_targets
from app.screening.universes.base import (
    ScreeningUniverse,
    ScreeningUniverseProvider,
    UniverseCapability,
    UniverseUnavailableError,
)

logger = logging.getLogger(__name__)

__all__ = ["AShareUniverseProvider"]


class AShareUniverseProvider(ScreeningUniverseProvider):
    """把股票列表 + 日线行情攒成一个可以执行技术条件的股票池。"""

    name = "a_share"
    #: 当前只承诺技术能力：真实财务数据层尚未实现，不伪造 financial / valuation
    capabilities = frozenset({UniverseCapability.TECHNICAL})

    def __init__(
        self,
        repository: StockRepository,
        quote_provider: QuoteProvider,
        *,
        quote_days: int,
        failure_threshold: int,
    ) -> None:
        """
        Args:
            repository: 已装载的股票仓库（股票列表来源）。
            quote_provider: 日线行情源。
            quote_days: 每只标的请求多少个**交易日**的行情。
            failure_threshold: 连续多少次行情请求抛错后判定行情源整体不可用。
        """
        self._repository = repository
        self._quote_provider = quote_provider
        self._quote_days = quote_days
        self._failure_threshold = max(1, failure_threshold)

    @property
    def quote_days(self) -> int:
        """每只标的请求多少个交易日的行情。"""
        return self._quote_days

    @property
    def failure_threshold(self) -> int:
        """连续多少次行情请求抛错后熔断。"""
        return self._failure_threshold

    async def load(self) -> ScreeningUniverse:
        stocks = self._stocks()

        inputs: list[QuoteInput] = []
        unavailable: list[ScreeningTarget] = []
        consecutive_failures = 0
        failure_messages: list[str] = []
        succeeded = 0

        for stock in stocks:
            try:
                quotes = await self._quote_provider.fetch_daily_quotes(
                    stock.symbol, days=self._quote_days
                )
            except QuoteProviderNotConfiguredError:
                # 配置缺失是整体性问题，继续遍历只会重复失败
                raise
            except StockDataError as error:
                consecutive_failures += 1
                failure_messages.append(f"{stock.symbol}: {error}")
                unavailable.append(self._without_quotes(stock))

                if consecutive_failures >= self._failure_threshold:
                    raise UniverseUnavailableError(
                        self._outage_message(failure_messages)
                    ) from error
                continue

            consecutive_failures = 0
            succeeded += 1

            if quotes:
                inputs.append(QuoteInput(stock=stock, quotes=quotes))
            else:
                # 请求成功但没有任何数据：数据源就是没有这只标的的行情。
                # 这是正常结果，不是故障，因此不计入熔断计数。
                unavailable.append(self._without_quotes(stock))

        if succeeded == 0 and stocks:
            raise UniverseUnavailableError(self._outage_message(failure_messages))

        if unavailable:
            logger.info(
                "A 股股票池：%d / %d 只标的没有可用行情",
                len(unavailable),
                len(stocks),
            )

        return ScreeningUniverse(
            name=self.name,
            capabilities=self.capabilities,
            data_source=self._describe(),
            targets=tuple(build_technical_targets(inputs)),
            unavailable=tuple(unavailable),
            quote_days=self._quote_days,
        )

    # ---------------------------------------------------------------- 内部

    def _stocks(self) -> Sequence[Stock]:
        if not self._repository.is_ready:
            raise UniverseUnavailableError(self._repository.info.message)

        stocks = self._repository.stocks
        if not stocks:
            raise UniverseUnavailableError("股票列表为空，无法构建 A 股股票池。")

        return stocks

    @staticmethod
    def _without_quotes(stock: Stock) -> ScreeningTarget:
        """构造一只「没有行情」的标的：技术取值全空，仍保留可读的标识信息。

        `build_technical_target` 在 `quotes` 为空时本来就会得到一个没有技术取值的
        标的，这里只是复用同一条路径，避免出现「有的地方空映射、有的地方缺键」。
        """
        return build_technical_targets([QuoteInput(stock=stock, quotes=())])[0]

    def _outage_message(self, failures: Sequence[str]) -> str:
        detail = "；".join(failures[:3]) or "未知原因"
        return (
            f"行情数据源 {self._quote_provider.name} 连续多次请求失败，"
            f"无法构建 A 股股票池（{detail}）。"
            "本服务不会用样本行情顶替真实行情，因此本次筛选未执行。"
        )

    def _describe(self) -> DataSourceDescriptor:
        stock_info = self._repository.info
        quote_info = self._quote_provider.describe()
        quote_name = self._quote_provider.name

        return DataSourceDescriptor(
            # 与「数据源直接给出的原始数据」区分开：这里的取值是**行情算出来的**
            kind="derived",
            provider=f"{stock_info.provider}+{quote_name}",
            # 只有股票列表与行情**都**是真实在线数据，才算 live。
            # 任何一侧是样本数据，is_live 都必须是 false。
            is_live=bool(stock_info.is_live and quote_info.is_live),
            message=(
                f"技术指标由 {quote_name} 提供的日线行情计算得出"
                f"（每只标的 {self._quote_days} 个交易日）：{quote_info.message} "
                f"股票列表来源：{stock_info.message} "
                "价格口径 raw（未复权）；财务 / 估值字段在本股票池中不可用。"
            ),
        )
