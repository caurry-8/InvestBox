"""按接口独立的 Tushare 限频控制。

为什么需要它：Tushare 的频次限制是**按接口**给的，不同接口差异极大 ——

| 接口 | 121 积分下的真实配额 | 本模块默认策略 |
| --- | --- | --- |
| `daily` | 50 次/分钟 | **45 次/分钟**（留安全余量） |
| `daily_basic` | 1 次/分钟 | **1 次/分钟** |
| `stock_basic` / `trade_cal` | 每次同步只调一次 | 不限制 |
| `fina_indicator` | 无权限 | 1 次/分钟（并靠 no_permission 短路） |

之前的实现里完全没有节流：一次 bootstrap 会对 `daily_basic` 连续打几百次请求，
必然撞上 40203；撞上之后重试逻辑又是「立刻再打一次」，等于继续撞。
本模块把「两次请求之间至少间隔多久」显式建模出来，让调用方**在发请求之前**等待，
而不是撞墙之后再补救。

设计要点：

1. **只控制「请求开始」的间隔**，不控制并发数 —— 同步是串行的；
2. **时钟与 sleep 可注入**，测试用假时钟，跑起来是确定性的、不真的睡；
3. **`penalize`**：被数据源明确告知限频后，把「下次允许时间」再往后推，
   避免「刚等到间隔就到、结果又超限」的抖动。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

#: 一小时的秒数（不需要，保留 60 作为窗口长度常量更清晰）
WINDOW_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class RateLimitPolicy:
    """单个 Tushare 接口的限频策略。"""

    #: 每分钟最多多少次；`<= 0` 表示不限制
    per_minute: int = 0

    #: 撞到限频后**至少**等待多久再重试（秒）
    retry_wait_seconds: float = 60.0

    @property
    def min_interval_seconds(self) -> float:
        """两次请求之间的最小间隔。"""
        if self.per_minute <= 0:
            return 0.0
        return WINDOW_SECONDS / self.per_minute

    @property
    def is_limited(self) -> bool:
        return self.per_minute > 0


#: 无限制策略（常量，避免每处都 new 一个）
UNLIMITED = RateLimitPolicy(per_minute=0)

#: 121 积分账号下的**保守**默认策略。
#: 取值有意低于 Tushare 公布值：同步是后台任务，宁可慢一点也不要撞 40203。
DEFAULT_API_POLICIES: dict[str, RateLimitPolicy] = {
    # stock_basic / trade_cal 每次同步只调用一次，限频没有意义
    "stock_basic": UNLIMITED,
    "trade_cal": UNLIMITED,
    # daily 官方 50 次/分钟 → 用 45 留出余量
    "daily": RateLimitPolicy(per_minute=45),
    # daily_basic 官方 1 次/分钟 → 必须严格按 60s 间隔
    "daily_basic": RateLimitPolicy(per_minute=1),
    # fina_indicator / dividend 都是低频接口
    "fina_indicator": RateLimitPolicy(per_minute=1),
    "dividend": RateLimitPolicy(per_minute=1),
}


def resolve_policy(
    api_name: str,
    policies: dict[str, RateLimitPolicy] | None = None,
) -> RateLimitPolicy:
    """取某个接口的策略；未登记的一律按「不限制」处理。

    未登记 = 没被证明会被限频，此时加限速只会拖慢同步而没有收益。
    """
    table = DEFAULT_API_POLICIES if policies is None else policies
    return table.get(api_name, UNLIMITED)


class AsyncRateLimiter:
    """串行请求用的最小间隔节流器。

    用法：

    ```python
    limiter = AsyncRateLimiter(RateLimitPolicy(per_minute=45))
    await limiter.acquire()      # 必要的话在这里等
    await do_request()
    ```

    注入 `clock` / `sleep` 的唯一目的是可测试性 —— 生产路径用真实时钟。
    """

    def __init__(
        self,
        policy: RateLimitPolicy,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._policy = policy
        self._clock = clock
        self._sleep = sleep
        #: 下一次允许发起请求的时间点（None 表示还没有发过请求）
        self._next_allowed_at: float | None = None
        #: 累计等待秒数（便于在测试与日志里断言「确实等了」）
        self._total_wait = 0.0

    @property
    def policy(self) -> RateLimitPolicy:
        return self._policy

    @property
    def total_wait_seconds(self) -> float:
        return self._total_wait

    async def acquire(self) -> float:
        """等待到允许发请求为止；返回本次实际等待的秒数。"""
        interval = self._policy.min_interval_seconds
        if interval <= 0:
            return 0.0

        now = self._clock()
        if self._next_allowed_at is None:
            self._next_allowed_at = now
        wait = self._next_allowed_at - now
        if wait > 0:
            await self._sleep(wait)
            self._total_wait += wait
            now = self._clock()
        self._next_allowed_at = now + interval
        return max(0.0, wait)

    def penalize(self, seconds: float | None = None) -> None:
        """被数据源告知超限后，把下一次允许时间再往后推。

        `seconds` 省略时用策略里的 `retry_wait_seconds`。
        """
        delay = self._policy.retry_wait_seconds if seconds is None else max(0.0, seconds)
        base = self._clock()
        current = self._next_allowed_at
        candidate = base + delay
        self._next_allowed_at = candidate if current is None else max(current, candidate)


class RateLimiterRegistry:
    """按 `api_name` 持有 limiter，保证同一接口跨调用共享节流状态。"""

    def __init__(
        self,
        policies: dict[str, RateLimitPolicy] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._policies = DEFAULT_API_POLICIES if policies is None else policies
        self._clock = clock
        self._sleep = sleep
        self._limiters: dict[str, AsyncRateLimiter] = {}

    def for_api(self, api_name: str) -> AsyncRateLimiter:
        limiter = self._limiters.get(api_name)
        if limiter is None:
            limiter = AsyncRateLimiter(
                resolve_policy(api_name, self._policies),
                clock=self._clock,
                sleep=self._sleep,
            )
            self._limiters[api_name] = limiter
        return limiter

    def total_wait_seconds(self) -> float:
        return sum(item.total_wait_seconds for item in self._limiters.values())


__all__ = [
    "DEFAULT_API_POLICIES",
    "UNLIMITED",
    "WINDOW_SECONDS",
    "AsyncRateLimiter",
    "RateLimitPolicy",
    "RateLimiterRegistry",
    "resolve_policy",
]
