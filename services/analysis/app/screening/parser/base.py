"""ScreeningParser：自然语言 → 结构化筛选规则。

Phase 2A 刻意**不绑定任何具体大模型**，只固定一条流水线：

```text
自然语言 → Parser → 结构化规则 → 解释 / 确认 → 确定性筛选
```

Parser 的职责边界（这也是整个项目「AI 负责理解、程序负责计算」的落点）：

- 只负责**把话翻译成规则**，绝不判断任何股票是否符合条件。
- 遇到模糊表述（「较高」「稳定」「合理」）时，必须给出 `assumption` 级解释，
  说明「当前按什么阈值理解」，交给用户确认或修改，
  **不允许悄悄替用户拍板**。

真实 LLM（DeepSeek / OpenAI 等）的接入属于后续阶段，
届时只需新增一个 `ScreeningParser` 实现，上层链路无需改动。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.screening.domain.rules import ConditionGroup

__all__ = ["ParseResult", "ParserUnavailableError", "PhraseInterpretation", "ScreeningParser"]


class ParserUnavailableError(RuntimeError):
    """解析器不可用（例如未来的真实 LLM 未配置凭据）。"""


@dataclass(frozen=True, slots=True)
class PhraseInterpretation:
    """一条「自然语言片段 → 结构化条件」的解释，用于和用户确认。"""

    #: 用户原话里的片段
    phrase: str
    #: 实际转换成的条件（人类可读）
    applied_as: str
    #: 为什么这样理解
    note: str
    #: `literal` = 原话本身就明确；`assumption` = 这是我们替用户做的默认假设
    kind: str
    #: 是否需要用户确认（`assumption` 一律为 True）
    requires_confirmation: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "phrase": self.phrase,
            "applied_as": self.applied_as,
            "note": self.note,
            "kind": self.kind,
            "requires_confirmation": self.requires_confirmation,
        }


@dataclass(frozen=True, slots=True)
class ParseResult:
    """解析结果。"""

    text: str
    rule: ConditionGroup | None
    interpretations: tuple[PhraseInterpretation, ...]
    warnings: tuple[str, ...]
    #: 解析器标识，便于区分 mock 与未来的真实 LLM
    parser: str = "unknown"

    @property
    def recognized(self) -> bool:
        """是否至少识别出一条条件。"""
        return self.rule is not None and bool(self.rule.conditions)

    @property
    def needs_confirmation(self) -> bool:
        """是否存在需要用户确认的默认假设。"""
        return any(item.requires_confirmation for item in self.interpretations)

    def to_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "parser": self.parser,
            "recognized": self.recognized,
            "needs_confirmation": self.needs_confirmation,
            "rule": self.rule.to_dict() if self.rule is not None else None,
            "interpretations": [item.to_dict() for item in self.interpretations],
            "warnings": list(self.warnings),
        }


class ScreeningParser(ABC):
    """自然语言解析器接口。"""

    @property
    @abstractmethod
    def name(self) -> str:
        """解析器标识。"""

    @abstractmethod
    async def parse(self, text: str) -> ParseResult:
        """把一段自然语言解析成结构化规则。

        实现方不应抛异常；无法识别的内容应通过 `warnings` 说明。
        只有环境级问题（例如缺少凭据）才抛 `ParserUnavailableError`。
        """
