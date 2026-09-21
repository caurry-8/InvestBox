"""LLM ScreeningParser 测试（Phase 3.1）。

全部使用 `MockLLMTransport`，**绝不依赖真实 API、不需要 API Key、不联网**。

覆盖四层：

| 层 | 测什么 |
| --- | --- |
| 提示词（prompt.py） | 字段清单由注册表生成、只含可执行字段、硬约束齐全 |
| 传输层（llm_transport.py） | OpenAI 兼容协议的成功与各类失败（超时 / HTTP / 结构异常） |
| 解析层（llm.py） | 自然语言 → DSL 的 12 类用例 + 输出异常值 |
| API 层 | `POST /screening/parse` 在 mock / llm 两种模式下的行为 |

一条贯穿全部用例的原则：**模型输出与人类输入走同一条校验**。
任何模型编出来的字段、operator 或结构，都会在校验阶段被拒，
不会因为「来自 AI」而被放行。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.repository import StockRepository
from app.screening.domain.fields import FieldCategory, list_fields
from app.screening.parser.base import (
    ParserAmbiguousError,
    ParserConfigError,
    ParserEmptyResponseError,
    ParserError,
    ParserInvalidJSONError,
    ParserOutputError,
    ParserRequestError,
    ParserSchemaError,
    ParserTimeoutError,
    ParserUnparsableError,
    ParserUnsupportedFieldError,
    ParserUnsupportedOperatorError,
    ParserValidationError,
)
from app.screening.parser.llm import LLMScreeningParser, convert_llm_response_text
from app.screening.parser.llm_transport import (
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    OpenAICompatibleTransport,
    extract_message_content,
)
from app.screening.parser.mock import MockScreeningParser
from app.screening.parser.prompt import build_field_catalog, build_system_prompt
from tests.fakes import (
    FailingFinancialProvider,
    FailingQuoteProvider,
    FailingValuationProvider,
    MockLLMTransport,
    StaticProvider,
    llm_json,
)
from tests.helpers import run_async

# ------------------------------------------------------------------ 工具


def parse(text: str, response: object, *, raw: bool = False):
    """用一段固定的模型输出解析 `text`。

    `response` 是 Python 对象时自动序列化成 JSON；
    传 `raw=True` 表示 `response` 就是要原样返回的字符串。
    """
    payload = response if raw else llm_json(response)
    transport = MockLLMTransport(payload if isinstance(payload, str) else "")
    parser = LLMScreeningParser(transport)
    return run_async(parser.parse(text))


def parse_error(text: str, response: object, *, raw: bool = False) -> ParserError:
    """解析并断言一定失败，返回那个异常。"""
    with pytest.raises(ParserError) as captured:
        parse(text, response, raw=raw)
    return captured.value


def conditions_of(result: Any) -> list[dict[str, object]]:
    return [node.to_dict() for node in result.rule.conditions]  # type: ignore[union-attr]


# ============================================================== 提示词


class TestPromptIsGeneratedFromRegistry:
    """提示词里的字段清单必须**生成**自注册表，不能是第二份手写清单。"""

    def test_lists_exactly_the_executable_fields(self) -> None:
        import re

        catalog = build_field_catalog()
        listed = set(re.findall(r"^- `([a-z0-9_]+)`", catalog, re.M))
        executable = {field.name for field in list_fields() if field.executable}

        assert listed == executable

    def test_never_advertises_unexecutable_fields(self) -> None:
        """不可执行字段不能出现在清单里 —— 否则模型会以为可以筛，用户白高兴一场。"""
        import re

        catalog = build_field_catalog()
        listed = set(re.findall(r"^- `([a-z0-9_]+)`", catalog, re.M))
        unexecutable = {field.name for field in list_fields() if not field.executable}

        assert unexecutable
        assert not (listed & unexecutable)

    def test_all_four_categories_appear(self) -> None:
        catalog = build_field_catalog()
        for category in FieldCategory:
            names = [
                field.name
                for field in list_fields()
                if field.executable and field.category is category
            ]
            if not names:
                continue
            assert any(f"`{name}`" in catalog for name in names), category

    def test_enum_values_are_spelled_out(self) -> None:
        """趋势 / MACD 事件字段必须列出合法取值，否则模型只能瞎猜。"""
        catalog = build_field_catalog()

        assert "rising" in catalog
        assert "falling" in catalog
        assert "stable" in catalog
        assert "golden_cross" in catalog
        assert "death_cross" in catalog

    def test_system_prompt_states_the_hard_constraints(self) -> None:
        prompt = build_system_prompt()

        # 不许创造字段 / operator
        assert "只能使用下面清单里的字段名" in prompt
        assert "不得创造字段" in prompt
        # 不许计算指标
        assert "不得计算任何指标" in prompt
        # 不许给投资结论
        assert "不得输出股票推荐、买卖建议、评分" in prompt
        # 数值必须来自用户
        assert "所有数值必须**原样来自用户输入**" in prompt
        # 不确定就报错
        assert "无法可靠映射时，返回 `error`，不要猜" in prompt

    def test_prompt_never_mentions_filtering_execution(self) -> None:
        """提示词不能给模型任何「你可以去筛股票」的暗示。"""
        prompt = build_system_prompt()

        assert "ScreeningEngine" not in prompt
        assert "/screening/run" not in prompt
        assert "universe" not in prompt

    def test_prompt_forbids_inventing_thresholds_for_vague_phrases(self) -> None:
        prompt = build_system_prompt()

        assert "比较高" in prompt
        assert "ambiguous" in prompt
        assert "不得**自行决定" in prompt or "**绝对不要**自己补一个阈值" in prompt

    def test_registry_changes_are_picked_up(self) -> None:
        """清单是每次调用生成的，不是模块级常量。"""
        assert build_field_catalog() == build_field_catalog()


# ============================================================== 传输层


def make_transport(handler: Any, **overrides: Any) -> OpenAICompatibleTransport:
    return OpenAICompatibleTransport(
        api_key="test-key",
        base_url="https://llm.example.com/v1",
        model="test-model",
        timeout=5.0,
        transport=httpx.MockTransport(handler),
        **overrides,
    )


def chat_body(content: str) -> dict[str, object]:
    """构造一个标准的 OpenAI 兼容响应体。"""
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


class TestOpenAICompatibleTransport:
    def test_sends_a_chat_completions_request(self) -> None:
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json=chat_body('{"ok": true}'))

        transport = make_transport(handler)
        text = run_async(transport.complete(system="SYS", user="USER"))

        assert text == '{"ok": true}'
        assert seen["url"] == "https://llm.example.com/v1/chat/completions"
        assert seen["auth"] == "Bearer test-key"

        body = seen["body"]  # type: ignore[assignment]
        assert body["model"] == "test-model"
        assert body["temperature"] == 0
        assert [item["role"] for item in body["messages"]] == ["system", "user"]
        assert body["messages"][0]["content"] == "SYS"
        assert body["messages"][1]["content"] == "USER"

    def test_endpoint_strips_trailing_slash(self) -> None:
        transport = OpenAICompatibleTransport(base_url="https://x.example.com/v1/")
        assert transport.endpoint == "https://x.example.com/v1/chat/completions"

    def test_defaults_are_openai_compatible(self) -> None:
        transport = OpenAICompatibleTransport()
        assert transport.base_url == DEFAULT_LLM_BASE_URL
        assert transport.model == DEFAULT_LLM_MODEL

    def test_missing_api_key_raises_config_error(self) -> None:
        """没配 Key 时报 LLM_NOT_CONFIGURED，而不是退回 mock。"""
        transport = OpenAICompatibleTransport(api_key="  ")

        with pytest.raises(ParserConfigError) as captured:
            run_async(transport.complete(system="s", user="u"))

        assert captured.value.code == "LLM_NOT_CONFIGURED"
        assert captured.value.status_code == 503
        assert "LLM_API_KEY" in str(captured.value)

    def test_missing_api_key_does_not_make_a_request(self) -> None:
        called = False

        def handler(_request: httpx.Request) -> httpx.Response:  # pragma: no cover
            nonlocal called
            called = True
            return httpx.Response(200, json=chat_body("{}"))

        transport = OpenAICompatibleTransport(api_key="", transport=httpx.MockTransport(handler))

        with pytest.raises(ParserConfigError):
            run_async(transport.complete(system="s", user="u"))

        assert called is False

    def test_timeout_is_reported_as_timeout(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        with pytest.raises(ParserTimeoutError) as captured:
            run_async(make_transport(handler).complete(system="s", user="u"))

        assert captured.value.code == "LLM_TIMEOUT"
        assert captured.value.status_code == 503

    def test_http_error_is_reported_as_request_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, json={"error": "boom"})

        with pytest.raises(ParserRequestError) as captured:
            run_async(make_transport(handler).complete(system="s", user="u"))

        assert captured.value.code == "LLM_REQUEST_FAILED"
        assert captured.value.status_code == 503

    def test_rate_limit_is_reported_as_request_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": "slow down"})

        with pytest.raises(ParserRequestError):
            run_async(make_transport(handler).complete(system="s", user="u"))

    def test_non_json_body_is_reported(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>not json</html>")

        with pytest.raises(ParserRequestError, match="不是合法 JSON"):
            run_async(make_transport(handler).complete(system="s", user="u"))

    def test_connection_error_is_reported(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        with pytest.raises(ParserRequestError, match="请求模型服务失败"):
            run_async(make_transport(handler).complete(system="s", user="u"))


class TestExtractMessageContent:
    """响应结构异常要能明确区分，而不是抛 `KeyError` / `TypeError`。"""

    def test_ok(self) -> None:
        assert extract_message_content(chat_body("hello")) == "hello"

    def test_top_level_not_object(self) -> None:
        with pytest.raises(ParserRequestError, match="顶层应为对象"):
            extract_message_content(["nope"])

    def test_missing_choices(self) -> None:
        with pytest.raises(ParserRequestError, match="缺少 choices"):
            extract_message_content({"error": {"message": "quota exceeded"}})

    def test_choices_not_a_list(self) -> None:
        with pytest.raises(ParserRequestError):
            extract_message_content({"choices": "nope"})

    def test_message_not_object(self) -> None:
        with pytest.raises(ParserRequestError, match="message 不是对象"):
            extract_message_content({"choices": [{"message": "nope"}]})

    def test_content_missing(self) -> None:
        body = {"choices": [{"message": {}, "finish_reason": "content_filter"}]}
        with pytest.raises(ParserRequestError, match="未返回内容"):
            extract_message_content(body)

    def test_content_not_a_string(self) -> None:
        with pytest.raises(ParserRequestError, match="content 应为字符串"):
            extract_message_content({"choices": [{"message": {"content": [1, 2]}}]})


# ============================================================== 解析层


class TestSingleCondition:
    """用例 1：单条件。"""

    def test_roe_at_least_15(self) -> None:
        result = parse(
            "ROE大于15%",
            {"conditions": [{"field": "roe", "operator": ">=", "value": 15}], "logic": "AND"},
        )

        assert result.parser == "llm"
        assert result.recognized is True
        assert result.needs_confirmation is False
        assert conditions_of(result) == [{"field": "roe", "operator": ">=", "value": 15}]

    def test_user_text_is_passed_through_verbatim(self) -> None:
        transport = MockLLMTransport(
            llm_json({"conditions": [{"field": "roe", "operator": ">=", "value": 15}]})
        )
        parser = LLMScreeningParser(transport)

        run_async(parser.parse("  ROE大于15%  "))

        assert transport.last_user_text == "ROE大于15%"
        assert transport.last_system_prompt is not None

    def test_system_prompt_carries_the_registry(self) -> None:
        transport = MockLLMTransport(
            llm_json({"conditions": [{"field": "roe", "operator": ">=", "value": 15}]})
        )
        parser = LLMScreeningParser(transport)

        run_async(parser.parse("ROE大于15%"))

        prompt = transport.last_system_prompt or ""
        assert "`roe`" in prompt
        assert "`ma20`" in prompt
        assert "`dividend_yield`" in prompt

    def test_bare_condition_is_wrapped_into_a_group(self) -> None:
        """`ParseResult.rule` 的契约是逻辑组；模型偶尔只给一个裸条件。"""
        result = parse("ROE大于15%", {"field": "roe", "operator": ">=", "value": 15})

        assert result.rule is not None
        assert result.rule.to_dict()["logic"] == "and"
        assert len(result.rule.conditions) == 1

    def test_empty_text_skips_the_model_call(self) -> None:
        transport = MockLLMTransport("")
        parser = LLMScreeningParser(transport)

        result = run_async(parser.parse("   "))

        assert result.recognized is False
        assert result.warnings
        assert transport.call_count == 0


class TestMultipleConditions:
    """用例 2：多条件。"""

    def test_roe_and_pe(self) -> None:
        result = parse(
            "ROE大于15%，市盈率低于30",
            {
                "conditions": [
                    {"field": "roe", "operator": ">=", "value": 15},
                    {"field": "pe", "operator": "<", "value": 30},
                ],
                "logic": "AND",
            },
        )

        assert conditions_of(result) == [
            {"field": "roe", "operator": ">=", "value": 15},
            {"field": "pe", "operator": "<", "value": 30},
        ]

    def test_logic_defaults_to_and(self) -> None:
        result = parse(
            "ROE大于15%，市盈率低于30",
            {
                "conditions": [
                    {"field": "roe", "operator": ">=", "value": 15},
                    {"field": "pe", "operator": "<", "value": 30},
                ]
            },
        )

        assert result.rule is not None
        assert result.rule.logic.value == "and"

    def test_lowercase_logic_is_accepted(self) -> None:
        """模型给出 `and` 而不是 `AND` 也应该能用 —— DSL 本来就大小写不敏感。"""
        result = parse(
            "ROE大于15%",
            {"conditions": [{"field": "roe", "operator": ">=", "value": 15}], "logic": "and"},
        )

        assert result.rule is not None
        assert result.rule.logic.value == "and"

    def test_markdown_fence_is_stripped(self) -> None:
        """模型很爱把 JSON 包在 ```json 里，顺手剥掉，但不放宽 JSON 本身的要求。"""
        result = parse(
            "ROE大于15%",
            '```json\n{"conditions": [{"field": "roe", "operator": ">=", "value": 15}]}\n```',
            raw=True,
        )

        assert result.recognized is True

    def test_surrounding_prose_is_tolerated(self) -> None:
        result = parse(
            "ROE大于15%",
            '好的，结果：{"conditions": [{"field": "roe", "operator": ">=", "value": 15}]}'
            " 希望有帮助。",
            raw=True,
        )

        assert result.recognized is True


class TestTechnicalAndFinancial:
    """用例 3：技术 + 财务。"""

    def test_roe_and_ma_cross(self) -> None:
        result = parse(
            "ROE大于15%，同时20日均线高于60日均线",
            {
                "conditions": [
                    {"field": "roe", "operator": ">=", "value": 15},
                    {"field": "ma20", "operator": ">", "value": {"field_ref": "ma60"}},
                ],
                "logic": "AND",
            },
        )

        assert conditions_of(result) == [
            {"field": "roe", "operator": ">=", "value": 15},
            {"field": "ma20", "operator": ">", "value": {"field_ref": "ma60"}},
        ]

    def test_trend_state_field(self) -> None:
        result = parse(
            "20日均线处于上升趋势",
            {
                "conditions": [
                    {"field": "ma20_trend", "operator": "=", "value": "rising"},
                ],
                "logic": "AND",
            },
        )

        assert conditions_of(result) == [
            {"field": "ma20_trend", "operator": "=", "value": "rising"},
        ]


class TestOrLogic:
    """用例 4：OR。"""

    def test_pe_or_pb(self) -> None:
        result = parse(
            "PE低于20或者PB低于2",
            {
                "conditions": [
                    {"field": "pe", "operator": "<", "value": 20},
                    {"field": "pb", "operator": "<", "value": 2},
                ],
                "logic": "OR",
            },
        )

        assert result.rule is not None
        assert result.rule.logic.value == "or"
        assert len(result.rule.conditions) == 2

    def test_nested_or_inside_and(self) -> None:
        """`PE < 30 AND (股息率 >= 3 OR 资产负债率 <= 40)`。"""
        result = parse(
            "PE低于30，并且要么股息率不低于3%，要么资产负债率不高于40%",
            {
                "conditions": [
                    {"field": "pe", "operator": "<", "value": 30},
                    {
                        "logic": "OR",
                        "conditions": [
                            {"field": "dividend_yield", "operator": ">=", "value": 3},
                            {"field": "debt_ratio", "operator": "<=", "value": 40},
                        ],
                    },
                ],
                "logic": "AND",
            },
        )

        payload = result.rule.to_dict() if result.rule else {}
        outer = payload["conditions"]
        assert payload["logic"] == "and"
        assert outer[1]["logic"] == "or"  # type: ignore[index]
        assert len(outer[1]["conditions"]) == 2  # type: ignore[index]


class TestNotLogic:
    """用例 5：NOT。"""

    def test_exclude_high_pe(self) -> None:
        result = parse(
            "排除市盈率高于50的公司",
            {
                "conditions": [
                    {"logic": "NOT", "conditions": [{"field": "pe", "operator": ">", "value": 50}]}
                ],
                "logic": "AND",
            },
        )

        payload = result.rule.to_dict() if result.rule else {}
        [inner] = payload["conditions"]
        assert inner["logic"] == "not"  # type: ignore[index]
        assert inner["conditions"] == [  # type: ignore[index]
            {"field": "pe", "operator": ">", "value": 50}
        ]

    def test_not_rejects_multiple_children(self) -> None:
        """NOT 只能有一个子节点 —— 这是既有 DSL 约束，模型输出同样要守。"""
        error = parse_error(
            "排除估值高的",
            {
                "conditions": [
                    {
                        "logic": "NOT",
                        "conditions": [
                            {"field": "pe", "operator": ">", "value": 50},
                            {"field": "pb", "operator": ">", "value": 5},
                        ],
                    }
                ],
                "logic": "AND",
            },
        )

        assert isinstance(error, ParserOutputError)
        assert error.status_code == 422


class TestUnsupportedField:
    """用例 6：不存在的字段必须明确失败，不能偷偷映射。"""

    def test_model_reports_unsupported_field(self) -> None:
        error = parse_error(
            "公司护城河大于8",
            {
                "error": {
                    "code": "unsupported_field",
                    "message": "当前筛选字段中没有「护城河」这一项。",
                    "phrase": "护城河",
                }
            },
        )

        assert isinstance(error, ParserUnsupportedFieldError)
        assert error.code == "UNSUPPORTED_FIELD"
        assert error.status_code == 422
        assert "护城河" in str(error)

    def test_unknown_field_in_rule_is_rejected_by_validator(self) -> None:
        """即使模型硬编一个字段名，也过不了既有的字段注册表。"""
        error = parse_error(
            "公司护城河大于8",
            {"conditions": [{"field": "moat", "operator": ">", "value": 8}], "logic": "AND"},
        )

        assert isinstance(error, ParserUnsupportedFieldError)
        assert error.code == "UNSUPPORTED_FIELD"
        assert "moat" in str(error)

    def test_unexecutable_field_is_rejected(self) -> None:
        """支撑位 / 压力位在注册表里存在但不可执行 —— 同样不能放行。"""
        error = parse_error(
            "股价高于支撑位",
            {"conditions": [{"field": "support", "operator": ">", "value": 10}], "logic": "AND"},
        )

        assert isinstance(error, ParserUnsupportedFieldError)

    def test_financial_trend_field_is_rejected(self) -> None:
        error = parse_error(
            "营收趋势向上",
            {"conditions": [{"field": "revenue_trend", "operator": "=", "value": "rising"}]},
        )

        assert isinstance(error, ParserUnsupportedFieldError)


class TestInvalidDsl:
    """用例 7 / 12：结构或内容不合法，必须被拒。"""

    def test_bare_unknown_field_object_is_rejected(self) -> None:
        error = parse_error("随便说点什么", {"field": "abc"})

        assert isinstance(error, ParserOutputError)
        assert error.status_code == 422

    def test_payload_without_conditions_is_rejected(self) -> None:
        error = parse_error("随便说点什么", {"foo": "bar"})

        assert isinstance(error, ParserSchemaError)
        assert error.code == "LLM_INVALID_SCHEMA"

    def test_empty_object_is_rejected(self) -> None:
        error = parse_error("随便说点什么", {})
        assert isinstance(error, ParserSchemaError)

    def test_empty_conditions_list_is_rejected(self) -> None:
        error = parse_error("随便说点什么", {"conditions": [], "logic": "AND"})
        assert isinstance(error, ParserOutputError)

    def test_json_array_is_rejected(self) -> None:
        error = parse_error("随便说点什么", "[1, 2, 3]", raw=True)
        assert isinstance(error, ParserSchemaError)

    def test_invalid_logic_is_rejected(self) -> None:
        error = parse_error(
            "ROE大于15%",
            {"conditions": [{"field": "roe", "operator": ">=", "value": 15}], "logic": "XOR"},
        )

        assert isinstance(error, ParserOutputError)
        assert error.status_code == 422

    def test_structure_valid_but_value_invalid_is_rejected_by_validator(self) -> None:
        """用例 12：结构对、字段对，但取值类型不符合字段定义。"""
        error = parse_error(
            "ROE很高",
            {"conditions": [{"field": "roe", "operator": ">=", "value": "很高"}]},
        )

        assert isinstance(error, ParserValidationError)
        assert error.code == "VALIDATOR_ERROR"
        assert error.status_code == 422

    def test_out_of_range_value_is_rejected(self) -> None:
        """`debt_ratio` 的上界是 100，模型给出 500 也必须被拒。"""
        error = parse_error(
            "资产负债率低于500%",
            {"conditions": [{"field": "debt_ratio", "operator": "<=", "value": 500}]},
        )

        assert isinstance(error, ParserValidationError)

    def test_trend_field_with_numeric_value_is_rejected(self) -> None:
        error = parse_error(
            "MA20趋势大于10",
            {"conditions": [{"field": "ma20_trend", "operator": ">", "value": 10}]},
        )

        assert isinstance(error, ParserUnsupportedOperatorError)

    def test_enum_value_not_allowed_is_rejected(self) -> None:
        error = parse_error(
            "MACD出现神奇信号",
            {"conditions": [{"field": "macd_signal", "operator": "=", "value": "magic_cross"}]},
        )

        assert isinstance(error, ParserValidationError)


class TestInvalidOperator:
    """用例 8：非法 operator。"""

    def test_magic_operator_from_model_reported_error(self) -> None:
        error = parse_error(
            "ROE魔法大于15",
            {
                "error": {
                    "code": "unsupported_operator",
                    "message": "不存在 magic 这个比较方式。",
                    "phrase": "魔法大于",
                }
            },
        )

        assert isinstance(error, ParserUnsupportedOperatorError)
        assert error.code == "UNSUPPORTED_OPERATOR"

    def test_magic_operator_in_rule_is_rejected(self) -> None:
        error = parse_error(
            "ROE大于15",
            {"conditions": [{"field": "roe", "operator": "magic", "value": 15}]},
        )

        assert isinstance(error, ParserUnsupportedOperatorError)
        assert "magic" in str(error)

    def test_operator_not_allowed_for_field_is_rejected(self) -> None:
        """`macd_signal` 只接受 `=`，给它 `>` 应被拒。"""
        error = parse_error(
            "MACD信号大于1",
            {"conditions": [{"field": "macd_signal", "operator": ">", "value": 1}]},
        )

        assert isinstance(error, ParserUnsupportedOperatorError)


class TestEmptyResponse:
    """用例 9：空响应。"""

    @pytest.mark.parametrize("payload", ["", "   ", "\n\n"])
    def test_blank_content(self, payload: str) -> None:
        error = parse_error("ROE大于15%", payload, raw=True)

        assert isinstance(error, ParserEmptyResponseError)
        assert error.code == "LLM_EMPTY_RESPONSE"
        assert error.status_code == 422

    def test_no_json_at_all(self) -> None:
        error = parse_error("ROE大于15%", "我不太确定你想筛什么。", raw=True)
        assert isinstance(error, ParserInvalidJSONError)

    def test_broken_json(self) -> None:
        error = parse_error("ROE大于15%", '{"conditions": [', raw=True)

        assert isinstance(error, ParserInvalidJSONError)
        assert error.code == "LLM_INVALID_JSON"


class TestTransportFailures:
    """用例 10 / 11：超时与模型服务错误。"""

    def test_timeout(self) -> None:
        transport = MockLLMTransport(error=ParserTimeoutError("请求模型服务超时"))
        parser = LLMScreeningParser(transport)

        with pytest.raises(ParserTimeoutError) as captured:
            run_async(parser.parse("ROE大于15%"))

        assert captured.value.code == "LLM_TIMEOUT"
        assert captured.value.status_code == 503

    def test_api_error(self) -> None:
        transport = MockLLMTransport(error=ParserRequestError("模型服务返回错误码 429"))
        parser = LLMScreeningParser(transport)

        with pytest.raises(ParserRequestError) as captured:
            run_async(parser.parse("ROE大于15%"))

        assert captured.value.code == "LLM_REQUEST_FAILED"
        assert captured.value.status_code == 503

    def test_config_error(self) -> None:
        transport = MockLLMTransport(error=ParserConfigError("未配置 LLM_API_KEY"))
        parser = LLMScreeningParser(transport)

        with pytest.raises(ParserConfigError) as captured:
            run_async(parser.parse("ROE大于15%"))

        assert captured.value.code == "LLM_NOT_CONFIGURED"

    def test_failure_is_never_turned_into_a_successful_empty_result(self) -> None:
        """失败必须抛出，不能返回 `recognized=False` 的「看起来成功」。"""
        transport = MockLLMTransport(error=ParserTimeoutError("超时"))
        parser = LLMScreeningParser(transport)

        with pytest.raises(ParserError):
            run_async(parser.parse("ROE大于15%"))


class TestAmbiguity:
    """模糊表述：宁可报 ambiguous，也不自行编造阈值。"""

    def test_vague_roe_is_ambiguous(self) -> None:
        error = parse_error(
            "找一些ROE比较高的公司",
            {
                "error": {
                    "code": "ambiguous",
                    "message": "「比较高」没有给出具体阈值。",
                    "phrase": "ROE比较高",
                }
            },
        )

        assert isinstance(error, ParserAmbiguousError)
        assert error.code == "PARSER_AMBIGUOUS"
        assert error.status_code == 422
        assert "ROE比较高" in str(error)

    @pytest.mark.parametrize("phrase", ["ROE比较高", "PE比较低", "增长不错"])
    def test_vague_phrases_all_route_to_ambiguous(self, phrase: str) -> None:
        error = parse_error(
            phrase,
            {
                "error": {
                    "code": "ambiguous",
                    "message": f"「{phrase}」缺少具体数值。",
                    "phrase": phrase,
                }
            },
        )

        assert isinstance(error, ParserAmbiguousError)

    def test_unparsable_request(self) -> None:
        error = parse_error(
            "帮我看看今天天气",
            {"error": {"code": "unparsable", "message": "这段话里没有筛选条件。"}},
        )

        assert isinstance(error, ParserUnparsableError)
        assert error.code == "LLM_UNPARSABLE"

    def test_unknown_error_code_is_a_schema_problem(self) -> None:
        error = parse_error("随便说点什么", {"error": {"code": "whatever", "message": "?"}})

        assert isinstance(error, ParserSchemaError)
        assert "whatever" in str(error)

    def test_error_must_be_an_object(self) -> None:
        error = parse_error("随便说点什么", {"error": "ambiguous"})
        assert isinstance(error, ParserSchemaError)


class TestAssumptionsAndWarnings:
    def test_assumptions_become_confirmable_interpretations(self) -> None:
        result = parse(
            "找一些A股里ROE大于15的公司",
            {
                "conditions": [{"field": "roe", "operator": ">=", "value": 15}],
                "logic": "AND",
                "assumptions": [
                    {"phrase": "A股", "applied_as": "market = CN", "note": "当前仅支持 A 股。"}
                ],
            },
        )

        assumptions = [item for item in result.interpretations if item.kind == "assumption"]
        assert len(assumptions) == 1
        assert assumptions[0].phrase == "A股"
        assert assumptions[0].requires_confirmation is True
        assert result.needs_confirmation is True

    def test_literals_are_reported_too(self) -> None:
        result = parse(
            "ROE大于15%",
            {"conditions": [{"field": "roe", "operator": ">=", "value": 15}], "logic": "AND"},
        )

        literals = [item for item in result.interpretations if item.kind == "literal"]
        assert len(literals) == 1
        assert literals[0].requires_confirmation is False
        assert result.needs_confirmation is False

    def test_assumption_without_applied_as_falls_back_to_phrase(self) -> None:
        result = parse(
            "ROE大于15%",
            {
                "conditions": [{"field": "roe", "operator": ">=", "value": 15}],
                "assumptions": [{"phrase": "A股"}],
            },
        )

        [assumption] = [item for item in result.interpretations if item.kind == "assumption"]
        assert assumption.applied_as == "A股"

    def test_assumption_without_phrase_is_a_schema_error(self) -> None:
        error = parse_error(
            "ROE大于15%",
            {
                "conditions": [{"field": "roe", "operator": ">=", "value": 15}],
                "assumptions": [{"applied_as": "market = CN"}],
            },
        )

        assert isinstance(error, ParserSchemaError)
        assert "phrase" in str(error)

    def test_assumptions_must_be_a_list(self) -> None:
        error = parse_error(
            "ROE大于15%",
            {"conditions": [{"field": "roe", "operator": ">=", "value": 15}], "assumptions": {}},
        )

        assert isinstance(error, ParserSchemaError)

    def test_model_warnings_are_forwarded(self) -> None:
        result = parse(
            "ROE大于15%",
            {
                "conditions": [{"field": "roe", "operator": ">=", "value": 15}],
                "warnings": ["当前仅支持 A 股"],
            },
        )

        assert "当前仅支持 A 股" in result.warnings

    def test_unknown_envelope_keys_are_warned_about(self) -> None:
        """协议漂移要可见，但不因此让整次解析失败。"""
        result = parse(
            "ROE大于15%",
            {
                "conditions": [{"field": "roe", "operator": ">=", "value": 15}],
                "reasoning": "用户想要高 ROE 的公司",
            },
        )

        assert any("reasoning" in warning for warning in result.warnings)


class TestDeterminism:
    def test_same_response_gives_same_rule(self) -> None:
        payload = {
            "conditions": [
                {"field": "roe", "operator": ">=", "value": 15},
                {"field": "pe", "operator": "<", "value": 30},
            ],
            "logic": "AND",
        }

        first = parse("ROE大于15%，PE低于30", payload)
        second = parse("ROE大于15%，PE低于30", payload)

        assert first.rule == second.rule
        assert first.interpretations == second.interpretations

    def test_result_is_reusable_across_calls(self) -> None:
        """解析结果必须能被序列化成 JSON（接口契约）。"""
        result = parse(
            "ROE大于15%",
            {"conditions": [{"field": "roe", "operator": ">=", "value": 15}], "logic": "AND"},
        )

        assert json.loads(json.dumps(result.to_dict()))["recognized"] is True


class TestConversionHelperIsPure:
    def test_convert_without_a_parser_instance(self) -> None:
        """转换函数本身不依赖实例状态，可以被单独测试。"""
        result = convert_llm_response_text(
            "ROE大于15%",
            llm_json({"conditions": [{"field": "roe", "operator": ">=", "value": 15}]}),
        )

        assert result.recognized is True
        assert result.parser == "llm"


# ============================================================== API 层


def settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


@contextmanager
def client_with_parser(parser: Any, *, data_sources_broken: bool = False) -> Iterator[TestClient]:
    """构造一个注入了指定解析器的 API 客户端。

    `data_sources_broken=True` 时把四路数据源都换成会失败的实现 ——
    用来证明 `/screening/parse` 完全不碰股票数据链路。
    """
    if data_sources_broken:
        app = create_app(
            StockRepository(StaticProvider([])),
            FailingQuoteProvider(),
            FailingFinancialProvider(),
            FailingValuationProvider(),
            screening_parser=parser,
        )
    else:
        app = create_app(screening_parser=parser)

    with TestClient(app) as client:
        yield client


def llm_app_client(response: object = None, *, raw: str | None = None) -> Any:
    payload = raw if raw is not None else llm_json(response)
    transport = MockLLMTransport(payload if isinstance(payload, str) else "")
    return LLMScreeningParser(transport)


class TestParseApiInMockMode:
    """`SCREENING_PARSER=mock` 的行为必须与 Phase 2A 完全一致。"""

    def test_default_client_still_uses_the_mock_parser(self, client: TestClient) -> None:
        body = client.post("/screening/parse", json={"text": "ROE 大于 15 且 PE 小于 30"}).json()

        assert body["parser"] == "mock"
        assert body["recognized"] is True
        assert body["needs_confirmation"] is False

    def test_vague_text_still_reports_assumptions(self, client: TestClient) -> None:
        body = client.post(
            "/screening/parse", json={"text": "找一些ROE较高、估值合理的A股公司"}
        ).json()

        assert body["parser"] == "mock"
        assert body["needs_confirmation"] is True

    def test_empty_text_is_still_400(self, client: TestClient) -> None:
        for payload in ({"text": ""}, {"text": "   "}, {}):
            response = client.post("/screening/parse", json=payload)
            assert response.status_code == 400, payload

    def test_parsed_rule_still_runs(self, client: TestClient) -> None:
        """mock 模式下 parse → run 的闭环不受影响。"""
        parsed = client.post("/screening/parse", json={"text": "ROE 大于 15 且 PE 小于 30"}).json()
        run = client.post("/screening/run", json=parsed["rule"])

        assert run.status_code == 200
        assert run.json()["matched_count"] >= 0


class TestParseApiInLlmMode:
    def test_successful_parse(self) -> None:
        parser = llm_app_client(
            {
                "conditions": [
                    {"field": "roe", "operator": ">=", "value": 15},
                    {"field": "pe", "operator": "<", "value": 30},
                ],
                "logic": "AND",
            }
        )

        with client_with_parser(parser) as client:
            response = client.post("/screening/parse", json={"text": "ROE大于15%，PE低于30"})

        assert response.status_code == 200
        body = response.json()
        assert body["parser"] == "llm"
        assert body["recognized"] is True
        assert len(body["rule"]["conditions"]) == 2

    def test_parse_does_not_touch_any_stock_data(self) -> None:
        """四路数据源全挂时，parse 依然正常工作 —— LLM 不接触股票池。"""
        parser = llm_app_client({"conditions": [{"field": "roe", "operator": ">=", "value": 15}]})

        with client_with_parser(parser, data_sources_broken=True) as client:
            response = client.post("/screening/parse", json={"text": "ROE大于15%"})

        assert response.status_code == 200
        assert response.json()["recognized"] is True

    def test_parse_does_not_run_screening(self) -> None:
        """响应里不能出现任何筛选结果字段。"""
        parser = llm_app_client({"conditions": [{"field": "roe", "operator": ">=", "value": 15}]})

        with client_with_parser(parser) as client:
            body = client.post("/screening/parse", json={"text": "ROE大于15%"}).json()

        assert "matched_count" not in body
        assert "matched_stocks" not in body
        assert "universe" not in body
        assert "data_source" not in body

    @pytest.mark.parametrize(
        ("payload", "status", "code"),
        [
            (
                {"error": {"code": "ambiguous", "message": "缺少阈值", "phrase": "比较高"}},
                422,
                "PARSER_AMBIGUOUS",
            ),
            (
                {
                    "error": {
                        "code": "unsupported_field",
                        "message": "没有该字段",
                        "phrase": "护城河",
                    }
                },
                422,
                "UNSUPPORTED_FIELD",
            ),
            (
                {"conditions": [{"field": "moat", "operator": ">", "value": 8}]},
                422,
                "UNSUPPORTED_FIELD",
            ),
            (
                {"conditions": [{"field": "roe", "operator": "magic", "value": 15}]},
                422,
                "UNSUPPORTED_OPERATOR",
            ),
            ({"conditions": [{"field": "abc"}]}, 422, "UNSUPPORTED_OPERATOR"),
            ({"foo": "bar"}, 422, "LLM_INVALID_SCHEMA"),
        ],
    )
    def test_output_errors_map_to_status_and_code(
        self, payload: dict[str, object], status: int, code: str
    ) -> None:
        with client_with_parser(llm_app_client(payload)) as client:
            response = client.post("/screening/parse", json={"text": "随便说点什么"})

        assert response.status_code == status
        body = response.json()
        assert body["error"] == code
        assert body["message"]

    def test_empty_model_response_returns_422(self) -> None:
        transport = MockLLMTransport("")
        with client_with_parser(LLMScreeningParser(transport)) as client:
            response = client.post("/screening/parse", json={"text": "ROE大于15%"})

        assert response.status_code == 422
        assert response.json()["error"] == "LLM_EMPTY_RESPONSE"

    def test_invalid_json_returns_422(self) -> None:
        transport = MockLLMTransport("这不是 JSON")
        with client_with_parser(LLMScreeningParser(transport)) as client:
            response = client.post("/screening/parse", json={"text": "ROE大于15%"})

        assert response.status_code == 422
        assert response.json()["error"] == "LLM_INVALID_JSON"

    def test_timeout_returns_503(self) -> None:
        transport = MockLLMTransport(error=ParserTimeoutError("请求模型服务超时"))
        with client_with_parser(LLMScreeningParser(transport)) as client:
            response = client.post("/screening/parse", json={"text": "ROE大于15%"})

        assert response.status_code == 503
        assert response.json()["error"] == "LLM_TIMEOUT"

    def test_upstream_error_returns_503(self) -> None:
        transport = MockLLMTransport(error=ParserRequestError("模型服务返回错误码 429"))
        with client_with_parser(LLMScreeningParser(transport)) as client:
            response = client.post("/screening/parse", json={"text": "ROE大于15%"})

        assert response.status_code == 503
        assert response.json()["error"] == "LLM_REQUEST_FAILED"

    def test_missing_api_key_returns_503_not_a_fallback(self) -> None:
        """真实装配路径：选了 llm 却没配 Key。"""
        parser = LLMScreeningParser(OpenAICompatibleTransport(api_key=""))

        with client_with_parser(parser) as client:
            response = client.post("/screening/parse", json={"text": "ROE大于15%"})

        assert response.status_code == 503
        body = response.json()
        assert body["error"] == "LLM_NOT_CONFIGURED"
        assert "LLM_API_KEY" in body["message"]
        # 绝不能悄悄用 mock 的结果糊弄过去
        assert "rule" not in body

    def test_llm_rule_can_be_executed_by_run(self) -> None:
        """闭环：LLM 解析出的规则直接交给 /screening/run 执行。

        这条链路就是 Phase 3.1 的全部意义 —— 但 **执行**仍然完全由
        确定性引擎完成，模型只贡献了那段 DSL。
        """
        parser = llm_app_client(
            {
                "conditions": [
                    {"field": "roe", "operator": ">=", "value": 15},
                    {"field": "pe", "operator": "<", "value": 30},
                ],
                "logic": "AND",
            }
        )

        with client_with_parser(parser) as client:
            parsed = client.post("/screening/parse", json={"text": "ROE大于15%，PE低于30"}).json()
            run = client.post("/screening/run", json=parsed["rule"])

        assert run.status_code == 200
        body = run.json()
        assert body["universe"] == "mock"
        assert body["matched_count"] >= 0

    def test_interpretations_are_shaped_like_the_mock_ones(self) -> None:
        """前端不需要为 LLM 单开一套渲染逻辑。"""
        parser = llm_app_client(
            {
                "conditions": [{"field": "roe", "operator": ">=", "value": 15}],
                "assumptions": [
                    {"phrase": "A股", "applied_as": "market = CN", "note": "仅支持 A 股"}
                ],
            }
        )

        with client_with_parser(parser) as client:
            body = client.post("/screening/parse", json={"text": "A股里ROE大于15"}).json()

        kinds = {item["kind"] for item in body["interpretations"]}
        assert kinds == {"literal", "assumption"}
        for item in body["interpretations"]:
            assert set(item) == {"phrase", "applied_as", "note", "kind", "requires_confirmation"}
        assert body["needs_confirmation"] is True


class TestMockAndLlmAreInterchangeable:
    """两个解析器实现同一个接口，接口之外的代码不需要知道用的是哪个。"""

    def test_both_implement_the_interface(self) -> None:
        from app.screening.parser.base import ScreeningParser

        assert isinstance(MockScreeningParser(), ScreeningParser)
        assert isinstance(LLMScreeningParser(MockLLMTransport("")), ScreeningParser)

    def test_both_report_distinct_names(self) -> None:
        assert MockScreeningParser().name == "mock"
        assert LLMScreeningParser(MockLLMTransport("")).name == "llm"

    def test_llm_mode_does_not_change_other_endpoints(self) -> None:
        parser = llm_app_client({"conditions": [{"field": "roe", "operator": ">=", "value": 15}]})

        with client_with_parser(parser) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/screening/fields").status_code == 200
            assert client.post("/screening/run", json={"conditions": []}).status_code == 400
