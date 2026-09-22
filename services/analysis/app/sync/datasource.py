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

网络层：

- 共用 `app.datasource.tushare.post_tushare_api`，错误码与限频处理
  与现有 Provider 完全一致；
- 单一连接 = 不复用；每次请求都新建一个 `httpx.AsyncClient`，
  简单可测，避免长连接跨上下文问题。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import httpx

from app.datasource.tushare import post_tushare_api

logger = logging.getLogger(__name__)

#: 全 A 股 universe 默认超时（5000+ 标的可能跑几十秒）
DEFAULT_BULK_TIMEOUT = 30.0


class TushareBulkFetchError(RuntimeError):
    """同步批量请求失败。"""

    code: str = "TUSHARE_BULK_FAILED"

    def __init__(self, message: str, *, api_name: str | None = None) -> None:
        super().__init__(message)
        self.api_name = api_name


class TushareBulkClient:
    """Tushare 同步专用批量客户端。

    用法：

    ```python
    client = TushareBulkClient(token=settings.tushare_token)
    stocks = await client.fetch_all_stocks()
    for d in trade_dates:
        rows = await client.fetch_daily_quotes(trade_date=d)
    ```
    """

    def __init__(
        self,
        token: str | None,
        *,
        timeout: float = DEFAULT_BULK_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = (token or "").strip()
        self._timeout = timeout
        self._transport = transport

    @property
    def is_configured(self) -> bool:
        return bool(self._token)

    @property
    def token(self) -> str:
        return self._token

    @property
    def timeout(self) -> float:
        return self._timeout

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

        返回字段：`ts_code, trade_date, open, high, low, close, pre_close, vol, amount`
        """
        return await self._post(
            "daily",
            params={"trade_date": _to_tushare_date(trade_date)},
            fields="ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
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
            fields="ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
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
            raise TushareBulkFetchError("未配置 TUSHARE_TOKEN", api_name=api_name)

        payload = {
            "api_name": api_name,
            "token": self._token,
            "params": params,
            "fields": fields,
        }
        try:
            body = await post_tushare_api(payload, timeout=self._timeout, transport=self._transport)
        except Exception as error:  # noqa: BLE001 — 转成带 api_name 的同步错
            raise TushareBulkFetchError(str(error), api_name=api_name) from error

        return _rows_from_body(body)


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
    max_attempts: int = 3,
    initial_backoff_seconds: float = 1.5,
) -> list[dict[str, Any]]:
    """带指数退避的重试包装。`coro_factory` 每次返回一个新的 awaitable。"""
    last_error: Exception | None = None
    backoff = initial_backoff_seconds
    for attempt in range(1, max_attempts + 1):
        try:
            return await coro_factory()
        except TushareBulkFetchError as error:
            last_error = error
            msg = str(error)
            # 限频/网络才重试；数据格式错误直接抛
            if "Tushare 请求失败" not in msg and "限频" not in msg and "code" not in msg:
                raise
            if attempt < max_attempts:
                logger.warning(
                    "Tushare bulk 请求失败，第 %d/%d 次重试（退避 %.1fs）：%s",
                    attempt,
                    max_attempts,
                    backoff,
                    error,
                )
                await asyncio.sleep(backoff)
                backoff *= 2
    assert last_error is not None
    raise last_error
