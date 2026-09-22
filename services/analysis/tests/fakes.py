"""测试用的假数据源。

目的是在不依赖网络、不依赖真实 Token 的前提下，覆盖数据源故障与降级路径。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date

from app.datasource.base import (
    DataSourceInfo,
    ProviderRequestError,
    StockDataError,
    StockProvider,
)
from app.datasource.financial_provider import (
    FinancialProvider,
    FinancialRequestError,
)
from app.datasource.market_provider import (
    MarketProvider,
    MarketRequestError,
)
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteRequestError,
    apply_days_window,
)
from app.datasource.valuation_provider import (
    ValuationProvider,
    ValuationRequestError,
)
from app.domain.financial import FinancialMetrics
from app.domain.market import MarketMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.domain.valuation import ValuationMetrics
from app.screening.parser.base import ParserError
from app.screening.parser.llm_transport import LLMTransport


class FailingProvider(StockProvider):
    """始终抛错的数据源，用于验证降级与 503 行为。"""

    name = "failing"
    is_live = True

    def __init__(self, error: StockDataError | None = None) -> None:
        self._error = error or ProviderRequestError("模拟数据源故障")

    async def fetch_stocks(self) -> list[Stock]:
        raise self._error

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="模拟故障数据源",
        )


class StaticProvider(StockProvider):
    """返回固定列表的数据源，用于隔离测试。"""

    name = "static"

    def __init__(self, stocks: list[Stock], *, is_live: bool = False) -> None:
        self._stocks = stocks
        self.is_live = is_live

    async def fetch_stocks(self) -> list[Stock]:
        return list(self._stocks)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=self.is_live,
            message="测试用静态数据源",
        )


# ------------------------------------------------------------------ 日线行情


class FailingQuoteProvider(QuoteProvider):
    """始终抛错的行情数据源，用于验证 503 与「绝不伪造行情」行为。"""

    name = "failing-quotes"
    is_live = True

    def __init__(self, error: StockDataError | None = None) -> None:
        self._error = error or QuoteRequestError("模拟行情源故障")

    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        raise self._error

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="模拟故障行情源",
        )


class StubQuoteProvider(QuoteProvider):
    """返回固定行情的行情源，用于隔离测试（含 is_live 传递）。"""

    def __init__(
        self,
        quotes: list[DailyQuote],
        *,
        name: str = "stub-quotes",
        is_live: bool = False,
    ) -> None:
        self.name = name
        self.is_live = is_live
        self._quotes = list(quotes)

    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        return list(self._quotes)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=self.is_live,
            message="测试用固定行情源",
        )


class MappingQuoteProvider(QuoteProvider):
    """按代码返回**不同**行情的行情源。

    用于验证股票池里的逐标的隔离：A 数据齐全、B 数据不足、C 直接失败、
    D 完全没有行情，四者互不影响。

    同时记录每次请求的 `(symbol, days, start_date, end_date)`，
    便于断言股票池确实按约定的交易日数量取数（而不是「最近 120 个自然日」）。
    """

    def __init__(
        self,
        quotes_by_symbol: dict[str, list[DailyQuote]],
        *,
        name: str = "mapping-quotes",
        is_live: bool = False,
        fail_for: Iterable[str] = (),
        error: StockDataError | None = None,
    ) -> None:
        self.name = name
        self.is_live = is_live
        self._quotes = {symbol: list(items) for symbol, items in quotes_by_symbol.items()}
        self._fail_for = set(fail_for)
        self._error = error or QuoteRequestError("模拟单只标的行情失败")
        #: 每次请求的记录，用于断言取数窗口
        self.calls: list[tuple[str, int | None]] = []

    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        self.calls.append((symbol, days))

        if symbol in self._fail_for:
            raise self._error

        # 与真实实现一致：只在交易日序列上切片，不按自然日补数据
        return apply_days_window(list(self._quotes.get(symbol, [])), days)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=self.is_live,
            message="测试用逐标的行情源",
        )


# ------------------------------------------------------------------ 财务数据


class FailingFinancialProvider(FinancialProvider):
    """始终抛错的财务数据源，用于验证 503 与「绝不伪造财务数据」行为。"""

    name = "failing-financials"
    is_live = True

    def __init__(self, error: StockDataError | None = None) -> None:
        self._error = error or FinancialRequestError("模拟财务源故障")

    async def fetch_financials(self, symbol: str) -> FinancialMetrics | None:
        raise self._error

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="模拟故障财务源",
        )


class MappingFinancialProvider(FinancialProvider):
    """按代码返回**不同**财务数据的财务源。

    未收录的代码返回 `None`（数据源就是没有这只标的的报表，属于正常结果）；
    `fail_for` 里的代码抛错，用于验证单只失败隔离与熔断。

    同时记录每次请求的代码，便于断言「按需取数」确实生效
    （纯技术条件不应该去拉财务）。
    """

    def __init__(
        self,
        metrics_by_symbol: dict[str, FinancialMetrics] | None = None,
        *,
        name: str = "mapping-financials",
        is_live: bool = False,
        fail_for: Iterable[str] = (),
        error: StockDataError | None = None,
    ) -> None:
        self.name = name
        self.is_live = is_live
        self._metrics = dict(metrics_by_symbol or {})
        self._fail_for = set(fail_for)
        self._error = error or FinancialRequestError("模拟单只标的财务失败")
        #: 每次请求的代码
        self.calls: list[str] = []

    async def fetch_financials(self, symbol: str) -> FinancialMetrics | None:
        self.calls.append(symbol)

        if symbol in self._fail_for:
            raise self._error

        return self._metrics.get(symbol)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=self.is_live,
            message="测试用逐标的财务源",
        )


def make_financials(
    symbol: str,
    *,
    report_period: date = date(2026, 6, 30),
    ann_date: date | None = date(2026, 8, 15),
    **fields: float | None,
) -> FinancialMetrics:
    """构造一条财务记录，只填显式传入的字段。"""
    return FinancialMetrics(
        symbol=symbol,
        report_period=report_period,
        ann_date=ann_date,
        **fields,
    )


# ------------------------------------------------------------------ 估值数据


class FailingValuationProvider(ValuationProvider):
    """始终抛错的估值数据源，用于验证 503 与「绝不伪造估值数据」行为。"""

    name = "failing-valuations"
    is_live = True

    def __init__(self, error: StockDataError | None = None) -> None:
        self._error = error or ValuationRequestError("模拟估值源故障")

    async def fetch_valuations(self, symbol: str) -> ValuationMetrics | None:
        raise self._error

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="模拟故障估值源",
        )


class MappingValuationProvider(ValuationProvider):
    """按代码返回**不同**估值数据的估值源。

    未收录的代码返回 `None`（数据源就是没有这只标的的估值，属于正常结果）；
    `fail_for` 里的代码抛错，用于验证单只失败隔离与熔断。

    同时记录每次请求的代码，便于断言「按需取数」确实生效
    （纯财务 / 技术条件不应该去拉估值）。
    """

    def __init__(
        self,
        metrics_by_symbol: dict[str, ValuationMetrics] | None = None,
        *,
        name: str = "mapping-valuations",
        is_live: bool = False,
        fail_for: Iterable[str] = (),
        error: StockDataError | None = None,
    ) -> None:
        self.name = name
        self.is_live = is_live
        self._metrics = dict(metrics_by_symbol or {})
        self._fail_for = set(fail_for)
        self._error = error or ValuationRequestError("模拟单只标的估值失败")
        #: 每次请求的代码
        self.calls: list[str] = []

    async def fetch_valuations(self, symbol: str) -> ValuationMetrics | None:
        self.calls.append(symbol)

        if symbol in self._fail_for:
            raise self._error

        return self._metrics.get(symbol)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=self.is_live,
            message="测试用逐标的估值源",
        )


def make_valuations(
    symbol: str,
    *,
    as_of_date: date | None = date(2026, 9, 19),
    **fields: float | None,
) -> ValuationMetrics:
    """构造一条估值记录，只填显式传入的字段。"""
    return ValuationMetrics(symbol=symbol, as_of_date=as_of_date, **fields)


# ------------------------------------------------------------ 当日行情指标


class FailingMarketProvider(MarketProvider):
    """始终抛错的行情指标源，用于验证 503 与「绝不伪造行情指标」行为。"""

    name = "failing-market"
    is_live = True

    def __init__(self, error: StockDataError | None = None) -> None:
        self._error = error or MarketRequestError("模拟行情指标源故障")

    async def fetch_market_metrics(self, symbol: str) -> MarketMetrics | None:
        raise self._error

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="模拟故障行情指标源",
        )


class MappingMarketProvider(MarketProvider):
    """按代码返回**不同**行情指标的数据源。

    未收录的代码返回 `None`（数据源就是没有这只标的的行情指标，属于正常结果）；
    `fail_for` 里的代码抛错，用于验证单只失败隔离与熔断。

    同时记录每次请求的代码，便于断言「按需取数」确实生效
    （纯财务 / 技术条件不应该去拉行情指标）。
    """

    def __init__(
        self,
        metrics_by_symbol: dict[str, MarketMetrics] | None = None,
        *,
        name: str = "mapping-market",
        is_live: bool = False,
        fail_for: Iterable[str] = (),
        error: StockDataError | None = None,
    ) -> None:
        self.name = name
        self.is_live = is_live
        self._metrics = dict(metrics_by_symbol or {})
        self._fail_for = set(fail_for)
        self._error = error or MarketRequestError("模拟单只标的行情指标失败")
        #: 每次请求的代码
        self.calls: list[str] = []

    async def fetch_market_metrics(self, symbol: str) -> MarketMetrics | None:
        self.calls.append(symbol)

        if symbol in self._fail_for:
            raise self._error

        return self._metrics.get(symbol)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=self.is_live,
            message="测试用逐标的行情指标源",
        )


def make_market(
    symbol: str,
    *,
    trade_date: date | None = date(2026, 9, 18),
    **fields: float | None,
) -> MarketMetrics:
    """构造一条行情指标记录，只填显式传入的字段。"""
    return MarketMetrics(symbol=symbol, trade_date=trade_date, **fields)


#: Tushare `stock_basic` 的字段顺序。用于把下面的记录转成 `items` 里的行数组。
_TUSHARE_FIELDS: tuple[str, ...] = (
    "ts_code",
    "symbol",
    "name",
    "fullname",
    "cnspell",
    "exchange",
    "market",
    "curr_type",
    "list_status",
    "list_date",
)

#: 用于 Tushare 解析测试的**人造**记录。
#: 这些只是照抄 Tushare `stock_basic` 文档描述的结构，用于验证字段映射与容错，
#: 不代表任何真实接口返回内容，也不是从网络获取的数据。
_TUSHARE_RECORDS: list[dict[str, object]] = [
    {
        "ts_code": "600519.SH",
        "symbol": "600519",
        "name": "贵州茅台",
        "fullname": "贵州茅台酒股份有限公司",
        "cnspell": "gzmt",
        "exchange": "SSE",
        "market": "主板",
        "curr_type": "CNY",
        "list_status": "L",
        # 上市日期是可选字段：这一行有值，其余行为 None，正好覆盖两种路径
        "list_date": "20010827",
    },
    {
        "ts_code": "000001.SZ",
        "symbol": "000001",
        "name": "平安银行",
        "fullname": "平安银行股份有限公司",
        "cnspell": "payh",
        "exchange": "SZSE",
        "market": "主板",
        "curr_type": "CNY",
        "list_status": "L",
        # 用非法值覆盖「上市日期格式异常时降级为 None，而不是让整批失败」
        "list_date": "not-a-date",
    },
    {
        # 交易所未收录，应当被跳过而不是让整批装载失败
        "ts_code": "999999.XX",
        "symbol": "999999",
        "name": "未知标的",
        "exchange": "UNKNOWN",
        "market": "其他",
        "curr_type": "CNY",
        "list_status": "L",
    },
    {
        # 退市样例，用于验证 list_status 映射
        "ts_code": "000003.SZ",
        "symbol": "000003",
        "name": "退市样例",
        "fullname": "退市样例股份有限公司",
        "cnspell": "YTSYL",
        "exchange": "SZSE",
        "market": "主板",
        "curr_type": "CNY",
        "list_status": "D",
    },
]


def _to_row(record: dict[str, object]) -> list[object]:
    return [record.get(field) for field in _TUSHARE_FIELDS]


TUSHARE_STOCK_BASIC_BODY: dict[str, object] = {
    "code": 0,
    "msg": None,
    "data": {
        "fields": list(_TUSHARE_FIELDS),
        "items": [_to_row(record) for record in _TUSHARE_RECORDS],
    },
}


# ------------------------------------------------------------------ LLM 传输层


class MockLLMTransport(LLMTransport):
    """假的模型传输层，用于在不联网、不需要 API Key 的前提下测试 LLM 解析器。

    三种工作方式：

    | 用法 | 行为 |
    | --- | --- |
    | `MockLLMTransport('{"conditions": [...]}')` | 固定返回这段文本 |
    | `MockLLMTransport(['a', 'b'])` | 按顺序依次返回（队列） |
    | `MockLLMTransport(error=ParserTimeoutError('超时'))` | 每次调用都抛这个异常 |

    `calls` 记录了每次请求的 `(system, user)`，便于断言「提示词里确实带了
    字段注册表」以及「用户原文被原样传下去了」。
    """

    name = "mock-llm"

    def __init__(
        self,
        responses: str | list[str] = "",
        *,
        error: ParserError | None = None,
    ) -> None:
        self._responses: list[str] = [responses] if isinstance(responses, str) else list(responses)
        self._error = error
        self._index = 0
        #: 每次请求的记录：(system prompt, user text)
        self.calls: list[tuple[str, str]] = []

    @property
    def call_count(self) -> int:
        return len(self.calls)

    @property
    def last_user_text(self) -> str | None:
        return self.calls[-1][1] if self.calls else None

    @property
    def last_system_prompt(self) -> str | None:
        return self.calls[-1][0] if self.calls else None

    async def complete(self, *, system: str, user: str) -> str:
        self.calls.append((system, user))

        if self._error is not None:
            raise self._error

        if not self._responses:
            return ""

        # 队列用完后重复最后一条，避免测试因为「调用次数比预期多一次」而莫名其妙地失败
        index = min(self._index, len(self._responses) - 1)
        self._index += 1
        return self._responses[index]


def llm_json(payload: object) -> str:
    """把 Python 对象序列化成模型风格的单行 JSON 响应。"""
    return json.dumps(payload, ensure_ascii=False)
