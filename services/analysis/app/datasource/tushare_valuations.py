"""Tushare 估值数据源（`daily_basic` 接口）。

只取 **4 个第一版估值字段**：市盈率（TTM）、市净率、股息率、总市值。
不取任何动态市盈率（`pe`，基于单期净利润，会被 TTM 跳变）或 SG&A 龙头指标，
**不自行重新计算 PE / PB / 股息率** —— 数据源给的什么口径就用什么口径。

字段口径对照（与字段注册表 `screening/domain/fields.py` 对齐）：

| `ValuationMetrics` 字段 | 字段注册表口径 | Tushare `daily_basic` 字段 | 备注 |
| --- | --- | --- | --- |
| `pe` | PE（TTM） | `pe_ttm` | 亏损公司为负或空 |
| `pb` | PB（MRQ） | `pb` | 同 MRQ 口径 |
| `dividend_yield` | 百分数 | `dv_ratio` | Tushare 同名同口径 |
| `market_cap` | **人民币元**（内部统一） | `total_mv` | Tushare 单位是**万元**，需要 `×1e4` |

Token 只从环境变量 / `.env` 读取，代码里不写死。以下情况一律**明确报错，
绝不伪造估值数据**：

| 情况 | 行为 |
| --- | --- |
| 未配置 Token | `ValuationProviderNotConfiguredError`，且不发起任何请求 |
| HTTP 状态异常 / 连接失败 / 超时 | `ValuationRequestError` |
| 响应不是合法 JSON | `ValuationRequestError` |
| 业务错误码非 0（Token 失效、积分不足、限流） | `ValuationRequestError`（带错误码与原因） |
| 缺少 data / fields / items | `ValuationRequestError` |
| 有数据行但交易日期全部无法解析 | `ValuationRequestError` |

返回 `None` 只代表「该代码确实没有估值数据」，不代表请求失败。

## 「最新时点」的选择规则

估值与财务不同：估值是**按交易日、高频**的数据，几乎每个交易日都有一条新记录。
本模块的实现**不显式按 `end_date` 过滤**，而是拉最近的几个交易日（受限于
`trade_date` 排版，按交易日期倒序），取**日期最大**的那一条作为「最新时点」：

1. 调 `daily_basic`（不指定 `trade_date`，Tushare 默认按日期倒序）；
2. 解析所有行的 `trade_date`，取**最大值**作为 `as_of_date`；
3. 只从该日的记录取值，其它日期的数据一律不用。

这样可以避开「Tushare 接口的具体字段语义猜测」（不传 `trade_date` /
`start_date` / `end_date`），并保证取到的就是「最新」一条。

如果 Tushare 在某只股票上**没有任何记录**，返回 `None`（正常情况，不是故障）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import httpx

from app.datasource.base import DataSourceInfo, ProviderRequestError
from app.datasource.quote_provider import to_ts_code
from app.datasource.tushare import post_tushare_api
from app.datasource.valuation_provider import (
    ValuationProvider,
    ValuationProviderNotConfiguredError,
    ValuationRequestError,
)
from app.domain.quote import parse_compact_date
from app.domain.valuation import ValuationMetrics, is_finite_number

__all__ = [
    "DAILY_BASIC_API_NAME",
    "DAILY_BASIC_FIELDS",
    "TushareValuationProvider",
]

logger = logging.getLogger(__name__)

#: Tushare daily_basic 接口名
DAILY_BASIC_API_NAME = "daily_basic"

#: 只取估值所需字段，避免拉取无关列
DAILY_BASIC_FIELDS = "ts_code,trade_date,pe_ttm,pb,dv_ratio,total_mv"

#: 万元 -> 人民币元
_WAN_TO_YUAN = 1e4


def _optional_float(value: object) -> float | None:
    """把可选数值字段转成 float；缺失或不可转换返回 None（绝不返回 0）。

    估值场景下 PE / 股息率在亏损 / 未分红公司上**本身就不可用**，把 None 误转成 0
    会让 `pe < 30` 把所有亏损公司错误地塞进候选名单 —— 必须保持 None。
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        candidate = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return candidate if is_finite_number(candidate) else None


@dataclass(frozen=True, slots=True)
class _BasicRow:
    """`daily_basic` 一行原始记录：交易日期 + 四个估值字段。"""

    trade_date: date
    pe: float | None
    pb: float | None
    dividend_yield: float | None
    market_cap: float | None


