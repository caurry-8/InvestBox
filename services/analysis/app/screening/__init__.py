"""InvestBox 确定性筛选引擎。

核心分工（Phase 2A 的第一原则）：

- **AI 负责理解**：把自然语言变成结构化规则（`parser/`）。
- **程序负责计算**：结构化规则 → 候选股票（`engine.py`）。

LLM 永远不参与「某只股票是否进入结果」的判断。
"""

from app.screening.engine import ScreeningEngine
from app.screening.validator import ScreeningValidator

__all__ = ["ScreeningEngine", "ScreeningValidator"]
