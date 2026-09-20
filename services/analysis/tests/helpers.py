"""测试辅助函数。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any, TypeVar

from app.datasource.base import StockProvider
from app.datasource.enrich import enrich_stocks
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.repository import StockRepository

T = TypeVar("T")

#: 用于表示「这个条件不应该带 value」
MISSING = object()

#: 技术指标单元测试用的行情 fixture（人工构造，不是真实行情）
TECHNICAL_FIXTURE_PATH = Path(__file__).parent / "fixtures" / "technical_quotes.json"

#: 合成序列的默认起点
DEFAULT_START = date(2026, 1, 5)


def run_async(coroutine: Coroutine[Any, Any, T]) -> T:
    """在同步测试中执行协程，避免引入异步测试插件。"""
    return asyncio.run(coroutine)


def load_stocks(provider: StockProvider) -> list[Stock]:
    """同步拉取并补全某个数据源的股票列表。"""
    return enrich_stocks(run_async(provider.fetch_stocks()))


def load_repository(repository: StockRepository) -> StockRepository:
    """同步执行仓库装载。"""
    run_async(repository.load())
    return repository


# ------------------------------------------------------------------ 筛选 DSL


def cond(field: str, operator: str, value: object = MISSING) -> dict[str, object]:
    """构造一个叶子条件；不传 value 时不会带上 value 键。"""
    node: dict[str, object] = {"field": field, "operator": operator}
    if value is not MISSING:
        node["value"] = value
    return node


def group(*children: dict[str, object], logic: str = "and") -> dict[str, object]:
    """构造一个逻辑组。"""
    return {"logic": logic, "conditions": list(children)}


def field_ref(name: str) -> dict[str, str]:
    """构造字段引用取值，表示「与另一个字段的值比较」，例如 MA20 > MA60。"""
    return {"field_ref": name}


def rule(*children: dict[str, object], logic: str = "and") -> dict[str, object]:
    """构造顶层规则（顶层 logic 可省略，这里显式写出便于阅读）。"""
    return group(*children, logic=logic)


# ------------------------------------------------------------------ 技术指标


def load_technical_fixture() -> list[DailyQuote]:
    """读取技术指标 fixture（1 只股票 × 100 个交易日，人工构造）。"""
    payload = json.loads(TECHNICAL_FIXTURE_PATH.read_text(encoding="utf-8"))
    symbol = str(payload["symbol"])

    return [
        DailyQuote(
            symbol=symbol,
            trade_date=date.fromisoformat(row["trade_date"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
        for row in payload["quotes"]
    ]


def make_quotes(
    closes: Sequence[float],
    *,
    volumes: Sequence[float] | None = None,
    symbol: str = "600519",
    start: date = DEFAULT_START,
) -> list[DailyQuote]:
    """用收盘价序列构造 K 线，便于把数学断言写清楚。

    构造时令 `open = high = low = close`：天然满足
    `high >= max(open, close)` 与 `low <= min(open, close)`，
    测试的注意力就能集中在指标计算本身。
    """
    if volumes is not None and len(volumes) != len(closes):
        raise ValueError("volumes 与 closes 长度必须一致")

    return [
        DailyQuote(
            symbol=symbol,
            trade_date=start + timedelta(days=index),
            open=close,
            high=close,
            low=close,
            close=close,
            volume=volumes[index] if volumes is not None else 1000.0,
        )
        for index, close in enumerate(closes)
    ]


def zigzag_closes(
    count: int,
    *,
    base: float = 100.0,
    step: float = 1.5,
    down_step: float = 1.3,
    cycle: int = 20,
) -> list[float]:
    """构造「半周期上涨 / 半周期下跌」的确定性锯齿收盘价序列。

    需要 MACD 反复穿越时用它：单调序列会让 DIF 与 DEA 收敛成常量，
    金叉死叉永远不出现。
    """
    closes: list[float] = []
    previous = base
    for index in range(count):
        delta = step if index % cycle < cycle // 2 else -down_step
        previous = round(previous + delta, 2)
        closes.append(previous)
    return closes


def broken_quote(
    *,
    symbol: str = "600519",
    trade_date: date | None = None,
    open_: float = 10.0,
    high: float = 11.0,
    low: float = 9.0,
    close: float = 10.0,
    volume: float = 100.0,
) -> DailyQuote:
    """构造一个**绕过 `DailyQuote` 自身校验**的行情对象。

    用于验证下游（技术指标层）的防御性校验：正常构造 `DailyQuote` 时
    不可能出现 `close <= 0` 这类数据，但指标层不该假设上游一定没被绕过。
    """
    quote = DailyQuote.__new__(DailyQuote)
    values = {
        "symbol": symbol,
        "trade_date": DEFAULT_START if trade_date is None else trade_date,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "amount": None,
        "pre_close": None,
    }
    for name, value in values.items():
        object.__setattr__(quote, name, value)
    return quote
