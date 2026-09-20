"""本地样本财务数据源。

⚠️ **这不是真实财务数据。**

数据来自随代码提交的 `seed_financials.json`（5 只 A 股标的、同一报告期 2026 年中报，
人工编写的确定性样本），只用于开发与自动化测试，让「财务 provider → 股票池 →
筛选引擎」这条链路在真实财务源尚未连接时依然完整可测。

该 Provider 始终声明 `is_live = False`，并且 API 响应中的 `data_source`
会带上文件里的警示语，避免样本财务数据被误认为真实财务指标。

与股票列表的 `LocalSeedProvider`、日线行情的 `LocalSeedQuoteProvider` 是
**互相独立的 Provider**：三者的数据源、更新频率与失败模式都不同，
不应该绑在一起（否则真实财务源一挂会连带把行情也拖下水）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from app.datasource.base import DataSourceInfo
from app.datasource.financial_provider import (
    FinancialProvider,
    FinancialRequestError,
)
from app.domain.financial import FINANCIAL_FIELDS, FinancialMetrics
from app.domain.quote import parse_iso_date
from app.domain.stock import Exchange
from app.search.engine import normalize_symbol

__all__ = [
    "DEFAULT_FINANCIALS_PATH",
    "LOCAL_FINANCIAL_PROVIDER_NAME",
    "LocalSeedFinancialProvider",
]

#: 默认样本财务文件路径（随分析服务一起提交）
DEFAULT_FINANCIALS_PATH = Path(__file__).parent / "seed_financials.json"

#: 数据源标识
LOCAL_FINANCIAL_PROVIDER_NAME = "local-seed-financials"

_FALLBACK_MESSAGE = (
    "当前使用本地样本财务数据（人工编造的样本数据，不是真实财务数据），真实财务数据源尚未连接。"
)


@dataclass(frozen=True, slots=True)
class _FinancialRecord:
    """某只股票的财务记录 + 它的交易所（用于识别后缀写错的代码）。"""

    exchange: Exchange
    metrics: FinancialMetrics


@lru_cache(maxsize=4)
def _load(path: str) -> tuple[Mapping[str, _FinancialRecord], str]:
    """加载并缓存样本财务数据，返回 `(代码 -> 记录 的只读映射, 警示语)`。

    样本文件是随代码提交的产物，因此这里**严格校验**：
    结构或数值不合法就直接报错，而不是静默跳过 —— 静默跳过会让
    「数据文件坏了」表现成「这只股票没有财务数据」，非常难排查。
    """
    seed_path = Path(path)

    try:
        raw_text = seed_path.read_text(encoding="utf-8")
    except OSError as error:
        raise FinancialRequestError(f"本地样本财务文件不可读：{seed_path}（{error}）") from error

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise FinancialRequestError(f"本地样本财务文件不是合法 JSON：{error}") from error

    if not isinstance(payload, dict):
        raise FinancialRequestError("本地样本财务文件顶层结构必须是对象")

    raw_stocks = payload.get("stocks")
    if not isinstance(raw_stocks, list) or not raw_stocks:
        raise FinancialRequestError("本地样本财务文件缺少非空的 stocks 列表")

    index: dict[str, _FinancialRecord] = {}
    for item in raw_stocks:
        if not isinstance(item, dict):
            raise FinancialRequestError(f"样本财务条目必须是对象：{item!r}")

        try:
            symbol = str(item["symbol"]).strip()
            exchange = Exchange(str(item["exchange"]))
        except KeyError as error:
            raise FinancialRequestError(f"样本财务条目缺少字段 {error}：{item!r}") from error
        except ValueError as error:
            raise FinancialRequestError(f"样本财务条目交易所非法：{item!r}") from error

        if not symbol:
            raise FinancialRequestError(f"样本财务条目的 symbol 不能为空：{item!r}")

        if symbol in index:
            raise FinancialRequestError(f"样本财务存在重复的 symbol：{symbol}")

        index[symbol] = _FinancialRecord(
            exchange=exchange,
            metrics=_build_metrics(symbol, item),
        )

    meta = payload.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    warning = str(meta.get("warning") or _FALLBACK_MESSAGE)

    # 只读映射：数据是进程级缓存的，一旦被调用方原地改动就会污染之后所有请求
    return MappingProxyType(index), warning


def _build_metrics(symbol: str, item: dict[str, object]) -> FinancialMetrics:
    """把一条原始记录转成 `FinancialMetrics`，任何问题都带上下文报错。"""
    report_period = parse_iso_date(item.get("report_period"))
    if report_period is None:
        raise FinancialRequestError(
            f"样本财务 {symbol} 的 report_period 非法（应为 YYYY-MM-DD）："
            f"{item.get('report_period')!r}"
        )

    ann_date = parse_iso_date(item.get("ann_date"))

    raw_metrics = item.get("metrics")
    if not isinstance(raw_metrics, dict):
        raise FinancialRequestError(f"样本财务 {symbol} 缺少 metrics 对象：{item!r}")

    unknown = sorted(set(raw_metrics) - set(FINANCIAL_FIELDS))
    if unknown:
        # 拼错字段名会被静默忽略，最后表现成「这个字段永远是 null」，很难排查
        raise FinancialRequestError(f"样本财务 {symbol} 含未知字段：{unknown}")

    values: dict[str, float | None] = {}
    for field in FINANCIAL_FIELDS:
        raw = raw_metrics.get(field)
        if raw is None:
            # 缺失是合法的（也是必要的）：它必须保持为 None，绝不用 0 顶替
            values[field] = None
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise FinancialRequestError(
                f"样本财务 {symbol} 的 {field} 必须是数值或 null，当前为 {raw!r}"
            )
        values[field] = float(raw)

    try:
        return FinancialMetrics(
            symbol=symbol,
            report_period=report_period,
            ann_date=ann_date,
            **values,
        )
    except ValueError as error:
        raise FinancialRequestError(f"样本财务 {symbol} 的记录非法：{error}") from error


class LocalSeedFinancialProvider(FinancialProvider):
    """从本地 JSON 样本文件读取财务数据。"""

    name = LOCAL_FINANCIAL_PROVIDER_NAME
    is_live = False

    def __init__(self, seed_path: Path | None = None) -> None:
        self._seed_path = seed_path or DEFAULT_FINANCIALS_PATH
        self._warning = _FALLBACK_MESSAGE

    @property
    def seed_path(self) -> Path:
        return self._seed_path

    async def fetch_financials(self, symbol: str) -> FinancialMetrics | None:
        index, warning = _load(str(self._seed_path))
        self._warning = warning

        code, exchange = _resolve_symbol(symbol)
        record = index.get(code)
        if record is None:
            return None
        if exchange is not None and record.exchange is not exchange:
            # 后缀与样本数据不一致时视为「没有这只标的的财务数据」，
            # 不静默返回另一只股票的报表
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
