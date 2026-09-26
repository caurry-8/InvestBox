"""Tushare 同步专用批量客户端。

设计目的：

- 现有 `app.datasource.tushare_*` Provider 都是为**筛选引擎**设计的：
  按 `symbol` 取行情、按 `symbol` 取财务；5000+ 标的逐只循环会
  拖到几小时，且触发限频。
- 同步需要**按交易日批量**（一个 `trade_date` 一把拿到全 A 股）、
  **按报告期批量**（一个 `period` 拿到全 A 股财报），与逐只模式
  完全不同的请求节奏。
- 这里只放同步服务需要的"按维度批量"接口，与现有 Provider 并列，
  不替代、不污染 `app.datasource` 抽象。

限频（本模块的核心职责之一）：

- 每个 Tushare 接口有**独立的**节流器（见 `app.sync.ratelimit`）：
  `daily` 45 次/分钟、`daily_basic` **1 次/小时**（实测配额），
  都是官方配额往下留余量后的值；
- 节流发生在**发请求之前**，而不是撞墙之后再补救；
- 撞到限频后由 `fetch_with_retry` **等待**而不是立刻重打；
  小时级限频的接口（latest-only 的 `daily_basic`）直接传 `max_attempts=1`
  —— 一小时窗口内重试没有任何意义，只会白等 + 白打一次请求；
- 无权限接口第一次撞到就登记进 `UnauthorizedApiRegistry`，
  之后同一进程内**一个请求都不再发**。

网络层：

- 共用 `app.datasource.tushare.post_tushare_api`，错误码与限频处理
  与现有 Provider 完全一致；
- 单一连接 = 不复用；每次请求都新建一个 `httpx.AsyncClient`，
  简单可测，避免长连接跨上下文问题。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import httpx

from app.datasource.base import ProviderRequestError
from app.datasource.tushare import post_tushare_api
from app.sync.errors import (
    RETRYABLE_KINDS,
    UNAUTHORIZED_APIS,
    TushareErrorKind,
    UnauthorizedApiRegistry,
    classify_tushare_error,
    error_code_for,
)
from app.sync.ratelimit import (
    DEFAULT_API_POLICIES,
    AsyncRateLimiter,
    RateLimiterRegistry,
    RateLimitPolicy,
)

logger = logging.getLogger(__name__)

#: 全 A 股 universe 默认超时（5000+ 标的可能跑几十秒）
DEFAULT_BULK_TIMEOUT = 30.0

#: 网络类失败时的默认重试次数
DEFAULT_MAX_ATTEMPTS = 3

#: 只请求一次的接口（如 latest-only 的 `daily_basic`）用这个：
#: 121 积分下 daily_basic 是 1 次/小时，重试只会白等 + 白打一次请求。
SINGLE_ATTEMPT = 1

#: 限频时默认等待秒数（大多数 Tushare 限频窗口是 1 分钟）
DEFAULT_RATE_LIMIT_WAIT_SECONDS = 60.0


class TushareBulkFetchError(RuntimeError):
    """同步批量请求失败。"""

    code: str = "TUSHARE_BULK_FAILED"

    def __init__(self, message: str, *, api_name: str | None = None) -> None:
        super().__init__(message)
        self.api_name = api_name


class TushareApiError(TushareBulkFetchError):
    """**已分类**的 Tushare 请求失败。

    比基类多带三个信息，让上层能做正确决策而不是靠字符串猜：

    - `kind`：限频 / 无权限 / 尚未发布 / 网络 / …（见 `TushareErrorKind`）
    - `tushare_code`：Tushare 原始业务码（40203 等）
    - `http_status`：HTTP 状态码（限频时 Tushare 常返回 402）
    """

    def __init__(
        self,
        message: str,
        *,
        kind: TushareErrorKind,
        api_name: str | None = None,
        tushare_code: int | None = None,
        http_status: int | None = None,
        retry_after_seconds: float = DEFAULT_RATE_LIMIT_WAIT_SECONDS,
    ) -> None:
        super().__init__(message, api_name=api_name)
        self.kind = kind
        self.tushare_code = tushare_code
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds
        #: 落库用的错误码，例如 `TUSHARE_RATE_LIMITED`
        self.code = error_code_for(kind)

    @property
    def is_retryable(self) -> bool:
        return self.kind in RETRYABLE_KINDS


class TushareBulkClient:
    """Tushare 同步专用批量客户端。

    用法：

    ```python
    client = TushareBulkClient(token=settings.tushare_token)
    stocks = await client.fetch_all_stocks()
    for d in trade_dates:
        rows = await client.fetch_daily_quotes(trade_date=d)
    ```

    限频状态由 `RateLimiterRegistry` 按接口持有，所以**同一个 client 实例
    要被整个同步过程复用** —— 每次新建 client 会丢失节流进度。
    """

    def __init__(
        self,
        token: str | None,
        *,
        timeout: float = DEFAULT_BULK_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
        policies: dict[str, RateLimitPolicy] | None = None,
        unauthorized: UnauthorizedApiRegistry | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._token = (token or "").strip()
        self._timeout = timeout
        self._transport = transport
        self._sleep = sleep
        self._unauthorized = unauthorized if unauthorized is not None else UNAUTHORIZED_APIS
        self._limiters = RateLimiterRegistry(
            DEFAULT_API_POLICIES if policies is None else policies,
            clock=clock,
            sleep=sleep,
        )

    @property
    def is_configured(self) -> bool:
        return bool(self._token)

    @property
    def token(self) -> str:
        return self._token

    @property
    def timeout(self) -> float:
        return self._timeout

    @property
    def limiters(self) -> RateLimiterRegistry:
        return self._limiters

    @property
    def sleep(self) -> Callable[[float], Awaitable[None]]:
        """本 client 注入的 sleep。

        暴露出来是为了让**不经过 client 自身节流器**的调用方（例如
        `app.sync.date_loop.fetch_window_trade_dates` 里 `fetch_with_retry`
        的限频等待）也能复用同一份 sleep —— 否则测试注入的假 sleep 管不到那里，
        `trade_cal` 撞限频时会真的睡满一个窗口。
        """
        return self._sleep

    def total_rate_limit_wait_seconds(self) -> float:
        """本次同步因为限频累计等待了多少秒（便于写进 sync 备注）。"""
        return self._limiters.total_wait_seconds()

    def limiter_for(self, api_name: str) -> AsyncRateLimiter:
        return self._limiters.for_api(api_name)

    # ---------------------------------------------------------------- universe

    async def fetch_all_stocks(self) -> list[dict[str, Any]]:
        """股票基础信息（`stock_basic`），全状态（L/D/P）一次拿全。"""
        return await self._post(
            "stock_basic",
            params={},  # 不指定 list_status → Tushare 默认全部
            fields="ts_code,symbol,name,fullname,cnspell,exchange,market,curr_type,list_status,list_date",
        )

    # ---------------------------------------------------------------- quotes

    async def fetch_daily_quotes(self, *, trade_date: str) -> list[dict[str, Any]]:
        """按交易日拉全 A 股日线行情。

        Tushare `daily` 在不传 `ts_code` 时按交易日拉全部 stock；
        传 `trade_date=YYYYMMDD` 即限定那一天。

        返回字段：`ts_code, trade_date, open, high, low, close, pre_close, pct_chg, vol, amount`

        注意 `pct_chg`（涨跌幅）来自 `daily` —— 按数据契约，涨跌幅的**唯一来源**
        是 `daily`，`daily_basic` 只提供换手率与量比。
        """
        return await self._post(
            "daily",
            params={"trade_date": _to_tushare_date(trade_date)},
            fields="ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount",
        )

    async def fetch_daily_quotes_range(
        self,
        *,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """按日期间隔拉全 A 股日线行情（一次性区间）。

        适用于 bootstrap 时一次拉够 120 个自然日。
        注意：Tushare 在区间模式下返回的是**所有匹配标的**在该区间内的全部记录。
        """
        return await self._post(
            "daily",
            params={
                "start_date": _to_tushare_date(start_date),
                "end_date": _to_tushare_date(end_date),
            },
            fields="ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount",
        )

    # ---------------------------------------------------------------- basic

    async def fetch_daily_basic(self, *, trade_date: str) -> list[dict[str, Any]]:
        """按交易日拉全 A 股每日指标。

        字段：`ts_code, trade_date, close, pct_chg, turnover_rate, turnover_rate_f,
        volume_ratio, pe, pe_ttm, pb, ps, ps_ttm, total_share, float_share,
        free_share, total_mv, circ_mv`。
        """
        return await self._post(
            "daily_basic",
            params={"trade_date": _to_tushare_date(trade_date)},
            fields=(
                "ts_code,trade_date,close,pct_chg,turnover_rate,turnover_rate_f,volume_ratio,"
                "pe,pe_ttm,pb,ps,ps_ttm,total_share,float_share,free_share,total_mv,circ_mv"
            ),
        )

    async def fetch_daily_basic_range(
        self,
        *,
        start_date: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        """按日期间隔拉全 A 股每日指标。"""
        return await self._post(
            "daily_basic",
            params={
                "start_date": _to_tushare_date(start_date),
                "end_date": _to_tushare_date(end_date),
            },
            fields=(
                "ts_code,trade_date,close,pct_chg,turnover_rate,turnover_rate_f,volume_ratio,"
                "pe,pe_ttm,pb,ps,ps_ttm,total_share,float_share,free_share,total_mv,circ_mv"
            ),
        )

    # ---------------------------------------------------------------- financial

    async def fetch_fina_indicator(
        self,
        *,
        period: str | None = None,
        ann_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """拉全 A 股财务指标。

        至少传一个限定条件，避免一次性把整张表拉回来：
        - `period=YYYYMMDD`：报告期
        - `ann_date=YYYYMMDD`：公告日
        - `start_date` + `end_date`：公告日 / 报告期区间
        """
        params: dict[str, object] = {}
        if period:
            params["period"] = _to_tushare_date(period)
        if ann_date:
            params["ann_date"] = _to_tushare_date(ann_date)
        if start_date:
            params["start_date"] = _to_tushare_date(start_date)
        if end_date:
            params["end_date"] = _to_tushare_date(end_date)
        if not params:
            raise ValueError("fina_indicator 必须指定 period / ann_date / start_date+end_date 之一")
        return await self._post(
            "fina_indicator",
            params=params,
            fields=(
                "ts_code,ann_date,end_date,roe,or_yoy,op_yoy,dt_yoy,"
                "revenue,net_profit,ocf,debt_to_assets"
            ),
        )

    # ---------------------------------------------------------------- dividend

    async def fetch_dividend(self, *, ann_date: str | None = None) -> list[dict[str, Any]]:
        """分红送股（`dividend`）—— 用于补 `dividend_yield`。

        字段：`ts_code, end_date, ann_date, div_proc, stk_div, cash_div,
        cash_div_tax, record_date, ex_date`
        """
        params: dict[str, object] = {}
        if ann_date:
            params["ann_date"] = _to_tushare_date(ann_date)
        return await self._post(
            "dividend",
            params=params,
            fields=(
                "ts_code,end_date,ann_date,div_proc,stk_div,cash_div,cash_div_tax,record_date,ex_date"
            ),
        )

    # ---------------------------------------------------------------- 交易日历

    async def fetch_trade_calendar(
        self,
        *,
        start_date: str,
        end_date: str,
    ) -> list[str]:
        """返回区间内所有 `is_open=1` 的交易日（YYYY-MM-DD）。

        用于：增量同步时只取「应该同步的日期」，把周末 / 节假日过滤掉。
        """
        rows = await self._post(
            "trade_cal",
            params={
                "exchange": "SSE",
                "start_date": _to_tushare_date(start_date),
                "end_date": _to_tushare_date(end_date),
                "is_open": "1",
            },
            fields="cal_date,is_open",
        )
        out: list[str] = []
        for row in rows:
            text = str(row.get("cal_date") or "")
            if len(text) == 8 and text.isdigit():
                out.append(f"{text[:4]}-{text[4:6]}-{text[6:]}")
        return out

    # ---------------------------------------------------------------- 内部

    async def _post(
        self,
        api_name: str,
        *,
        params: dict[str, object],
        fields: str,
    ) -> list[dict[str, Any]]:
        if not self._token:
            raise TushareApiError(
                "未配置 TUSHARE_TOKEN",
                api_name=api_name,
                kind=TushareErrorKind.AUTH_FAILED,
            )

        # 已知无权限的接口：一个请求都不发。
        # 没有权限是永久性事实，再撞一次只会浪费配额并制造噪音日志。
        if self._unauthorized.contains(api_name):
            reason = self._unauthorized.reason(api_name) or "权限不足"
            raise TushareApiError(
                f"{api_name} 已确认无权限，本次不再请求（{reason}）",
                api_name=api_name,
                kind=TushareErrorKind.NO_PERMISSION,
            )

        limiter = self._limiters.for_api(api_name)
        waited = await limiter.acquire()
        if waited > 0:
            logger.info("Tushare %s 限频节流：等待 %.1fs 后发起请求", api_name, waited)

        payload = {
            "api_name": api_name,
            "token": self._token,
            "params": params,
            "fields": fields,
        }
        try:
            body = await post_tushare_api(payload, timeout=self._timeout, transport=self._transport)
        except ProviderRequestError as error:
            api_error = self._classify(error, api_name=api_name, limiter=limiter)
            raise api_error from error
        except Exception as error:  # noqa: BLE001 — 兜底：转成带分类的同步错
            raise self._classify_unexpected(error, api_name=api_name) from error

        return _rows_from_body(body)

    def _classify(
        self,
        error: ProviderRequestError,
        *,
        api_name: str,
        limiter: AsyncRateLimiter | None = None,
    ) -> TushareApiError:
        """把 Provider 层的异常翻译成带分类的同步异常，并维护副作用。"""
        return self._build_api_error(
            message=str(error),
            api_name=api_name,
            tushare_code=getattr(error, "tushare_code", None),
            http_status=getattr(error, "http_status", None),
            limiter=limiter,
        )

    def _classify_unexpected(self, error: Exception, *, api_name: str) -> TushareApiError:
        return self._build_api_error(
            message=str(error) or error.__class__.__name__,
            api_name=api_name,
            tushare_code=None,
            http_status=None,
            limiter=None,
        )

    def _build_api_error(
        self,
        *,
        message: str,
        api_name: str,
        tushare_code: int | None,
        http_status: int | None,
        limiter: AsyncRateLimiter | None,
    ) -> TushareApiError:
        kind = classify_tushare_error(
            code=tushare_code,
            message=message,
            http_status=http_status,
        )
        wait = DEFAULT_RATE_LIMIT_WAIT_SECONDS
        if limiter is not None:
            # 用 cooldown（= max(retry_wait, 一个完整窗口)）而不是裸的 retry_wait：
            # daily_basic 是 1 次/小时，只等 60s 再重试必然还是超限。
            wait = limiter.policy.cooldown_seconds
            if kind is TushareErrorKind.RATE_LIMITED:
                # 被明确告知超限：把下一次允许时间再往后推，避免刚等完间隔又超限
                limiter.penalize()
        if kind is TushareErrorKind.NO_PERMISSION:
            # 永久性结论，登记后本进程内不再请求该接口
            self._unauthorized.mark(api_name, message)
        return TushareApiError(
            message,
            api_name=api_name,
            kind=kind,
            tushare_code=tushare_code,
            http_status=http_status,
            retry_after_seconds=wait,
        )


def _rows_from_body(body: dict[str, Any]) -> list[dict[str, Any]]:
    """把 Tushare 顶层响应解出 `{field: value}` 列表。"""
    data = body.get("data")
    if not isinstance(data, dict):
        return []
    fields = data.get("fields")
    items = data.get("items")
    if not isinstance(fields, list) or not isinstance(items, list):
        return []
    field_names = [str(name) for name in fields]
    rows: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, list):
            continue
        rows.append(dict(zip(field_names, item, strict=False)))
    return rows


def _to_tushare_date(value: str | date) -> str:
    """把 `YYYY-MM-DD` 或 `date` 规范化成 Tushare 的 `YYYYMMDD`。"""
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text.replace("-", "")
    if len(text) == 8 and text.isdigit():
        return text
    raise ValueError(f"非法日期格式：{value!r}（期望 YYYY-MM-DD 或 YYYY/MM/DD）")


async def fetch_with_retry(
    coro_factory: Callable[[], Awaitable[list[dict[str, Any]]]],
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    initial_backoff_seconds: float = 1.5,
    rate_limit_wait_seconds: float | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[dict[str, Any]]:
    """按错误分类决定「重试还是放弃」的包装。

    分类驱动（不再靠 `"限频" in str(error)` 这种字符串猜）：

    | 分类 | 行为 |
    | --- | --- |
    | `rate_limited` | **等待**（默认 60s）后重试，绝不立刻连打 |
    | `network` / `unknown` | 指数退避后重试 |
    | `no_permission` / `auth_failed` / `bad_request` | **立即抛出**，重试无意义 |
    | `not_published` | 立即抛出，交给上层记 `waiting_for_source` |

    `rate_limit_wait_seconds` 用于覆盖限频等待（测试注入 0 或假 sleep）。
    `max_attempts=1`（`SINGLE_ATTEMPT`）表示**不重试** —— 只该用于
    小时级限频的接口：等 1 分钟再打必然还是超限，交给下一个小时窗口更划算。
    """
    last_error: Exception | None = None
    backoff = initial_backoff_seconds

    for attempt in range(1, max_attempts + 1):
        try:
            return await coro_factory()
        except TushareApiError as error:
            last_error = error
            if not error.is_retryable or attempt >= max_attempts:
                raise

            if error.kind is TushareErrorKind.RATE_LIMITED:
                wait = (
                    error.retry_after_seconds
                    if rate_limit_wait_seconds is None
                    else max(0.0, rate_limit_wait_seconds)
                )
                logger.warning(
                    "Tushare %s 触发限频，等待 %.0fs 后重试（第 %d/%d 次）",
                    error.api_name,
                    wait,
                    attempt,
                    max_attempts,
                )
            else:
                wait = backoff
                backoff *= 2
                logger.warning(
                    "Tushare %s 请求失败，退避 %.1fs 后重试（第 %d/%d 次）：%s",
                    error.api_name,
                    wait,
                    attempt,
                    max_attempts,
                    error,
                )
            await sleep(wait)
        except TushareBulkFetchError:
            # 未分类的同步错（例如未配置 Token）—— 不重试
            raise

    assert last_error is not None
    raise last_error
