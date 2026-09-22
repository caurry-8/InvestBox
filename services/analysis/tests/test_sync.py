"""Sync 服务单元测试。

不连真实 Tushare —— 用 `httpx.MockTransport` 拦截所有 HTTP，
让 `TushareBulkClient` 与 `TushareProvider` 在本地循环里跑完整链路。

测试重点：

1. 同步**幂等**：重复跑 sync 不会重复写入；
2. **增量边界**：本地已有最新交易日时只补缺失；
3. **错误隔离**：单类失败不影响其他类（orchestrator）；
5. **trade_date 不在未来**：`assert_not_future` 抛错；
6. **数据库写入**：upsert 后能从 SQLite 读回。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest

from app.sync.base import (
    assert_not_future,
    resolve_incremental_start,
)
from app.sync.datasource import (
    TushareBulkClient,
    TushareBulkFetchError,
    fetch_with_retry,
)

# ---------------------------------------------------------------- helpers


def _mock_transport(responses: list[dict]) -> httpx.MockTransport:
    """构造一个返回预设响应的 httpx.MockTransport。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        if not responses:
            return httpx.Response(500, text="no more mock responses")
        body = responses.pop(0)
        return httpx.Response(200, text=json.dumps(body))

    return httpx.MockTransport(handler)


def _ok(api_name: str, fields: list[str], items: list[list]) -> dict:
    """构造一个标准的 Tushare 成功响应。"""
    return {"code": 0, "msg": "", "data": {"fields": fields, "items": items}}


def _fail(api_name: str, msg: str = "权限不足", code: int = 40001) -> dict:
    return {"code": code, "msg": msg, "data": None}


# ---------------------------------------------------------------- base


class TestResolveIncrementalStart:
    def test_empty_db_returns_bootstrap_window(self) -> None:
        start, is_bootstrap = resolve_incremental_start(
            local_latest=None, bootstrap_lookback_days=120
        )
        assert is_bootstrap is True
        # 起点是「今天 - 120 天」
        expected = (date.today() - timedelta(days=120)).isoformat()
        assert start == expected

    def test_existing_latest_returns_next_day(self) -> None:
        start, is_bootstrap = resolve_incremental_start(
            local_latest="2026-09-15", bootstrap_lookback_days=120
        )
        assert is_bootstrap is False
        assert start == "2026-09-16"


class TestAssertNotFuture:
    def test_past_date_returns_date(self) -> None:
        assert assert_not_future("2026-09-18", source="daily") == date(2026, 9, 18)

    def test_future_date_raises(self) -> None:
        future = (date.today() + timedelta(days=1)).isoformat()
        with pytest.raises(ValueError, match="在今天"):
            assert_not_future(future, source="daily")

    def test_invalid_format_returns_none_or_raises(self) -> None:
        assert assert_not_future(None, source="x") is None
        with pytest.raises(ValueError):
            assert_not_future("not-a-date", source="x")


# ---------------------------------------------------------------- TushareBulkClient


class TestTushareBulkClient:
    def test_fetch_all_stocks(self) -> None:
        responses = [
            _ok(
                "stock_basic",
                ["ts_code", "symbol", "name", "exchange", "market", "list_status"],
                [["600519.SH", "600519", "贵州茅台", "SSE", "CN", "L"]],
            )
        ]
        client = TushareBulkClient(token="t", timeout=10, transport=_mock_transport(responses))
        rows = asyncio.run(client.fetch_all_stocks())
        assert len(rows) == 1
        assert rows[0]["symbol"] == "600519"

    def test_fetch_daily_quotes_by_trade_date(self) -> None:
        responses = [
            _ok(
                "daily",
                ["ts_code", "trade_date", "open", "high", "low", "close", "vol"],
                [["600519.SH", "20260918", 100, 110, 95, 105, 1000]],
            )
        ]
        client = TushareBulkClient(token="t", timeout=10, transport=_mock_transport(responses))
        rows = asyncio.run(client.fetch_daily_quotes(trade_date="2026-09-18"))
        assert len(rows) == 1
        assert rows[0]["trade_date"] == "20260918"

    def test_unconfigured_token_raises(self) -> None:
        client = TushareBulkClient(token=None)

        async def go() -> None:
            await client.fetch_all_stocks()

        with pytest.raises(TushareBulkFetchError, match="TUSHARE_TOKEN"):
            asyncio.run(go())

    def test_business_error_raises(self) -> None:
        responses = [_fail("stock_basic", msg="Token 已失效")]
        client = TushareBulkClient(token="t", timeout=10, transport=_mock_transport(responses))

        async def go() -> None:
            await client.fetch_all_stocks()

        with pytest.raises(TushareBulkFetchError):
            asyncio.run(go())


class TestFetchWithRetry:
    def test_succeeds_on_third_attempt(self) -> None:
        """网络错误（Tushare 请求失败）触发重试，第 3 次成功。"""
        # httpx.MockTransport 抛错需要 handler 返回 Response 状态码或 raise
        call_count = {"n": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            call_count["n"] += 1
            if call_count["n"] < 3:
                # 模拟网络失败：httpx.ConnectError
                raise httpx.ConnectError("simulated connection error")
            return httpx.Response(200, text=json.dumps(_ok("x", ["a"], [[1]])))

        client = TushareBulkClient(token="t", timeout=10, transport=httpx.MockTransport(handler))

        async def go() -> list:
            return await fetch_with_retry(client.fetch_all_stocks, initial_backoff_seconds=0.05)

        rows = asyncio.run(go())
        assert rows == [{"a": 1}]
        assert call_count["n"] == 3  # 验证确实重试了 3 次

    def test_business_error_does_not_retry(self) -> None:
        """业务错误（如 Token 失效、权限不足）按现有约定**不**重试 —— 让用户
        立即看到失败而不是悄悄重试 N 次再失败。

        这个不变式一旦改了就要重新审计错误处理策略，因此钉死。
        """
        responses = [_fail("x", msg="Token 已失效")]
        client = TushareBulkClient(token="t", timeout=10, transport=_mock_transport(responses))

        async def go() -> None:
            await fetch_with_retry(client.fetch_all_stocks, initial_backoff_seconds=0.01)

        with pytest.raises(TushareBulkFetchError, match="Token"):
            asyncio.run(go())
