"""Tushare 当日行情指标数据源（`daily` + `daily_basic`）。

三个指标落在两个接口上，本模块把它们**按同一个交易日**合并成一条
`MarketMetrics`：

| 字段 | 接口 | 字段名 | 单位 |
| --- | --- | --- | --- |
| `change_pct` | `daily` | `pct_chg` | % |
| `turnover_rate` | `daily_basic` | `turnover_rate` | % |
| `volume_ratio` | `daily_basic` | `volume_ratio` | 无 |

**只取数据源直接给出的值，不自行重算。** 换手率需要流通股本口径、
量比需要数据源自己的历史成交量窗口，自己算一个「看起来差不多」的数字
出来就是伪造。Tushare 也**不做复权处理** —— 复权属于后续独立阶段。

## 「同一个交易日」这条硬约束

两个接口各自可能落后一天（`daily_basic` 通常在 `daily` 之后更新）。
本模块的处理是：

1. 取两边的**最新**一条记录；
2. `trade_date` 取两者中**较新**的那个日期；
3. 只填**日期恰好等于该日期**的那一侧的字段，落后一天的那侧保持 `None`。

这样返回的三个数字**一定描述同一天**。「涨跌幅 3% 且换手率 8%」如果
把两天的数据拼在一起比较，结论是没有意义的。落后一侧的字段保持 `None`
是如实反映「这一天的这个值还没拿到」，而不是故障。

Token 只从环境变量 / `.env` 读取，代码里不写死。以下情况一律**明确报错，
绝不伪造行情指标**：

| 情况 | 行为 |
| --- | --- |
| 未配置 Token | `MarketProviderNotConfiguredError`，且不发起任何请求 |
| HTTP 状态异常 / 连接失败 / 超时 | `MarketRequestError` |
| 响应不是合法 JSON | `MarketRequestError` |
| 业务错误码非 0（Token 失效、积分不足、限流） | `MarketRequestError`（带错误码与原因） |
| 缺少 data / fields / items | `MarketRequestError` |
| 有数据行但交易日期全部无法解析 | `MarketRequestError` |

两个接口**都没有**这只标的的记录时返回 `None`（正常结果，不是故障）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import httpx

from app.datasource.base import DataSourceInfo, ProviderRequestError
from app.datasource.market_provider import (
    MarketProvider,
    MarketProviderNotConfiguredError,
    MarketRequestError,
)
from app.datasource.quote_provider import to_ts_code
from app.datasource.tushare import post_tushare_api
from app.domain.market import MarketMetrics
from app.domain.quote import parse_compact_date
from app.domain.valuation import is_finite_number

__all__ = [
    "DAILY_API_NAME",
    "DAILY_BASIC_API_NAME",
    "DAILY_MARKET_FIELDS",
    "DAILY_BASIC_MARKET_FIELDS",
    "TushareMarketProvider",
]

logger = logging.getLogger(__name__)

#: Tushare 日线行情接口名（提供涨跌幅）
DAILY_API_NAME = "daily"

#: 只取涨跌幅所需字段 —— 不复权、不取价格
DAILY_MARKET_FIELDS = "ts_code,trade_date,pct_chg"

#: Tushare 每日指标接口名（提供换手率 / 量比）
DAILY_BASIC_API_NAME = "daily_basic"

#: 只取换手率与量比，不重复拉估值列
DAILY_BASIC_MARKET_FIELDS = "ts_code,trade_date,turnover_rate,volume_ratio"


def _optional_float(value: object) -> float | None:
    """把可选数值字段转成 float；缺失或不可转换返回 None（绝不返回 0）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        candidate = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return candidate if is_finite_number(candidate) else None


@dataclass(frozen=True, slots=True)
class _DayChange:
    """`daily` 一行：交易日 + 涨跌幅。"""

    trade_date: date
    change_pct: float | None


@dataclass(frozen=True, slots=True)
class _DayIntensity:
    """`daily_basic` 一行：交易日 + 换手率 / 量比。"""

    trade_date: date
    turnover_rate: float | None
    volume_ratio: float | None


