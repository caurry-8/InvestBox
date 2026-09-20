"""本地样本日线行情数据源。

⚠️ **这不是真实行情。**

数据来自随代码提交的 `seed_daily_quotes.json`（5 只股票 × 30 个交易日，
人工确定性生成），只用于开发与自动化测试，让「行情 provider → API」
这条链路在真实行情源尚未连接时依然完整可用。

该 Provider 始终声明 `is_live = False`，并且 API 响应中的 `data_source`
会带上文件里的警示语，避免样本行情被误认为真实行情。

与股票基础信息的 `LocalSeedProvider` 是**两个独立的 Provider**：
行情与股票列表的更新频率、数据量、失败模式都不同，不应该绑在一起。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from app.datasource.base import DataSourceInfo
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteRequestError,
    apply_days_window,
)
from app.domain.quote import DailyQuote, parse_iso_date
from app.domain.stock import Exchange
from app.search.engine import normalize_symbol

__all__ = [
    "DEFAULT_QUOTES_PATH",
    "LOCAL_QUOTE_PROVIDER_NAME",
    "LocalSeedQuoteProvider",
]

#: 默认样本行情文件路径（随分析服务一起提交）
DEFAULT_QUOTES_PATH = Path(__file__).parent / "seed_daily_quotes.json"

#: 数据源标识
LOCAL_QUOTE_PROVIDER_NAME = "local-seed-quotes"

_FALLBACK_MESSAGE = (
    "当前使用本地样本日线行情（人工生成的样本数据，不是真实行情），真实行情源尚未连接。"
)

#: 单条行情记录里必需的数值字段
_REQUIRED_NUMERIC_FIELDS: tuple[str, ...] = ("open", "high", "low", "close", "volume")

#: 可选数值字段
_OPTIONAL_NUMERIC_FIELDS: tuple[str, ...] = ("amount", "pre_close")


@dataclass(frozen=True, slots=True)
class _QuoteSeries:
    """某只股票的行情序列。"""

    exchange: Exchange
    quotes: tuple[DailyQuote, ...]


def _to_float(value: object, *, symbol: str, field: str) -> float:
    """把样本文件里的数值字段转成 float；不合法时报错而不是猜测。

    单独排除 `bool`：Python 里 `True` 是 `int` 的实例，
    否则 JSON 里的 `true` 会被当成 1 变成价格。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QuoteRequestError(f"样本行情 {symbol} 的 {field} 必须是数值，当前为 {value!r}")
    return float(value)


def _to_optional_float(value: object, *, symbol: str, field: str) -> float | None:
    if value is None:
        return None
    return _to_float(value, symbol=symbol, field=field)


