"""本地样本数据源。

⚠️ **这不是真实数据源。**

它读取随代码一起提交的本地样本文件，只用于开发与自动化测试，
保证在「真实数据源尚未连接」的情况下，搜索链路依然完整可用。

该 Provider 始终声明 `is_live = False`，且 API 响应中会带上对应的
`data_source` 说明，避免样本数据被误认为真实、完整的 A 股列表。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from app.datasource.base import (
    DataSourceInfo,
    ProviderRequestError,
    StockProvider,
)
from app.domain.stock import EXCHANGE_MARKET, Exchange, ListStatus, Stock

#: 默认样本文件路径（随分析服务一起提交）
DEFAULT_SEED_PATH = Path(__file__).parent / "seed_a_share.json"

_FALLBACK_MESSAGE = "当前使用本地样本数据（非完整 A 股列表），真实数据源尚未连接。"


def _to_status(value: object) -> ListStatus:
    try:
        return ListStatus(str(value))
    except ValueError:
        return ListStatus.UNKNOWN


def _to_listed_date(value: object) -> date | None:
    """解析样本条目里的上市日期（`YYYY-MM-DD`）。

    `listed_date` 是可选字段：缺失或格式非法一律返回 None，
    不应该因为一个附加信息就让整批样本装载失败。
    """
    if not isinstance(value, str) or not value.strip():
        return None

    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


class LocalSeedProvider(StockProvider):
    """从本地 JSON 样本文件读取股票列表。"""

    name = "local-seed"
    is_live = False

    def __init__(self, seed_path: Path | None = None) -> None:
        self._seed_path = seed_path or DEFAULT_SEED_PATH
        self._meta: dict[str, object] = {}

    @property
    def seed_path(self) -> Path:
        return self._seed_path

    async def fetch_stocks(self) -> list[Stock]:
        try:
            raw_text = self._seed_path.read_text(encoding="utf-8")
        except OSError as error:
            raise ProviderRequestError(
                f"本地样本文件不可读：{self._seed_path}（{error}）"
            ) from error

        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as error:
            raise ProviderRequestError(f"本地样本文件不是合法 JSON：{error}") from error

        if not isinstance(payload, dict):
            raise ProviderRequestError("本地样本文件顶层结构必须是对象")

        meta = payload.get("_meta")
        self._meta = meta if isinstance(meta, dict) else {}

        raw_stocks = payload.get("stocks")
        if not isinstance(raw_stocks, list):
            raise ProviderRequestError("本地样本文件缺少 stocks 列表")

        stocks: list[Stock] = []
        for item in raw_stocks:
            if not isinstance(item, dict):
                raise ProviderRequestError(f"本地样本条目必须是对象：{item!r}")

            try:
                exchange = Exchange(str(item["exchange"]))
                symbol = str(item["symbol"]).strip()
                name = str(item["name"]).strip()
            except KeyError as error:
                raise ProviderRequestError(f"本地样本条目缺少字段 {error}：{item!r}") from error
            except ValueError as error:
                raise ProviderRequestError(f"本地样本条目交易所非法：{item!r}") from error

            full_name = item.get("full_name")
            stocks.append(
                Stock(
                    market=EXCHANGE_MARKET[exchange],
                    exchange=exchange,
                    symbol=symbol,
                    name=name,
                    full_name=str(full_name).strip() if full_name else None,
                    listed_date=_to_listed_date(item.get("listed_date")),
                    currency=str(item.get("currency") or "").strip(),
                    status=_to_status(item.get("status", ListStatus.LISTED.value)),
                )
            )

        return stocks

    def describe(self) -> DataSourceInfo:
        message = self._meta.get("warning")
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=str(message) if message else _FALLBACK_MESSAGE,
        )
