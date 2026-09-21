"""`LLMScreeningParser`：用大模型把自然语言翻译成 Screening DSL（Phase 3.1）。

```text
用户自然语言
      ↓
LLMScreeningParser
      ├── system prompt（由字段注册表生成，见 prompt.py）
      ├── LLMTransport    → 模型服务（可换成任何 OpenAI 兼容实现）
      └── 响应解析 / 校验
      ↓
Screening DSL（Condition / ConditionGroup）
      ↓
ScreeningValidator        ← 守门人，模型输出与人类输入走的是同一条校验
      ↓
ParseResult
```

## 边界：模型只做翻译

- 模型**只**产出 Screening DSL，不产出自然语言结论。
- 模型**不**接触 `ScreeningEngine`、不接触股票池、不产生任何股票结果。
- 模型输出的每一条规则都要过 `ScreeningValidator` —— 和用户手写规则
  用完全相同的校验。**不会因为「这是 AI 输出」就放行。**

## 与 mock parser 的关系

两者实现同一个 `ScreeningParser` 接口，由配置 `SCREENING_PARSER` 二选一。
`mock` 的行为在 Phase 3.1 **没有任何变化**：默认值仍是 `mock`，
没配 LLM 的环境照常运行。

## 输出协议

沿用项目既有的 DSL JSON（不另造一套），外面套一层可选的元信息：

```json
{
  "conditions": [ { "field": "roe", "operator": ">=", "value": 15 } ],
  "logic": "AND",
  "assumptions": [ { "phrase": "A股", "applied_as": "market = CN", "note": "..." } ],
  "warnings": [ "..." ]
}
```

无法解析时模型返回 `{"error": {"code": ..., "message": ..., "phrase": ...}}`，
这里会转成对应的 `ParserError` 子类，而不是伪装成「没识别出条件」。

## 模糊表述：宁可报错，不编阈值

用户说「ROE 比较高」时，模型**必须**报 `ambiguous`，不许自行决定按 15 理解。
编一个用户没说的数字，比明确告诉用户「请补充阈值」危险得多 ——
前者会安安静静地筛出一批用户从未要求的股票。

已知的「模糊表述 → 默认阈值」映射只存在于 `MockScreeningParser.PHRASE_MAPPINGS`
（那里每条都带 `requires_confirmation=True`），
**刻意不交给 LLM**：两套阈值体系并存，用户将无法判断自己看到的是哪一套。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from app.screening.domain.rules import (
    ConditionGroup,
    LogicOperator,
    RuleNode,
    iter_conditions,
)
from app.screening.parser.base import (
    ParserAmbiguousError,
    ParserEmptyResponseError,
    ParserError,
    ParseResult,
    ParserInvalidJSONError,
    ParserSchemaError,
    ParserUnparsableError,
    ParserUnsupportedFieldError,
    ParserUnsupportedOperatorError,
    ParserValidationError,
    PhraseInterpretation,
    ScreeningParser,
)
from app.screening.parser.llm_transport import LLMTransport
from app.screening.parser.prompt import build_system_prompt
from app.screening.validator import ScreeningValidator

__all__ = ["LLMScreeningParser", "convert_llm_response_text"]

_NAME = "llm"

#: 响应信封里属于 DSL 的键。其余键（assumptions / warnings）单独读取。
_DSL_KEYS: tuple[str, ...] = ("conditions", "logic", "field", "operator", "value")

#: 响应信封里允许出现的全部键。出现别的键会在 warnings 里点出来 ——
#: 不因此失败（可能是服务商加的字段），但要让协议漂移可见。
_KNOWN_KEYS: frozenset[str] = frozenset(
    {"conditions", "logic", "field", "operator", "value", "assumptions", "warnings", "error"}
)

#: Markdown 代码块围栏。模型很爱把 JSON 包在 ```json 里。
_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)

#: 模型上报的错误码 → 本地异常类型
_MODEL_ERRORS: dict[str, type[ParserError]] = {
    "ambiguous": ParserAmbiguousError,
    "unsupported_field": ParserUnsupportedFieldError,
    "unsupported_operator": ParserUnsupportedOperatorError,
    "unparsable": ParserUnparsableError,
}

#: 校验问题码 → 本地异常类型。命中优先级按本字典的定义顺序判断。
_ISSUE_ERRORS: tuple[tuple[str, type[ParserError]], ...] = (
    ("UNKNOWN_FIELD", ParserUnsupportedFieldError),
    ("UNSUPPORTED_CONDITION", ParserUnsupportedFieldError),
    ("UNKNOWN_OPERATOR", ParserUnsupportedOperatorError),
    ("OPERATOR_NOT_ALLOWED", ParserUnsupportedOperatorError),
)


@dataclass(frozen=True, slots=True)
class _Envelope:
    """模型响应的信封：规则本体 + 元信息。"""

    rule_payload: dict[str, object]
    assumptions: tuple[dict[str, str], ...]
    warnings: tuple[str, ...]


def convert_llm_response_text(text: str, raw: str) -> ParseResult:
    """把模型输出的原始文本转换成 `ParseResult`（公开给测试直接用）。"""
    envelope = _read_envelope(raw)
    return _build_result(text, envelope)


class LLMScreeningParser(ScreeningParser):
    """用大模型解析自然语言筛选条件的解析器。"""

    def __init__(self, transport: LLMTransport) -> None:
        """
        Args:
            transport: 模型服务传输层。测试注入 `MockLLMTransport`，
                生产注入 `OpenAICompatibleTransport`。
        """
        self._transport = transport
        # 提示词只由字段注册表决定，构造时生成一次即可。
        # 每个请求重新生成只会白白拼字符串，也让「提示词里到底有什么」
        # 变成一件难以断言的事。
        self._system_prompt = build_system_prompt()

    @property
    def name(self) -> str:
        return _NAME

    @property
    def system_prompt(self) -> str:
        """当前的 system prompt（只读，便于测试与排查）。"""
        return self._system_prompt

    async def parse(self, text: str) -> ParseResult:
        original = text or ""
        stripped = original.strip()

        if not stripped:
            # 空输入是「没有可解析内容」，不是解析失败 —— 与 mock parser 的
            # 行文保持一致，也省掉一次毫无意义的模型调用。
            return ParseResult(
                text=original,
                rule=None,
                interpretations=(),
                warnings=("输入为空，没有可解析的内容。",),
                parser=_NAME,
            )

        raw = await self._transport.complete(system=self._system_prompt, user=stripped)
        envelope = _read_envelope(raw)
        return _build_result(original, envelope)


# ------------------------------------------------------------------ 响应解析


def _read_envelope(raw: str) -> _Envelope:
    """解析模型输出：提取 JSON → 判错误分支 → 取规则本体与元信息。"""
    payload = _load_payload(raw)

    error = payload.get("error")
    if error is not None:
        # 模型主动报告无法解析 —— 这不是异常，是协议内的正常出口
        raise _error_from_payload(error)

    if "conditions" not in payload and "field" not in payload:
        raise ParserSchemaError(
            "模型返回的 JSON 既没有 conditions 也没有 field，"
            f"无法还原成筛选规则。收到：{_preview(payload)}"
        )

    unknown = sorted(set(payload) - _KNOWN_KEYS)
    warnings = () if not unknown else (f"模型返回了未知字段 {unknown}，已忽略。",)

    return _Envelope(
        rule_payload={key: payload[key] for key in _DSL_KEYS if key in payload},
        assumptions=_read_assumptions(payload.get("assumptions")),
        warnings=warnings + _read_warnings(payload.get("warnings")),
    )


def _load_payload(raw: str) -> dict[str, object]:
    """从模型输出里取出 JSON 对象。

    取两次：先按整段文本解析，失败再退到「第一个 `{` 到最后一个 `}`」。
    后者是为了容忍模型在 JSON 前后加了一句寒暄，而不是放宽 JSON 本身的合法性。

    先试整段是必要的：模型返回一个 JSON 数组（`[{...}, {...}]`）时，
    只做括号截取会得到 `{...}, {...}` 这种半截内容，
    报出来的「不是合法 JSON」会把「结构用错了」误报成「语法坏了」。
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ParserEmptyResponseError("模型返回了空内容，无法解析出筛选条件。")

    text = raw.strip()

    fence = _FENCE.search(text)
    if fence:
        # 模型经常无视「不要用 markdown 代码块」的指示，这里顺手剥掉
        text = fence.group(1).strip()

    candidates = [text]
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start and (sliced := text[start : end + 1]) != text:
        candidates.append(sliced)

    failure: ValueError | None = None
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except ValueError as error:
            failure = failure or error
            continue

        if not isinstance(payload, dict):
            raise ParserSchemaError(
                f"模型返回的 JSON 顶层必须是对象，实际为 {type(payload).__name__}。"
            )

        if not payload:
            raise ParserSchemaError("模型返回了一个空的 JSON 对象。")

        return payload

    raise ParserInvalidJSONError(f"模型返回的内容不是合法 JSON：{failure}。收到：{_preview(text)}")


