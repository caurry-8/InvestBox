"""单股研究（Phase 4.1）。

把已有的四类数据（股票基础信息 / 日线行情 / 财务 / 估值）与
`app.indicators` 算出的技术指标装配成一份可直接渲染的单股研究结果。

```text
GET /stocks/{symbol}/research
        ↓
app.research.service.collect_research
        ↓
StockResearch（含逐域 data_status）
```

设计约束：

- **只装配，不新增计算**：指标算法唯一来源是 `app.indicators`，
  财务 / 估值分别走各自的 Provider。
- **局部不可用不影响整体**：某一域拿不到数据只在 `data_status` 里标注该域，
  数值保持 `None`，不让整个接口变成 503。
- **缺失绝不用 `0` 顶替**。
- 不做评分、不做排名、不做预测、不给任何买卖建议。
"""

from app.research.models import (
    DataStatusReport,
    DomainKey,
    DomainReport,
    DomainStatus,
    OverallStatus,
    QuoteSeries,
    StockResearch,
    summarize_overall,
)
from app.research.service import DOMAIN_LABELS, collect_research

__all__ = [
    "DOMAIN_LABELS",
    "DataStatusReport",
    "DomainKey",
    "DomainReport",
    "DomainStatus",
    "OverallStatus",
    "QuoteSeries",
    "StockResearch",
    "collect_research",
    "summarize_overall",
]
