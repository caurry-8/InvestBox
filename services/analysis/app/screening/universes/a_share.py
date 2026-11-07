"""`universe=a_share`：真实 A 股股票池（行情 + 技术 + 财务 + 估值）。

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
      ├── MarketProvider         当日行情指标（涨跌幅 / 换手率 / 量比）
      │        ↓                 支持批量取数的数据源一次取回全池（见「性能」）
      │   MarketMetrics
      │
      ├── FinancialProvider      逐只取某个报告期的财务数据（Phase 2B-4A）
      │        ↓
      │   FinancialMetrics
      │
      └── ValuationProvider      逐只取某个交易日的估值数据（Phase 2B-4B）
               ↓
          ValuationMetrics
               ↓
      app.screening.target_adapter   把四个维度装进同一个 `ScreeningTarget`
               ↓
         ScreeningEngine            只做「取值 → operator 判断」
```

## 按需取数

`load(required=...)` 只取本轮规则真正需要的维度：纯技术条件不会去拉财务与估值，
纯财务条件也不会去拉行情与估值，纯行情指标条件不会去拉行情序列。
这既是省事，也是**正确性**上的必要 —— 否则估值源挂掉会把一条跟估值无关的
财务筛选一起拖成败。

「行情指标」与「行情序列」刻意分开两路：涨跌幅 / 换手率 / 量比来自
`daily` + `daily_basic`，而 MA / MACD / RSI 需要完整的日线序列。
一条只要换手率的规则不该因为行情序列拉不到而失败；反过来也一样。

## 诚实性约束（本模块最重要的部分）

- **不做降级**。任一路数据源整体不可用就返回 503，绝不回落到样本数据 ——
  否则用户会把基于人造数据的筛选结果当成真实 A 股结论。
- **不补交易日**。默认取 120 个**交易日**，直接把 `days=120` 交给 `QuoteProvider`，
  由它按交易日切片；不会用「最近 120 个自然日」硬凑，也不会给周末补一根
  成交量 0 的假 K 线（那会污染 `volume_ma20`）。
- **报告期的选择在财务 Provider 里完成**，本模块只接收结果。
  这里不会把两个报告期的数据拼起来，也不会用 `0` 顶替缺失字段。
- **估值时点的选择在估值 Provider 里完成**，本模块只接收结果。
  不自行挑选交易日，也不会用「历史 PE」顶替「当日 PE」。
- **行情指标的交易日选择在行情指标 Provider 里完成**，本模块只接收结果。
- **单只失败不拖垮整池**。某只标的取不到数据只标记为不可用或数据不全，
  其余标的照常判断；但连续多次请求失败会熔断，直接判定数据源整体不可用。
- **缺哪一维就只是缺哪一维**：没有行情的标的仍然可以用财务 / 估值条件筛，
  反之亦然。只有**四个维度都拿不到**的标的才完全不进入执行器。

## 性能

取数整体仍是「顺序 `await`、不爬并发」—— 并发容易触发数据源限流，
而且本地 SQLite 的瓶颈根本不在并发度上。

行情指标这一路（`daily` + `daily_basic`，每只标的只有几个数字）改用
**批量取数**：本地 SQLite 一次连接 + 两条批量 SQL 就能覆盖全市场，
替换掉「每只标的各开一个连接」。实测（沪深 5222 只）：

| 实现 | 耗时 |
| --- | --- |
| 逐只：每只各开一个连接 | ≈ 9.7 s |
| 批量：一次连接 + 批量 SQL | ≈ 0.12 s |

行情序列（技术指标用，每只 120 个交易日）是**同一个瓶颈**，也同样批量化：
瓶颈是「每只各开一个连接」而不是查询本身。实测（沪深 5222 只、每只最近 120 天）：

| 实现 | 耗时 |
| --- | --- |
| 逐只：每只各开一个连接 | ≈ 16.6 s |
| 批量：一个连接跑完全部查询 | ≈ 1.0 s |

财务 / 估值两路仍走逐只路径 —— 它们每只只有一行，且本地没有对应的批量收益
（当前账号也拿不到财务数据），不做无谓改动。

`ScreeningUniverseProvider` 这个接缝留给后续加缓存 / 落库。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from app.datasource.base import StockDataError
from app.datasource.financial_provider import (
    FinancialProvider,
    FinancialProviderNotConfiguredError,
)
from app.datasource.market_provider import (
    MarketProvider,
    MarketProviderNotConfiguredError,
)
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteProviderNotConfiguredError,
)
from app.datasource.valuation_provider import (
    ValuationProvider,
    ValuationProviderNotConfiguredError,
)
from app.domain.financial import FinancialMetrics
from app.domain.market import MarketMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import CN_EXCHANGES, Exchange, Stock
from app.domain.valuation import ValuationMetrics
from app.repository import StockRepository
from app.screening.domain.rules import Condition, field_reference_name
from app.screening.models import DataSourceDescriptor, ScreeningTarget
from app.screening.target_adapter import TargetInput, build_target, build_targets
from app.screening.universes.base import (
    ScreeningUniverse,
    ScreeningUniverseProvider,
    UniverseCapability,
    UniverseUnavailableError,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ASHARE_CAPABILITIES",
    "EXCHANGE_SCOPE_LABEL",
    "SCREENING_EXCHANGES",
    "AShareUniverseProvider",
]


# ---------------------------------------------------------------- 股票池范围

#: 当前生产筛选范围：沪深两市。
#:
#: **北交所（BSE）暂不纳入** —— 原因见
#: `experiments/acceptance_2026-09-25/REPORT.md` 问题 3：读取链路按 6 位代码首位
#: 推断交易所，而北交所新代码段 `920xxx` 以 `9` 开头，被
#: `app.domain.stock._CN_CODE_PREFIX_EXCHANGE` 判成上交所 → 推出 `920000.SH`，
#: 在 `daily_quotes` 里查不到（真实代码是 `920000.BJ`）→ 346 只标的明明各有
#: 139 天行情，却被计成 `data_unavailable`。
#:
#: 在 BJ 支持补齐之前，股票池**明确只纳入沪深**：把读路径缺陷暴露成
#: 「不在筛选范围内」，而不是伪装成「北交所没有数据」。
#: 数据库里的 BJ 历史数据**不删除**；底层结构（`Exchange.BSE`、行情表、
#: 各适配器）也原样保留 —— 将来只需把 BSE 加回本集合即可扩展。
SCREENING_EXCHANGES: frozenset[Exchange] = frozenset({Exchange.SSE, Exchange.SZSE})

#: 股票池范围的对外说明（会写进 `data_source.message`，便于前端与排查时自证口径）
EXCHANGE_SCOPE_LABEL = "沪深 A 股（SSE + SZSE，不含北交所）"


# ---------------------------------------------------------------- 能力

#: `a_share` **声明**的能力。
#:
#: ⚠️ `FINANCIAL` 刻意不在其中：当前生产账号是 Tushare 121 积分，
#: **没有 `fina_indicator` 权限**，本地 `financial_metrics` 恒为 0 行。
#: 继续声明它会带来一个很隐蔽的坏结果 —— 财务条件顺利通过能力闸门，
#: 然后因为「每只标的都取不到财务数据」而返回 `matched_count = 0`，
#: 那看起来像「没有一只满足」，实际是「压根没有这项数据」。
#: 现在改为在能力闸门处明确拒绝：400 + `UNSUPPORTED_DATA_CAPABILITY`。
#:
#: **字段注册表（`app.screening.domain.fields`）、财务适配器与 DSL 全部原样保留**，
#: 未来拿到权限后把 `FINANCIAL` 加回本集合即可重新启用。
ASHARE_CAPABILITIES: frozenset[UniverseCapability] = frozenset(
    {
        UniverseCapability.TECHNICAL,
        UniverseCapability.MARKET,
        UniverseCapability.VALUATION,
        UniverseCapability.IDENTITY,
    }
)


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

    def succeed(self, count: int = 1) -> None:
        """记录成功；`count` 用于「一次批量调用覆盖了 count 只标的」。"""
        self.consecutive = 0
        self.successes += count

    def detail(self) -> str:
        return "；".join(self.messages[:3]) or "未知原因"


class AShareUniverseProvider(ScreeningUniverseProvider):
    """把沪深 A 股股票列表 + 日线行情 + 当日行情指标 + 估值数据攒成一个可以执行
    技术 / 行情 / 估值条件的股票池。

    范围与能力的口径见模块顶部的 `SCREENING_EXCHANGES` 与 `ASHARE_CAPABILITIES`：
    **只纳入沪深两市**、**不声明财务能力**（当前账号拿不到财务数据）。
    """

    name = "a_share"
    capabilities = ASHARE_CAPABILITIES
    #: 本股票池纳入的交易所（测试与排查可以直接读它核对口径）
    exchanges = SCREENING_EXCHANGES
    scope_label = EXCHANGE_SCOPE_LABEL

    def __init__(
        self,
        repository: StockRepository,
        quote_provider: QuoteProvider,
        financial_provider: FinancialProvider,
        valuation_provider: ValuationProvider,
        market_provider: MarketProvider,
        *,
        quote_days: int,
        quote_failure_threshold: int,
        financial_failure_threshold: int,
        valuation_failure_threshold: int,
        market_failure_threshold: int,
        technical_conditions: tuple[Condition, ...] | None = None,
    ) -> None:
        """
        Args:
            repository: 已装载的股票仓库（股票列表来源）。
            quote_provider: 日线行情源（技术指标用）。
            financial_provider: 财务数据源。
            valuation_provider: 估值数据源。
            market_provider: 当日行情指标源（涨跌幅 / 换手率 / 量比）。
            quote_days: 每只标的请求多少个**交易日**的行情。
            quote_failure_threshold: 连续多少次行情请求抛错后熔断。
            financial_failure_threshold: 连续多少次财务请求抛错后熔断。
            valuation_failure_threshold: 连续多少次估值请求抛错后熔断。
            market_failure_threshold: 连续多少次行情指标请求抛错后熔断。
        """
        self._repository = repository
        self._quote_provider = quote_provider
        self._financial_provider = financial_provider
        self._valuation_provider = valuation_provider
        self._market_provider = market_provider
        self._quote_days = quote_days
        self._technical_conditions = technical_conditions
        self._full_nxx_history = any(
            name in ("nxx_decision", "nxx_bull")
            for condition in (technical_conditions or ())
            for name in (condition.field, field_reference_name(condition.value))
        )
        self._quote_failure_threshold = max(1, quote_failure_threshold)
        self._financial_failure_threshold = max(1, financial_failure_threshold)
        self._valuation_failure_threshold = max(1, valuation_failure_threshold)
        self._market_failure_threshold = max(1, market_failure_threshold)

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

    @property
    def valuation_failure_threshold(self) -> int:
        """估值连续失败多少次后熔断。"""
        return self._valuation_failure_threshold

    @property
    def market_failure_threshold(self) -> int:
        """行情指标连续失败多少次后熔断。"""
        return self._market_failure_threshold

    async def load(
        self,
        *,
        required: frozenset[UniverseCapability] = frozenset(),
    ) -> ScreeningUniverse:
        stocks = self._stocks()
        wants_technical = _wants(required, UniverseCapability.TECHNICAL)
        wants_market = _wants(required, UniverseCapability.MARKET)
        wants_financial = _wants(required, UniverseCapability.FINANCIAL)
        wants_valuation = _wants(required, UniverseCapability.VALUATION)
        wants_identity = UniverseCapability.IDENTITY in required

        quote_failures = _ConsecutiveFailures(self._quote_failure_threshold)
        financial_failures = _ConsecutiveFailures(self._financial_failure_threshold)
        valuation_failures = _ConsecutiveFailures(self._valuation_failure_threshold)
        market_failures = _ConsecutiveFailures(self._market_failure_threshold)

        inputs: list[TargetInput] = []
        unavailable: list[ScreeningTarget] = []
        with_technical = 0
        with_market = 0
        with_financial = 0
        with_valuation = 0

        # 行情指标（涨跌幅 / 换手率 / 量比）只有「每只标的几个数字」，全池一次性
        # 取回的内存开销可以忽略；而逐只取在本地 SQLite 上意味着每只各开一次连接
        # （实测 5222 只 ≈ 9.7s，其中 9.6s 是连接开销）。支持批量取数的数据源
        # 因此在这里一次取回，其余数据源仍走逐只路径（保留「单只失败只影响那一只」
        # 的容错 —— 批量调用无法按标的归因）。
        markets_by_symbol: dict[str, MarketMetrics | None] = {}
        bulk_market = wants_market and _supports_bulk_market(self._market_provider)
        if bulk_market:
            markets_by_symbol = await self._fetch_markets_bulk(stocks, market_failures)

        # 行情序列（每只标的最近 N 个交易日）同理：本地 SQLite 的瓶颈是「每只
        # 各开一个连接」，不是查询本身（实测 5222 只：逐只 16.6s → 一个连接 1.0s）。
        # 只在数据源真的覆写了批量取数时才走这条路，其余（HTTP 接口 / 测试替身）
        # 保持逐只路径与原有的「单只失败只影响那一只」容错。
        quotes_by_symbol: dict[str, Sequence[DailyQuote]] = {}
        bulk_quotes = wants_technical and _supports_bulk_quotes(self._quote_provider)
        if bulk_quotes:
            quotes_by_symbol = await self._fetch_quotes_bulk(stocks, quote_failures)

        for stock in stocks:
            quotes: Sequence[DailyQuote] = ()
            financials: FinancialMetrics | None = None
            valuations: ValuationMetrics | None = None
            markets: MarketMetrics | None = None

            if wants_technical:
                quotes = (
                    quotes_by_symbol.get(stock.symbol, ())
                    if bulk_quotes
                    else await self._fetch_quotes(stock, quote_failures)
                )

            if wants_market:
                markets = (
                    markets_by_symbol.get(stock.symbol)
                    if bulk_market
                    else await self._fetch_markets(stock, market_failures)
                )

            if wants_financial:
                financials = await self._fetch_financials(stock, financial_failures)

            if wants_valuation:
                valuations = await self._fetch_valuations(stock, valuation_failures)

            has_technical = bool(quotes)
            has_market = markets is not None and not markets.is_empty
            has_financial = financials is not None and not financials.is_empty
            has_valuation = valuations is not None and not valuations.is_empty

            if not any((has_technical, has_market, has_financial, has_valuation, wants_identity)):
                # 四个维度都没有数据：不进执行器。
                # 让一只「什么都没有」的标的参与判断，一条 NOT 规则会因为
                # 取值为 None 而被翻转成满足，得出荒谬的入选结果。
                unavailable.append(build_target(stock))
                continue

            inputs.append(
                TargetInput(
                    stock=stock,
                    quotes=quotes[-self._quote_days:] if self._full_nxx_history else quotes,
                    nxx_history=quotes if self._full_nxx_history else None,
                    financials=financials,
                    valuations=valuations,
                    market=markets,
                )
            )
            with_technical += 1 if has_technical else 0
            with_market += 1 if has_market else 0
            with_financial += 1 if has_financial else 0
            with_valuation += 1 if has_valuation else 0

        self._assert_source_alive(
            "行情", self._quote_provider.name, quote_failures, wants_technical
        )
        self._assert_source_alive(
            "行情指标", self._market_provider.name, market_failures, wants_market
        )
        self._assert_source_alive(
            "财务", self._financial_provider.name, financial_failures, wants_financial
        )
        self._assert_source_alive(
            "估值", self._valuation_provider.name, valuation_failures, wants_valuation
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
                market_count=with_market,
                financial_count=with_financial,
                valuation_count=with_valuation,
                wants_technical=wants_technical,
                wants_market=wants_market,
                wants_financial=wants_financial,
                wants_valuation=wants_valuation,
            ),
            targets=tuple(build_targets(inputs, technical_conditions=self._technical_conditions)),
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
                stock.ts_code if stock.exchange is Exchange.BSE else stock.symbol,
                days=None if self._full_nxx_history else self._quote_days,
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

    async def _fetch_quotes_bulk(
        self,
        stocks: Sequence[Stock],
        failures: _ConsecutiveFailures,
    ) -> dict[str, Sequence[DailyQuote]]:
        """一次取回全池的日线行情（一个连接，取代「每只各开一个连接」）。

        与逐只调用 `fetch_daily_quotes` **逐位等价**：返回字典覆盖每只标的，
        没有数据的值为空序列。整体请求失败时按一次失败计入熔断，
        并在全部失败时由 `_assert_source_alive` 判定为数据源不可用（503）。
        """
        keys = {stock.symbol: stock.ts_code if stock.exchange is Exchange.BSE else stock.symbol
                for stock in stocks}
        symbols = list(keys.values())
        try:
            quotes = await self._quote_provider.fetch_daily_quotes_many(
                symbols, days=None if self._full_nxx_history else self._quote_days
            )
        except QuoteProviderNotConfiguredError:
            raise
        except StockDataError as error:
            if failures.fail(f"{len(symbols)} 只标的的行情批量查询", error):
                raise UniverseUnavailableError(
                    self._outage_message("行情", self._quote_provider.name, failures)
                ) from error
            return {}

        failures.succeed(count=len(symbols))
        return {symbol: quotes.get(key, ()) for symbol, key in keys.items()}

    async def _fetch_markets(
        self,
        stock: Stock,
        failures: _ConsecutiveFailures,
    ) -> MarketMetrics | None:
        """取一只标的的当日行情指标；请求失败时返回 None（已计入熔断）。"""
        try:
            markets = await self._market_provider.fetch_market_metrics(stock.symbol)
        except MarketProviderNotConfiguredError:
            raise
        except StockDataError as error:
            if failures.fail(stock.symbol, error):
                raise UniverseUnavailableError(
                    self._outage_message("行情指标", self._market_provider.name, failures)
                ) from error
            return None

        failures.succeed()
        return markets

    async def _fetch_markets_bulk(
        self,
        stocks: Sequence[Stock],
        failures: _ConsecutiveFailures,
    ) -> dict[str, MarketMetrics | None]:
        """一次取回全池的当日行情指标（批量 SQL，取代逐只开连接）。

        与逐只调用 `fetch_market_metrics` **逐位等价**：返回字典覆盖每只标的，
        没有数据的值为 `None`。整体请求失败时按一次失败计入熔断，
        并在全部失败时由 `_assert_source_alive` 判定为数据源不可用（503），
        而不是把整池说成「都没有数据」。
        """
        symbols = [stock.symbol for stock in stocks]
        try:
            markets = await self._market_provider.fetch_market_metrics_many(symbols)
        except MarketProviderNotConfiguredError:
            raise
        except StockDataError as error:
            if failures.fail(f"{len(symbols)} 只标的的行情指标批量查询", error):
                raise UniverseUnavailableError(
                    self._outage_message("行情指标", self._market_provider.name, failures)
                ) from error
            return {}

        failures.succeed(count=len(symbols))
        return markets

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

    async def _fetch_valuations(
        self,
        stock: Stock,
        failures: _ConsecutiveFailures,
    ) -> ValuationMetrics | None:
        """取一只标的的估值数据；请求失败时返回 None（已计入熔断）。"""
        try:
            valuations = await self._valuation_provider.fetch_valuations(stock.symbol)
        except ValuationProviderNotConfiguredError:
            raise
        except StockDataError as error:
            if failures.fail(stock.symbol, error):
                raise UniverseUnavailableError(
                    self._outage_message("估值", self._valuation_provider.name, failures)
                ) from error
            return None

        failures.succeed()
        return valuations

    # ---------------------------------------------------------------- 内部

    def _stocks(self) -> Sequence[Stock]:
        if not self._repository.is_ready:
            raise UniverseUnavailableError(self._repository.info.message)

        # 只纳入沪深两市：北交所读路径尚有缺陷（见模块顶部 SCREENING_EXCHANGES），
        # 与其让它伪装成「没有数据」，不如明确排除在范围外。
        stocks = tuple(
            stock for stock in self._repository.stocks if stock.exchange in self.exchanges
        )
        if not stocks:
            raise UniverseUnavailableError(
                f"{self.scope_label}股票列表为空，无法构建 A 股股票池。"
            )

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
        market_count: int,
        financial_count: int,
        valuation_count: int,
        wants_technical: bool,
        wants_market: bool,
        wants_financial: bool,
        wants_valuation: bool,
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
            if self._full_nxx_history:
                parts.append(
                    "NXX 单独使用该股票全部可用有效日线，"
                    "从历史起点递推；其他指标范围不变。"
                )

        if wants_market:
            market_info = self._market_provider.describe()
            market_name = self._market_provider.name
            providers.append(market_name)
            parts.append(
                f"涨跌幅 / 换手率 / 量比来自 {market_name}"
                f"（{market_count}/{stock_count} 只标的提供行情指标）：{market_info.message}"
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

        if wants_valuation:
            valuation_info = self._valuation_provider.describe()
            valuation_name = self._valuation_provider.name
            providers.append(valuation_name)
            parts.append(
                f"估值字段来自 {valuation_name}"
                f"（{valuation_count}/{stock_count} 只标的提供估值数据）："
                f"{valuation_info.message}"
            )

        parts.append(f"股票池范围：{self.scope_label}。")
        parts.append(f"股票列表来源：{stock_info.message}")
        parts.append("价格口径 raw（未复权）。")

        return DataSourceDescriptor(
            # 与「数据源直接给出的原始数据」区分开：技术取值是行情算出来的，
            # 财务 / 估值 / 行情指标取值是数据源给出的原始字段，都不经二次加工
            kind="derived",
            provider="+".join(providers),
            # 只有**用到的**每一路数据源都是真实在线数据，才算 live
            is_live=bool(stock_info.is_live)
            and (self._quote_provider.is_live if wants_technical else True)
            and (self._market_provider.is_live if wants_market else True)
            and (self._financial_provider.is_live if wants_financial else True)
            and (self._valuation_provider.is_live if wants_valuation else True),
            message=" ".join(parts),
        )


class AllAShareUniverseProvider(AShareUniverseProvider):
    """显式全 A 股范围；旧 a_share 的沪深范围保持不变。"""

    name = "a_share_all"
    exchanges = CN_EXCHANGES
    scope_label = "全部 A 股（沪深及北交所）"


def _wants(required: frozenset[UniverseCapability], capability: UniverseCapability) -> bool:
    """本轮是否需要某个维度的数据；`required` 为空表示不限定，全都取。"""
    return not required or capability in required


def _supports_bulk_market(provider: MarketProvider) -> bool:
    """行情指标数据源是否**覆写**了批量取数。

    只看「是否覆写」而不是「能不能调」：基类给的默认实现就是逐只循环，
    真正省下的是「一个连接覆盖全市场」这件事。没有覆写的数据源（HTTP 接口）
    继续走原来那条逐只路径，好处是**单只失败只影响那一只** —— 批量调用
    做不到按标的归因，一次瞬时失败会把整池的行情指标一起丢掉。
    """
    return type(provider).fetch_market_metrics_many is not MarketProvider.fetch_market_metrics_many


def _supports_bulk_quotes(provider: QuoteProvider) -> bool:
    """日线行情数据源是否**覆写**了批量取数（判定口径同上）。"""
    return type(provider).fetch_daily_quotes_many is not QuoteProvider.fetch_daily_quotes_many
