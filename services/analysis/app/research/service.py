"""单股研究页的数据装配（Phase 4.1）。

```text
Stock ────────────────┐
QuoteProvider ────────┼─→ DailyQuote[] ─→ compute_technical_metrics ─→ TechnicalMetrics
FinancialProvider ────┼─→ FinancialMetrics
ValuationProvider ────┴─→ ValuationMetrics
                                  ↓  本模块（取数 + 隔离 + 汇总状态）
                            StockResearch
```

## 复用，不复制

- 技术指标的唯一来源是 `app.indicators.compute_technical_metrics` ——
  本模块**不会**自己算 MA / MACD / RSI，也不会为了「少取几天数据」改动窗口。
- 财务 / 估值分别走 `FinancialProvider` / `ValuationProvider` ——
  本模块不会绕开 Provider 直接读数据集或调 HTTP。

## 一个数据域挂了，不能让整页打不开

单股研究页同时依赖四路数据。任何一路失败都**只**影响它自己那一块：

- 不抛异常把整个接口打成 503（那会让「财务源没配置」变成「这只股票看不了」）；
- 不用 `0` 或样本数据顶替（那是编数据）；
- 在 `data_status` 里如实标注该域为 `unavailable` 并带上原因，
  数值字段保持 `None`，前端显示「数据不可用」。

> 「不做降级」与「不整体失败」是两件事：不做降级指的是**不拿假的顶替真的**；
> 局部不可用就明确说局部不可用，恰恰是诚实的做法。

## 串行取数

与 `AShareUniverseProvider` 一致，本阶段刻意用最直白的顺序 `await`，
以正确、可测试、可扩展为先。要加并发或缓存，改动点就在本模块。
"""

from __future__ import annotations

from app.datasource.base import DataSourceInfo, StockDataError
from app.datasource.financial_provider import FinancialProvider
from app.datasource.quote_provider import QuoteProvider
from app.datasource.valuation_provider import ValuationProvider
from app.domain.financial import FINANCIAL_FIELDS, FinancialMetrics
from app.domain.quote import DailyQuote
from app.domain.stock import Stock
from app.domain.valuation import VALUATION_FIELDS, ValuationMetrics
from app.indicators.models import IndicatorInputError, TechnicalMetrics
from app.indicators.technical import compute_technical_metrics
from app.research.models import (
    DataStatusReport,
    DomainKey,
    DomainReport,
    DomainStatus,
    QuoteSeries,
    StockResearch,
)

__all__ = [
    "DOMAIN_LABELS",
    "collect_research",
]

#: 各数据域的展示名
DOMAIN_LABELS: dict[DomainKey, str] = {
    DomainKey.STOCK: "股票基础信息",
    DomainKey.QUOTE: "日线行情",
    DomainKey.TECHNICAL: "技术指标",
    DomainKey.FINANCIAL: "财务数据",
    DomainKey.VALUATION: "估值数据",
}

#: 判断技术指标是否「齐备」时看的字段。
#: 只列门槛最高、含义最直白的那几个：K 线不足时它们会集体变 None，
#: 因此它们足以区分「数据不足」与「数据齐备」。
_CORE_TECHNICAL_FIELDS: tuple[str, ...] = ("ma20", "ma60", "macd", "rsi", "volume_ma20")

_TECHNICAL_LABELS: dict[str, str] = {
    "ma20": "MA20",
    "ma60": "MA60",
    "macd": "MACD",
    "rsi": "RSI14",
    "volume_ma20": "20 日成交量均值",
}

_FINANCIAL_LABELS: dict[str, str] = {
    "revenue": "营业收入",
    "revenue_growth": "营业收入增长率",
    "net_profit": "净利润",
    "net_profit_growth": "净利润增长率",
    "roe": "净资产收益率",
    "operating_cash_flow": "经营活动现金流",
    "debt_ratio": "资产负债率",
}

_VALUATION_LABELS: dict[str, str] = {
    "pe": "市盈率",
    "pb": "市净率",
    "dividend_yield": "股息率",
    "market_cap": "总市值",
}


