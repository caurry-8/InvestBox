"""筛选股票池的抽象与能力模型（Phase 2B-3）。

```text
StockProvider ─┐
               ├─→ ScreeningUniverseProvider ─→ ScreeningUniverse ─→ ScreeningEngine
QuoteProvider ─┘        （数据获取层）              （只承载取值）        （只做条件判断）
```

**为什么需要这一层。** `ScreeningEngine` 必须始终只做「取值 → operator 判断」，
它不该知道行情从哪来、要取多少天、以及某只标的的行情是失败了还是本来就没有。
把「股票池是怎么攒出来的」收进本层，才能让引擎保持完全确定、可独立测试。

本层负责三件事，且只负责这三件事：

1. **取数**：复用已有的 `StockProvider` / `QuoteProvider`，不另写一套请求。
2. **算指标**：唯一入口是 `app.indicators.compute_technical_metrics`，
   经 `app.screening.technical_adapter` 映射成 `ScreeningTarget`。
   本层不实现任何指标公式。
3. **诚实标注**：每只标的的数据状态（`TargetDataStatus`）、整个股票池的能力
   （`UniverseCapability`）、以及数据来源，都要如实说出来。

---

## 能力（capability）

「能力」描述的是**某个股票池能否提供某一组字段的数据**，与字段本身是否可执行
（`FieldDefinition.executable`）是两个不同的维度：

| | 含义 |
| --- | --- |
| `executable` | 引擎拿到值以后会不会比较（字段级，全局一致） |
| `capability` | 这个股票池有没有这组数据（股票池级，逐个不同） |

两者都不能互相替代。技术字段在引擎里完全可执行，但 `mock` 池里根本没有技术数据 ——
如果不做区分，`universe=mock` + `RSI < 70` 会静默返回「0 只符合」，
用户无法区分「没有一只满足」和「压根没有这项数据」。

## 数据状态（data status）

| 状态 | 含义 | 是否交给引擎判断 |
| --- | --- | --- |
| `evaluated` | 行情与规则所需指标都齐全 | ✅ |
| `insufficient` | 有行情，但某些指标因 K 线不足而无值 | ✅（缺值条件判为不满足） |
| `unavailable` | 数据源没有提供这只标的的行情 | ❌（没有数据就没有可判断的内容） |

`unavailable` 的标的**不进入执行器**：否则一条 `NOT (RSI > 70)` 会在一只
完全没有行情的股票上因为 `RSI` 为 `None` 而判成「满足」，得出一个荒谬的入选结果。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from app._compat import StrEnum
from app.datasource.base import StockDataError
from app.domain.stock import Market
from app.screening.codes import CODE_UNIVERSE_UNAVAILABLE
from app.screening.domain.fields import FieldCategory, get_field
from app.screening.models import DataSourceDescriptor, ScreeningTarget

__all__ = [
    "DEFAULT_UNIVERSE",
    "UNIVERSE_PROVIDER_NAMES",
    "ScreeningUniverse",
    "ScreeningUniverseProvider",
    "TargetDataStatus",
    "UniverseCapability",
    "UniverseUnavailableError",
    "classify_target",
    "field_capability",
    "missing_capabilities",
    "required_capabilities",
]


class UniverseCapability(StrEnum):
    """股票池能提供哪一组字段的数据。取值会出现在 API 响应里，属于对外契约。"""

    FINANCIAL = "financial"
    VALUATION = "valuation"
    #: 当日行情指标（涨跌幅 / 换手率 / 量比）。
    #: 与 TECHNICAL 分开：TECHNICAL 是「有日线行情、能算指标」，
    #: MARKET 是「数据源直接给出了当日行情字段」。两者通常同时具备，
    #: 但来源与失败模式不同 —— 一条只要换手率的规则不该因为行情序列取不到而失败。
    MARKET = "market"
    TECHNICAL = "technical"
    IDENTITY = "identity"


class TargetDataStatus(StrEnum):
    """单只标的在本次筛选中的数据状态。"""

    EVALUATED = "evaluated"
    INSUFFICIENT = "insufficient"
    UNAVAILABLE = "unavailable"


#: 字段分类 -> 它需要的能力。
#: 财务趋势（`FieldCategory.TREND` 下现有的三个字段）属于财务序列的衍生，
#: 因此归到 financial；它们当前不可执行，正常不会走到能力判断这一步。
_CATEGORY_CAPABILITY: Mapping[FieldCategory, UniverseCapability] = MappingProxyType(
    {
        FieldCategory.FINANCIAL: UniverseCapability.FINANCIAL,
        FieldCategory.VALUATION: UniverseCapability.VALUATION,
        FieldCategory.TREND: UniverseCapability.FINANCIAL,
        FieldCategory.MARKET: UniverseCapability.MARKET,
        FieldCategory.TECHNICAL: UniverseCapability.TECHNICAL,
        FieldCategory.IDENTITY: UniverseCapability.IDENTITY,
    }
)

#: 未显式指定时的股票池
DEFAULT_UNIVERSE = "mock"

#: 已知股票池名称（真正可用的名单由 registry 决定，这里只用于错误提示与校验）
UNIVERSE_PROVIDER_NAMES: tuple[str, ...] = ("mock", "a_share", "a_share_all")


class UniverseUnavailableError(StockDataError):
    """整个股票池都无法构建（行情源整体不可用）。

    继承 `StockDataError`，因此会被统一错误处理器转成 503 + 明确错误码，
    而不是退化成 500。**刻意不做任何降级**：`universe=a_share` 拿不到行情时
    绝不回落到样本数据 —— 那会让用户以为筛选结果来自真实 A 股。
    """

    code = CODE_UNIVERSE_UNAVAILABLE


def field_capability(field_name: str) -> UniverseCapability | None:
    """字段名 -> 它需要的能力；未知字段返回 None。"""
    definition = get_field(field_name)
    if definition is None:
        return None
    return _CATEGORY_CAPABILITY.get(definition.category)


def missing_capabilities(
    field_names: Sequence[str],
    capabilities: frozenset[UniverseCapability],
) -> tuple[str, ...]:
    """列出规则里「本股票池无法提供数据」的字段。

    返回**字段名**而不是能力名：报错时要能让用户看到具体是哪一条条件用不了。
    无法识别的字段也一并列出（它同样不可能被满足），保持「不静默」的原则。
    """
    unsupported: list[str] = []
    for name in field_names:
        capability = field_capability(name)
        if capability is None or capability not in capabilities:
            unsupported.append(name)
    return tuple(unsupported)


def required_capabilities(field_names: Sequence[str]) -> frozenset[UniverseCapability]:
    """一条规则引用到的字段需要哪些数据能力。

    用于告诉股票池「本轮到底要取哪几路数据」：只筛技术条件时不必去拉财务，
    只筛财务条件时也不必去拉行情。这既是性能上的省事，也是**正确性**上的必要 ——
    否则财务源挂掉会把一条纯技术筛选也一起拖成败。

    无法识别的字段会被跳过（它已经在校验阶段被 `UNKNOWN_FIELD` 拦下了）。
    """
    return frozenset(
        capability
        for capability in (field_capability(name) for name in field_names)
        if capability is not None
    )


def classify_target(
    target: ScreeningTarget,
    required_fields: Sequence[str],
) -> TargetDataStatus:
    """按「规则实际用到的字段」判断一只标的是否数据齐全。

    只检查规则引用到的字段：一只只有 45 根 K 线的股票，在 `MA20 > 10` 下是
    `evaluated`，在 `MA60 > 10` 下才是 `insufficient`。
    脱离规则谈「数据够不够」是没有意义的。
    """
    for name in required_fields:
        if target.value_of(name) is None:
            return TargetDataStatus.INSUFFICIENT
    return TargetDataStatus.EVALUATED


@dataclass(frozen=True, slots=True)
class ScreeningUniverse:
    """一个可以直接喂给 `ScreeningEngine` 的股票池。

    `targets` 是**会进入执行器**的标的；`unavailable` 是数据源没有提供行情的标的，
    它们被排除在判断之外，但仍计入 `size`，这样「池子里有多少只」和
    「真正判断了多少只」不会被混为一谈。
    """

    name: str
    capabilities: frozenset[UniverseCapability]
    data_source: DataSourceDescriptor
    targets: tuple[ScreeningTarget, ...]
    unavailable: tuple[ScreeningTarget, ...] = ()
    #: 本次实际请求行情的交易日数量；不取行情的股票池为 None
    quote_days: int | None = None

    @property
    def size(self) -> int:
        """股票池中的标的总数（含没有行情的那些）。"""
        return len(self.targets) + len(self.unavailable)

    def targets_for(self, market: Market | None) -> tuple[ScreeningTarget, ...]:
        """按市场筛选会进入执行器的标的。"""
        if market is None:
            return self.targets
        return tuple(item for item in self.targets if item.market is market)

    def unavailable_for(self, market: Market | None) -> tuple[ScreeningTarget, ...]:
        """按市场筛选没有行情的标的。"""
        if market is None:
            return self.unavailable
        return tuple(item for item in self.unavailable if item.market is market)


class ScreeningUniverseProvider(ABC):
    """股票池数据源接口。

    这是「数据获取」与「筛选执行」之间的接缝：未来要加批量拉取、缓存或落库，
    都应该实现本接口，而不是把逻辑写进路由或执行器。
    """

    #: 股票池标识，会出现在 API 的 `universe` 字段里
    name: str = "unknown"

    #: 这个股票池能提供哪些字段组的数据
    capabilities: frozenset[UniverseCapability] = frozenset()

    @abstractmethod
    async def load(
        self,
        *,
        required: frozenset[UniverseCapability] = frozenset(),
    ) -> ScreeningUniverse:
        """构建股票池。

        Args:
            required: 本轮规则实际需要的数据能力。空集合表示「不限定」，
                由实现自行决定取哪些维度。路由层在调用前已经用能力闸门保证
                `required` 是 `capabilities` 的子集。

        整体不可用时抛出 `UniverseUnavailableError`（→ 503）。
        单只标的取不到数据属于正常情况，标记为 `unavailable` 继续，不得抛出。
        """
