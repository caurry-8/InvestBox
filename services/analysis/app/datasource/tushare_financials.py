"""Tushare 财务数据源（`income` / `fina_indicator` / `cashflow` 三个接口）。

只取 **7 个第一版财务字段**：营业收入、营业收入增长率、净利润、
净利润增长率、ROE、经营活动现金流、资产负债率。
**不取任何估值字段**（PE / PB / 股息率 / 市值）—— 那属于后续阶段。

Token 只从环境变量 / `.env` 读取，代码里不写死。以下情况一律**明确报错，
绝不伪造财务数据**：

| 情况 | 行为 |
| --- | --- |
| 未配置 Token | `FinancialProviderNotConfiguredError`，且不发起任何请求 |
| HTTP 状态异常 / 连接失败 / 超时 | `FinancialRequestError` |
| 响应不是合法 JSON | `FinancialRequestError` |
| 业务错误码非 0（Token 失效、积分不足、限流） | `FinancialRequestError`（带错误码与原因） |
| 缺少 data / fields / items | `FinancialRequestError` |
| 有数据行但报告期全部无法解析 | `FinancialRequestError` |

返回 `None` 只代表「该代码确实没有财务数据」，不代表请求失败。

## 报告期的选择规则（本模块最关键的一条）

**先定报告期，再取数。** 具体做法：

1. 三个接口各拉一次（不按日期过滤，只按 `ts_code`）；
2. 汇总所有接口返回记录里出现过的 `end_date`，取**最大值**作为 `report_period`；
3. 只从「该报告期」的行里取值，其它报告期的数据一律不用。

因此：

- 一份 `FinancialMetrics` 里的**所有非空字段都属于同一个报告期**，
  绝不会出现「收入取 Q2、ROE 取 Q1」这种情况；
- 某个接口还没更新到最新报告期时，对应字段就是 `None`，
  **不会从上个报告期借一个值过来**，也不会用 `0` 顶替；
- 公告日期 `ann_date` 与报告期 `end_date` 分别来自同一行记录，两者不混淆。

## 单位换算

Tushare 的金额字段单位是**元**，而本项目的字段注册表与模拟数据统一用**亿元**。
换算只在本层发生一次（`/ 1e8`），比率字段（增长率 / ROE / 资产负债率）
Tushare 本身就是百分数，不做换算。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import httpx

from app.datasource.base import DataSourceInfo, ProviderRequestError
from app.datasource.financial_provider import (
    FinancialProvider,
    FinancialProviderNotConfiguredError,
    FinancialRequestError,
)
from app.datasource.quote_provider import to_ts_code
from app.datasource.tushare import post_tushare_api
from app.domain.financial import FinancialMetrics
from app.domain.quote import parse_compact_date

__all__ = [
    "CASHFLOW_API_NAME",
    "CASHFLOW_FIELDS",
    "FINA_INDICATOR_API_NAME",
    "FINA_INDICATOR_FIELDS",
    "INCOME_API_NAME",
    "INCOME_FIELDS",
    "TushareFinancialProvider",
]

logger = logging.getLogger(__name__)

#: 利润表：营业收入、归母净利润
INCOME_API_NAME = "income"
INCOME_FIELDS = "ts_code,end_date,ann_date,report_type,revenue,n_income_attr_p"

#: 财务指标：ROE、资产负债率、营收 / 净利润同比
FINA_INDICATOR_API_NAME = "fina_indicator"
FINA_INDICATOR_FIELDS = "ts_code,end_date,ann_date,roe,roe_waa,debt_to_assets,netprofit_yoy,or_yoy"

#: 现金流量表：经营活动产生的现金流量净额
CASHFLOW_API_NAME = "cashflow"
CASHFLOW_FIELDS = "ts_code,end_date,ann_date,report_type,n_cashflow_act"

#: 元 -> 亿元
_YUAN_PER_YI = 1e8

#: 合并报表在 Tushare 里固定是 1；同一个报告期有多行时优先取它。
_CONSOLIDATED_REPORT_TYPE = "1"


def _optional_float(value: object) -> float | None:
    """把可选数值字段转成 float；缺失或不可转换返回 None（绝不返回 0）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _to_yi(value: object) -> float | None:
    """元 -> 亿元；无法转换返回 None。"""
    amount = _optional_float(value)
    return None if amount is None else amount / _YUAN_PER_YI


@dataclass(frozen=True, slots=True)
class _ApiRows:
    """一个接口在某个报告期上的原始行。"""

    api_name: str
    #: 报告期 -> 该期记录（同一报告期有多行时已按合并报表优先收敛成一行）
    by_period: dict[date, dict[str, object]]