async def collect_research(
    stock: Stock,
    *,
    stock_info: DataSourceInfo,
    quote_provider: QuoteProvider,
    financial_provider: FinancialProvider,
    valuation_provider: ValuationProvider,
    quote_days: int,
) -> StockResearch:
    """装配某只股票的研究数据。

    Args:
        stock: 已确认存在的股票。
        stock_info: 股票列表的数据来源说明（仓库提供）。
        quote_days: 取多少个**交易日**的行情；同时决定技术指标能算到哪一步。
    """
    quotes, quote_report = await _load_quotes(stock, quote_provider, quote_days)
    technical, technical_report = _compute_technical(stock, quotes, quote_report)
    financials, financial_report = await _load_financials(stock, financial_provider)
    valuations, valuation_report = await _load_valuations(stock, valuation_provider)

    reports = (
        DomainReport(
            key=DomainKey.STOCK,
            label=DOMAIN_LABELS[DomainKey.STOCK],
            status=DomainStatus.AVAILABLE,
            message=stock_info.message,
            provider=stock_info.provider,
            is_live=stock_info.is_live,
        ),
        quote_report,
        technical_report,
        financial_report,
        valuation_report,
    )

    return StockResearch(
        stock=stock,
        quote=QuoteSeries(items=tuple(quotes)),
        technical=technical,
        financial=financials,
        valuation=valuations,
        data_status=DataStatusReport.from_reports(reports),
        data_source=_describe(
            stock_info=stock_info,
            reports=reports,
            quotes=quotes,
            financials=financials,
            valuations=valuations,
            live={
                "quote": quote_provider.is_live,
                "financial": financial_provider.is_live,
                "valuation": valuation_provider.is_live,
            },
        ),
    )


# ------------------------------------------------------------------ 行情


async def _load_quotes(
    stock: Stock,
    provider: QuoteProvider,
    quote_days: int,
) -> tuple[list[DailyQuote], DomainReport]:
    """取日线行情。失败时返回空列表 + `unavailable` 说明。"""
    label = DOMAIN_LABELS[DomainKey.QUOTE]

    try:
        quotes = list(await provider.fetch_daily_quotes(stock.symbol, days=quote_days))
    except StockDataError as error:
        return [], DomainReport(
            key=DomainKey.QUOTE,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message=f"行情数据不可用：{error}",
            provider=provider.name,
            is_live=provider.is_live,
        )

    if not quotes:
        return [], DomainReport(
            key=DomainKey.QUOTE,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message=f"{provider.name} 没有提供这只股票的日线行情。",
            provider=provider.name,
            is_live=provider.is_live,
        )

    return quotes, DomainReport(
        key=DomainKey.QUOTE,
        label=label,
        status=DomainStatus.AVAILABLE,
        message=f"最近 {len(quotes)} 个交易日（价格口径 raw，未复权）。",
        provider=provider.name,
        is_live=provider.is_live,
    )


def _compute_technical(
    stock: Stock,
    quotes: list[DailyQuote],
    quote_report: DomainReport,
) -> tuple[TechnicalMetrics | None, DomainReport]:
    """复用 `compute_technical_metrics` 计算技术指标。

    行情本身不可用时直接给出 `unavailable`，并**照抄**行情的原因 ——
    技术指标算不出来是行情没有，而不是指标层的问题，报错要指向真正的原因。
    """
    label = DOMAIN_LABELS[DomainKey.TECHNICAL]
    key = DomainKey.TECHNICAL

    if not quotes:
        return None, DomainReport(
            key=key,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message="没有行情数据，无法计算技术指标。",
            provider=None,
            is_live=None,
        )

    try:
        metrics = compute_technical_metrics(quotes)
    except IndicatorInputError as error:
        return None, DomainReport(
            key=key,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message=f"行情数据不满足指标计算条件：{error}",
            provider=None,
            is_live=None,
        )

    missing = [
        _TECHNICAL_LABELS[name] for name in _CORE_TECHNICAL_FIELDS if getattr(metrics, name) is None
    ]

    if not missing:
        status = DomainStatus.AVAILABLE
        message = f"基于 {metrics.bar_count} 根 K 线计算（未复权）。"
    elif len(missing) < len(_CORE_TECHNICAL_FIELDS):
        status = DomainStatus.PARTIAL
        message = f"基于 {metrics.bar_count} 根 K 线计算；{'、'.join(missing)} 因数据不足暂无值。"
    else:
        status = DomainStatus.UNAVAILABLE
        message = f"只有 {metrics.bar_count} 根 K 线，不足以计算技术指标。"

    return metrics, DomainReport(
        key=key,
        label=label,
        status=status,
        message=message,
        provider=quote_report.provider,
        is_live=quote_report.is_live,
    )


# ------------------------------------------------------------------ 财务


async def _load_financials(
    stock: Stock,
    provider: FinancialProvider,
) -> tuple[FinancialMetrics | None, DomainReport]:
    label = DOMAIN_LABELS[DomainKey.FINANCIAL]
    key = DomainKey.FINANCIAL

    try:
        metrics = await provider.fetch_financials(stock.symbol)
    except StockDataError as error:
        return None, DomainReport(
            key=key,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message=f"财务数据不可用：{error}",
            provider=provider.name,
            is_live=provider.is_live,
        )

    if metrics is None or metrics.is_empty:
        return None, DomainReport(
            key=key,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message=f"{provider.name} 没有提供这只股票的财务数据。",
            provider=provider.name,
            is_live=provider.is_live,
        )

    missing = [
        _FINANCIAL_LABELS[name] for name in FINANCIAL_FIELDS if getattr(metrics, name) is None
    ]

    if missing:
        status = DomainStatus.PARTIAL
        message = (
            f"报告期 {metrics.report_period.isoformat()}；{'、'.join(missing)} 未披露，按缺失处理。"
        )
    else:
        status = DomainStatus.AVAILABLE
        message = f"报告期 {metrics.report_period.isoformat()}。"

    return metrics, DomainReport(
        key=key,
        label=label,
        status=status,
        message=message,
        provider=provider.name,
        is_live=provider.is_live,
    )


