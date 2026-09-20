"""技术指标计算层（Phase 2B-2A）。

```text
DailyQuote[]  →  compute_technical_metrics  →  TechnicalMetrics
```

设计约束：

- **纯计算、完全确定**：不联网、不读配置、不调用大模型、不做主观判断。
- **不接入筛选引擎**：本阶段的产物不会影响 `/screening/run` 的任何行为。
- **不新增 API**：这一层目前只通过单元测试与后续阶段使用。
- **不复权**：`price_basis` 固定为 `raw`，复权是后续独立阶段的事。
"""

from app.indicators.models import (
    IndicatorInputError,
    MacdSignal,
    PriceBasis,
    TechnicalMetrics,
    TrendState,
)
from app.indicators.series import (
    detect_macd_signals,
    difference_series,
    exponential_moving_average,
    last_defined,
    macd_histogram_series,
    simple_moving_average,
    trend_of,
    wilder_rsi,
)
from app.indicators.technical import (
    MA20_PERIOD,
    MA60_PERIOD,
    MACD_FAST_PERIOD,
    MACD_READY_BARS,
    MACD_SIGNAL_BARS,
    MACD_SIGNAL_PERIOD,
    MACD_SLOW_PERIOD,
    RSI_PERIOD,
    VOLUME_MA_PERIOD,
    compute_technical_metrics,
    prepare_quotes,
)

__all__ = [
    "MACD_FAST_PERIOD",
    "MACD_READY_BARS",
    "MACD_SIGNAL_BARS",
    "MACD_SIGNAL_PERIOD",
    "MACD_SLOW_PERIOD",
    "MA20_PERIOD",
    "MA60_PERIOD",
    "RSI_PERIOD",
    "VOLUME_MA_PERIOD",
    "IndicatorInputError",
    "MacdSignal",
    "PriceBasis",
    "TechnicalMetrics",
    "TrendState",
    "compute_technical_metrics",
    "detect_macd_signals",
    "difference_series",
    "exponential_moving_average",
    "last_defined",
    "macd_histogram_series",
    "prepare_quotes",
    "simple_moving_average",
    "trend_of",
    "wilder_rsi",
]
