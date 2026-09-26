"""Tushare HTTP 层的错误信息与分类。

回归 `experiments/acceptance_2026-09-25/REPORT.md` 问题 2：一次真实同步里
13 个日期失败，但落库的消息是**空的** `Tushare 请求失败：`（冒号后什么都没有）——
真实响应其实是 `HTTP 403 Forbidden`。成因有两条：

1. `f"...：{httpx_error}"` 里 httpx 传输异常的 `str()` 是空串
   （连接被中途关闭 / 读 body 失败时很常见）；
2. 那条分支**不传 `http_status`**，于是 403 丢掉状态码 → 被关键词兜底判成
   可重试的网络故障 → 每个失败日期白重试 3 次。

这里钉住：状态码与接口名必须保留；403 按既有分类体系归到 `AUTH_FAILED`（终态）；
终态错误不得重试。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest

from app.datasource.base import ProviderRequestError
from app.datasource.tushare import post_tushare_api
from app.sync.datasource import (
    TushareApiError,
    TushareBulkClient,
    fetch_with_retry,
)
from app.sync.errors import TushareErrorKind

# ---------------------------------------------------------------- 夹具


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += max(0.0, seconds)


class _FailingStream(httpx.AsyncByteStream):
    """响应头已到、读 body 时连接被关掉 —— httpx 异常的 `str()` 是空串。"""

    async def __aiter__(self) -> AsyncIterator[bytes]:  # pragma: no cover
        raise httpx.ReadError("")
        yield b""

    async def aclose(self) -> None:
        return None


def _payload(api_name: str = "daily") -> dict[str, object]:
    return {"api_name": api_name, "token": "t", "params": {}, "fields": ""}


def _request(transport: httpx.MockTransport) -> ProviderRequestError:
    with pytest.raises(ProviderRequestError) as excinfo:
        asyncio.run(post_tushare_api(_payload(), timeout=5, transport=transport))
    return excinfo.value


# ---------------------------------------------------------------- HTTP 403


class TestHttp403KeepsEnoughInformation:
    def test_plain_403_keeps_status_api_name_and_body(self) -> None:
        transport = httpx.MockTransport(
            lambda request: httpx.Response(403, text="Forbidden: ip not allowed")
        )

        error = _request(transport)

        assert error.http_status == 403
        message = str(error)
        assert "HTTP 403" in message
        assert "接口=daily" in message
        # 非 JSON 的响应体也要留一份摘录，便于诊断
        assert "Forbidden" in message

    def test_body_read_failure_still_reports_the_status(self) -> None:
        """**核心回归**：响应头是 403、body 读失败时，消息不能是空的。"""
        transport = httpx.MockTransport(
            lambda request: httpx.Response(403, stream=_FailingStream())
        )

        error = _request(transport)

        assert error.http_status == 403
        message = str(error)
        # 旧实现是 `Tushare 请求失败：`（空），这里必须有两个关键信息
        assert message.startswith("Tushare 请求失败：")
        assert message != "Tushare 请求失败："
        assert "HTTP 403" in message
        assert "接口=daily" in message
        # httpx 异常自身没有文本 → 退化为异常类名
        assert "ReadError" in message

    def test_transport_error_without_any_response_is_never_empty(self) -> None:
        """连响应头都没拿到时，消息也要有内容（绝不能是空串）。"""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("")

        transport = httpx.MockTransport(handler)

        error = _request(transport)

        assert error.http_status is None
        message = str(error)
        assert message != "Tushare 请求失败："
        assert "ConnectError" in message
        assert "接口=daily" in message


# ---------------------------------------------------------------- 分类与重试


class TestHttp403Classification:
    def test_403_is_auth_failed_not_a_retryable_network_error(self) -> None:
        clock = FakeClock()
        transport = httpx.MockTransport(lambda request: httpx.Response(403, text="Forbidden"))
        client = TushareBulkClient(
            token="t", timeout=5, transport=transport, clock=clock, sleep=clock.sleep
        )

        with pytest.raises(TushareApiError) as excinfo:
            asyncio.run(client.fetch_daily_quotes(trade_date="2026-09-24"))

        error = excinfo.value
        assert error.kind is TushareErrorKind.AUTH_FAILED
        assert error.http_status == 403
        assert error.is_retryable is False
        assert "403" in str(error)

    def test_403_is_not_retried(self) -> None:
        """终态错误只打一次 —— 旧实现每个失败日期要白打 3 次。"""
        clock = FakeClock()
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(json.loads(request.content).get("api_name"))
            return httpx.Response(403, text="Forbidden")

        transport = httpx.MockTransport(handler)
        client = TushareBulkClient(
            token="t", timeout=5, transport=transport, clock=clock, sleep=clock.sleep
        )

        with pytest.raises(TushareApiError):
            asyncio.run(
                fetch_with_retry(
                    lambda: client.fetch_daily_quotes(trade_date="2026-09-24"),
                    sleep=clock.sleep,
                )
            )

        assert calls == ["daily"]
        assert clock.slept == []

    def test_body_read_failure_is_also_classified_as_auth_failed(self) -> None:
        clock = FakeClock()
        transport = httpx.MockTransport(
            lambda request: httpx.Response(403, stream=_FailingStream())
        )
        client = TushareBulkClient(
            token="t", timeout=5, transport=transport, clock=clock, sleep=clock.sleep
        )

        with pytest.raises(TushareApiError) as excinfo:
            asyncio.run(client.fetch_daily_quotes(trade_date="2026-09-24"))

        assert excinfo.value.kind is TushareErrorKind.AUTH_FAILED
        assert "HTTP 403" in str(excinfo.value)


# ---------------------------------------------------------------- 既有行为不回归


class TestExistingClassificationsAreUnchanged:
    def test_40203_rate_limit_is_still_retryable(self) -> None:
        """40203 + 「频率超限」文案仍然是限频（可重试），不能被 403 的改动带偏。"""
        body = {
            "code": 40203,
            "msg": (
                "抱歉，您访问接口(daily)频率超限(1次/分钟)，"
                "具体频次详情：https://tushare.pro/document/1?doc_id=108。"
            ),
            "data": None,
        }
        transport = httpx.MockTransport(lambda request: httpx.Response(402, text=json.dumps(body)))

        error = _request(transport)

        assert error.tushare_code == 40203
        assert error.http_status == 402
        assert "接口=daily" in str(error)

    def test_40203_no_permission_is_still_terminal(self) -> None:
        body = {
            "code": 40203,
            "msg": (
                "抱歉，您没有接口(fina_indicator)访问权限，"
                "权限的具体详情访问：https://tushare.pro/document/1?doc_id=108。"
            ),
            "data": None,
        }
        clock = FakeClock()
        transport = httpx.MockTransport(lambda request: httpx.Response(402, text=json.dumps(body)))
        client = TushareBulkClient(
            token="t", timeout=5, transport=transport, clock=clock, sleep=clock.sleep
        )

        with pytest.raises(TushareApiError) as excinfo:
            asyncio.run(client.fetch_daily_basic(trade_date="2026-09-24"))

        error = excinfo.value
        assert error.kind is TushareErrorKind.NO_PERMISSION
        assert error.is_retryable is False
        # 无权限要登记短路，同进程内不再请求该接口
        assert client._unauthorized.contains("daily_basic")  # noqa: SLF001

    def test_success_response_is_parsed_as_before(self) -> None:
        body = {
            "code": 0,
            "msg": "",
            "data": {
                "fields": ["ts_code", "trade_date", "close"],
                "items": [["600519.SH", "20260924", 1500.0]],
            },
        }
        transport = httpx.MockTransport(lambda request: httpx.Response(200, text=json.dumps(body)))

        result = asyncio.run(post_tushare_api(_payload(), timeout=5, transport=transport))

        assert result["data"]["items"] == [["600519.SH", "20260924", 1500.0]]