# ------------------------------------------------------------------ 估值


async def _load_valuations(
    stock: Stock,
    provider: ValuationProvider,
) -> tuple[ValuationMetrics | None, DomainReport]:
    label = DOMAIN_LABELS[DomainKey.VALUATION]
    key = DomainKey.VALUATION

    try:
        metrics = await provider.fetch_valuations(stock.symbol)
    except StockDataError as error:
        return None, DomainReport(
            key=key,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message=f"估值数据不可用：{error}",
            provider=provider.name,
            is_live=provider.is_live,
        )

    if metrics is None or metrics.is_empty:
        return None, DomainReport(
            key=key,
            label=label,
            status=DomainStatus.UNAVAILABLE,
            message=f"{provider.name} 没有提供这只股票的估值数据。",
            provider=provider.name,
            is_live=provider.is_live,
        )

    missing = [name for name in VALUATION_FIELDS if getattr(metrics, name) is None]

    if missing:
        status = DomainStatus.PARTIAL
        label_text = "、".join(_VALUATION_LABELS[name] for name in missing)
        message = f"{'、'.join(filter(None, [_as_of(metrics), f'{label_text} 暂无值']))}。"
    else:
        status = DomainStatus.AVAILABLE
        message = f"{_as_of(metrics) or '估值数据齐备'}。"

    return metrics, DomainReport(
        key=key,
        label=label,
        status=status,
        message=message,
        provider=provider.name,
        is_live=provider.is_live,
    )


def _as_of(metrics: ValuationMetrics) -> str:
    """估值时点说明；没有时点时如实说明，不猜一个日期。"""
    if metrics.as_of_date is None:
        return "数据源未提供估值对应的交易日"
    return f"估值时点 {metrics.as_of_date.isoformat()}"


# ------------------------------------------------------------------ 来源


def _describe(
    *,
    stock_info: DataSourceInfo,
    reports: tuple[DomainReport, ...],
    quotes: list[DailyQuote],
    financials: FinancialMetrics | None,
    valuations: ValuationMetrics | None,
    live: dict[str, bool],
) -> DataSourceInfo:
    """汇总本次研究用到的数据来源。

    `provider` 只列出**实际提供了数据**的那些源：把失败的源也写进去，
    「数据来自哪里」就不准确了。四路都没有数据时只剩股票列表来源。
    """
    providers = [stock_info.provider]
    parts: list[str] = []

    if quotes:
        parts.append(
            f"日线行情来自 {_provider_name(reports, DomainKey.QUOTE)}"
            f"（最近 {len(quotes)} 个交易日，价格口径 raw 未复权）"
        )

    if financials is not None:
        parts.append(
            f"财务字段来自 {_provider_name(reports, DomainKey.FINANCIAL)}"
            f"（报告期 {financials.report_period.isoformat()}）"
        )

    if valuations is not None:
        parts.append(
            f"估值字段来自 {_provider_name(reports, DomainKey.VALUATION)}（{_as_of(valuations)}）"
        )

    for report in reports:
        if report.status is DomainStatus.UNAVAILABLE:
            parts.append(f"{report.label}不可用：{report.message}")

    parts.append(f"股票列表来源：{stock_info.message}")

    providers = [stock_info.provider]
    for key in (DomainKey.QUOTE, DomainKey.FINANCIAL, DomainKey.VALUATION):
        report = _find_report(reports, key)
        # 只有**真的产出了数据**的域才把来源写进 provider 列表：
        # 把失败的源也写进去，「数据来自哪里」就不准确了。
        if (
            report is not None
            and report.status is not DomainStatus.UNAVAILABLE
            and report.provider
            and report.provider not in providers
        ):
            providers.append(report.provider)

    return DataSourceInfo(
        provider="+".join(providers),
        # 四路数据源必须**全部**是真实在线数据，整页才算 live ——
        # 与筛选股票池同一口径：任何一侧是样本数据都不能标成 live
        is_live=stock_info.is_live and all(live.values()),
        message=" ".join(parts),
    )


def _find_report(reports: tuple[DomainReport, ...], key: DomainKey) -> DomainReport | None:
    for report in reports:
        if report.key is key:
            return report
    return None


def _provider_name(reports: tuple[DomainReport, ...], key: DomainKey) -> str:
    """取某个数据域的来源标识；没记录时给出中性说法，不编造名字。"""
    report = _find_report(reports, key)
    return report.provider if report and report.provider else "数据源"
