"""服务配置。

所有配置项均有安全默认值，Phase 0 不依赖任何外部密钥即可启动。
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """分析服务配置，可通过环境变量或同目录下的 .env 覆盖。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    analysis_port: int = 8000
    analysis_cors_origin: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    """返回进程内单例配置。"""
    return Settings()
