"""Tushare 数据源。

Phase 1 只调用 `stock_basic` 一个接口（股票基础信息），
不接入行情、财务等其它接口，避免为骨架阶段引入不必要的依赖面。

Token 一律来自环境变量 / `.env` 的 `TUSHARE_TOKEN`：
不写死在代码里、不提交到仓库。未配置 Token 时 `fetch_stocks()`
会抛出 `ProviderNotConfiguredError`，由上层决定是否降级。
"""

from __future__ import annotations

import httpx

from app.datasource.base import (
    DataSourceInfo,
    ProviderNotConfiguredError,
    ProviderRequestError,
    StockProvider,
)
from app.domain.stock import (
    EXCHANGE_MARKET,
    Exchange,
    ListStatus,
    Stock,
)
from app.search.pinyin import normalize_key

#: Tushare 官方接口地址
TUSHARE_ENDPOINT = "http://api.tushare.pro"

#: 只取基础信息所需字段，避免拉取无关数据
STOCK_BASIC_FIELDS = "ts_code,symbol,name,fullname,cnspell,exchange,market,curr_type,list_status"

#: Tushare list_status -> 本地上市状态
_LIST_STATUS_MAP: dict[str, ListStatus] = {
    "L": ListStatus.LISTED,
    "D": ListStatus.DELISTED,
    "P": ListStatus.PAUSED,
}

#: Tushare exchange -> 本地交易所枚举。未收录的交易所会被跳过。
_EXCHANGE_MAP: dict[str, Exchange] = {
    "SSE": Exchange.SSE,
    "SZSE": Exchange.SZSE,
    "BSE": Exchange.BSE,
}

#: 成功返回码
_SUCCESS_CODE = 0


class TushareProvider(StockProvider):
    """基于 Tushare `stock_basic` 接口的股票列表数据源。"""

    name = "tushare"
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
            transport: 可选的 httpx transport。仅用于测试时注入 MockTransport，
                生产路径保持 None 即使用 httpx 默认实现。
        """
        self._token = (token or "").strip()
        self._timeout = timeout
        self._transport = transport
        self._last_error: str | None = None
        #: 是否已经成功拉取过数据。只有真正取到数据才会声明 is_live=True，
        #: 避免「配了 Token」被误读成「已连通」。
        self._authenticated = False

    @property
    def is_configured(self) -> bool:
        """是否已提供 Token。"""
        return bool(self._token)

    async def fetch_stocks(self) -> list[Stock]:
        if not self.is_configured:
            raise ProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法从 Tushare 获取股票列表。")

        payload = {
            "api_name": "stock_basic",
            "token": self._token,
            "params": {"list_status": ListStatus.LISTED.value.upper()[:1]},
            "fields": STOCK_BASIC_FIELDS,
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(TUSHARE_ENDPOINT, json=payload)
                response.raise_for_status()
        except httpx.HTTPError as error:
            self._last_error = f"请求失败：{error}"
            raise ProviderRequestError(f"Tushare 请求失败：{error}") from error

        try:
            body = response.json()
        except ValueError as error:
            self._last_error = "返回内容不是合法 JSON"
            raise ProviderRequestError("Tushare 返回内容不是合法 JSON") from error

        if not isinstance(body, dict):
            raise ProviderRequestError("Tushare 返回结构异常：顶层不是对象")

        code = body.get("code")
        if code != _SUCCESS_CODE:
            message = str(body.get("msg") or "未知错误")
            self._last_error = f"错误码 {code}：{message}"
            raise ProviderRequestError(f"Tushare 返回错误码 {code}：{message}")

        stocks = self._parse_rows(body)
        self._authenticated = True
        self._last_error = None
        return stocks

    def _parse_rows(self, body: dict[str, object]) -> list[Stock]:
        data = body.get("data")
        if not isinstance(data, dict):
            raise ProviderRequestError("Tushare 返回结构异常：缺少 data")

        fields = data.get("fields")
        items = data.get("items")
        if not isinstance(fields, list) or not isinstance(items, list):
            raise ProviderRequestError("Tushare 返回结构异常：缺少 fields / items")

        field_names = [str(name) for name in fields]
        stocks: list[Stock] = []

        for row in items:
            if not isinstance(row, list):
                continue

            record = dict(zip(field_names, row, strict=False))

            exchange = _EXCHANGE_MAP.get(str(record.get("exchange") or "").upper())
            if exchange is None:
                # 非 A 股（或尚未支持的交易所）直接跳过，不影响整体装载
                continue

            symbol = str(record.get("symbol") or "").strip()
            name = str(record.get("name") or "").strip()
            if not symbol or not name:
                continue

            full_name = str(record.get("fullname") or "").strip() or None
            # cnspell 是 Tushare 提供的拼音首字母，比 pypinyin 更贴合官方读法，优先采用
            initials = normalize_key(str(record.get("cnspell") or ""))

            stocks.append(
                Stock(
                    market=EXCHANGE_MARKET[exchange],
                    exchange=exchange,
                    symbol=symbol,
                    name=name,
                    full_name=full_name,
                    pinyin_initials=initials or None,
                    currency=str(record.get("curr_type") or "").strip(),
                    status=_LIST_STATUS_MAP.get(
                        str(record.get("list_status") or "").upper(), ListStatus.UNKNOWN
                    ),
                )
            )

        return stocks

    def describe(self) -> DataSourceInfo:
        if not self.is_configured:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message="未配置 TUSHARE_TOKEN，真实数据源尚未连接。",
            )

        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message="已连接 Tushare stock_basic（股票基础信息）。",
            )

        if self._last_error:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message=f"Tushare 最近一次请求失败：{self._last_error}",
            )

        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="已配置 TUSHARE_TOKEN，但尚未成功拉取数据，连通性未验证。",
        )
