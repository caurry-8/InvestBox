"""LLM 传输层：把「向模型要一段文本」这件事从 Parser 里拆出来。

```text
LLMScreeningParser
      ↓  只管「提示词 → 模型文本 → Screening DSL」
LLMTransport（本模块）
      ↓  只管「把两条消息发出去，拿回一段文本」
OpenAI 兼容的 /chat/completions
```

**为什么要拆。** Parser 的职责是「自然语言的语义 → 结构化规则」，这是业务逻辑；
HTTP、鉴权、超时、错误码映射是传输细节。混在一起会有两个直接后果：

1. 测试必须联网或伪造 `httpx` —— 而本项目的测试约定是**绝不依赖真实 API**；
2. 换一家模型服务（DeepSeek / OpenAI / 本地 vLLM）要改动业务代码。

拆开之后，测试注入 `MockLLMTransport`（见 `tests/fakes.py`）即可，
Parser 一行都不用改。

## 与 Tushare 数据源的关系

和 `app/datasource/` 的四路数据源是同一种分工，但**刻意不是同一个抽象**：
数据源返回的是结构化行情 / 财务记录，模型返回的是一段自然语言文本。
硬套成同一个接口只会让两边的实现都别扭。

错误类型也复用同一种思路（见 `base.py` 的错误分层）：
这里只抛 `ParserTimeoutError` / `ParserRequestError`，
「拿到文本之后怎么解析」是 Parser 的事。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import httpx

from app.screening.parser.base import ParserRequestError, ParserTimeoutError

__all__ = [
    "DEFAULT_LLM_BASE_URL",
    "DEFAULT_LLM_MODEL",
    "LLMTransport",
    "OpenAICompatibleTransport",
    "extract_message_content",
]


#: 默认的模型服务地址。OpenAI 兼容协议，可换成任何自建 / 第三方部署。
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"

#: 默认模型。显式配置 `LLM_MODEL` 可覆盖。
DEFAULT_LLM_MODEL = "deepseek-chat"

#: 解析任务不需要创造力，温度固定为 0 以保证「同样的输入 → 同样的规则」尽量成立。
_TEMPERATURE = 0.0

#: 从 `choices[0].message.content` 取文本。
#: 不支持 function calling / tool calls —— 本项目要的就是一段 JSON 文本，
#: 多一层工具协议只会增加模型出错的面。
_CONTENT_PATH = "choices[0].message.content"


class LLMTransport(ABC):
    """模型服务传输层接口。"""

    #: 传输层标识，仅用于日志与错误信息
    name: str = "llm-transport"

    @abstractmethod
    async def complete(self, *, system: str, user: str) -> str:
        """发送一次对话补全请求，返回模型输出的**原始文本**。

        失败时抛出 `ParserTimeoutError` / `ParserRequestError`。
        返回空字符串是允许的（由 Parser 判定为 `LLM_EMPTY_RESPONSE`）——
        「有响应但内容为空」和「请求失败」是两件事。
        """


@dataclass(frozen=True, slots=True)
class OpenAICompatibleTransport(LLMTransport):
    """OpenAI 兼容的 `/chat/completions` 传输层。

    适配 DeepSeek、OpenAI 及任何遵循同一协议的网关。只用到了协议里最稳定的
    几个字段（`model` / `messages` / `temperature` / `response_format`），
    因此换服务商通常只需要改 `base_url` 与 `model`。

    `api_key` 为空时**不在这里报错**：构造失败会让整个服务起不来，
    而「没配 Key」应该是一个可诊断的接口错误。真正的拒绝发生在
    `complete()`，错误码为 `LLM_NOT_CONFIGURED`。

    `transport` 参数仅用于测试注入 `httpx.MockTransport`，生产路径保持 None。
    """

    api_key: str = ""
    base_url: str = DEFAULT_LLM_BASE_URL
    model: str = DEFAULT_LLM_MODEL
    timeout: float = 30.0
    #: 覆盖 httpx 传输层（测试用）
    transport: httpx.AsyncBaseTransport | None = None

    name = "openai-compatible"

    @property
    def endpoint(self) -> str:
        """完整的 chat completions 地址。"""
        return f"{self.base_url.rstrip('/')}/chat/completions"

    async def complete(self, *, system: str, user: str) -> str:
        if not self.api_key.strip():
            # 延迟到这里才报：让服务能正常启动，把「没配 Key」变成一个
            # 能看懂的接口错误，而不是启动期崩溃
            from app.screening.parser.base import ParserConfigError

            raise ParserConfigError(
                "LLM 解析器未配置 API Key（环境变量 LLM_API_KEY）。"
                "本服务不会退回 mock parser —— 那会让调用方误以为拿到的是模型结果。"
            )

        payload: dict[str, object] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": _TEMPERATURE,
            # 要求模型返回 JSON 对象。不支持该参数的服务商会忽略它，
            # 因此 Parser 侧仍然要从文本里提取 JSON（见 json_extraction）。
            "response_format": {"type": "json_object"},
        }

        headers = {
            "authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.post(self.endpoint, json=payload, headers=headers)
                response.raise_for_status()
        except httpx.TimeoutException as error:
            raise ParserTimeoutError(f"请求模型服务超时（{self.timeout:g} 秒）：{error}") from error
        except httpx.HTTPError as error:
            raise ParserRequestError(f"请求模型服务失败：{error}") from error

        try:
            body = response.json()
        except ValueError as error:
            raise ParserRequestError("模型服务返回内容不是合法 JSON") from error

        return extract_message_content(body)


def extract_message_content(body: object) -> str:
    """从 OpenAI 兼容的响应体里取出模型输出文本。

    结构异常时抛出 `ParserRequestError`（这是**协议层**的问题，属于传输失败，
    不是「模型说了句废话」）。字段缺失与内容为空是两件事：
    前者是上游不兼容，后者交给 Parser 判 `LLM_EMPTY_RESPONSE`。
    """
    if not isinstance(body, dict):
        raise ParserRequestError(
            f"模型服务返回结构异常：顶层应为对象，实际为 {type(body).__name__}"
        )

    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        message = body.get("error")
        detail = f"（{message}）" if message else ""
        raise ParserRequestError(f"模型服务返回结构异常：缺少 choices{detail}")

    first = choices[0]
    if not isinstance(first, dict):
        raise ParserRequestError("模型服务返回结构异常：choices[0] 不是对象")

    message = first.get("message")
    if not isinstance(message, dict):
        raise ParserRequestError("模型服务返回结构异常：choices[0].message 不是对象")

    content = message.get("content")
    if content is None:
        # 有些服务商在拒答时把内容放在 refusal / finish_reason 里
        reason = first.get("finish_reason") or message.get("refusal")
        detail = f"（finish_reason={reason}）" if reason else ""
        raise ParserRequestError(f"模型服务未返回内容{detail}")

    if not isinstance(content, str):
        raise ParserRequestError(
            f"模型服务返回结构异常：content 应为字符串，实际为 {type(content).__name__}"
        )

    return content
