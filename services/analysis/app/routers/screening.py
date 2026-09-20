"""筛选相关接口。

```text
GET  /screening/fields     字段与 operator 注册表
POST /screening/validate   只校验规则，不执行；永不因「规则不合法」而报错
POST /screening/run        校验通过后执行确定性筛选
POST /screening/parse      自然语言 → 结构化规则（Phase 2A 使用 mock parser）
```

设计要点：

- **validate 永远返回 200**（除非请求体本身不是对象），
  用 `valid` 字段表达结果 —— 这是一个「查询」，不是「命令」。
- **run 在规则不合法时返回 400**，`details.errors` 里带上完整的问题列表。
- 筛选数据来自服务端的模拟股票池，调用方无法注入自己的数据，
  避免绕过数据来源标注。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request

from app.errors import ApiError
from app.screening import codes
from app.screening.domain.fields import list_fields
from app.screening.domain.operators import OPERATOR_LABELS, Operator
from app.screening.engine import ScreeningEngine
from app.screening.models import DataSourceDescriptor, ScreeningResult
from app.screening.parser.base import ParserUnavailableError, ScreeningParser
from app.screening.universe import MockUniverseError, load_mock_universe
from app.screening.validator import ScreeningValidator

router = APIRouter(prefix="/screening", tags=["screening"])

validator = ScreeningValidator()

#: Phase 2A 只提供这一套股票池
SUPPORTED_UNIVERSES = ("mock",)
DEFAULT_UNIVERSE = "mock"

MAX_RUN_LIMIT = 200


def get_screening_parser(request: Request) -> ScreeningParser:
    """取出解析器实例（由 lifespan 装配，便于替换成真实 LLM 实现）。"""
    parser = getattr(request.app.state, "screening_parser", None)
    if not isinstance(parser, ScreeningParser):
        raise RuntimeError("筛选解析器尚未初始化，请检查应用 lifespan 是否执行。")
    return parser


ParserDep = Annotated[ScreeningParser, Depends(get_screening_parser)]


@router.get("/fields", summary="筛选字段与 operator 注册表")
async def list_screening_fields() -> dict[str, object]:
    """返回全部字段定义，供前端渲染条件编辑器和提示可用取值。

    同时返回当前股票池的数据来源说明 —— 让前端在**用户动手筛选之前**
    就能看到「这是模拟数据」，而不是等执行完才告知。
    """
    fields = [field.to_dict() for field in list_fields()]

    operators = [
        {
            "operator": operator.value,
            "label": OPERATOR_LABELS[operator],
        }
        for operator in sorted(Operator, key=lambda item: item.value)
    ]

    # 可执行的 kind 从字段注册表推出来，不再硬编码 ——
    # 硬编码的值会在技术指标接入后变成一句谎话。
    executable_kinds = sorted({field.kind.value for field in list_fields() if field.executable})
    unimplemented = "、".join(field.label for field in list_fields() if not field.executable)

    try:
        _, data_source = load_mock_universe()
        source_payload = data_source.to_dict()
    except MockUniverseError as error:
        source_payload = DataSourceDescriptor(
            kind="unavailable",
            provider="mock-metrics",
            is_live=False,
            message=f"筛选数据当前不可用：{error}",
        ).to_dict()

    return {
        "fields": fields,
        "operators": operators,
        "executable_kinds": executable_kinds,
        "data_source": source_payload,
        "note": (
            "字段能否执行以 executable 为准，executable_kinds 列出当前可执行的 kind；"
            f"当前不可执行的字段：{unimplemented}（校验时返回 UNSUPPORTED_CONDITION）。"
            "注意：当前股票池只提供财务 / 估值模拟指标，没有技术指标数据，"
            "因此技术字段虽然可执行，但在 /screening/run 上会全部判定为不满足"
            "（actual 为 null）—— 技术条件需要行情算出的指标作为输入。"
        ),
    }


@router.post("/validate", summary="校验筛选规则")
async def validate_screening_rule(
    payload: Annotated[dict[str, object] | None, Body()] = None,
) -> dict[str, object]:
    """校验规则并返回规范化结果。

    无论规则是否合法都返回 200，由 `valid` 字段表达结论。
    """
    report = validator.validate(payload if payload is not None else {})
    return report.to_dict()


@router.post("/run", summary="执行筛选")
async def run_screening(
    payload: Annotated[dict[str, object] | None, Body()] = None,
) -> dict[str, object]:
    """在服务端股票池上执行筛选。"""
    body: dict[str, object] = payload if isinstance(payload, dict) else {}

    universe = body.get("universe") or DEFAULT_UNIVERSE
    if not isinstance(universe, str) or universe not in SUPPORTED_UNIVERSES:
        raise ApiError(
            400,
            codes.CODE_UNSUPPORTED_UNIVERSE,
            f"不支持的股票池 {universe!r}，当前仅支持：{list(SUPPORTED_UNIVERSES)}。",
        )

    limit = _parse_limit(body.get("limit"))
    if limit == "invalid":
        raise ApiError(
            400,
            codes.CODE_VALIDATION_ERROR,
            f"limit 必须是 1-{MAX_RUN_LIMIT} 之间的整数。",
        )

    report, rule = validator.inspect(body)
    if not report.valid or rule is None:
        raise ApiError(
            400,
            codes.CODE_INVALID_RULE,
            "筛选规则不合法，请先修正 details.errors 中列出的问题。",
            details={
                "errors": [issue.to_dict() for issue in report.errors],
                "warnings": [issue.to_dict() for issue in report.warnings],
            },
        )

    try:
        targets, data_source = load_mock_universe()
    except MockUniverseError as error:
        raise ApiError(503, codes.CODE_UNIVERSE_UNAVAILABLE, str(error)) from error

    resolved_market, _ = validator.resolve_market(body)

    engine = ScreeningEngine(targets)
    outcome = engine.run(
        rule,
        market=resolved_market,
        limit=limit,
        include_failed=bool(body.get("include_failed", True)),
    )

    result = ScreeningResult(
        universe_size=outcome.universe_size,
        matched_count=outcome.matched_total,
        returned_count=len(outcome.matched),
        truncated=outcome.matched_total > len(outcome.matched),
        matched=outcome.matched,
        failed=outcome.failed,
        rule_statistics=outcome.rule_statistics,
        normalized_rule=report.normalized_rule or {},
        data_source=data_source,
    )
    return result.to_dict()


@router.post("/parse", summary="自然语言 → 结构化筛选规则")
async def parse_screening_text(
    parser: ParserDep,
    payload: Annotated[dict[str, object] | None, Body()] = None,
) -> dict[str, object]:
    """把自然语言转成结构化规则。

    Phase 2A 使用确定性的 mock parser，**不调用任何真实大模型**。
    模糊表述会以 `interpretations` 里的 `assumption` 形式返回，等待用户确认。
    """
    body: dict[str, object] = payload if isinstance(payload, dict) else {}
    raw_text = body.get("text")
    text = raw_text.strip() if isinstance(raw_text, str) else ""

    if not text:
        raise ApiError(400, codes.CODE_VALIDATION_ERROR, "text 不能为空。")

    try:
        result = await parser.parse(text)
    except ParserUnavailableError as error:
        raise ApiError(503, "PARSER_UNAVAILABLE", str(error)) from error

    return result.to_dict()


def _parse_limit(raw: object) -> int | None | str:
    """解析 limit；返回 "invalid" 表示非法，None 表示未提供。"""
    if raw is None or raw == "":
        return None

    if isinstance(raw, bool) or not isinstance(raw, int):
        return "invalid"

    if raw < 1 or raw > MAX_RUN_LIMIT:
        return "invalid"

    return raw