def _error_from_payload(error: object) -> ParserError:
    """把模型上报的 `error` 转成本地异常。"""
    if not isinstance(error, dict):
        raise ParserSchemaError(f"模型返回的 error 必须是对象，实际为 {type(error).__name__}。")

    code = error.get("code")
    normalized = code.strip().lower() if isinstance(code, str) else ""
    message = error.get("message")
    detail = message.strip() if isinstance(message, str) and message.strip() else ""

    phrase = error.get("phrase")
    if isinstance(phrase, str) and phrase.strip():
        suffix = f"（原话片段：{phrase.strip()}）"
        detail = f"{detail}{suffix}" if detail else f"无法解析原话片段：{phrase.strip()}"

    error_type = _MODEL_ERRORS.get(normalized)
    if error_type is None:
        raise ParserSchemaError(
            f"模型返回了无法识别的错误码 {code!r}（只允许 "
            f"{sorted(_MODEL_ERRORS)}）：{detail or '未提供说明'}"
        )

    return error_type(detail or "模型无法把这段话转换成筛选条件。")


def _read_assumptions(raw: object) -> tuple[dict[str, str], ...]:
    """读取模型上报的「默认假设」。

    这些条目会在响应里标成 `requires_confirmation=True` —— 和 mock parser 的
    模糊表述走同一套确认机制，前端不需要为 LLM 单独做一套。
    """
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ParserSchemaError(f"assumptions 必须是数组，实际为 {type(raw).__name__}。")

    items: list[dict[str, str]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ParserSchemaError(f"assumptions[{index}] 必须是对象。")

        phrase = item.get("phrase")
        if not isinstance(phrase, str) or not phrase.strip():
            # phrase 是必须的：没有它就无法向用户指出「是哪句话被这样理解了」
            raise ParserSchemaError(f"assumptions[{index}] 缺少非空的 phrase。")

        applied_as = item.get("applied_as")
        note = item.get("note")

        items.append(
            {
                "phrase": phrase.strip(),
                # applied_as 缺失时退回 phrase：不该因为一条元信息不完整
                # 就让整个解析结果作废。
                "applied_as": (
                    applied_as.strip()
                    if isinstance(applied_as, str) and applied_as.strip()
                    else phrase.strip()
                ),
                "note": note.strip() if isinstance(note, str) else "",
            }
        )

    return tuple(items)


def _read_warnings(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ParserSchemaError(f"warnings 必须是数组，实际为 {type(raw).__name__}。")

    return tuple(str(item).strip() for item in raw if str(item).strip())


# ------------------------------------------------------------------ DSL 转换


def _build_result(text: str, envelope: _Envelope) -> ParseResult:
    """把信封里的规则本体交给既有校验器，并组装 `ParseResult`。"""
    report, node = ScreeningValidator().inspect(envelope.rule_payload)

    if not report.valid or node is None:
        raise _error_from_issues(report.errors)

    rule = _as_group(node)
    interpretations = _literal_interpretations(rule) + _assumption_interpretations(
        envelope.assumptions
    )

    return ParseResult(
        text=text,
        rule=rule,
        interpretations=interpretations,
        warnings=envelope.warnings,
        parser=_NAME,
    )


def _as_group(node: RuleNode) -> ConditionGroup:
    """统一成逻辑组。

    `ParseResult.rule` 的契约是 `ConditionGroup`，而 DSL 允许顶层直接写一个
    裸条件（`{"field": ..., "operator": ...}`）。模型偶尔会这样输出，
    这里补一层 AND 包起来，前端就不必处理两种形状。
    """
    if isinstance(node, ConditionGroup):
        return node
    return ConditionGroup(
        logic=LogicOperator.AND,
        conditions=(node,),
        path="",
    )


def _literal_interpretations(rule: ConditionGroup) -> tuple[PhraseInterpretation, ...]:
    """为每条叶子条件生成一条 `literal` 解释。

    模型没有回传「原话片段」，所以 `phrase` 直接用条件本身的可读描述 ——
    用途是让用户看到「系统实际理解成了什么」，而不是做原文溯源。
    """
    return tuple(
        PhraseInterpretation(
            phrase=condition.label,
            applied_as=condition.label,
            note="由模型从原话中直接提取，未做数值假设。",
            kind="literal",
            requires_confirmation=False,
        )
        for condition in iter_conditions(rule)
    )


def _assumption_interpretations(
    assumptions: tuple[dict[str, str], ...],
) -> tuple[PhraseInterpretation, ...]:
    return tuple(
        PhraseInterpretation(
            phrase=item["phrase"],
            applied_as=item["applied_as"],
            note=item["note"],
            kind="assumption",
            requires_confirmation=True,
        )
        for item in assumptions
    )


def _error_from_issues(issues: tuple[object, ...]) -> ParserError:
    """把校验器的问题列表转成对外的解析错误。

    按 `_ISSUE_ERRORS` 的优先级挑选异常类型：一条规则里同时有未知字段和
    非法取值时，「字段不存在」是用户更需要知道的那件事。
    """
    codes = [getattr(issue, "code", "") for issue in issues]

    error_type: type[ParserError] = ParserValidationError
    for code, candidate in _ISSUE_ERRORS:
        if code in codes:
            error_type = candidate
            break

    details = "；".join(
        f"{getattr(issue, 'message', '')}（位置 {getattr(issue, 'path', '') or '根节点'}）"
        for issue in issues[:3]
    )
    return error_type(f"模型返回的规则未通过校验：{details}")


def _preview(payload: object, limit: int = 200) -> str:
    """截断预览，避免把整段模型输出塞进错误信息。"""
    text = payload if isinstance(payload, str) else repr(payload)
    text = text.replace("\n", " ").strip()
    return text if len(text) <= limit else f"{text[:limit]}…"
