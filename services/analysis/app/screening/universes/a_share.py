"""`universe=a_share`：真实 A 股股票池（技术 + 财务）。

数据链路（每一段都复用已有组件，不重写任何请求或指标算法）：

```text
StockProvider → StockRepository            股票列表（symbol / name / market / exchange / status）
      ↓
      ├── QuoteProvider          逐只取日线行情（复用 Phase 2B-1 的行情层）
      │        ↓
      │   DailyQuote[]
      │        ↓  app.indicators.compute_technical_metrics   ← 指标算法唯一来源
      │   TechnicalMetrics
      │
      └── FinancialProvider      逐只取某个报告期的财务数据（Phase 2B-4A）
               ↓
          FinancialMetrics
               ↓
      app.screening.target_adapter   把两个维度装进同一个 ScreeningTarget
               ↓
      ScreeningEngine            只做「取值 → operator 判断」
```

## 按需取数

`load(required=...)` 只取本轮规则真正需要的维度：纯技术条件不会去拉财务，
纯财务条件也不会去拉行情。这既是省事，也是**正确性**上的必要 ——
否则财务源挂掉会把一条跟财务无关的技术筛选一起拖成败。

## 诚实性约束（本模块最重要的部分）

- **不做降级**。任一路数据源整体不可用就返回 503，绝不回落到样本数据 ——
  否则用户会把基于人造数据的筛选结果当成真实 A 股结论。
- **不补交易日**。默认取 120 个**交易日**，直接把 `days=120` 交给 `QuoteProvider`，
  由它按交易日切片；不会用「最近 120 个自然日」硬凑，也不会给周末补一根
  成交量 0 的假 K 线（那会污染 `volume_ma20`）。
- **报告期的选择在财务 Provider 里完成**，本模块只接收结果。
  这里不会把两个报告期的数据拼起来，也不会用 `0` 顶替缺失字段。
- **单只失败不拖垮整池**。某只标的取不到数据只标记为不可用或数据不全，
  其余标的照常判断；但连续多次请求失败会熔断，直接判定数据源整体不可用。
- **缺哪一维就只是缺哪一维**：没有行情的标的仍然可以用财务条件筛，
  反之亦然。只有**两个维度都拿不到**的标的才完全不进入执行器。

## 性能

本阶段刻意用最直白的顺序 `await`，以正确、可测试、可扩展为先。
`ScreeningUniverseProvider` 这个接缝就是留给后续加批量拉取 / 缓存 / 落库的位置；
爬并发反而容易触发数据源限流，本阶段不做。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from app.datasource.base import StockDataError
from app.datasource.financial_provider import (
    FinancialProvider,
    FinancialProviderNotConfiguredError,
)
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteProviderNotConfiguredError,
)
from app.domain.financial import FinancialMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.repository import StockRepository
from app.screening.models import DataSourceDescriptor, ScreeningTarget
from app.screening.target_adapter import TargetInput, build_target, build_targets
from app.screening.universes.base import (
    ScreeningUniverse,
    ScreeningUniverseProvider,
    UniverseCapability,
    UniverseUnavailableError,
)

logger = logging.getLogger(__name__)

__all__ = ["AShareUniverseProvider"]


class _ConsecutiveFailures:
    """连续失败计数器（熔断用）。

    「请求成功但没有这只标的的数据」不算失败 —— 那是数据源在正常工作，
    只是这只标的确实没有数据。只有请求本身抛错才计入。
    """

    def __init__(self, threshold: int) -> None:
        self._threshold = max(1, threshold)
        self.consecutive = 0
        self.total = 0
        self.successes = 0
        self.messages: list[str] = []

    def fail(self, subject: str, error: object) -> bool:
        """记录一次失败；返回 True 表示已达到熔断阈值。"""
        self.consecutive += 1
        self.total += 1
        self.messages.append(f"{subject}: {error}")
        return self.consecutive >= self._threshold

    def succeed(self) -> None:
        self.consecutive = 0
        self.successes += 1

    def detail(self) -> str:
        return "；".join(self.messages[:3]) or "未知原因"


class AShareUniverseProvider(ScreeningUniverseProvider):
    """把股票列表 + 日线行情 + 财务数据攒成一个可以执行技术 / 财务条件的股票池。"""

    name = "a_share"
    #: 估值（PE / PB / 股息率 / 市值）尚无数据源，**不声明**该能力
    capabilities = frozenset({UniverseCapability.TECHNICAL, UniverseCapability.FINANCIAL})

    def __init__(
        self,
        repository: StockRepository,
        quote_provider: QuoteProvider,
        financial_provider: FinancialProvider,
        *,
        quote_days: int,
        quote_failure_threshold: int,
        financial_failure_threshold: int,
    ) -> None:
        """
        Args:
            repository: 已装载的股票仓库（股票列表来源）。
            quote_provider: 日线行情源。
            financial_provider: 财务数据源。
            quote_days: 每只标的请求多少个**交易日**的行情。
            quote_failure_threshold: 连续多少次行情请求抛错后熔断。
            financial_failure_threshold: 连续多少次财务请求抛错后熔断。
        """
        self._repository = repository
        self._quote_provider = quote_provider
        self._financial_provider = financial_provider
        self._quote_days = quote_days
        self._quote_failure_threshold = max(1, quote_failure_threshold)
        self._financial_failure_threshold = max(1, financial_failure_threshold)

    @property
    def quote_days(self) -> int:
        """每只标的请求多少个交易日的行情。"""
        return self._quote_days

    @property
    def quote_failure_threshold(self) -> int:
        """行情连续失败多少次后熔断。"""
        return self._quote_failure_threshold

    @property
    def financial_failure_threshold(self) -> int:
        """财务连续失败多少次后熔断。"""
        return self._financial_failure_threshold

    async def load(
        self,
        *,
        required: frozenset[UniverseCapability] = frozenset(),
    ) -> ScreeningUniverse:
        stocks = self._stocks()
        wants_technical = _wants(required, UniverseCapability.TECHNICAL)
        wants_financial = _wants(required, UniverseCapability.FINANCIAL)

        quote_failures = _ConsecutiveFailures(self._quote_failure_threshold)
        financial_failures = _ConsecutiveFailures(self._financial_failure_threshold)

        inputs: list[TargetInput] = []
        unavailable: list[ScreeningTarget] = []
        with_technical = 0
        with_financial = 0

        for stock in stocks:
            quotes: Sequence[DailyQuote] = ()
            financials: FinancialMetrics | None = None

            if wants_technical:
                quotes = await self._fetch_quotes(stock, quote_failures)

            if wants_financial:
                financials = await self._fetch_financials(stock, financial_failures)

            has_technical = bool(quotes)
            has_financial = financials is not None and not financials.is_empty

            if not has_technical and not has_financial:
                # 两个维度都没有数据：不进执行器。
                # 让一只「什么都没有」的标的参与判断，一条 NOT 规则会因为
                # 取值为 None 而被翻转成满足，得出荒谬的入选结果。
                unavailable.append(build_target(stock))
                continue

            inputs.append(TargetInput(stock=stock, quotes=quotes, financials=financials))
            with_technical += 1 if has_technical else 0
            with_financial += 1 if has_financial else 0

        self._assert_source_alive(
            "行情", self._quote_provider.name, quote_failures, wants_technical
        )
        self._assert_source_alive(
            "财务", self._financial_provider.name, financial_failures, wants_financial
        )

        if unavailable:
            logger.info(
                "A 股股票池：%d / %d 只标的没有任何可用数据",
                len(unavailable),
                len(stocks),
            )

        return ScreeningUniverse(
            name=self.name,
            capabilities=self.capabilities,
            data_source=self._describe(
                stock_count=len(stocks),
                technical_count=with_technical,
                financial_count=with_financial,
                wants_technical=wants_technical,
                wants_financial=wants_financial,
            ),
            targets=tuple(build_targets(inputs)),
            unavailable=tuple(unavailable),
            quote_days=self._quote_days if wants_technical else None,
        )

    # ---------------------------------------------------------------- 取数

    async def _fetch_quotes(
        self,
        stock: Stock,
        failures: _ConsecutiveFailures,
    ) -> Sequence[DailyQuote]:
        """取一只标的的日线行情；请求失败时返回空序列（已计入熔断）。"""
        try:
            quotes = await self._quote_provider.fetch_daily_quotes(
                stock.symbol, days=self._quote_days
            )
        except QuoteProviderNotConfiguredError:
            # 配置缺失是整体性问题，继续遍历只会重复失败
            raise
        except StockDataError as error:
            if failures.fail(stock.symbol, error):
                raise UniverseUnavailableError(
                    self._outage_message("行情", self._quote_provider.name, failures)
                ) from error
            return ()

        failures.succeed()
        return quotes

    async def _fetch_financials(
        self,
        stock: Stock,
        failures: _ConsecutiveFailures,
    ) -> FinancialMetrics | None:
        """取一只标的的财务数据；请求失败时返回 None（已计入熔断）。"""
        try:
            financials = await self._financial_provider.fetch_financials(stock.symbol)
        except FinancialProviderNotConfiguredError:
            raise
        except StockDataError as error:
            if failures.fail(stock.symbol, error):
                raise UniverseUnavailableError(
                    self._outage_message("财务", self._financial_provider.name, failures)
                ) from error
            return None

        failures.succeed()
        return financials

    # ---------------------------------------------------------------- 内部

    def _stocks(self) -> Sequence[Stock]:
        if not self._repository.is_ready:
            raise UniverseUnavailableError(self._repository.info.message)

        stocks = self._repository.stocks
        if not stocks:
            raise UniverseUnavailableError("股票列表为空，无法构建 A 股股票池。")

        return stocks

    def _assert_source_alive(
        self,
        label: str,
        provider_name: str,
        failures: _ConsecutiveFailures,
        wanted: bool,
    ) -> None:
        """一路数据源的所有请求全部失败 —— 判定为整体不可用，而不是「都没有数据」。"""
        if wanted and failures.total > 0 and failures.successes == 0:
            raise UniverseUnavailableError(self._outage_message(label, provider_name, failures))

    @staticmethod
    def _outage_message(
        label: str,
        provider_name: str,
        failures: _ConsecutiveFailures,
    ) -> str:
        return (
            f"{label}数据源 {provider_name} 连续多次请求失败，无法构建 A 股股票池"
            f"（{failures.detail()}）。"
            "本服务不会用样本数据顶替真实数据，因此本次筛选未执行。"
        )

    def _describe(
        self,
        *,
        stock_count: int,
        technical_count: int,
        financial_count: int,
        wants_technical: bool,
        wants_financial: bool,
    ) -> DataSourceDescriptor:
        stock_info = self._repository.info

        providers = [stock_info.provider]
        parts: list[str] = []

        if wants_technical:
            quote_info = self._quote_provider.describe()
            quote_name = self._quote_provider.name
            providers.append(quote_name)
            parts.append(
                f"技术指标由 {quote_name} 提供的日线行情计算得出"
                f"（每只标的 {self._quote_days} 个交易日，"
                f"{technical_count}/{stock_count} 只标的提供行情）：{quote_info.message}"
            )

        if wants_financial:
            financial_info = self._financial_provider.describe()
            financial_name = self._financial_provider.name
            providers.append(financial_name)
            parts.append(
                f"财务字段来自 {financial_name}"
                f"（{financial_count}/{stock_count} 只标的提供财务数据）："
                f"{financial_info.message}"
            )

        parts.append(f"股票列表来源：{stock_info.message}")
        parts.append(
            "价格口径 raw（未复权）；本股票池不提供估值字段（PE / PB / 股息率 / 市值），"
            "估值数据源尚未实现。"
        )

        return DataSourceDescriptor(
            # 与「数据源直接给出的原始数据」区分开：技术取值是行情算出来的，
            # 财务取值是数据源给出的原始报表字段，两者都不经二次加工
            kind="derived",
            provider="+".join(providers),
            # 只有**用到的**每一路数据源都是真实在线数据，才算 live
            is_live=bool(stock_info.is_live)
            and (self._quote_provider.is_live if wants_technical else True)
            and (self._financial_provider.is_live if wants_financial else True),
            message=" ".join(parts),
        )


def _wants(required: frozenset[UniverseCapability], capability: UniverseCapability) -> bool:
    """本轮是否需要某个维度的数据；`required` 为空表示不限定，全都取。"""
    return not required or capability in required
