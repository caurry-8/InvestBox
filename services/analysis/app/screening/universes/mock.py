"""`universe=mock`：基于模拟指标数据文件的股票池。

这就是 Phase 2A 起一直在用的那套股票池，行为保持不变：16 只标的、
人工编造的财务 / 估值指标（不是真实财务数据，也不是实时行情）。

**它能提供的能力只有财务与估值两项。** 这一点必须如实声明：
`mock_metrics.json` 里没有任何行情，因此算不出 MA / MACD / RSI，
也没有涨跌幅 / 换手率 / 量比这类当日行情指标。
声明成 `TECHNICAL` 会让 `universe=mock` + `RSI < 70` 静默返回「0 只符合」，
而真实原因是「这个池子根本没有技术数据」—— 这正是本阶段要消除的误导。

需要技术条件或行情指标条件时用 `universe=a_share`。
"""

from __future__ import annotations

from app.screening.models import DataSourceDescriptor
from app.screening.universe import MockUniverseError, load_mock_universe
from app.screening.universes.base import (
    ScreeningUniverse,
    ScreeningUniverseProvider,
    UniverseCapability,
    UniverseUnavailableError,
)

__all__ = ["MockUniverseProvider"]


class MockUniverseProvider(ScreeningUniverseProvider):
    """加载 `mock_metrics.json`，不做任何行情请求。"""

    name = "mock"
    capabilities = frozenset({UniverseCapability.FINANCIAL, UniverseCapability.VALUATION})

    async def load(  # noqa: ARG002 - 接口要求带 required，本池不需要区分
        self,
        *,
        required: frozenset[UniverseCapability] = frozenset(),
    ) -> ScreeningUniverse:
        """加载模拟数据文件。

        `required` 被忽略：这套数据是一次性从文件读出来的，
        没有「按维度分路取数」的成本，也就不需要按需裁剪。
        """
        try:
            targets, descriptor = load_mock_universe()
        except MockUniverseError as error:
            # 数据文件损坏属于「整个股票池不可用」，统一转成 503 出口
            raise UniverseUnavailableError(str(error)) from error

        return ScreeningUniverse(
            name=self.name,
            capabilities=self.capabilities,
            data_source=self._describe(descriptor),
            targets=tuple(targets),
            # 模拟数据文件里每只标的都有指标，不存在「没有数据」的标的
            unavailable=(),
        )

    @staticmethod
    def _describe(descriptor: DataSourceDescriptor) -> DataSourceDescriptor:
        """在原始来源说明后补一句能力范围，避免只看到「模拟数据」却不知道缺什么。"""
        return DataSourceDescriptor(
            kind=descriptor.kind,
            provider=descriptor.provider,
            is_live=descriptor.is_live,
            message=(
                f"{descriptor.message}"
                "该股票池只提供财务 / 估值模拟指标，没有行情数据，"
                "因此既算不出 MA / MACD / RSI 等技术指标，也没有涨跌幅 / 换手率 / 量比"
                "这类当日行情指标 —— 技术条件与行情指标条件请改用 universe=a_share。"
            ),
        )
