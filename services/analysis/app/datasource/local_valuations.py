"""本地样本估值数据源。

⚠️ **这不是真实估值数据。**

数据来自随代码提交的 `seed_valuations.json`（5 只 A 股标的、同一交易日 2026-09-19，
人工构造的确定性样本），只用于开发与自动化测试，让「估值 provider → 股票池 →
筛选引擎」这条链路在真实估值源尚未连接时依然完整可测。

该 Provider 始终声明 `is_live = False`，并且 API 响应中的 `data_source`
会带上文件里的警示语，避免样本估值数据被误认为真实估值指标。

与股票列表的 `LocalSeedProvider`、日线行情的 `LocalSeedQuoteProvider`、
财务的 `LocalSeedFinancialProvider` 是**互相独立的 Provider** —— 四者的
数据源、更新频率与失败模式都不同，不应该绑在一起。

## 单位约定

样本文件里 `market_cap` 单位是**亿元**（开发者便于阅读），
`ValuationMetrics` 内部单位是**人民币元**，因此这里要做一次换算（`×1e8`）。
倍数（`pe` / `pb`）与百分数（`dividend_yield`）不需要换算。
真实 Tushare Provider 也要换算 —— 它给出的 `total_mv` 是**万元**，
所以换算系数不一样。两边的差异被「Provider 负责单位换算、领域模型只关心元」
这条边界封装在 Provider 内部。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from app.datasource.base import DataSourceInfo
from app.datasource.valuation_provider import (
    ValuationProvider,
    ValuationRequestError,
)
from app.domain.stock import Exchange
from app.domain.valuation import VALUATION_FIELDS, ValuationMetrics
from app.search.engine import normalize_symbol

__all__ = [
    "DEFAULT_VALUATIONS_PATH",
    "LOCAL_VALUATION_PROVIDER_NAME",
    "LocalSeedValuationProvider",
]

#: 默认样本估值文件路径（随分析服务一起提交）
DEFAULT_VALUATIONS_PATH = Path(__file__).parent / "seed_valuations.json"

#: 数据源标识
LOCAL_VALUATION_PROVIDER_NAME = "local-seed-valuations"

#: 亿元 -> 人民币元
_YI_TO_YUAN = 1e8

_FALLBACK_MESSAGE = (
    "当前使用本地样本估值数据（人工编造的样本数据，不是真实估值数据），真实估值数据源尚未连接。"
)


@dataclass(frozen=True, slots=True)
class _ValuationRecord:
    """某只股票的估值记录 + 它的交易所（用于识别后缀写错的代码）。"""

    exchange: Exchange
    metrics: ValuationMetrics


@lru_cache(maxsize=4)
def _load(path: str) -> tuple[Mapping[str, _ValuationRecord], str]:
    """加载并缓存样本估值数据，返回 `(代码 -> 记录 的只读映射, 警示语)`。

    样本文件是随代码提交的产物，因此这里**严格校验**：
    结构或数值不合法就直接报错，而不是静默跳过 —— 静默跳过会让
    「数据文件坏了」表现成「这只股票没有估值数据」，非常难排查。
    """
    seed_path = Path(path)

    try:
        raw_text = seed_path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValuationRequestError(f"本地样本估值文件不可读：{seed_path}（{error}）") from error

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise ValuationRequestError(f"本地样本估值文件不是合法 JSON：{error}") from error

    if not isinstance(payload, dict):
        raise ValuationRequestError("本地样本估值文件顶层结构必须是对象")

    raw_stocks = payload.get("stocks")
    if not isinstance(raw_stocks, list) or not raw_stocks:
        raise ValuationRequestError("本地样本估值文件缺少非空的 stocks 列表")

    index: dict[str, _ValuationRecord] = {}
    for item in raw_stocks:
        if not isinstance(item, dict):
            raise ValuationRequestError(f"样本估值条目必须是对象：{item!r}")

        try:
            symbol = str(item["symbol"]).strip()
            exchange = Exchange(str(item["exchange"]))
        except KeyError as error:
            raise ValuationRequestError(f"样本估值条目缺少字段 {error}：{item!r}") from error
        except ValueError as error:
            raise ValuationRequestError(f"样本估值条目交易所非法：{item!r}") from error

        if not symbol:
            raise ValuationRequestError(f"样本估值条目的 symbol 不能为空：{item!r}")

        if symbol in index:
            raise ValuationRequestError(f"样本估值存在重复的 symbol：{symbol}")

        index[symbol] = _ValuationRecord(
            exchange=exchange,
            metrics=_build_metrics(symbol, item),
        )

    meta = payload.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    warning = str(meta.get("warning") or _FALLBACK_MESSAGE)

    # 只读映射：数据是进程级缓存的，一旦被调用方原地改动就会污染之后所有请求
    return MappingProxyType(index), warning


def _parse_iso_date(value: object) -> object:
    """从样本 JSON 里解析 `YYYY-MM-DD` 格式的日期。"""
    # 用 date.fromisoformat 即可；放在这里是为了让错误信息带上「这是样本数据」的上下文
    from datetime import date

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValuationRequestError(f"as_of_date 必须是字符串：{value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValuationRequestError(
            f"as_of_date 格式必须为 YYYY-MM-DD：{value!r}（{error}）"
        ) from error


def _build_metrics(symbol: str, item: dict[str, object]) -> ValuationMetrics:
    """把一条原始记录转成 `ValuationMetrics`，任何问题都带上下文报错。"""
    as_of_date = _parse_iso_date(item.get("as_of_date"))
    if as_of_date is None:
        raise ValuationRequestError(
            f"样本估值 {symbol} 的 as_of_date 非法（应为 YYYY-MM-DD）：{item.get('as_of_date')!r}"
        )

    raw_metrics = item.get("metrics")
    if not isinstance(raw_metrics, dict):
        raise ValuationRequestError(f"样本估值 {symbol} 缺少 metrics 对象：{item!r}")

    unknown = sorted(set(raw_metrics) - set(VALUATION_FIELDS))
    if unknown:
        # 拼错字段名会被静默忽略，最后表现成「这个字段永远是 null」，很难排查
        raise ValuationRequestError(f"样本估值 {symbol} 含未知字段：{unknown}")

    values: dict[str, float | None] = {}
    for field in VALUATION_FIELDS:
        raw = raw_metrics.get(field)
        if raw is None:
            # 缺失是合法的（也是必要的）：它必须保持为 None，绝不用 0 顶替
            values[field] = None
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValuationRequestError(
                f"样本估值 {symbol} 的 {field} 必须是数值或 null，当前为 {raw!r}"
            )
        # market_cap 在样本文件中以亿元表示，换算到内部单位（人民币元）
        if field == "market_cap":
            values[field] = float(raw) * _YI_TO_YUAN
        else:
            values[field] = float(raw)

    try:
        return ValuationMetrics(
            symbol=symbol,
            as_of_date=as_of_date,
            **values,
        )
    except ValueError as error:
        raise ValuationRequestError(f"样本估值 {symbol} 的记录非法：{error}") from error


class LocalSeedValuationProvider(ValuationProvider):
    """从本地 JSON 样本文件读取估值数据。"""

    name = LOCAL_VALUATION_PROVIDER_NAME
    is_live = False

    def __init__(self, seed_path: Path | None = None) -> None:
        self._seed_path = seed_path or DEFAULT_VALUATIONS_PATH
        self._warning = _FALLBACK_MESSAGE

    @property
    def seed_path(self) -> Path:
        return self._seed_path

    async def fetch_valuations(self, symbol: str) -> ValuationMetrics | None:
        index, warning = _load(str(self._seed_path))
        self._warning = warning

        code, exchange = _resolve_symbol(symbol)
        record = index.get(code)
        if record is None:
            return None
        if exchange is not None and record.exchange is not exchange:
            # 后缀与样本数据不一致时视为「没有这只标的的估值数据」，
            # 不静默返回另一只股票的估值
            return None

        return record.metrics

    def describe(self) -> DataSourceInfo:
        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message=self._warning,
        )


def _resolve_symbol(symbol: str) -> tuple[str, Exchange | None]:
    """解析用户输入的代码；无法识别时原样返回，交由查表决定「没有数据」。"""
    resolved = normalize_symbol(symbol)
    if resolved is None:
        return symbol.strip(), None
    return resolved
