"""服务配置。

所有配置项均有安全默认值，缺少 Token 等凭据时服务依旧可以启动，
只是对应的真实数据源不会被启用。
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.screening.parser.llm_transport import DEFAULT_LLM_BASE_URL, DEFAULT_LLM_MODEL

#: 支持的股票数据源
#:
#: - `local`：本地样本（默认；开发 / 单测）
#: - `sqlite`：本地 SQLite 缓存（**推荐生产**；由 `app.sync` 从 Tushare 落地）
#: - `tushare`：**已废弃**，仅保留兼容；筛选时直接调 Tushare 接口
#:
#: 三个取值都在 `app.deps.create_provider` / `create_*_provider` 里有对应实现。
#: 漏掉 `sqlite` 会让 `STOCK_PROVIDER=sqlite` 在 `Settings()` 构造时直接
#: `ValidationError` —— 所以这里必须与 deps 的实现保持同步。
StockProviderName = Literal["local", "sqlite", "tushare"]

#: 自然语言解析器实现
ScreeningParserName = Literal["mock", "llm"]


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
    #: 首选数据源：
    #:   - `local`（默认）：本地样本（开发 / 单测用）
    #:   - `sqlite`：本地 SQLite（推荐生产配置；需先跑 sync 服务）
    #:   - `tushare`：**已废弃**，仅保留兼容；筛选时直接调 Tushare 接口
    stock_provider: StockProviderName = "local"

    #: 首选数据源失败时，是否降级到本地样本数据
    #: （仅 `stock_provider=tushare` 时生效；`sqlite` 模式永远不会降级）
    stock_enable_fallback: bool = True

    #: Tushare Token。仅在 STOCK_PROVIDER=tushare 或同步 Tushare 数据时需要，
    #: 留空表示未连接。
    tushare_token: str = ""

    #: 数据源请求超时（秒）
    stock_request_timeout: float = 15.0

    #: 搜索返回条数上限
    stock_search_limit: int = 20

    #: SQLite 数据库文件路径。留空 → 使用 `INVESTBOX_DB_PATH` 环境变量或
    #: `<仓库根>/database/investbox.db`。**仅 `stock_provider=sqlite` 时生效**。
    sqlite_path: str = ""
    #: Desktop/portable runtime can read an existing database without initialization writes.
    sqlite_read_only: bool = False
    # Desktop technical screening needs stocks + daily, without a daily_basic permission dependency.
    desktop_daily_only: bool = False

    # ---------------------------------------------------------- 数据同步（限频）
    # Tushare 的频次限制是**按接口**给的，121 积分账号尤其紧：
    #   daily        官方 50 次/分钟
    #   daily_basic  **1 次/小时**（实测 40203：`频率超限(1次/小时)`）
    #   stock_basic  **1 次/小时**
    # 同步是后台任务，宁可慢一点也不要撞 40203 —— 所以下面默认值
    # 都留了余量。参见 `app.sync.ratelimit`。

    #: `daily` 每分钟最多请求多少次（官方 50，默认留余量）
    sync_daily_per_minute: int = 45

    #: `daily_basic` 每分钟最多请求多少次（121 积分下的分钟窗口）
    sync_daily_basic_per_minute: int = 1

    #: `daily_basic` 每小时最多请求多少次（**实测就是 1**；与分钟窗口取更严的）
    sync_daily_basic_per_hour: int = 1

    #: `fina_indicator` / `dividend` 每分钟最多请求多少次
    sync_financial_per_minute: int = 1

    #: `trade_cal` 每分钟最多请求多少次。
    #: **实测报文出现过 `频率超限(1次/分钟)` 与 `频率超限(1次/小时)` 两种**
    #: （2026-09-26 连续两次 sync）；这里按 1 次/分钟设**进程内**下限，
    #: 而跨进程的重复调用由「撞限频后不重试、明确失败」兜底
    #: （见 `app.sync.date_loop.fetch_window_trade_dates`）。
    sync_trade_cal_per_minute: int = 1

    #: 单轮 `sync` 最多请求多少个交易日的 `daily`（0 = 不限制）
    sync_daily_max_dates_per_run: int = 45

    #: 单轮 `sync` 最多请求多少个交易日的 `daily_basic`。
    #: **121 积分低成本模式下必须为 1** —— 一次普通 sync 只请求一个日期，
    #: 绝不连续请求多个日期（否则会撞 1 次/小时的 40203）。
    #: 只有把 `sync_daily_basic_latest_only` 关掉（回到缺口补齐模式）时，
    #: 这个上限才会真正起作用。
    sync_daily_basic_max_dates_per_run: int = 1

    #: `daily_basic` 是否使用「只同步最新交易日」策略（121 积分低成本模式）。
    #:
    #: - `true`（默认）：只盯最新可用交易日，**不补历史缺口**。
    #:   最新交易日已存在 → 0 请求；尚未发布 → `waiting_for_source`；
    #:   限频 → `throttled`（映射 `waiting_for_source`）。
    #:   数据库允许存在历史空洞（例如 2026-03-09 → 最新交易日）。
    #: - `false`：回到原来的「固定回看窗口 + 缺口补齐」，会逐轮补历史 ——
    #:   在 1 次/小时的配额下后果是每轮耗掉一小时配额且几乎无收益。
    sync_daily_basic_latest_only: bool = True

    #: `valuation` 是否同样只派生最新交易日（跟随 `daily_basic`）。
    #: 估值从本地 `daily_basic` 派生，**不单独请求 Tushare**。
    sync_valuation_latest_only: bool = True

    #: 撞到限频后至少等待多少秒再重试
    sync_rate_limit_wait_seconds: float = 60.0

    #: 日期驱动同步（行情 / 每日指标 / 估值）的回看窗口（自然日）。
    #: 200 ≈ 120 个交易日，够 MA60 / MACD / RSI14 用。
    #: 固定回看而不是「本地最新 + 1」，是为了让被限频打断留下的缺口能被补齐。
    sync_lookback_days: int = 200

    #: `trade_cal` 不可用时，`daily` 回退探测的自然日上限。
    #:
    #: 交易日历只是**辅助**数据源（实测 1 次/分钟 ~ 1 次/小时，极不稳定）。
    #: 它挂掉时改由「本地最新行情之后 → 今天」逐日请求 `daily`、由返回值
    #: 决定哪一天真的是交易日 —— 而不是让当日行情永远进不来。
    #: 10 天足够覆盖周末 + 小长假，且远在 `daily`（45 次/分钟）的配额之内。
    #: 设为 0 或负数会被夹到 1。见 `app.sync.date_loop.fallback_candidate_dates`。
    sync_fallback_window_days: int = 10

    #: 无权限的接口类型是否在**全链路同步**里跳过。
    #: 只影响 `bootstrap` / `sync`（不带 `--type`）；显式
    #: `sync --type=financial` 仍然会尝试（人为意图优先）。
    sync_skip_known_denied: bool = True

    #: 普通增量 sync 是否强制刷新股票列表（`stock_basic`）。
    #: 默认 False：本地 `stocks` 已有数据时不再请求 —— `stock_basic` 在
    #: 121 积分下限制 1 次/小时，每次 sync 都请求必然撞 40203。
    #: `bootstrap` 与显式 `sync --type=universe` 不受本开关影响，总会请求。
    sync_universe_refresh: bool = False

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

    # ---------------------------------------------------------- 筛选股票池
    # `universe=a_share` 需要为股票池里的每只标的取日线行情来算技术指标。
    #
    #: 每只标的默认取多少个**交易日**的行情。
    #: 120 是覆盖面而不是指标参数：MA20 要 20 根、MA60 要 60 根、
    #: MACD 要 34 根、RSI14 要 15 根，120 根能让它们全部有值并留出余量。
    #: 指标窗口本身始终是 Phase 2B-2A 定死的 20 / 60 / 12-26-9 / 14，不受此配置影响。
    screening_quote_days: int = 120

    #: 连续多少次行情请求**抛错**后判定行情源整体不可用（熔断）。
    #: 目的是避免「数据源已经挂了，却还要把 5000 只标的挨个请求一遍」。
    #: 注意：请求成功但没有该标的的数据不算失败，不影响本计数。
    screening_quote_failure_threshold: int = 5

    #: 财务数据源跟随 `stock_provider`（与行情一致），不单独配置。
    # 财务同样**没有降级**：拿不到就明确失败，绝不用样本财务数据顶替真实 A 股。
    #
    #: 连续多少次财务请求抛错后判定财务源整体不可用（熔断）。
    #: 与行情分开计数：两路数据源的失败互不相干，
    #: 「只筛技术条件」时也不会因为财务源挂掉而失败。
    screening_financial_failure_threshold: int = 5

    #: 估值数据源跟随 `stock_provider`（与财务 / 行情一致），不单独配置。
    # 估值也**没有降级**：拿不到就明确失败，绝不用样本估值数据顶替真实 A 股。
    #
    #: 连续多少次估值请求抛错后判定估值源整体不可用（熔断）。
    #: 与行情 / 财务分开计数：「只筛技术条件」或「只筛财务条件」时
    #: 不会因为估值源挂掉而失败。
    screening_valuation_failure_threshold: int = 5

    #: 当日行情指标数据源（涨跌幅 / 换手率 / 量比）跟随 `stock_provider`，
    #: 与行情 / 财务 / 估值一致，同样**没有降级**。
    #
    #: 连续多少次行情指标请求抛错后判定该源整体不可用（熔断）。
    #: 与行情序列分开计数：只筛换手率的规则不该因为行情序列拉不到而失败。
    screening_market_failure_threshold: int = 5

    # ---------------------------------------------------------- 自然语言解析
    # `POST /screening/parse` 用哪个解析器：
    #   mock（默认）→ 确定性词表，无外部依赖，未配置 LLM 的环境照常运行
    #   llm         → 调用 OpenAI 兼容的模型服务，把自然语言翻译成 Screening DSL
    #
    # ⚠️ 两条铁律：
    #   1. 模型只产出 DSL，**不**参与筛选计算，**不**产生股票结果；
    #   2. 模型输出与用户手写规则走**同一个** ScreeningValidator。
    #: 解析器实现
    screening_parser: ScreeningParserName = "mock"

    #: 模型服务的 API Key。留空表示未配置 —— 选了 llm 模式时会返回
    #: `LLM_NOT_CONFIGURED`，而不是悄悄退回 mock（那会让人以为拿到了模型结果）。
    #: 切勿写入版本库：只从环境变量 / .env 读取。
    llm_api_key: str = ""

    #: OpenAI 兼容的模型服务地址（不含 /chat/completions）
    llm_base_url: str = DEFAULT_LLM_BASE_URL

    #: 模型名
    llm_model: str = DEFAULT_LLM_MODEL

    #: 单次模型请求超时（秒）。解析是交互式操作，超时不宜过长。
    llm_timeout: float = 30.0

    @property
    def fallback_provider(self) -> StockProviderName | None:
        """降级数据源；首选已是 local / sqlite 时无需再降级。

        - `local` → 无降级（已经是本地）
        - `sqlite` → 无降级（SQLite 是缓存，没有"降级到缓存"的概念）
        - `tushare` → 在 Tushare 拉取失败时降级到 local（保持旧版本行为）
        """
        if self.stock_provider == "local":
            return None
        if self.stock_provider == "sqlite":
            return None
        if not self.stock_enable_fallback:
            return None
        return "local"


@lru_cache
def get_settings() -> Settings:
    """返回进程内单例配置。"""
    return Settings()