class TushareValuationProvider(ValuationProvider):
    """基于 Tushare `daily_basic` 接口的 A 股估值数据源。"""

    name = "tushare-valuations"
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
            timeout: 请求超时（秒）。
            transport: 可选 httpx transport，仅用于测试注入 MockTransport。
        """
        self._token = (token or "").strip()
        self._timeout = timeout
        self._transport = transport
        self._last_error: str | None = None
        #: 只有真正成功取到数据（哪怕是空结果）才声明已连通，
        #: 避免「配了 Token」被误读成「估值数据可用」。
        self._authenticated = False

    @property
    def is_configured(self) -> bool:
        """是否已提供 Token。"""
        return bool(self._token)

    async def fetch_valuations(self, symbol: str) -> ValuationMetrics | None:
        if not self.is_configured:
            raise ValuationProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取估值数据。")

        ts_code = to_ts_code(symbol)

        try:
            rows, raw_count = await self._fetch_rows(ts_code)
        except ProviderRequestError as error:
            # 复用同一个请求实现，但对外统一成估值层的错误码，
            # 让调用方能区分「股票列表不可用 / 行情不可用 / 财务不可用 / 估值不可用」。
            self._last_error = str(error)
            raise ValuationRequestError(str(error)) from error

        self._authenticated = True
        self._last_error = None

        if not rows:
            if raw_count > 0:
                # 有原始行但全部无法解析：接口结构与预期不符，不能当成「没有估值数据」
                raise ValuationRequestError(
                    f"Tushare daily_basic 返回的 {raw_count} 行估值数据全部无法解析（{ts_code}）。"
                )

            # 数据源确实没有这只标的的估值数据 —— 正常情况
            logger.debug("Tushare daily_basic 未返回 %s 的任何记录", ts_code)
            return None

        latest = _latest_row(rows)
        if latest is None:
            raise ValuationRequestError(
                f"Tushare daily_basic 返回的 {len(rows)} 行估值数据全部无法解析（{ts_code}）。"
            )

        return _build_metrics(ts_code, latest)

    # ---------------------------------------------------------------- 内部

    async def _fetch_rows(self, ts_code: str) -> tuple[list[_BasicRow], int]:
        """调用 `daily_basic` 并把返回行解析为结构化记录。

        返回 `(rows, total_item_rows)`：`rows` 是解析成功的行，
        `total_item_rows` 是 `items` 里类型为列表的原始条目数。
        两者都为 0 表示「数据源没有返回这只标的的任何记录」（正常），
        `total_item_rows > 0 && rows == []` 表示「接口结构与预期不符，需要报错」。

        刻意不传 `trade_date` / `start_date` / `end_date`：Tushare 默认按日期倒序，
        拉最近的若干条后在内存里取最新一日。**绝对不**假设 `fields` 的具体拼写或
        「某日无数据则跳过」的语义 —— 接口字段名是本模块写死的固定串。
        """
        payload = {
            "api_name": DAILY_BASIC_API_NAME,
            "token": self._token,
            "params": {"ts_code": ts_code},
            "fields": DAILY_BASIC_FIELDS,
        }
        body = await post_tushare_api(payload, timeout=self._timeout, transport=self._transport)

        data = body.get("data")
        if not isinstance(data, dict):
            raise ValuationRequestError("Tushare daily_basic 返回结构异常：缺少 data")

        raw_fields = data.get("fields")
        items = data.get("items")
        if not isinstance(raw_fields, list) or not isinstance(items, list):
            raise ValuationRequestError("Tushare daily_basic 返回结构异常：缺少 fields / items")

        field_names = [str(name) for name in raw_fields]
        rows: list[_BasicRow] = []
        #: 区分「数据源确实没有这只标的的数据」与「接口返回了行但全部无法解析」：
        #: 前者是正常情况（返回 None），后者是接口结构与预期不符，必须明确报错。
        total_item_rows = 0

        for row in items:
            if not isinstance(row, list):
                continue

            total_item_rows += 1
            record = dict(zip(field_names, row, strict=False))
            trade_date = parse_compact_date(record.get("trade_date"))
            if trade_date is None:
                continue

            rows.append(
                _BasicRow(
                    trade_date=trade_date,
                    pe=_optional_float(record.get("pe_ttm")),
                    pb=_optional_float(record.get("pb")),
                    dividend_yield=_optional_float(record.get("dv_ratio")),
                    market_cap=_wan_to_yuan(record.get("total_mv")),
                )
            )

        # 把这个事实传递给调用方，避免「全部无法解析」的接口与「没有任何数据」
        # 两种语义在「`rows` 为空」上撞在一起。
        return rows, total_item_rows

    def describe(self) -> DataSourceInfo:
        if not self.is_configured:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message="未配置 TUSHARE_TOKEN，真实估值数据源尚未连接。",
            )

        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message="已连接 Tushare daily_basic（A 股估值数据：PE / PB / 股息率 / 总市值）。",
            )

        if self._last_error:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message=f"Tushare daily_basic 最近一次请求失败：{self._last_error}",
            )

        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="已配置 TUSHARE_TOKEN，但尚未成功拉取估值数据，连通性未验证。",
        )


def _wan_to_yuan(value: object) -> float | None:
    """万元 -> 人民币元；缺失或不可转换返回 None。"""
    wan = _optional_float(value)
    if wan is None:
        return None
    return wan * _WAN_TO_YUAN


def _latest_row(rows: list[_BasicRow]) -> _BasicRow | None:
    """取交易日期最大的一行；空列表返回 None。"""
    if not rows:
        return None
    return max(rows, key=lambda item: item.trade_date)


def _build_metrics(ts_code: str, row: _BasicRow) -> ValuationMetrics:
    """把一行最新记录组装成 `ValuationMetrics`。"""
    return ValuationMetrics(
        symbol=ts_code.split(".", 1)[0],
        as_of_date=row.trade_date,
        pe=row.pe,
        pb=row.pb,
        dividend_yield=row.dividend_yield,
        market_cap=row.market_cap,
    )
