"""服务配置。

所有配置项均有安全默认值，缺少 Token 等凭据时服务依旧可以启动，
只是对应的真实数据源不会被启用。
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

#: 支持的股票数据源
StockProviderName = Literal["local", "tushare"]


class Settings(BaseSettings):
    """分析服务配置，可通过环境变量或同目录下的 .env 覆盖。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    analysis_port: int = 8000
    #: 允许跨域的前端地址，逗号分隔。
    #: 默认同时放行 localhost 与 127.0.0.1 —— 它们是不同的 origin，
    #: 但都能打开本地开发服务器，只放行一个会让另一种写法静默失败。
    analysis_cors_origin: str = "http://localhost:3000,http://127.0.0.1:3000"

    @property
    def cors_origins(self) -> list[str]:
        """把逗号分隔的 origin 拆成列表。"""
        return [item.strip() for item in self.analysis_cors_origin.split(",") if item.strip()]

    # ---------------------------------------------------------- 股票数据源
    #: 首选数据源：local（本地样本）| tushare（真实在线）
    stock_provider: StockProviderName = "local"

    #: 首选数据源失败时，是否降级到本地样本数据
    stock_enable_fallback: bool = True

    #: Tushare Token。仅在 STOCK_PROVIDER=tushare 时需要，留空表示未连接。
    tushare_token: str = ""

    #: 数据源请求超时（秒）
    stock_request_timeout: float = 15.0

    #: 搜索返回条数上限
    stock_search_limit: int = 20

    # ---------------------------------------------------------- 日线行情
    # 行情数据源**跟随 `stock_provider`**，不再单独配置：
    # 同一套配置下不应该出现「股票列表来自 Tushare、行情来自本地样本」
    # 这种半真半假的组合，那正是最容易被误读成真实数据的情形。
    #
    # 与股票基础信息不同，行情**没有降级**：真实行情源不可用时宁可返回 503，
    # 也不回落到本地样本 —— 把样本行情混进真实链路等于伪造数据。

    #: 未显式指定 days 时，默认返回多少个交易日
    quote_default_days: int = 120

    #: 单次请求最多返回多少个交易日（防止一次拉取过长时间窗）
    quote_max_days: int = 1000

    @property
    def fallback_provider(self) -> StockProviderName | None:
        """降级数据源；首选已是 local 时无需再降级。"""
        if not self.stock_enable_fallback or self.stock_provider == "local":
            return None
        return "local"


@lru_cache
def get_settings() -> Settings:
    """返回进程内单例配置。"""
    return Settings()