@lru_cache(maxsize=4)
def _load(path: str) -> tuple[Mapping[str, _QuoteSeries], str]:
    """加载并缓存样本行情，返回 `(代码 -> 序列 的只读映射, 警示语)`。

    样本文件是随代码提交的产物，因此这里**严格校验**：
    结构或数值不合法就直接报错，而不是静默跳过 —— 静默跳过会让
    「数据坏了」表现成「这几天没行情」，非常难排查。
    """
    seed_path = Path(path)

    try:
        raw_text = seed_path.read_text(encoding="utf-8")
    except OSError as error:
        raise QuoteRequestError(f"本地样本行情文件不可读：{seed_path}（{error}）") from error

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise QuoteRequestError(f"本地样本行情文件不是合法 JSON：{error}") from error

    if not isinstance(payload, dict):
        raise QuoteRequestError("本地样本行情文件顶层结构必须是对象")

    raw_stocks = payload.get("stocks")
    if not isinstance(raw_stocks, list) or not raw_stocks:
        raise QuoteRequestError("本地样本行情文件缺少非空的 stocks 列表")

    index: dict[str, _QuoteSeries] = {}
    for item in raw_stocks:
        if not isinstance(item, dict):
            raise QuoteRequestError(f"样本行情条目必须是对象：{item!r}")

        try:
            symbol = str(item["symbol"]).strip()
            exchange = Exchange(str(item["exchange"]))
        except KeyError as error:
            raise QuoteRequestError(f"样本行情条目缺少字段 {error}：{item!r}") from error
        except ValueError as error:
            raise QuoteRequestError(f"样本行情条目交易所非法：{item!r}") from error

        if not symbol:
            raise QuoteRequestError(f"样本行情条目的 symbol 不能为空：{item!r}")

        raw_quotes = item.get("quotes")
        if not isinstance(raw_quotes, list) or not raw_quotes:
            raise QuoteRequestError(f"样本行情 {symbol} 缺少非空的 quotes 列表")

        quotes = tuple(
            _build_quote(symbol, raw, position) for position, raw in enumerate(raw_quotes)
        )

        dates = [quote.trade_date for quote in quotes]
        if dates != sorted(dates):
            raise QuoteRequestError(f"样本行情 {symbol} 的 trade_date 必须按升序排列")
        if len(set(dates)) != len(dates):
            raise QuoteRequestError(f"样本行情 {symbol} 存在重复的 trade_date")

        if symbol in index:
            raise QuoteRequestError(f"样本行情存在重复的 symbol：{symbol}")

        index[symbol] = _QuoteSeries(exchange=exchange, quotes=quotes)

    meta = payload.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    warning = str(meta.get("warning") or _FALLBACK_MESSAGE)

    # 只读映射：数据是进程级缓存的，一旦被调用方原地改动就会污染之后所有请求
    return MappingProxyType(index), warning


def _build_quote(symbol: str, raw: object, position: int) -> DailyQuote:
    """把一条原始记录转成 `DailyQuote`，任何问题都带上位置信息报错。"""
    if not isinstance(raw, dict):
        raise QuoteRequestError(f"样本行情 {symbol} 的第 {position} 条记录必须是对象")

    trade_date = parse_iso_date(raw.get("trade_date"))
    if trade_date is None:
        raise QuoteRequestError(
            f"样本行情 {symbol} 的第 {position} 条记录 trade_date 非法"
            f"（应为 YYYY-MM-DD）：{raw.get('trade_date')!r}"
        )

    values = {
        field: _to_float(raw.get(field), symbol=symbol, field=field)
        for field in _REQUIRED_NUMERIC_FIELDS
    }
    optional = {
        field: _to_optional_float(raw.get(field), symbol=symbol, field=field)
        for field in _OPTIONAL_NUMERIC_FIELDS
    }

    try:
        return DailyQuote(symbol=symbol, trade_date=trade_date, **values, **optional)
    except ValueError as error:
        raise QuoteRequestError(
            f"样本行情 {symbol} 的第 {position} 条记录非法（{trade_date}）：{error}"
        ) from error


class LocalSeedQuoteProvider(QuoteProvider):
    """从本地 JSON 样本文件读取日线行情。"""

    name = LOCAL_QUOTE_PROVIDER_NAME
    is_live = False

    def __init__(self, seed_path: Path | None = None) -> None:
        self._seed_path = seed_path or DEFAULT_QUOTES_PATH
        self._warning = _FALLBACK_MESSAGE

    @property
    def seed_path(self) -> Path:
        return self._seed_path

    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        index, warning = _load(str(self._seed_path))
        self._warning = warning

        code, exchange = _resolve_symbol(symbol)
        series = index.get(code)
        if series is None:
            return []
        if exchange is not None and series.exchange is not exchange:
            # 后缀与样本数据不一致时视为「没有这只标的的行情」，不静默返回另一只的数据
            return []

        selected = [
            quote
            for quote in series.quotes
            if (start_date is None or quote.trade_date >= start_date)
            and (end_date is None or quote.trade_date <= end_date)
        ]
        return apply_days_window(selected, days)

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=self._warning,
        )


def _resolve_symbol(symbol: str) -> tuple[str, Exchange | None]:
    """解析用户输入的代码；无法识别时原样返回，交由查表决定「没有数据」。"""
    resolved = normalize_symbol(symbol)
    if resolved is None:
        return symbol.strip(), None
    return resolved