class TushareMarketProvider(MarketProvider):
    """基于 Tushare `daily` + `daily_basic` 的 A 股当日行情指标数据源。"""

    name = "tushare-market"
    is_live = True

    def __init__(
        self,
        token: str | None,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        Args:
            token: Tushare Token，只从环境变量 / `.env` 读取。
            timeout: 单次请求超时（秒）。
            transport: 可选 httpx transport，仅用于测试注入 MockTransport。
        """
        self._token = (token or "").strip()
        self._timeout = timeout
        self._transport = transport
        self._last_error: str | None = None
        #: 只有真正成功取到数据（哪怕是空结果）才声明已连通，
        #: 避免「配了 Token」被误读成「行情指标可用」。
        self._authenticated = False

    @property
    def is_configured(self) -> bool:
        """是否已提供 Token。"""
        return bool(self._token)

    async def fetch_market_metrics(self, symbol: str) -> MarketMetrics | None:
        if not self.is_configured:
            raise MarketProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取行情指标。")

        ts_code = to_ts_code(symbol)

        try:
            # 顺序调用：一次筛选里这两个接口各只打一次，串行比并发更容易排查，
            # 也避免同时抢占数据源限流额度（与股票池的取数风格保持一致）。
            daily = await self._fetch_daily(ts_code)
            basic = await self._fetch_basic(ts_code)
        except ProviderRequestError as error:
            # 复用同一个请求实现，但对外统一成行情指标层的错误码，
            # 让调用方能区分「股票列表 / 行情 / 财务 / 估值 / 行情指标」哪一路不可用。
            self._last_error = str(error)
            raise MarketRequestError(str(error)) from error

        self._authenticated = True
        self._last_error = None

        if daily is None and basic is None:
            # 两个接口都没有这只标的的记录 —— 正常情况，不是故障
            logger.debug("Tushare 未返回 %s 的任何行情指标记录", ts_code)
            return None

        return _merge_metrics(ts_code.split(".", 1)[0], daily, basic)

    # ---------------------------------------------------------------- 内部

    async def _fetch_daily(self, ts_code: str) -> _DayChange | None:
        """取 `daily` 里最新的一个交易日（只关心 `pct_chg`）。"""
        records = await self._post(DAILY_API_NAME, DAILY_MARKET_FIELDS, ts_code)

        rows: list[_DayChange] = []
        for record in records:
            trade_date = parse_compact_date(record.get("trade_date"))
            if trade_date is None:
                continue
            rows.append(
                _DayChange(
                    trade_date=trade_date,
                    change_pct=_optional_float(record.get("pct_chg")),
                )
            )

        if not rows:
            if records:
                # 有原始行却一行都用不了，说明返回结构与预期不符 —— 不能当成「没有数据」
                raise MarketRequestError(
                    f"Tushare daily 返回的 {len(records)} 行涨跌幅数据全部无法解析（{ts_code}）。"
                )
            return None

        return max(rows, key=lambda item: item.trade_date)

    async def _fetch_basic(self, ts_code: str) -> _DayIntensity | None:
        """取 `daily_basic` 里最新的一个交易日（只关心换手率 / 量比）。"""
        records = await self._post(DAILY_BASIC_API_NAME, DAILY_BASIC_MARKET_FIELDS, ts_code)

        rows: list[_DayIntensity] = []
        for record in records:
            trade_date = parse_compact_date(record.get("trade_date"))
            if trade_date is None:
                continue
            rows.append(
                _DayIntensity(
                    trade_date=trade_date,
                    turnover_rate=_optional_float(record.get("turnover_rate")),
                    volume_ratio=_optional_float(record.get("volume_ratio")),
                )
            )

        if not rows:
            if records:
                raise MarketRequestError(
                    f"Tushare daily_basic 返回的 {len(records)} 行行情指标数据全部无法解析"
                    f"（{ts_code}）。"
                )
            return None

        return max(rows, key=lambda item: item.trade_date)

    async def _post(self, api_name: str, fields: str, ts_code: str) -> list[dict[str, object]]:
        """调一个 Tushare 接口并把 `items` 摊成「字段名 -> 值」的字典列表。

        `items` 里不是列表的条目直接跳过；只要有原始行却一行都摊不出来，
        调用方会把它当成「接口结构与预期不符」处理。
        """
        payload = {
            "api_name": api_name,
            "token": self._token,
            "params": {"ts_code": ts_code},
            "fields": fields,
        }
        body = await post_tushare_api(payload, timeout=self._timeout, transport=self._transport)

        data = body.get("data")
        if not isinstance(data, dict):
            raise MarketRequestError(f"Tushare {api_name} 返回结构异常：缺少 data")

        raw_fields = data.get("fields")
        items = data.get("items")
        if not isinstance(raw_fields, list) or not isinstance(items, list):
            raise MarketRequestError(f"Tushare {api_name} 返回结构异常：缺少 fields / items")

        field_names = [str(name) for name in raw_fields]
        return [dict(zip(field_names, row, strict=False)) for row in items if isinstance(row, list)]

    def describe(self) -> DataSourceInfo:
        if not self.is_configured:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message="未配置 TUSHARE_TOKEN，真实行情指标源尚未连接。",
            )

        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message="已连接 Tushare daily / daily_basic（A 股涨跌幅 / 换手率 / 量比）。",
            )

        if self._last_error:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message=f"Tushare 行情指标最近一次请求失败：{self._last_error}",
            )

        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="已配置 TUSHARE_TOKEN，但尚未成功拉取行情指标，连通性未验证。",
        )


def _merge_metrics(
    symbol: str,
    daily: _DayChange | None,
    basic: _DayIntensity | None,
) -> MarketMetrics:
    """按「同一个交易日」把两个接口的记录合并成一条 `MarketMetrics`。

    `trade_date` 取两者中较新的日期；落后一天的那一侧字段保持 `None`，
    避免把两天的数据拼在一起比较。
    """
    daily_date = daily.trade_date if daily is not None else None
    basic_date = basic.trade_date if basic is not None else None

    candidates = [item for item in (daily_date, basic_date) if item is not None]
    # 调用方已保证至少一侧有记录，因此这里一定非空
    trade_date = max(candidates)

    return MarketMetrics(
        symbol=symbol,
        trade_date=trade_date,
        change_pct=daily.change_pct if daily is not None and daily_date == trade_date else None,
        turnover_rate=(
            basic.turnover_rate if basic is not None and basic_date == trade_date else None
        ),
        volume_ratio=(
            basic.volume_ratio if basic is not None and basic_date == trade_date else None
        ),
    )
