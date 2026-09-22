"""当日行情指标领域模型。

职责边界（刻意收得很窄）：

- **只承载数据源在某个交易日直接给出的行情指标**（涨跌幅 / 换手率 / 量比）。
- **不做任何计算**：三个值都来自数据源给出的原始字段
  （Tushare `daily.pct_chg` / `daily_basic.turnover_rate` / `daily_basic.volume_ratio`）。
  换手率需要流通股本口径、量比需要数据源自己的历史成交量窗口，
  自行用「成交量 ÷ 某个猜测的股本」凑一个值出来就是伪造。
- **不做多日衍生**：没有 5 日涨跌幅、没有区间涨跌幅、没有平均换手率。
  本模块定义的就是**最近一个可用交易日**的单日指标。

## 与其它领域模型的关系

| 模型 | 时间颗粒 | 内容 | 数据来源 |
| --- | --- | --- | --- |
| `DailyQuote` | 每个交易日 | 开高低收 / 成交量额 / 前收 | `daily`（行情） |
| `TechnicalMetrics` | 最新交易日 | MA / MACD / RSI（由行情算出） | `app.indicators` |
| `FinancialMetrics` | 每个报告期 | 营收 / 利润 / ROE | `income` / `fina_indicator` / `cashflow` |
| `ValuationMetrics` | 每个交易日 | PE / PB / 股息率 / 市值 | `daily_basic` |
| **`MarketMetrics`** | 每个交易日 | **涨跌幅 / 换手率 / 量比** | `daily` + `daily_basic` |

刻意**不并进 `DailyQuote`**：那会让「每一根 K 线」都带上两个只对最新一天
有意义的接口数据，读取历史序列时凭空多出两种「这一天的换手率是空的」状态。
也刻意**不并进 `TechnicalMetrics`**：技术指标是算出来的，这三个是数据源
直接给出的，两者的缺失原因与更新频率都不同。

## 单位

| 字段 | 单位 | 说明 |
| --- | --- | --- |
| `change_pct` | % | 相对前一交易日的涨跌幅，例如 `3.2` 表示 +3.2% |
| `turnover_rate` | % | 换手率，例如 `5.1` 表示 5.1% |
| `volume_ratio` | 无 | 量比，1.5 表示当日成交量是近期均量的 1.5 倍 |

## 缺失语义

三个字段都允许 `None`：「数据源这一路没有给」就保持缺失，
**绝不用 0 顶替**。`change_pct = 0`（平盘）与 `change_pct = 缺失` 是两件
完全不同的事，`volume_ratio < 1` 这类规则下两者会得出相反结论。

NaN / Infinity / 字符串 / 哨兵值一律构造失败 —— 它们会让所有数值比较
静默变成 False，把整池的行情条件悄悄废掉。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from app.domain.valuation import is_finite_number

__all__ = [
    "MARKET_FIELDS",
    "MarketMetrics",
]


#: 本阶段实现的全部当日行情指标（顺序即展示顺序）。
#: 新增字段时同步 `app/screening/market_adapter.py` 的映射表与本文档。
MARKET_FIELDS: tuple[str, ...] = (
    "change_pct",
    "turnover_rate",
    "volume_ratio",
)


@dataclass(frozen=True, slots=True)
class MarketMetrics:
    """某只股票**某个交易日**的当日行情指标。

    `trade_date` 是这三个数字共同描述的那个交易日。它是单个值而不是每个字段
    各带一个：**三个指标必须来自同一个交易日**，否则「涨跌幅 3% 且换手率 8%」
    这样的条件会把两天的数据拼在一起比较。数据源给出的日期不一致时，
    取较新的那个日期，并对不在该日期的字段保持 `None`（见 Tushare Provider）。
    """

    symbol: str
    #: 三个指标共同对应的交易日；数据源未给出时为 None，不猜测。
    trade_date: date | None

    #: 涨跌幅（%）。数据源未提供且无法由收盘 / 前收盘推得时为 None。
    change_pct: float | None = None
    #: 换手率（%）。数据源未提供时为 None（本地用成交量凑出来的值不算）。
    turnover_rate: float | None = None
    #: 量比（无单位）。数据源未提供时为 None。
    volume_ratio: float | None = None

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("行情指标记录的 symbol 不能为空")

        if self.trade_date is not None and (
            isinstance(self.trade_date, datetime) or not isinstance(self.trade_date, date)
        ):
            raise ValueError(f"{self.symbol} 的 trade_date 必须是日期，当前为 {self.trade_date!r}")

        for name in MARKET_FIELDS:
            value = getattr(self, name)
            if value is None:
                continue
            if not is_finite_number(value):
                raise ValueError(
                    f"{self.symbol} 的行情指标 {name} 必须是有限数值或 None，当前为 {value!r}"
                )

    def available_fields(self) -> frozenset[str]:
        """本条记录里确实有值的字段。"""
        return frozenset(name for name in MARKET_FIELDS if getattr(self, name) is not None)

    @property
    def is_empty(self) -> bool:
        """三个字段一个都没有 —— 等价于「没有行情指标数据」。"""
        return not self.available_fields()

    def to_dict(self) -> dict[str, object]:
        """转成对外结构（snake_case；日期用 ISO 8601）。"""
        payload: dict[str, object] = {
            "symbol": self.symbol,
            "trade_date": self.trade_date.isoformat() if self.trade_date else None,
        }
        payload.update({name: getattr(self, name) for name in MARKET_FIELDS})
        return payload
