"""Tushare 日线行情数据源（`daily` 接口）。

只取「原始日线行情」：开高低收、成交量、成交额、前收盘。
**不取任何技术指标**，也**不做复权** —— 复权因子是后续阶段的事，
提前处理会让原始价与复权价无法区分。

Token 只从环境变量 / `.env` 读取，代码里不写死。以下情况一律**明确报错，
绝不伪造行情**：

| 情况 | 行为 |
| --- | --- |
| 未配置 Token | `QuoteProviderNotConfiguredError`，且不发起任何请求 |
| HTTP 状态异常 / 连接失败 / 超时 | `QuoteRequestError` |
| 响应不是合法 JSON | `QuoteRequestError` |
| 业务错误码非 0（Token 失效、权限不足、限流） | `QuoteRequestError`（带错误码与原因） |
| 缺少 data / fields / items | `QuoteRequestError` |
| 单行数据异常（缺字段、非数值、K 线自相矛盾） | 跳过该行；若**全部**行都不可解析则报错 |

返回空列表只代表「该代码在请求窗口内确实没有行情」，不代表请求失败。
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

import httpx

from app.datasource.base import DataSourceInfo, ProviderRequestError
from app.datasource.quote_provider import (
    QuoteProvider,
    QuoteProviderNotConfiguredError,
    QuoteRequestError,
    apply_days_window,
    to_ts_code,
)
from app.datasource.tushare import post_tushare_api
from app.domain.quote import DailyQuote, parse_compact_date

__all__ = [
    "DAILY_API_NAME",
    "DAILY_FIELDS",
    "TushareDailyQuoteProvider",
]

logger = logging.getLogger(__name__)

#: Tushare 日线接口名
DAILY_API_NAME = "daily"

#: 只取日线行情所需字段
DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,vol,amount"

#: 只给了 days 时，需要往前多取多少自然日才能凑够 N 个交易日。
#: 交易日不等于自然日（周末 + 节假日约占 3 成），这里用 2 倍 + 固定冗余来覆盖，
#: 取多了只会多几行数据，取少了却会静默少几天。
_DAYS_TO_CALENDAR_FACTOR = 2
_CALENDAR_PADDING_DAYS = 10


def _optional_float(value: object) -> float | None:
    """把可选数值字段转成 float；缺失或不可转换返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


class TushareDailyQuoteProvider(QuoteProvider):
    """基于 Tushare `daily` 接口的 A 股日线行情数据源。"""

    name = "tushare-daily"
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
        #: 避免「配了 Token」被误读成「行情可用」。
        self._authenticated = False

    @property
    def is_configured(self) -> bool:
        """是否已提供 Token。"""
        return bool(self._token)

    async def fetch_daily_quotes(
        self,
        symbol: str,
        *,
        days: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[DailyQuote]:
        if not self.is_configured:
            raise QuoteProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取日线行情。")

        ts_code = to_ts_code(symbol)
        params = self._build_params(ts_code, days=days, start_date=start_date, end_date=end_date)
        payload = {
            "api_name": DAILY_API_NAME,
            "token": self._token,
            "params": params,
            "fields": DAILY_FIELDS,
        }

        try:
            body = await post_tushare_api(payload, timeout=self._timeout, transport=self._transport)
            quotes = self._parse_rows(body, ts_code)
        except ProviderRequestError as error:
            # 复用同一个请求实现，但对外统一成行情层的错误码，
            # 让调用方能区分「股票列表不可用」还是「行情不可用」。
            self._last_error = str(error)
            raise QuoteRequestError(str(error)) from error

        self._authenticated = True
        self._last_error = None
        return apply_days_window(quotes, days)

    # ---------------------------------------------------------------- 内部

    @staticmethod
    def _build_params(
        ts_code: str,
        *,
        days: int | None,
        start_date: date | None,
        end_date: date | None,
    ) -> dict[str, object]:
        """组装 `daily` 接口的请求参数（Tushare 用 `YYYYMMDD` 紧凑日期）。"""
        params: dict[str, object] = {"ts_code": ts_code}

        window_start = start_date
        if window_start is None and days is not None and days > 0:
            anchor = end_date or date.today()
            window_start = anchor - timedelta(
                days=days * _DAYS_TO_CALENDAR_FACTOR + _CALENDAR_PADDING_DAYS
            )

        if window_start is not None:
            params["start_date"] = window_start.strftime("%Y%m%d")
        if end_date is not None:
            params["end_date"] = end_date.strftime("%Y%m%d")

        return params

    def _parse_rows(self, body: dict[str, object], ts_code: str) -> list[DailyQuote]:
        data = body.get("data")
        if not isinstance(data, dict):
            raise QuoteRequestError("Tushare 返回结构异常：缺少 data")

        fields = data.get("fields")
        items = data.get("items")
        if not isinstance(fields, list) or not isinstance(items, list):
            raise QuoteRequestError("Tushare 返回结构异常：缺少 fields / items")

        field_names = [str(name) for name in fields]
        symbol = ts_code.split(".", 1)[0]

        quotes: list[DailyQuote] = []
        skipped = 0

        for row in items:
            if not isinstance(row, list):
                skipped += 1
                continue

            record = dict(zip(field_names, row, strict=False))
            quote = self._to_quote(record, symbol)
            if quote is None:
                skipped += 1
                continue
            quotes.append(quote)

        if skipped:
            logger.warning("Tushare 日线行情 %s 有 %d 行数据无法解析，已跳过。", ts_code, skipped)

        # 有原始行却一行都用不了，说明返回结构与预期不符 —— 不能当成「没有行情」
        if not quotes and items:
            raise QuoteRequestError(
                f"Tushare 返回的 {len(items)} 行日线行情数据全部无法解析（{ts_code}）。"
            )

        quotes.sort(key=lambda item: item.trade_date)
        return quotes

    @staticmethod
    def _to_quote(record: dict[str, object], symbol: str) -> DailyQuote | None:
        """把一行记录转成 `DailyQuote`；无法解析或 K 线自相矛盾时返回 None。"""
        trade_date = parse_compact_date(record.get("trade_date"))
        if trade_date is None:
            return None

        try:
            return DailyQuote(
                symbol=symbol,
                trade_date=trade_date,
                open=float(record["open"]),  # type: ignore[arg-type]
                high=float(record["high"]),  # type: ignore[arg-type]
                low=float(record["low"]),  # type: ignore[arg-type]
                close=float(record["close"]),  # type: ignore[arg-type]
                volume=float(record["vol"]),  # type: ignore[arg-type]
                amount=_optional_float(record.get("amount")),
                pre_close=_optional_float(record.get("pre_close")),
            )
        except (KeyError, TypeError, ValueError) as error:
            logger.debug("跳过无法解析的日线行情行（%s）：%s", symbol, error)
            return None

    def describe(self) -> DataSourceInfo:
        if not self.is_configured:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message="未配置 TUSHARE_TOKEN，真实日线行情源尚未连接。",
            )

        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message="已连接 Tushare daily（A 股日线行情）。",
            )

        if self._last_error:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message=f"Tushare 日线行情最近一次请求失败：{self._last_error}",
            )

        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="已配置 TUSHARE_TOKEN，但尚未成功拉取日线行情，连通性未验证。",
        )
