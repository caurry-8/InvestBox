"""模拟股票池的**数据文件加载**。

Phase 2A 起这里只负责把 `mock_metrics.json` 读成 `ScreeningTarget`：
不接入真实财务数据库，也不接入实时行情。

> Phase 2B-3 起，「按股票池取数」这件事搬到了 `app/screening/universes/`：
> `universe=mock` 由 `MockUniverseProvider` 包装本模块，
> `universe=a_share` 由 `AShareUniverseProvider` 走「行情 → 技术指标」链路。
> 本模块保持只做文件解析，不懂路由，也不懂行情。

数据文件里的 `_meta` 会被原样转成 `DataSourceDescriptor` 并随接口返回，
保证调用方在任何时候都能看到「这是模拟数据」，不会把它当成真实指标。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from app.datasource.base import StockDataError
from app.domain.stock import EXCHANGE_MARKET, Exchange
from app.screening.codes import CODE_UNIVERSE_UNAVAILABLE
from app.screening.domain.fields import FieldCategory, get_field
from app.screening.models import DataSourceDescriptor, ScreeningTarget

__all__ = [
    "DEFAULT_MOCK_PATH",
    "MOCK_PROVIDER_NAME",
    "MockUniverseError",
    "load_mock_universe",
]

#: 默认的模拟数据文件
DEFAULT_MOCK_PATH = Path(__file__).parent / "data" / "mock_metrics.json"

#: 数据来源标识
MOCK_PROVIDER_NAME = "mock-metrics"

_FALLBACK_WARNING = (
    "当前使用模拟指标数据（既不是真实财务数据，也不是实时行情），仅用于验证筛选逻辑。"
)


class MockUniverseError(StockDataError):
    """模拟数据文件不可用。

    刻意继承 `StockDataError`：它和「股票数据源不可用」是同一类问题
    （外部数据拿不到，属于可预期的 503，而不是 500）。
    若哪天这个异常从别处漏出去，也能被统一的 StockDataError 处理器接住，
    不会退化成「服务内部错误」。
    """

    code = CODE_UNIVERSE_UNAVAILABLE


@lru_cache(maxsize=4)
def _load_cached(path: str) -> tuple[tuple[ScreeningTarget, ...], DataSourceDescriptor]:
    return _load(Path(path))


def load_mock_universe(
    path: Path | None = None,
) -> tuple[list[ScreeningTarget], DataSourceDescriptor]:
    """加载模拟股票池。

    返回 `(股票列表, 数据来源说明)`；文件不可用时抛出 `MockUniverseError`。
    """
    targets, descriptor = _load_cached(str(path or DEFAULT_MOCK_PATH))
    return list(targets), descriptor


def _load(path: Path) -> tuple[tuple[ScreeningTarget, ...], DataSourceDescriptor]:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise MockUniverseError(f"模拟数据文件不可读：{path}（{error}）") from error

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise MockUniverseError(f"模拟数据文件不是合法 JSON：{error}") from error

    if not isinstance(payload, dict):
        raise MockUniverseError("模拟数据文件顶层结构必须是对象")

    raw_stocks = payload.get("stocks")
    if not isinstance(raw_stocks, list) or not raw_stocks:
        raise MockUniverseError("模拟数据文件缺少非空的 stocks 列表")

    targets: list[ScreeningTarget] = []
    for item in raw_stocks:
        if not isinstance(item, dict):
            raise MockUniverseError(f"模拟数据条目必须是对象：{item!r}")

        try:
            symbol = str(item["symbol"]).strip()
            name = str(item["name"]).strip()
            exchange = Exchange(str(item["exchange"]))
        except KeyError as error:
            raise MockUniverseError(f"模拟数据条目缺少字段 {error}：{item!r}") from error
        except ValueError as error:
            raise MockUniverseError(f"模拟数据条目交易所非法：{item!r}") from error

        raw_metrics = item.get("metrics")
        if not isinstance(raw_metrics, dict):
            raise MockUniverseError(f"模拟数据条目缺少 metrics：{item!r}")

        # 数据文件里是扁平的 metrics，这里按**字段注册表的业务分类**拆进
        # financial / valuation 两个命名空间 —— 分类口径只有一处定义（fields.py），
        # 数据文件不必重复声明，也不会出现「文件说是财务、注册表说是估值」。
        financial: dict[str, float] = {}
        valuation: dict[str, float] = {}
        for field_name, value in raw_metrics.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise MockUniverseError(
                    f"{symbol} 的指标 {field_name} 必须是数值，当前为 {value!r}"
                )

            name_key = str(field_name)
            definition = get_field(name_key)
            # 注册表里没有的字段放进 financial：它无论如何都不会被校验器接受，
            # 放在哪个命名空间都不影响筛选，但放错会让人以为它是估值字段
            if definition is not None and definition.category is FieldCategory.VALUATION:
                valuation[name_key] = float(value)
            else:
                financial[name_key] = float(value)

        targets.append(
            ScreeningTarget(
                symbol=symbol,
                name=name,
                market=EXCHANGE_MARKET[exchange],
                exchange=exchange,
                # 转成只读映射：股票池是**进程级缓存**的，
                # 一旦有调用方原地修改取值，就会污染之后所有请求的数据。
                # 只读映射让这个约束由运行时保证，而不只是写在类型注解里。
                financial=MappingProxyType(financial),
                valuation=MappingProxyType(valuation),
            )
        )

    meta = payload.get("_meta")
    meta = meta if isinstance(meta, dict) else {}

    descriptor = DataSourceDescriptor(
        kind=str(meta.get("kind") or "mock"),
        provider=MOCK_PROVIDER_NAME,
        is_live=bool(meta.get("is_live", False)),
        message=str(meta.get("warning") or _FALLBACK_WARNING),
    )

    return tuple(targets), descriptor
