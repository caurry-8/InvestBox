"""限频与错误分类的单元测试。

背景（这次要修的 bug）：原实现里
1. 完全没有节流 —— 一次 bootstrap 会连续打几百次请求，必然撞 40203；
2. 撞上之后的重试是「立刻再打一次」，等于继续撞；
3. 错误分类靠 `"限频" in str(error)` 猜，而 Tushare 把「限频」和「无权限」
   都塞在 `code=40203` 里，且**两条 msg 都含「权限」两字**
   （限频那条的尾巴是「权限的具体详情访问：…」）——
   于是限频被误判成永久失败，整个同步任务被误报成「数据源故障」。

这里把限频器、分类器、无权限短路三件事分别钉住。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator

import httpx
import pytest

from app.sync.datasource import (
    TushareApiError,
    TushareBulkClient,
    fetch_with_retry,
)
from app.sync.errors import (
    RATE_LIMIT_CODE,
    UNAUTHORIZED_APIS,
    TushareErrorKind,
    UnauthorizedApiRegistry,
    classify_tushare_error,
    error_code_for,
)
from app.sync.ratelimit import (
    DEFAULT_API_POLICIES,
    UNLIMITED,
    AsyncRateLimiter,
    RateLimiterRegistry,
    RateLimitPolicy,
    resolve_policy,
)

# ---------------------------------------------------------------- 夹具


class FakeClock:
    """可注入的假时钟：`sleep` 推进它，于是等待是确定性的、不真的睡。"""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += max(0.0, seconds)

    @property
    def total_slept(self) -> float:
        return sum(self.slept)


@pytest.fixture(autouse=True)
def _clean_unauthorized_registry() -> Iterator[None]:
    """`UNAUTHORIZED_APIS` 是进程级单例，测试之间必须清干净。"""
    UNAUTHORIZED_APIS.clear()
    try:
        yield
    finally:
        UNAUTHORIZED_APIS.clear()


def _ok(fields: list[str], items: list[list]) -> httpx.Response:
    return httpx.Response(
        200, text=json.dumps({"code": 0, "msg": "", "data": {"fields": fields, "items": items}})
    )


def _biz_error(code: int, msg: str, *, http_status: int = 200) -> httpx.Response:
    return httpx.Response(http_status, text=json.dumps({"code": code, "msg": msg, "data": None}))


#: Tushare 官方两种 40203 的真实文案（注意两条都含「权限」）
RATE_LIMIT_MSG = "抱歉，您每分钟最多访问该接口1次，权限的具体详情访问：https://tushare.pro/document/1?doc_id=108。"
#: `stock_basic` 在 121 积分下的真实配额文案
RATE_LIMIT_HOURLY_MSG = "抱歉，您每小时最多访问该接口1次，权限的具体详情访问：https://tushare.pro/document/1?doc_id=108。"
NO_PERMISSION_MSG = (
    "抱歉，您没有访问该接口的权限，权限的具体详情访问：https://tushare.pro/document/1?doc_id=108。"
)
#: **真实遇到过**的无权限措辞：`没有接口(xxx)访问权限`。
#: 它与上面那条 `没有访问该接口的权限` 是**两条不同模板** ——
#: 关键词表只收一种就会漏判，无权限于是被归到 40203 的兜底分支、记成
#: `TUSHARE_RATE_LIMITED`（这正是要修的那个 bug）。
NO_PERMISSION_INTERFACE_MSG = (
    "抱歉，您没有接口(fina_indicator)访问权限，权限的具体详情访问："
    "https://tushare.pro/document/1?doc_id=108。"
)


# ---------------------------------------------------------------- 策略


class TestRateLimitPolicy:
    def test_min_interval_derived_from_per_minute(self) -> None:
        assert RateLimitPolicy(per_minute=45).min_interval_seconds == pytest.approx(60 / 45)
        assert RateLimitPolicy(per_minute=1).min_interval_seconds == pytest.approx(60.0)
        assert RateLimitPolicy(per_minute=0).min_interval_seconds == 0.0

    def test_defaults_match_documented_quotas(self) -> None:
        """daily ≤ 45/分钟（官方 50 留余量）、daily_basic = 1/**小时**。"""
        assert resolve_policy("daily").per_minute == 45
        assert resolve_policy("daily_basic").per_minute == 1
        assert resolve_policy("daily_basic").per_hour == 1
        assert resolve_policy("daily_basic").min_interval_seconds == pytest.approx(3600.0)

    def test_stock_basic_is_unlimited(self) -> None:
        """stock_basic 每次同步只调一次（且本地有股票池时根本不请求），限速没有收益。"""
        assert resolve_policy("stock_basic") is UNLIMITED

    def test_trade_cal_is_one_per_minute(self) -> None:
        """`trade_cal` 实测是 **1 次/分钟**，绝不能再配成 UNLIMITED。

        节流器状态是**进程内**的：连续两次 `sync`（两个 CLI 进程）之间只隔几十秒时，
        第二个进程的 limiter 是全新的，`UNLIMITED` 直接放行 → 必然撞 40203。
        真实报文：`抱歉，您访问接口(trade_cal)频率超限(1次/分钟)`。
        """
        policy = resolve_policy("trade_cal")
        assert policy is not UNLIMITED
        assert policy.per_minute == 1
        assert policy.min_interval_seconds == pytest.approx(60.0)
        # 撞限频后要等满一个窗口再重试，否则刚等完间隔又超限
        assert policy.cooldown_seconds == pytest.approx(60.0)

    def test_orchestrator_policy_matches_the_documented_quota(self) -> None:
        """`build_rate_limit_policies` 也要给出同样的 trade_cal 口径。"""
        from app.config import Settings
        from app.sync.orchestrator import build_rate_limit_policies

        policies = build_rate_limit_policies(Settings(_env_file=None))

        assert policies["trade_cal"].per_minute == 1
        assert policies["trade_cal"].min_interval_seconds == pytest.approx(60.0)

    def test_orchestrator_trade_cal_policy_is_configurable(self) -> None:
        from app.config import Settings
        from app.sync.orchestrator import build_rate_limit_policies

        policies = build_rate_limit_policies(Settings(_env_file=None, sync_trade_cal_per_minute=3))

        assert policies["trade_cal"].min_interval_seconds == pytest.approx(20.0)

    def test_unknown_api_is_unlimited(self) -> None:
        assert resolve_policy("some_future_api") is UNLIMITED

    def test_registry_shares_limiter_per_api(self) -> None:
        registry = RateLimiterRegistry(DEFAULT_API_POLICIES)
        assert registry.for_api("daily") is registry.for_api("daily")
        assert registry.for_api("daily") is not registry.for_api("daily_basic")


# ---------------------------------------------------------------- 限频器


class TestAsyncRateLimiter:
    def test_unlimited_never_waits(self) -> None:
        clock = FakeClock()
        limiter = AsyncRateLimiter(UNLIMITED, clock=clock, sleep=clock.sleep)

        async def go() -> list[float]:
            return [await limiter.acquire() for _ in range(5)]

        waits = asyncio.run(go())
        assert waits == [0.0] * 5
        assert clock.slept == []

    def test_second_call_waits_min_interval(self) -> None:
        clock = FakeClock()
        limiter = AsyncRateLimiter(RateLimitPolicy(per_minute=45), clock=clock, sleep=clock.sleep)

        async def go() -> list[float]:
            return [await limiter.acquire() for _ in range(3)]

        waits = asyncio.run(go())
        interval = 60 / 45
        # 第一次不等，后两次各等一个间隔
        assert waits[0] == 0.0
        assert waits[1] == pytest.approx(interval)
        assert waits[2] == pytest.approx(interval)
        assert clock.total_slept == pytest.approx(interval * 2)

    def test_one_per_minute_waits_a_full_minute(self) -> None:
        clock = FakeClock()
        limiter = AsyncRateLimiter(RateLimitPolicy(per_minute=1), clock=clock, sleep=clock.sleep)

        async def go() -> float:
            await limiter.acquire()
            return await limiter.acquire()

        assert asyncio.run(go()) == pytest.approx(60.0)

    def test_penalize_pushes_next_allowed_forward(self) -> None:
        """撞到限频后要把下一次允许时间再往后推，避免刚等完间隔就又超限。"""
        clock = FakeClock()
        limiter = AsyncRateLimiter(RateLimitPolicy(per_minute=45), clock=clock, sleep=clock.sleep)

        async def go() -> float:
            await limiter.acquire()
            limiter.penalize(30.0)
            return await limiter.acquire()

        # 默认间隔只有 1.33s，但被罚了 30s
        assert asyncio.run(go()) == pytest.approx(30.0)

    def test_total_wait_is_accumulated(self) -> None:
        clock = FakeClock()
        limiter = AsyncRateLimiter(RateLimitPolicy(per_minute=1), clock=clock, sleep=clock.sleep)

        async def go() -> None:
            for _ in range(3):
                await limiter.acquire()

        asyncio.run(go())
        assert limiter.total_wait_seconds == pytest.approx(120.0)


# ---------------------------------------------------------------- 分类


class TestErrorClassification:
    def test_rate_limit_message_wins_over_permission_word(self) -> None:
        """限频文案里也含「权限」——必须先认出「每分钟」，否则会被误判成永久失败。"""
        kind = classify_tushare_error(
            code=RATE_LIMIT_CODE,
            message=f"Tushare 返回错误码 {RATE_LIMIT_CODE}：{RATE_LIMIT_MSG}",
        )
        assert kind is TushareErrorKind.RATE_LIMITED

    def test_permission_message_is_no_permission(self) -> None:
        kind = classify_tushare_error(
            code=RATE_LIMIT_CODE,
            message=f"Tushare 返回错误码 {RATE_LIMIT_CODE}：{NO_PERMISSION_MSG}",
        )
        assert kind is TushareErrorKind.NO_PERMISSION

    def test_interface_permission_message_is_no_permission(self) -> None:
        """真实文案 `您没有接口(fina_indicator)访问权限` 必须归为无权限。

        回归：旧关键词表只收了「没有访问该接口的权限」，漏了这条模板，
        于是它落到 40203 兜底分支被记成 `TUSHARE_RATE_LIMITED`。
        """
        kind = classify_tushare_error(
            code=RATE_LIMIT_CODE,
            message=f"Tushare 返回错误码 {RATE_LIMIT_CODE}：{NO_PERMISSION_INTERFACE_MSG}",
        )
        assert kind is TushareErrorKind.NO_PERMISSION

    def test_hourly_rate_limit_is_rate_limited(self) -> None:
        """`stock_basic` 的「每小时 1 次」必须归为限频（可等），不是无权限。

        与上面那条互为反向保护：无权限措辞收宽之后，不能把限频吞成无权限。
        """
        kind = classify_tushare_error(
            code=RATE_LIMIT_CODE,
            message=f"Tushare 返回错误码 {RATE_LIMIT_CODE}：{RATE_LIMIT_HOURLY_MSG}",
        )
        assert kind is TushareErrorKind.RATE_LIMITED

    def test_permission_templates_are_both_recognised(self) -> None:
        """两条无权限模板都要命中 —— 只认一条是这次 bug 的根因。"""
        from app.sync.errors import looks_like_permission_denied

        assert looks_like_permission_denied(NO_PERMISSION_MSG)
        assert looks_like_permission_denied(NO_PERMISSION_INTERFACE_MSG)
        # 两条限频模板都不能被误判成无权限
        assert not looks_like_permission_denied(RATE_LIMIT_MSG)
        assert not looks_like_permission_denied(RATE_LIMIT_HOURLY_MSG)

    def test_http_402_is_rate_limited(self) -> None:
        assert (
            classify_tushare_error(http_status=402, message="Tushare 请求失败：HTTP 402")
            is TushareErrorKind.RATE_LIMITED
        )

    def test_http_5xx_is_network(self) -> None:
        assert (
            classify_tushare_error(http_status=503, message="Tushare 请求失败：HTTP 503")
            is TushareErrorKind.NETWORK
        )

    def test_token_code_is_auth_failure(self) -> None:
        assert (
            classify_tushare_error(code=40001, message="Tushare 返回错误码 40001：Token 已失效")
            is TushareErrorKind.AUTH_FAILED
        )

    def test_connection_error_is_network(self) -> None:
        assert (
            classify_tushare_error(message="Tushare 请求失败：simulated connection error")
            is TushareErrorKind.NETWORK
        )

    def test_bare_40203_defaults_to_rate_limited(self) -> None:
        """没识别出文案时按限频处理（等待比永久放弃安全）。"""
        assert classify_tushare_error(code=RATE_LIMIT_CODE) is TushareErrorKind.RATE_LIMITED

    def test_error_codes_are_distinct_per_kind(self) -> None:
        assert error_code_for(TushareErrorKind.RATE_LIMITED) == "TUSHARE_RATE_LIMITED"
        assert error_code_for(TushareErrorKind.NO_PERMISSION) == "TUSHARE_NO_PERMISSION"
        assert error_code_for(TushareErrorKind.NOT_PUBLISHED) == "TUSHARE_DATA_NOT_PUBLISHED"


# ---------------------------------------------------------------- 客户端


class TestBulkClientRateLimit:
    def test_http_402_body_code_is_preserved(self) -> None:
        """Tushare 限频常返回 HTTP 402 + body 里带 40203。

        如果先 `raise_for_status()`，这个 code 就丢了 —— 只能靠状态码猜。
        """
        calls = {"n": 0}

        def handler(_request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _biz_error(RATE_LIMIT_CODE, RATE_LIMIT_MSG, http_status=402)

        client = TushareBulkClient(token="t", timeout=5, transport=httpx.MockTransport(handler))

        with pytest.raises(TushareApiError) as info:
            asyncio.run(client.fetch_daily_quotes(trade_date="2026-09-18"))

        error = info.value
        assert error.kind is TushareErrorKind.RATE_LIMITED
        assert error.tushare_code == RATE_LIMIT_CODE
        assert error.http_status == 402
        assert error.code == "TUSHARE_RATE_LIMITED"
        assert error.is_retryable is True
        assert calls["n"] == 1

    def test_daily_basic_is_throttled_to_one_per_hour(self) -> None:
        """daily_basic 的**实测**配额是 1 次/小时：两次请求之间必须等满 3600s。

        回归：早期按「1 次/分钟」建模，间隔只有 60s，比真实需求短 60 倍 ——
        同一小时内的第二次请求必然撞 40203，而等 60s 重试也毫无意义。
        """
        clock = FakeClock()
        client = TushareBulkClient(
            token="t",
            timeout=5,
            transport=httpx.MockTransport(lambda _r: _ok(["ts_code"], [["600519.SH"]])),
            clock=clock,
            sleep=clock.sleep,
        )

        async def go() -> None:
            await client.fetch_daily_basic(trade_date="2026-09-17")
            await client.fetch_daily_basic(trade_date="2026-09-18")

        asyncio.run(go())
        assert clock.total_slept == pytest.approx(3600.0)
        assert client.total_rate_limit_wait_seconds() == pytest.approx(3600.0)

    def test_daily_is_throttled_to_45_per_minute(self) -> None:
        clock = FakeClock()
        client = TushareBulkClient(
            token="t",
            timeout=5,
            transport=httpx.MockTransport(lambda _r: _ok(["ts_code"], [["600519.SH"]])),
            clock=clock,
            sleep=clock.sleep,
        )

        async def go() -> None:
            for day in ("2026-09-16", "2026-09-17", "2026-09-18"):
                await client.fetch_daily_quotes(trade_date=day)

        asyncio.run(go())
        # 3 次请求 → 2 个间隔，每个 60/45 秒
        assert clock.total_slept == pytest.approx(60 / 45 * 2)

    def test_no_permission_is_remembered_and_short_circuits(self) -> None:
        """无权限是永久性结论：第一次撞到后，同进程内一个请求都不再发。"""
        calls = {"n": 0}

        def handler(_request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _biz_error(RATE_LIMIT_CODE, NO_PERMISSION_MSG)

        registry = UnauthorizedApiRegistry()
        client = TushareBulkClient(
            token="t",
            timeout=5,
            transport=httpx.MockTransport(handler),
            unauthorized=registry,
        )

        async def go() -> list[TushareErrorKind]:
            kinds = []
            for _ in range(3):
                with pytest.raises(TushareApiError) as info:
                    await client.fetch_fina_indicator(period="20260331")
                kinds.append(info.value.kind)
            return kinds

        kinds = asyncio.run(go())
        assert kinds == [TushareErrorKind.NO_PERMISSION] * 3
        assert calls["n"] == 1, "第二次起必须在本地短路，不再发 HTTP"
        assert registry.contains("fina_indicator")

    def test_unconfigured_token_is_auth_failure(self) -> None:
        client = TushareBulkClient(token=None)

        with pytest.raises(TushareApiError) as info:
            asyncio.run(client.fetch_all_stocks())

        assert info.value.kind is TushareErrorKind.AUTH_FAILED
        assert "TUSHARE_TOKEN" in str(info.value)


# ---------------------------------------------------------------- 重试


class TestFetchWithRetryClassification:
    def test_rate_limit_waits_then_retries(self) -> None:
        """限频必须**等待**后重试，不能立刻连打。"""
        clock = FakeClock()
        calls = {"n": 0}

        def handler(_request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return _biz_error(RATE_LIMIT_CODE, RATE_LIMIT_MSG)
            return _ok(["a"], [[1]])

        client = TushareBulkClient(
            token="t",
            timeout=5,
            transport=httpx.MockTransport(handler),
            clock=clock,
            sleep=clock.sleep,
        )

        async def go() -> list:
            return await fetch_with_retry(
                lambda: client.fetch_daily_quotes(trade_date="2026-09-18"),
                sleep=clock.sleep,
                rate_limit_wait_seconds=60.0,
            )

        rows = asyncio.run(go())
        assert rows == [{"a": 1}]
        assert calls["n"] == 2
        # 60s 是限频等待；另外限频器自己也会加 ~1.33s 的间隔等待
        assert clock.total_slept >= 60.0

    def test_no_permission_is_not_retried(self) -> None:
        calls = {"n": 0}

        def handler(_request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return _biz_error(RATE_LIMIT_CODE, NO_PERMISSION_MSG)

        client = TushareBulkClient(token="t", timeout=5, transport=httpx.MockTransport(handler))

        async def go() -> None:
            await fetch_with_retry(
                lambda: client.fetch_fina_indicator(period="20260331"),
                sleep=asyncio.sleep,
            )

        with pytest.raises(TushareApiError) as info:
            asyncio.run(go())

        assert info.value.kind is TushareErrorKind.NO_PERMISSION
        assert calls["n"] == 1, "无权限不该重试"

    def test_network_error_uses_exponential_backoff(self) -> None:
        clock = FakeClock()
        calls = {"n": 0}

        def handler(_request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            raise httpx.ConnectError("simulated connection error")

        client = TushareBulkClient(
            token="t",
            timeout=5,
            transport=httpx.MockTransport(handler),
            clock=clock,
            sleep=clock.sleep,
        )

        async def go() -> None:
            await fetch_with_retry(
                lambda: client.fetch_all_stocks(),
                initial_backoff_seconds=0.5,
                sleep=clock.sleep,
            )

        with pytest.raises(TushareApiError):
            asyncio.run(go())

        assert calls["n"] == 3
        assert clock.slept == [0.5, 1.0]
