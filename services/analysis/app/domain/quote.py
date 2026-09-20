"""日线行情领域模型。

职责边界（Phase 2B-1 刻意收得很窄）：

- **只承载数据源给出的原始行情**：开高低收、成交量、成交额、前收盘。
- **不做任何技术指标计算**：MA / MACD / RSI / KDJ / 趋势判断都不在这里，
  它们属于后续阶段的独立计算层。这里出现一个指标字段就是越界。
- **不做复权**：拿到的就是数据源返回的价格本身。复权口径属于数据层之外的决策，
  提前在这里"帮忙"处理会让后续无法区分原始价与复权价。

行情与股票静态信息（`app.domain.stock.Stock`）是两个独立的模型，
不要把行情字段塞进 `Stock`。

单位约定（与 Tushare `daily` 接口保持一致，不做换算，避免静默改变量纲）：

| 字段 | 单位 |
| --- | --- |
| `open` / `high` / `low` / `close` / `pre_close` | 元 |
| `volume` | 手 |
| `amount` | 千元 |
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

__all__ = [
    "DailyQuote",
    "parse_compact_date",
    "parse_iso_date",
]

#: ISO 日期（2026-09-18）的长度，用来快速排除明显不合法的输入
_ISO_DATE_LENGTH = 10


def parse_iso_date(value: object) -> date | None:
    """解析 `YYYY-MM-DD`；无法解析返回 None，不抛异常。

    本地样本数据使用这种写法（与对外 API 的输出格式一致）。
    """
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None

    text = value.strip()
    if len(text) != _ISO_DATE_LENGTH:
        return None

    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_compact_date(value: object) -> date | None:
    """解析 Tushare 的紧凑日期写法 `YYYYMMDD`；无法解析返回 None，不抛异常。"""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None

    text = value.strip()
    if len(text) != 8 or not text.isdigit():
        return None

    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class DailyQuote:
    """某只股票在某个交易日的日线行情。

    构造时即校验价格内部一致性：数据源返回的异常 K 线（例如
    `close` 落在 `[low, high]` 之外）不会被静默接受，
    调用方必须显式处理，避免脏数据进入后续计算。
    """

    symbol: str
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    #: 成交量（手）
    volume: float
    #: 成交额（千元）。数据源未提供时为 None，不编造。
    amount: float | None = None
    #: 前收盘价（元）。数据源未提供时为 None，不编造。
    pre_close: float | None = None

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("行情记录的 symbol 不能为空")

        if self.volume < 0:
            raise ValueError(f"{self.symbol} 的成交量不能为负：{self.volume}")

        if self.high <= 0:
            raise ValueError(f"{self.symbol} 的最高价必须大于 0：{self.high}")

        if self.low > self.high:
            raise ValueError(f"{self.symbol} 的最低价 {self.low} 不能高于最高价 {self.high}")

        for name, value in (("开盘价", self.open), ("收盘价", self.close)):
            if not self.low <= value <= self.high:
                raise ValueError(
                    f"{self.symbol} 的{name} {value} 不在 [{self.low}, {self.high}] 区间内"
                )

    def to_dict(self) -> dict[str, object]:
        """转成对外返回的结构（snake_case；日期用 ISO 8601）。"""
        return {
            "symbol": self.symbol,
            "trade_date": self.trade_date.isoformat(),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "amount": self.amount,
            "pre_close": self.pre_close,
        }
