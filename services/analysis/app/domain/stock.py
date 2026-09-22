"""股票领域模型。

设计目标：当前只实际支持 A 股，但模型不写死为「中国股票」。
后续接入 HK / US 时，只需扩展 `Market` / `Exchange` 枚举与对应数据源 Provider，
搜索引擎与 API 层无需改动。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app._compat import StrEnum


class Market(StrEnum):
    """市场。当前仅启用 CN。"""

    CN = "CN"
    HK = "HK"
    US = "US"


class Exchange(StrEnum):
    """交易所。

    SSE / SZSE 为当前 A 股实际使用的交易所；
    BSE（北交所）同为 A 股，保留以兼容真实数据源返回的标的；
    HKEX / NASDAQ / NYSE 为后续扩展预留。
    """

    SSE = "SSE"
    SZSE = "SZSE"
    BSE = "BSE"
    HKEX = "HKEX"
    NASDAQ = "NASDAQ"
    NYSE = "NYSE"


class ListStatus(StrEnum):
    """上市状态。"""

    LISTED = "listed"
    DELISTED = "delisted"
    PAUSED = "paused"
    UNKNOWN = "unknown"


class MarketNotEnabledError(ValueError):
    """使用了当前阶段尚未启用的市场。"""


# ---------------------------------------------------------------- 市场 / 交易所

#: 当前实际启用的市场
ENABLED_MARKETS: frozenset[Market] = frozenset({Market.CN})

#: A 股（中国内地）交易所
CN_EXCHANGES: frozenset[Exchange] = frozenset({Exchange.SSE, Exchange.SZSE, Exchange.BSE})

#: 各市场的计价货币，Provider 未提供时按市场取默认值
MARKET_CURRENCY: dict[Market, str] = {
    Market.CN: "CNY",
    Market.HK: "HKD",
    Market.US: "USD",
}

#: 交易所 -> 代码后缀（如 600519.SH）
EXCHANGE_SUFFIX: dict[Exchange, str] = {
    Exchange.SSE: "SH",
    Exchange.SZSE: "SZ",
    Exchange.BSE: "BJ",
    Exchange.HKEX: "HK",
    Exchange.NASDAQ: "US",
    Exchange.NYSE: "US",
}

#: 代码后缀 -> 交易所
SUFFIX_EXCHANGE: dict[str, Exchange] = {
    "SH": Exchange.SSE,
    "SS": Exchange.SSE,  # 部分数据源使用 SS 表示上交所
    "SZ": Exchange.SZSE,
    "BJ": Exchange.BSE,
    "HK": Exchange.HKEX,
}

#: 交易所 -> 所属市场
EXCHANGE_MARKET: dict[Exchange, Market] = {
    Exchange.SSE: Market.CN,
    Exchange.SZSE: Market.CN,
    Exchange.BSE: Market.CN,
    Exchange.HKEX: Market.HK,
    Exchange.NASDAQ: Market.US,
    Exchange.NYSE: Market.US,
}

#: 根据 6 位代码首位推断 A 股交易所（无后缀时的兜底推断）
_CN_CODE_PREFIX_EXCHANGE: tuple[tuple[str, Exchange], ...] = (
    ("6", Exchange.SSE),
    ("9", Exchange.SSE),
    ("0", Exchange.SZSE),
    ("2", Exchange.SZSE),
    ("3", Exchange.SZSE),
    ("4", Exchange.BSE),
    ("8", Exchange.BSE),
)


def infer_exchange(symbol: str, market: Market = Market.CN) -> Exchange | None:
    """在数据源未明确给出交易所时，按代码前缀推断交易所。

    推断失败返回 None，交由调用方决定如何处理，不抛异常。
    """
    if market is not Market.CN or not symbol:
        return None

    for prefix, exchange in _CN_CODE_PREFIX_EXCHANGE:
        if symbol.startswith(prefix):
            return exchange
    return None


# ---------------------------------------------------------------- 股票模型


@dataclass(frozen=True, slots=True)
class Stock:
    """单只股票的静态基础信息。

    `pinyin` / `pinyin_initials` 由数据入库时统一计算（见 `search.pinyin`），
    查询时不再实时计算。
    """

    market: Market
    exchange: Exchange
    symbol: str
    name: str
    full_name: str | None = None
    #: 上市日期。数据源未提供时为 None —— 它是附加信息，
    #: 不参与搜索与筛选，缺失不应该影响股票本身可用。
    listed_date: date | None = None
    pinyin: str | None = None
    pinyin_initials: str | None = None
    currency: str = ""
    status: ListStatus = ListStatus.LISTED
    aliases: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("股票代码 symbol 不能为空")
        if not self.name:
            raise ValueError("股票简称 name 不能为空")

        market = EXCHANGE_MARKET.get(self.exchange)
        if market is not None and market is not self.market:
            raise ValueError(f"交易所 {self.exchange.value} 不属于市场 {self.market.value}")

    @property
    def ts_code(self) -> str:
        """带交易所后缀的完整代码，例如 600519.SH。"""
        return f"{self.symbol}.{EXCHANGE_SUFFIX.get(self.exchange, '')}"

    @property
    def resolved_currency(self) -> str:
        """计价货币；数据源未提供时按市场取默认值。"""
        return self.currency or MARKET_CURRENCY.get(self.market, "")

    def to_summary(self) -> dict[str, object]:
        """转成对外返回的摘要结构（snake_case，与前端契约一致）。

        ⚠️ 这里刻意**不含** `listed_date`：摘要是搜索命中的结构，
        增减字段会改变搜索接口的响应契约。上市日期只在详情里给出。
        """
        return {
            "market": self.market.value,
            "exchange": self.exchange.value,
            "symbol": self.symbol,
            "ts_code": self.ts_code,
            "name": self.name,
            "full_name": self.full_name,
            "currency": self.resolved_currency,
            "status": self.status.value,
        }

    def to_detail(self) -> dict[str, object]:
        """转成对外返回的详情结构。"""
        return {
            **self.to_summary(),
            "listed_date": self.listed_date.isoformat() if self.listed_date else None,
            "pinyin": self.pinyin,
            "pinyin_initials": self.pinyin_initials,
            "aliases": list(self.aliases),
        }
