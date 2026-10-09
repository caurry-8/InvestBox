"""筛选相关接口。

```text
GET  /screening/fields     字段 / operator 注册表 + 可用股票池与能力
POST /screening/validate   只校验规则，不执行；永不因「规则不合法」而报错
POST /screening/run        校验通过后执行确定性筛选（可选股票池）
POST /screening/parse      自然语言 → 结构化规则（mock 词表 / LLM，由配置切换）
```

设计要点：

- **validate 永远返回 200**（除非请求体本身不是对象），
  用 `valid` 字段表达结果 —— 这是一个「查询」，不是「命令」。
- **run 在规则不合法时返回 400**，`details.errors` 里带上完整的问题列表。
- **能力闸门在执行之前**。`universe=a_share` 上跑 `ROE >= 15` 时，
  必须在拉取行情**之前**就以 `UNSUPPORTED_DATA_CAPABILITY` 拒绝：
  真正的问题是「这个股票池没有财务数据」，而不是「没有一只满足」。
- 筛选数据来自服务端的股票池，调用方无法注入自己的数据，
  避免绕过数据来源标注。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request

from app.config import get_settings
from app.datasource.financial_provider import FinancialProvider
from app.datasource.market_provider import MarketProvider
from app.datasource.quote_provider import QuoteProvider
from app.datasource.valuation_provider import ValuationProvider
from app.deps import (
    get_financial_provider,
    get_market_provider,
    get_quote_provider,
    get_repository,
    get_valuation_provider,
)
from app.errors import ApiError
from app.repository import StockRepository
from app.screening import codes
from app.screening.domain.fields import list_fields
from app.screening.domain.operators import OPERATOR_LABELS, Operator
from app.screening.domain.rules import MAX_LOOKBACK_DAYS, iter_conditions, required_value_fields
from app.screening.engine import ScreeningEngine
from app.screening.models import (
    DataSourceDescriptor,
    ScreeningResult,
    StockEvaluation,
)
from app.screening.parser.base import ParserError, ScreeningParser
from app.screening.universe import MockUniverseError, load_mock_universe
from app.screening.universes import (
    DEFAULT_UNIVERSE,
    TargetDataStatus,
    UniverseCapability,
    UniverseUnavailableError,
    classify_target,
    create_universe_provider,
    describe_universes,
    field_capability,
    missing_capabilities,
    required_capabilities,
    universe_capabilities,
    universe_names,
)
from app.screening.validator import ScreeningValidator

router = APIRouter(prefix="/screening", tags=["screening"])

validator = ScreeningValidator()

#: 可用股票池。顺序与 `/screening/fields` 的展示顺序一致
SUPPORTED_UNIVERSES = universe_names()

MAX_RUN_LIMIT = 200

#: 依赖：已装载的股票仓库 / 行情数据源 / 财务数据源 / 估值数据源（都由 lifespan 装配）
RepositoryDep = Annotated[StockRepository, Depends(get_repository)]
QuoteProviderDep = Annotated[QuoteProvider, Depends(get_quote_provider)]
FinancialProviderDep = Annotated[FinancialProvider, Depends(get_financial_provider)]
ValuationProviderDep = Annotated[ValuationProvider, Depends(get_valuation_provider)]
MarketProviderDep = Annotated[MarketProvider, Depends(get_market_provider)]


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

    同时返回可用股票池及各自的数据能力 —— 让前端在**用户动手筛选之前**
    就能知道「技术条件与真实财务条件要用 a_share、估值条件要用 mock」，
    而不是等执行完才告知。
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

    return {
        "fields": fields,
        "operators": operators,
        "crossing_window_max_days": MAX_LOOKBACK_DAYS,
        "executable_kinds": executable_kinds,
        # 股票池与能力：字段「可执行」与股票池「有数据」是两件事，必须分别说清
        "universes": describe_universes(),
        "default_universe": DEFAULT_UNIVERSE,
        "data_source": _default_universe_source(),
        "note": (
            "字段能否执行以 executable 为准，executable_kinds 列出当前可执行的 kind；"
            f"当前不可执行的字段：{unimplemented}（校验时返回 UNSUPPORTED_CONDITION）。"
            "股票池的数据能力见 universes：universe=a_share 提供技术 / 财务 / 估值 / 当日行情"
            "（涨跌幅 / 换手率 / 量比）四路数据；universe=mock 提供财务 / 估值模拟指标，"
            "没有行情与技术指标。"
            "用某个股票池不支持的字段筛选时，会在执行前返回 UNSUPPORTED_DATA_CAPABILITY，"
            "而不是静默把所有标的判定为不符合条件。"
        ),
    }


def _default_universe_source() -> dict[str, object]:
    """默认股票池的数据来源说明（字段接口不接收 universe 参数，这里给默认池）。"""
    try:
        _, data_source = load_mock_universe()
        return data_source.to_dict()
    except MockUniverseError as error:
        return DataSourceDescriptor(
            kind="unavailable",
            provider="mock-metrics",
            is_live=False,
            message=f"筛选数据当前不可用：{error}",
        ).to_dict()


@router.post("/validate", summary="校验筛选规则")
async def validate_screening_rule(
    payload: Annotated[dict[str, object] | None, Body()] = None,
) -> dict[str, object]:
    """校验规则并返回规范化结果。

    无论规则是否合法都返回 200，由 `valid` 字段表达结论。

    **刻意不在这里做股票池能力判断**：本接口回答的是「这条规则本身写对了吗」，
    而「这个股票池有没有对应的数据」是执行期的问题，由 `/screening/run` 回答。
    把两者混在一起会让同一份规则在不同股票池下拿到不同的 valid。
    """
    report = validator.validate(payload if payload is not None else {})
    return report.to_dict()


@router.post("/run", summary="执行筛选")
async def run_screening(
    repository: RepositoryDep,
    quote_provider: QuoteProviderDep,
    financial_provider: FinancialProviderDep,
    valuation_provider: ValuationProviderDep,
    market_provider: MarketProviderDep,
    payload: Annotated[dict[str, object] | None, Body()] = None,
) -> dict[str, object]:
    """在服务端股票池上执行筛选。

    执行顺序（越靠前的越省事，也越不容易产生误导性结果）：

    1. 股票池名称是否合法
    2. `limit` 是否合法
    3. 规则本身是否合法（含字段可执行性）
    4. **股票池是否具备规则所需的数据能力** ← 在拉取数据之前
    5. 构建股票池（可能失败 → 503，**不做任何降级**）
    6. 交给 `ScreeningEngine` 逐只判断
    """
    body: dict[str, object] = payload if isinstance(payload, dict) else {}

    universe_name = body.get("universe") or DEFAULT_UNIVERSE
    if not isinstance(universe_name, str) or universe_name not in SUPPORTED_UNIVERSES:
        raise ApiError(
            400,
            codes.CODE_UNSUPPORTED_UNIVERSE,
            f"不支持的股票池 {universe_name!r}，当前仅支持：{list(SUPPORTED_UNIVERSES)}。",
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

    capabilities = universe_capabilities(universe_name) or frozenset()
    unsupported = missing_capabilities(report.referenced_fields, capabilities)
    if unsupported:
        raise ApiError(
            400,
            codes.CODE_UNSUPPORTED_DATA_CAPABILITY,
            _capability_message(universe_name, unsupported, capabilities),
            details={
                "universe": universe_name,
                "unsupported_fields": list(unsupported),
                "capabilities": sorted(item.value for item in capabilities),
            },
        )

    resolved_market, _ = validator.resolve_market(body)
    if resolved_market is None:
        # resolve_market 的失败已经计入 report.errors，正常走不到这里
        raise ApiError(400, codes.CODE_UNSUPPORTED_MARKET, "市场参数不合法。")

    # 本轮到底需要哪几路数据：只筛技术条件时不去拉财务与估值，反之亦然。
    # 这既是省事，也是正确性上的必要 —— 否则财务 / 估值源挂掉会把一条
    # 跟它们无关的筛选一起拖成败。行情指标（涨跌幅 / 换手率 / 量比）
    # 单独一路：只筛换手率的规则不会去拉日线行情序列。
    required = required_capabilities(report.referenced_fields)

    provider = create_universe_provider(
        universe_name,
        settings=get_settings(),
        repository=repository,
        quote_provider=quote_provider,
        financial_provider=financial_provider,
        valuation_provider=valuation_provider,
        market_provider=market_provider,
        technical_conditions=tuple(iter_conditions(rule)),
    )

    try:
        universe = await provider.load(required=required)
    except UniverseUnavailableError as error:
        raise ApiError(503, error.code, str(error)) from error

    targets = universe.targets_for(resolved_market)
    unavailable = universe.unavailable_for(resolved_market)

    # 规则引用到的字段决定「这只标的的数据够不够」：同一只 45 根 K 线的股票，
    # 在 `MA20 > 10` 下数据齐备，在 `MA60 > 10` 下才算数据不足。
    value_fields = required_value_fields(rule)
    statuses = {target.symbol: classify_target(target, value_fields) for target in targets}
    evaluated_count = sum(1 for status in statuses.values() if status is TargetDataStatus.EVALUATED)

    engine = ScreeningEngine(targets)
    outcome = engine.run(
        rule,
        # market 已经在上面按标的筛过了，这里不再重复过滤
        market=None,
        limit=limit,
        include_failed=bool(body.get("include_failed", True)),
    )

    result = ScreeningResult(
        universe=universe_name,
        capabilities=tuple(sorted(item.value for item in universe.capabilities)),
        universe_size=len(targets) + len(unavailable),
        evaluated_count=evaluated_count,
        # 「有行情但指标不全」与「没有行情」必须分开统计，
        # 否则「筛出来 0 只」无法区分是条件太严还是数据没拿到
        skipped_count=len(targets) - evaluated_count,
        data_unavailable_count=len(unavailable),
        matched_count=outcome.matched_total,
        returned_count=len(outcome.matched),
        truncated=outcome.matched_total > len(outcome.matched),
        matched=_annotate(outcome.matched, statuses),
        failed=_annotate(outcome.failed, statuses),
        unavailable=unavailable,
        rule_statistics=outcome.rule_statistics,
        normalized_rule=report.normalized_rule or {},
        data_source=universe.data_source,
    )
    return result.to_dict()


@router.post("/parse", summary="自然语言 → 结构化筛选规则")
async def parse_screening_text(
    parser: ParserDep,
    payload: Annotated[dict[str, object] | None, Body()] = None,
) -> dict[str, object]:
    """把自然语言转成结构化规则。

    走哪个解析器由配置 `SCREENING_PARSER` 决定：

    - `mock`（默认）：确定性的词表解析，**不调用任何大模型**，
      行为与 Phase 2A 完全一致；
    - `llm`（Phase 3.1）：调用 OpenAI 兼容的模型服务，把自然语言翻译成
      Screening DSL，然后交给与人工输入**完全相同**的 `ScreeningValidator`。

    无论哪种模式，这里都**只产出规则**：不执行筛选、不返回股票、不产生建议。
    解析完成后的执行仍然由调用方显式调用 `/screening/run`，与 Phase 2A 一致。

    解析失败按两类返回：

    - **503 `ParserUnavailableError`**：解析器本身不工作 ——
      未配置 Key（`LLM_NOT_CONFIGURED`）、请求失败（`LLM_REQUEST_FAILED`）、
      超时（`LLM_TIMEOUT`）。过一会儿重试可能就好了。
    - **422 `ParserOutputError`**：上游有响应但输出用不了 ——
      空响应、非法 JSON、结构不对、字段或 operator 不支持、表述模糊。
      重试同样的输入不会变好，需要用户改说法。

    刻意不做「失败就返回一个空规则」的兜底：那会把「模型没解析出来」
    伪装成「没有什么可筛的」。
    """
    body: dict[str, object] = payload if isinstance(payload, dict) else {}
    raw_text = body.get("text")
    text = raw_text.strip() if isinstance(raw_text, str) else ""

    if not text:
        raise ApiError(400, codes.CODE_VALIDATION_ERROR, "text 不能为空。")

    try:
        result = await parser.parse(text)
    except ParserError as error:
        # 解析器自带 status_code + code，直接透出，不再套一层
        raise ApiError(error.status_code, error.code, str(error)) from error

    return result.to_dict()


# ------------------------------------------------------------------ 内部


def _annotate(
    evaluations: tuple[StockEvaluation, ...],
    statuses: dict[str, TargetDataStatus],
) -> tuple[StockEvaluation, ...]:
    """给判断结果补上数据状态。

    状态由股票池侧判定（它知道行情是怎么来的），执行器不看它 ——
    这里只是把两边拼到一起再返回。`unavailable` 的标的不在执行器里，
    因此取不到状态时按 `evaluated` 兜底。
    """
    return tuple(
        replace(
            item,
            data_status=statuses.get(item.target.symbol, TargetDataStatus.EVALUATED).value,
        )
        for item in evaluations
    )


def _capability_message(
    universe_name: str,
    unsupported: tuple[str, ...],
    capabilities: frozenset[UniverseCapability],
) -> str:
    """把「哪些字段不可用 + 为什么」说清楚，而不是只报一个错误码。"""
    detail = "、".join(
        f"{name}（需要 {_capability_label(field_capability(name))}）" for name in unsupported
    )
    available = "、".join(sorted(item.value for item in capabilities)) or "无"
    return (
        f"股票池 {universe_name} 不提供以下字段所需的数据：{detail}。"
        f"该股票池当前具备的数据能力：{available}。"
        "为避免把「没有数据」误报成「没有一只符合条件」，本次筛选未执行。"
        "请改用具备相应能力的股票池，或去掉这些条件。"
    )


def _capability_label(capability: UniverseCapability | None) -> str:
    return capability.value if capability is not None else "未知"


def _parse_limit(raw: object) -> int | None | str:
    """解析 limit；返回 "invalid" 表示非法，None 表示未提供。"""
    if raw is None or raw == "":
        return None

    if isinstance(raw, bool) or not isinstance(raw, int):
        return "invalid"

    if raw < 1 or raw > MAX_RUN_LIMIT:
        return "invalid"

    return raw
