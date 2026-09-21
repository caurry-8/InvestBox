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

Phase 3.1 起新增 `LLMScreeningParser`（`app/screening/parser/llm.py`），
但**接口与流水线没有任何变化**：LLM 只负责产出 Screening DSL，
后面的校验、执行仍然完全由确定性代码负责。

## 错误分层

解析失败的原因分两类，必须能被调用方区分 —— 否则「模型挂了」会被误读成
「你的话没法解析」，用户会一直改措辞而不知道真正的问题在服务端：

- **环境 / 依赖**（`ParserUnavailableError`）：解析器本身不工作 ——
  缺凭据、上游请求失败、超时。典型错误码：`LLM_NOT_CONFIGURED`、
  `LLM_REQUEST_FAILED`、`LLM_TIMEOUT`。
- **输出不可用**（`ParserOutputError`）：上游有响应，但内容无法变成合法规则。
  典型错误码：`LLM_EMPTY_RESPONSE`、`LLM_INVALID_JSON`、`LLM_INVALID_SCHEMA`、
  `UNSUPPORTED_FIELD`、`UNSUPPORTED_OPERATOR`、`PARSER_AMBIGUOUS`、
  `VALIDATOR_ERROR`。

两者都带 `status_code`：环境类是 503（过一会儿重试可能就好了），
输出类是 422（重试同样的输入不会变好，需要用户改说法或改模型）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.screening.domain.rules import ConditionGroup

__all__ = [
    "ParseResult",
    "ParserAmbiguousError",
    "ParserConfigError",
    "ParserEmptyResponseError",
    "ParserError",
    "ParserInvalidJSONError",
    "ParserOutputError",
    "ParserRequestError",
    "ParserSchemaError",
    "ParserTimeoutError",
    "ParserUnavailableError",
    "ParserUnparsableError",
    "ParserUnsupportedFieldError",
    "ParserUnsupportedOperatorError",
    "ParserValidationError",
    "PhraseInterpretation",
    "ScreeningParser",
]


class ParserError(RuntimeError):
    """解析器异常基类。

    路由层按 `status_code` + `code` 转成统一的错误响应，
    因此每个子类都必须给出这两个取值。
    """

    #: 对外返回的错误码
    code: str = "PARSER_ERROR"
    #: 对外返回的 HTTP 状态码
    status_code: int = 502


class ParserUnavailableError(ParserError):
    """解析器不可用：配置缺失、上游请求失败或超时。

    这类问题是**服务端 / 外部依赖**的问题，与用户说了什么无关。
    """

    code = "PARSER_UNAVAILABLE"
    status_code = 503


class ParserConfigError(ParserUnavailableError):
    """解析器缺少必要配置，例如选了 llm 模式却没有提供 API Key。"""

    code = "LLM_NOT_CONFIGURED"


class ParserRequestError(ParserUnavailableError):
    """请求模型服务失败：网络、限流、返回结构异常。"""

    code = "LLM_REQUEST_FAILED"


class ParserTimeoutError(ParserUnavailableError):
    """请求模型服务超时。"""

    code = "LLM_TIMEOUT"


class ParserOutputError(ParserError):
    """模型有响应，但输出无法变成合法规则。

    这类失败**不应该被静默吞掉**：它意味着用户这次拿不到结果，
    必须让调用方知道原因。status 用 422（请求本身没毛病，是内容不合规）。
    """

    code = "PARSER_OUTPUT_INVALID"
    status_code = 422


class ParserEmptyResponseError(ParserOutputError):
    """模型返回了空内容。"""

    code = "LLM_EMPTY_RESPONSE"


class ParserInvalidJSONError(ParserOutputError):
    """模型返回的内容不是合法 JSON。"""

    code = "LLM_INVALID_JSON"


class ParserSchemaError(ParserOutputError):
    """模型返回的 JSON 结构不符合约定（缺字段、类型不对）。"""

    code = "LLM_INVALID_SCHEMA"


class ParserUnparsableError(ParserOutputError):
    """模型明确表示：这段话没法变成筛选条件。

    与 `ParserSchemaError` 的区别：这里模型的**协议层输出是合法的**，
    它只是在业务上判定「这段话不是可以筛选的条件」（例如闲聊、
    「帮我找只好股票」这类没有可执行条件的请求）。
    """

    code = "LLM_UNPARSABLE"


class ParserAmbiguousError(ParserOutputError):
    """自然语言表述模糊，且**没有**给出可提取的具体数值。

    刻意不做「高 ROE = ROE > 15」这种自行编造阈值的映射：
    编一个用户没说的数字，比明确告诉用户「我理解不了」危险得多。
    """

    code = "PARSER_AMBIGUOUS"


class ParserUnsupportedFieldError(ParserOutputError):
    """自然语言里的概念在当前字段注册表里没有对应字段。"""

    code = "UNSUPPORTED_FIELD"


class ParserUnsupportedOperatorError(ParserOutputError):
    """解析出的比较符不存在，或不能用在对应字段上。"""

    code = "UNSUPPORTED_OPERATOR"


class ParserValidationError(ParserOutputError):
    """结构合法但没通过既有的 `ScreeningValidator`。"""

    code = "VALIDATOR_ERROR"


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

        返回 `ParseResult` 表示「解析动作本身完成了」：
        识别到条件就放进 `rule`，没识别到就用 `warnings` 说明
        （`mock` 解析器全程走这条路，行为在 Phase 3.1 未变）。

        无法完成解析时抛出 `ParserError` 的子类，由路由层按
        `status_code` + `code` 转成统一错误响应。**不要**吞掉异常再返回一个
        `recognized=False` 的结果 —— 那会把「模型挂了」伪装成「你没说清楚」。
        """
