"""确定性的股票搜索引擎。

设计原则：

1. **不使用 LLM**。全部由字符串规则 + 加权评分决定，结果可复现、可解释。
2. 每条命中都带上 `match_type` 与 `matched_on`，说明「为什么它被搜出来」，
   便于前端展示、也便于排查排序问题。
3. 对代码、中文简称、公司全称、别名、拼音、拼音首字母、模糊输入给出统一的排序语义。
4. 排序完全确定：先按评分降序，再按交易所顺序，最后按代码升序，
   不存在并列时的随机顺序。

规模说明：当前采用线性扫描。A 股全量约 5000 余只，单次查询的扫描成本在
毫秒级，足够 Phase 1 使用；若后续数据量或并发显著上升，可在不改动对外
契约的前提下把 `_stocks` 换成倒排索引。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app._compat import StrEnum
from app.domain.stock import SUFFIX_EXCHANGE, Exchange, Stock
from app.search.pinyin import normalize_key

__all__ = [
    "MATCH_SCORES",
    "MatchType",
    "ParsedQuery",
    "SearchHit",
    "StockSearchEngine",
    "normalize_symbol",
    "parse_query",
]


class MatchType(StrEnum):
    """命中方式。取值会直接出现在 API 响应里，属于对外契约的一部分。"""

    CODE_WITH_SUFFIX = "code_with_suffix"
    CODE_EXACT = "code_exact"
    NAME_EXACT = "name_exact"
    ALIAS_EXACT = "alias_exact"
    PINYIN_EXACT = "pinyin_exact"
    PINYIN_INITIALS_EXACT = "pinyin_initials_exact"
    NAME_PREFIX = "name_prefix"
    ALIAS_PREFIX = "alias_prefix"
    PINYIN_PREFIX = "pinyin_prefix"
    PINYIN_INITIALS_PREFIX = "pinyin_initials_prefix"
    NAME_CONTAINS = "name_contains"
    ALIAS_CONTAINS = "alias_contains"
    CODE_PREFIX = "code_prefix"
    FULL_NAME_CONTAINS = "full_name_contains"
    PINYIN_CONTAINS = "pinyin_contains"
    PINYIN_INITIALS_CONTAINS = "pinyin_initials_contains"
    FUZZY_SUBSEQUENCE = "fuzzy_subsequence"


#: 各命中方式的权重。数值本身没有含义，只用于相对排序。
MATCH_SCORES: dict[MatchType, int] = {
    MatchType.CODE_WITH_SUFFIX: 1000,
    MatchType.CODE_EXACT: 980,
    MatchType.NAME_EXACT: 950,
    MatchType.ALIAS_EXACT: 900,
    MatchType.PINYIN_EXACT: 880,
    MatchType.PINYIN_INITIALS_EXACT: 860,
    MatchType.NAME_PREFIX: 840,
    MatchType.ALIAS_PREFIX: 820,
    MatchType.PINYIN_PREFIX: 800,
    MatchType.PINYIN_INITIALS_PREFIX: 780,
    MatchType.NAME_CONTAINS: 740,
    MatchType.ALIAS_CONTAINS: 720,
    MatchType.CODE_PREFIX: 700,
    MatchType.FULL_NAME_CONTAINS: 660,
    MatchType.PINYIN_CONTAINS: 640,
    MatchType.PINYIN_INITIALS_CONTAINS: 620,
    MatchType.FUZZY_SUBSEQUENCE: 480,
}

#: 交易所优先级，用于评分相同时的确定性排序（A 股先行）
_EXCHANGE_ORDER: dict[Exchange, int] = {
    Exchange.SSE: 0,
    Exchange.SZSE: 1,
    Exchange.BSE: 2,
    Exchange.HKEX: 3,
    Exchange.NASDAQ: 4,
    Exchange.NYSE: 5,
}

_CODE_WITH_SUFFIX = re.compile(r"^(\d{6})[.\-_]?([A-Z]{2})$")
_CODE_WITH_PREFIX = re.compile(r"^([A-Z]{2})[.\-_]?(\d{6})$")
_PURE_CODE = re.compile(r"^\d{6}$")
_CODE_PREFIX = re.compile(r"^\d{1,5}$")
_WHITESPACE = re.compile(r"\s+")


def normalize_symbol(value: str) -> tuple[str, Exchange | None] | None:
    """把用户输入的代码解析成 `(6 位代码, 交易所或 None)`。

    支持 `600519`、`600519.SH`、`600519-SH`、`SH600519`、`sh.600519` 等写法。
    解析失败返回 None，不抛异常。
    """
    compact = _WHITESPACE.sub("", value).upper()

    match = _CODE_WITH_SUFFIX.match(compact)
    if match:
        return match.group(1), SUFFIX_EXCHANGE.get(match.group(2))

    match = _CODE_WITH_PREFIX.match(compact)
    if match:
        return match.group(2), SUFFIX_EXCHANGE.get(match.group(1))

    if _PURE_CODE.match(compact):
        return compact, None

    return None


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    """解析后的查询条件。"""

    raw: str
    symbol: str | None = None
    symbol_prefix: str | None = None
    exchange: Exchange | None = None
    #: 用于名称 / 别名 / 全称匹配的紧凑文本（保留中文）
    name_key: str = ""
    #: 用于拼音 / 首字母匹配的键（已去掉非字母数字）
    pinyin_key: str = ""
    #: 是否只可能是代码查询（纯数字或带后缀代码）
    code_only: bool = False

    @property
    def is_empty(self) -> bool:
        return not (self.symbol or self.symbol_prefix or self.name_key or self.pinyin_key)


def parse_query(raw: str) -> ParsedQuery:
    """把用户输入解析成查询条件。"""
    text = raw.strip()
    if not text:
        return ParsedQuery(raw=text)

    compact = _WHITESPACE.sub("", text)

    resolved = normalize_symbol(compact)
    if resolved is not None:
        symbol, exchange = resolved
        return ParsedQuery(
            raw=text,
            symbol=symbol,
            exchange=exchange,
            name_key=compact.lower(),
            code_only=True,
        )

    if _CODE_PREFIX.match(compact):
        return ParsedQuery(raw=text, symbol_prefix=compact, code_only=True)

    return ParsedQuery(
        raw=text,
        name_key=compact.lower(),
        pinyin_key=normalize_key(compact),
    )


@dataclass(frozen=True, slots=True)
class SearchHit:
    """单条命中结果。"""

    stock: Stock
    score: int
    match_type: MatchType
    matched_on: str

    def to_dict(self) -> dict[str, object]:
        return {
            **self.stock.to_summary(),
            "score": self.score,
            "match_type": self.match_type.value,
            "matched_on": self.matched_on,
        }


def _is_subsequence(needle: str, haystack: str) -> bool:
    """判断 needle 是否为 haystack 的子序列（字符顺序一致但不要求连续）。"""
    iterator = iter(haystack)
    return all(char in iterator for char in needle)


def _match_code(stock: Stock, parsed: ParsedQuery) -> tuple[MatchType, str] | None:
    if parsed.symbol is not None:
        if stock.symbol != parsed.symbol:
            return None
        # 输入带后缀时，后缀必须与交易所一致，避免 600519.SZ 命中上交所标的
        if parsed.exchange is not None and stock.exchange is not parsed.exchange:
            return None
        if parsed.exchange is not None:
            return MatchType.CODE_WITH_SUFFIX, stock.ts_code
        return MatchType.CODE_EXACT, stock.symbol

    if parsed.symbol_prefix is not None and stock.symbol.startswith(parsed.symbol_prefix):
        return MatchType.CODE_PREFIX, stock.symbol

    return None


def _match_text(stock: Stock, parsed: ParsedQuery) -> tuple[MatchType, str] | None:
    """名称 / 别名 / 全称 / 拼音 匹配，返回其中权重最高的一种。"""
    found: list[tuple[MatchType, str]] = []

    name_key = parsed.name_key
    if name_key:
        name = stock.name.lower()
        if name == name_key:
            found.append((MatchType.NAME_EXACT, stock.name))
        elif name.startswith(name_key):
            found.append((MatchType.NAME_PREFIX, stock.name))
        elif name_key in name:
            found.append((MatchType.NAME_CONTAINS, stock.name))

        for alias in stock.aliases:
            alias_lower = alias.lower()
            if alias_lower == name_key:
                found.append((MatchType.ALIAS_EXACT, alias))
            elif alias_lower.startswith(name_key):
                found.append((MatchType.ALIAS_PREFIX, alias))
            elif name_key in alias_lower:
                found.append((MatchType.ALIAS_CONTAINS, alias))

        if stock.full_name:
            full_name = stock.full_name.lower()
            if name_key in full_name:
                found.append((MatchType.FULL_NAME_CONTAINS, stock.full_name))

    # 拼音键为空说明输入里没有字母数字（例如纯中文），必须短路，
    # 否则空串会被判定为「包含于任意拼音」而命中全部数据。
    pinyin_key = parsed.pinyin_key
    if pinyin_key:
        pinyin = stock.pinyin or ""
        if pinyin:
            if pinyin == pinyin_key:
                found.append((MatchType.PINYIN_EXACT, pinyin))
            elif pinyin.startswith(pinyin_key):
                found.append((MatchType.PINYIN_PREFIX, pinyin))
            elif pinyin_key in pinyin:
                found.append((MatchType.PINYIN_CONTAINS, pinyin))

        initials = stock.pinyin_initials or ""
        if initials:
            if initials == pinyin_key:
                found.append((MatchType.PINYIN_INITIALS_EXACT, initials))
            elif initials.startswith(pinyin_key):
                found.append((MatchType.PINYIN_INITIALS_PREFIX, initials))
            elif pinyin_key in initials:
                found.append((MatchType.PINYIN_INITIALS_CONTAINS, initials))

    if not found:
        return None

    return max(found, key=lambda item: MATCH_SCORES[item[0]])


def _match_fuzzy(stock: Stock, parsed: ParsedQuery) -> tuple[MatchType, str] | None:
    """模糊匹配：子序列。只在输入长度 >= 2 时启用，避免单字造成的噪声。"""
    if len(parsed.name_key) >= 2 and _is_subsequence(parsed.name_key, stock.name.lower()):
        return MatchType.FUZZY_SUBSEQUENCE, stock.name

    initials = stock.pinyin_initials or ""
    if len(parsed.pinyin_key) >= 2 and _is_subsequence(parsed.pinyin_key, initials):
        return MatchType.FUZZY_SUBSEQUENCE, initials

    return None


def _match(stock: Stock, parsed: ParsedQuery) -> SearchHit | None:
    if parsed.code_only:
        code_result = _match_code(stock, parsed)
        if code_result is None:
            return None
        match_type, matched_on = code_result
        return SearchHit(stock, MATCH_SCORES[match_type], match_type, matched_on)

    code_result = _match_code(stock, parsed)
    text_result = _match_text(stock, parsed)
    fuzzy_result = _match_fuzzy(stock, parsed)

    candidates = [item for item in (code_result, text_result, fuzzy_result) if item]
    if not candidates:
        return None

    match_type, matched_on = max(candidates, key=lambda item: MATCH_SCORES[item[0]])
    return SearchHit(stock, MATCH_SCORES[match_type], match_type, matched_on)


class StockSearchEngine:
    """基于内存快照的股票搜索引擎。

    引擎本身不感知数据源，只接受规范化后的 `Stock` 列表。
    """

    def __init__(self, stocks: Iterable[Stock]) -> None:
        self._stocks: tuple[Stock, ...] = tuple(stocks)
        self._by_symbol: dict[str, Stock] = {stock.symbol: stock for stock in self._stocks}

    @property
    def size(self) -> int:
        """当前索引中的股票数量。"""
        return len(self._stocks)

    @property
    def stocks(self) -> Sequence[Stock]:
        return self._stocks

    def get(self, symbol: str) -> Stock | None:
        """按代码取单只股票，支持带后缀写法。"""
        resolved = normalize_symbol(symbol)
        if resolved is None:
            return None

        code, exchange = resolved
        stock = self._by_symbol.get(code)
        if stock is None:
            return None
        if exchange is not None and stock.exchange is not exchange:
            return None
        return stock

    def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """执行搜索并返回按匹配程度排序的结果。"""
        parsed = parse_query(query)
        if parsed.is_empty:
            return []

        hits: list[SearchHit] = []
        for stock in self._stocks:
            hit = _match(stock, parsed)
            if hit is not None:
                hits.append(hit)

        hits.sort(
            key=lambda hit: (
                -hit.score,
                _EXCHANGE_ORDER.get(hit.stock.exchange, 99),
                hit.stock.symbol,
            )
        )
        return hits[:limit]