class TushareFinancialProvider(FinancialProvider):
    """基于 Tushare 财务接口的 A 股财务数据源。"""

    name = "tushare-financials"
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
        #: 避免「配了 Token」被误读成「财务数据可用」。
        self._authenticated = False

    @property
    def is_configured(self) -> bool:
        """是否已提供 Token。"""
        return bool(self._token)

    async def fetch_financials(self, symbol: str) -> FinancialMetrics | None:
        if not self.is_configured:
            raise FinancialProviderNotConfiguredError("未配置 TUSHARE_TOKEN，无法获取财务数据。")

        ts_code = to_ts_code(symbol)

        try:
            results = [
                await self._fetch_rows(INCOME_API_NAME, INCOME_FIELDS, ts_code),
                await self._fetch_rows(FINA_INDICATOR_API_NAME, FINA_INDICATOR_FIELDS, ts_code),
                await self._fetch_rows(CASHFLOW_API_NAME, CASHFLOW_FIELDS, ts_code),
            ]
        except ProviderRequestError as error:
            # 复用同一个请求实现，但对外统一成财务层的错误码，
            # 让调用方能区分「股票列表不可用 / 行情不可用 / 财务不可用」。
            self._last_error = str(error)
            raise FinancialRequestError(str(error)) from error

        self._authenticated = True
        self._last_error = None

        period = _latest_period(results)
        if period is None:
            # 三个接口都没有任何可用报告期：数据源确实没有这只标的的财务数据
            logger.debug("Tushare 财务接口未返回 %s 的任何可用报告期", ts_code)
            return None

        return _build_metrics(ts_code, period, results)

    # ---------------------------------------------------------------- 内部

    async def _fetch_rows(
        self,
        api_name: str,
        fields: str,
        ts_code: str,
    ) -> _ApiRows:
        """调用一个 Tushare 财务接口，并把返回行按报告期收敛。

        刻意只传 `ts_code`，不猜 `period` / `start_date` 的过滤语义 ——
        猜错会静默少取一期数据，而「报告期怎么选」是本模块自己负责的事。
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
            raise FinancialRequestError(f"Tushare {api_name} 返回结构异常：缺少 data")

        raw_fields = data.get("fields")
        items = data.get("items")
        if not isinstance(raw_fields, list) or not isinstance(items, list):
            raise FinancialRequestError(f"Tushare {api_name} 返回结构异常：缺少 fields / items")

        field_names = [str(name) for name in raw_fields]
        by_period: dict[date, dict[str, object]] = {}

        for row in items:
            if not isinstance(row, list):
                continue

            record = dict(zip(field_names, row, strict=False))
            period = parse_compact_date(record.get("end_date"))
            if period is None:
                continue

            existing = by_period.get(period)
            if existing is None or _is_better_row(record, existing):
                by_period[period] = record

        if items and not by_period:
            # 有原始行却一行都用不了，说明返回结构与预期不符 —— 不能当成「没有财务数据」
            raise FinancialRequestError(
                f"Tushare {api_name} 返回的 {len(items)} 行财务数据全部无法解析（{ts_code}）。"
            )

        return _ApiRows(api_name=api_name, by_period=by_period)

    def describe(self) -> DataSourceInfo:
        if not self.is_configured:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message="未配置 TUSHARE_TOKEN，真实财务数据源尚未连接。",
            )

        if self._authenticated:
            return DataSourceInfo(
                provider=self.name,
                is_live=True,
                message=(
                    "已连接 Tushare income / fina_indicator / cashflow（财务数据，不含估值指标）。"
                ),
            )

        if self._last_error:
            return DataSourceInfo(
                provider=self.name,
                is_live=False,
                message=f"Tushare 财务接口最近一次请求失败：{self._last_error}",
            )

        return DataSourceInfo(
            provider=self.name,
            is_live=False,
            message="已配置 TUSHARE_TOKEN，但尚未成功拉取财务数据，连通性未验证。",
        )


def _is_better_row(candidate: dict[str, object], current: dict[str, object]) -> bool:
    """同一个报告期有多行时，判断新行是否更值得保留。

    唯一的判断依据是「是否合并报表」：Tushare 的利润表 / 现金流量表会同时返回
    合并报表与母公司报表，用错基准会让营收差出一个数量级。
    其它情况一律保留先出现的那一行，保证结果可复现。
    """
    candidate_is_consolidated = _report_type(candidate) == _CONSOLIDATED_REPORT_TYPE
    current_is_consolidated = _report_type(current) == _CONSOLIDATED_REPORT_TYPE
    return candidate_is_consolidated and not current_is_consolidated


def _report_type(record: dict[str, object]) -> str:
    value = record.get("report_type")
    return "" if value is None else str(value).strip()


def _latest_period(results: list[_ApiRows]) -> date | None:
    """所有接口出现过的报告期里最大的那个；一个都没有则返回 None。"""
    periods = [period for result in results for period in result.by_period]
    return max(periods) if periods else None


def _record_for(results: list[_ApiRows], api_name: str, period: date) -> dict[str, object]:
    """取某个接口在目标报告期上的记录；该接口没有这一期时返回空记录。"""
    for result in results:
        if result.api_name == api_name:
            return result.by_period.get(period, {})
    return {}


def _build_metrics(
    ts_code: str,
    period: date,
    results: list[_ApiRows],
) -> FinancialMetrics:
    """把目标报告期上的三张表拼成一条 `FinancialMetrics`。

    只在**同一个报告期**内取值：某个接口缺少这一期时，相关字段保持 `None`。
    """
    income = _record_for(results, INCOME_API_NAME, period)
    fina = _record_for(results, FINA_INDICATOR_API_NAME, period)
    cashflow = _record_for(results, CASHFLOW_API_NAME, period)

    # 公告日期以利润表为准，缺失时依次回落到其它两张表；全都缺失则为 None
    ann_date = None
    for record in (income, fina, cashflow):
        ann_date = parse_compact_date(record.get("ann_date"))
        if ann_date is not None:
            break

    # ROE 优先取「加权平均净资产收益率」，它与字段注册表的描述一致；
    # 该字段缺失时才回落到口径不同的 roe，并且不做任何换算
    roe = _optional_float(fina.get("roe_waa"))
    if roe is None:
        roe = _optional_float(fina.get("roe"))

    return FinancialMetrics(
        symbol=ts_code.split(".", 1)[0],
        report_period=period,
        ann_date=ann_date,
        revenue=_to_yi(income.get("revenue")),
        revenue_growth=_optional_float(fina.get("or_yoy")),
        net_profit=_to_yi(income.get("n_income_attr_p")),
        net_profit_growth=_optional_float(fina.get("netprofit_yoy")),
        roe=roe,
        operating_cash_flow=_to_yi(cashflow.get("n_cashflow_act")),
        debt_ratio=_optional_float(fina.get("debt_to_assets")),
    )
