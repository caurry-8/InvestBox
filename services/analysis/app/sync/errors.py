"""Tushare 错误分类，以及「无权限接口」的短路登记。

为什么需要单独分类：Tushare 把**性质完全不同**的情况混在同一个错误码里。
最典型的是 40203，它既可能是「频率超限」也可能是「没有权限」，
官方只给 code，靠 `msg` 文本区分：

| msg 形态 | 真实含义 | 应该怎么做 |
| --- | --- | --- |
| `抱歉，您每分钟最多访问该接口1次，权限的具体详情访问：…` | 频率超限 | **等待后重试** |
| `抱歉，您没有访问该接口的权限，…` | 无权限 | **立刻放弃，重试无意义** |
| `抱歉，您没有接口(xxx)访问权限，…` | 无权限 | **立刻放弃，重试无意义** |

注意两点，它们都是真实踩过的坑：

1. 几条 msg **都包含「权限」两个字**（限频那条的尾巴是「权限的具体详情」），
   所以**绝不能用 `"权限" in msg` 判无权限** —— 那会把限频误判成永久失败，
   整个同步任务就被误报成「数据源故障」；
2. 无权限的措辞**不止一种**。`您没有接口(xxx)访问权限` 和
   `您没有访问该接口的权限` 是两条不同的模板 —— 关键词表必须按**短语**
   收全（`访问权限` / `接口权限` / `没有接口` …），只收一种就会漏判，
   于是无权限又被归到 40203 的兜底分支、记成 `TUSHARE_RATE_LIMITED`。

另外「数据尚未发布」根本不是错误码：请求成功、`code=0`，只是 `items` 为空。
它必须由调用方按**结构**判断（交易日 + 0 行 → 尚未发布）。

本模块只负责**分类**；等待/重试策略在 `app.sync.datasource.fetch_with_retry`。
"""

from __future__ import annotations

from app._compat import StrEnum

# --------------------------------------------------------------------- 错误码

#: Tushare 的「频率超限 / 无权限」共用错误码
RATE_LIMIT_CODE = 40203

#: Token 相关错误（未上传 / 无效 / 过期）
AUTH_ERROR_CODES = frozenset({40001, 40101})

#: 参数错误（本地 bug，重试无意义）
BAD_REQUEST_CODES = frozenset({-2001, -2002, -2003})

# --------------------------------------------------------------------- 关键词
#
# 用**短语**而不是单个词匹配：限频消息里也含「权限」，只在短语层面
# 才分得清「没有访问该接口的权限」和「权限的具体详情访问」。

_PERMISSION_PHRASES = (
    # 「抱歉，您没有访问该接口的权限，权限的具体详情访问：…」
    "没有访问该接口的权限",
    "没有访问权限",
    # 「抱歉，您没有接口(fina_indicator)访问权限，权限的具体详情访问：…」
    # 这是**真实遇到过**的措辞：`没有接口(xxx)访问权限`。
    # 旧的关键词表里没有「访问权限」，于是这条被当成限频 —— 见模块顶部说明。
    "访问权限",
    "接口权限",
    "没有接口",
    "无此接口",
    # 泛化兜底
    "无权限",
    "没有权限",
    "权限不足",
    "权限不够",
    "无权访问",
    "未开通",
    "没有开通",
    # 积分不够 = 拿不到接口，等待也解决不了
    "积分不足",
    "积分不够",
    "积分太低",
)

#: 限频措辞是**高度模板化**的（「每分钟/每小时/每天最多访问该接口 N 次」），
#: 而权限措辞相当发散 —— 所以先匹配更具体的限频模板。
#: 注意：限频那条 msg 的尾巴是「权限的具体详情访问：…」，**含「权限」两字**，
#: 因此绝不能用 `"权限" in msg` 判无权限（这正是要修的 bug）。
_RATE_PHRASES = (
    "每分钟",
    "每小时",
    "每天最多",
    "访问次数",
    "请求过于频繁",
    "频率",
    "次/分钟",
    "次/小时",
    "访问太频繁",
)

_NETWORK_PHRASES = (
    "请求失败",
    "connect",
    "timed out",
    "timeout",
    "超时",
    "连接",
    "network",
    "connection",
)

_AUTH_PHRASES = ("token", "令牌", "认证", "登录", "登陆")


class TushareErrorKind(StrEnum):
    """一次 Tushare 请求失败的归类。"""

    #: 频率超限 —— 等待后重试
    RATE_LIMITED = "rate_limited"
    #: 接口无权限 —— 永久性，不重试，并登记到短路表
    NO_PERMISSION = "no_permission"
    #: Token 无效 / 未配置 —— 永久性，不重试
    AUTH_FAILED = "auth_failed"
    #: 数据尚未发布（交易日已到但数据源还没有）—— 不重试，保持 waiting_for_source
    NOT_PUBLISHED = "not_published"
    #: 网络 / 超时 —— 指数退避重试
    NETWORK = "network"
    #: 参数错误 —— 本地 bug，不重试
    BAD_REQUEST = "bad_request"
    #: 其它未识别错误 —— 保守地按可重试处理
    UNKNOWN = "unknown"


#: 需要「等待 + 重试」的类别
RETRYABLE_KINDS = frozenset(
    {
        TushareErrorKind.RATE_LIMITED,
        TushareErrorKind.NETWORK,
        TushareErrorKind.UNKNOWN,
    }
)

#: 永久失败、重试只会浪费配额的类别
TERMINAL_KINDS = frozenset(
    {
        TushareErrorKind.NO_PERMISSION,
        TushareErrorKind.AUTH_FAILED,
        TushareErrorKind.BAD_REQUEST,
        TushareErrorKind.NOT_PUBLISHED,
    }
)


def _contains_any(text: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase in text for phrase in phrases)


def looks_like_permission_denied(message: str) -> bool:
    """消息是否明确表达「没有权限」。

    刻意不用 `"权限" in message`：限频消息里同样含「权限」。
    """
    return _contains_any(message or "", _PERMISSION_PHRASES)


def looks_like_rate_limited(message: str) -> bool:
    return _contains_any(message or "", _RATE_PHRASES)


def looks_like_network_failure(message: str) -> bool:
    return _contains_any((message or "").lower(), _NETWORK_PHRASES)


def looks_like_auth_failure(message: str) -> bool:
    return _contains_any((message or "").lower(), _AUTH_PHRASES)


def classify_tushare_error(
    *,
    code: int | None = None,
    message: str = "",
    http_status: int | None = None,
) -> TushareErrorKind:
    """把一次失败归类。

    Tushare 的**限频**和**无权限**共用 `code=40203`，只能靠 msg 文本区分，
    而两条 msg **都含「权限」**（限频那条的尾巴是「权限的具体详情访问：…」）。
    所以匹配必须是**短语级**的，判定顺序也必须固定：

    1. **无权限短语**（`没有接口(xxx)访问权限` / `没有访问该接口的权限` / `积分不足` …）
       —— 短语级匹配，限频模板里不含这些短语，所以先判它是安全的；
    2. **限频短语**（`每分钟` / `每小时` / `每天最多` …）—— 高度模板化；
    3. 错误码（40203 兜底归类为限频；Token 码归认证；参数码归 bad_request）；
    4. HTTP 状态码（402 → 限频，5xx → 网络，401/403 → 认证）；
    5. 关键词兜底（网络 / 认证）；
    6. 都不匹配 → `UNKNOWN`（保守地当作可重试）。

    为什么第 1 步敢放在第 2 步前面：第 1 步用的是**完整短语**而不是
    `"权限" in msg`。`tests/test_sync_ratelimit.py` 里有针对两条**真实模板**
    的回归用例，任何把限频认成无权限（或反之）的改动都会立刻失败。
    """
    text = message or ""

    # 1) 无权限（短语级匹配）
    if looks_like_permission_denied(text):
        return TushareErrorKind.NO_PERMISSION

    # 2) 限频
    if looks_like_rate_limited(text):
        return TushareErrorKind.RATE_LIMITED

    # 3) 错误码
    if code is not None:
        if code == RATE_LIMIT_CODE:
            # 走到这里说明 msg 里既没有无权限短语也没有限频短语；
            # 40203 的语义就是「配额相关」，按限频处理更安全（等待而不是永久放弃）
            return TushareErrorKind.RATE_LIMITED
        if code in AUTH_ERROR_CODES:
            return TushareErrorKind.AUTH_FAILED
        if code in BAD_REQUEST_CODES:
            return TushareErrorKind.BAD_REQUEST

    # 4) HTTP 状态码
    if http_status is not None:
        if http_status == 402:
            return TushareErrorKind.RATE_LIMITED
        if http_status in (401, 403):
            return TushareErrorKind.AUTH_FAILED
        if 500 <= http_status < 600:
            return TushareErrorKind.NETWORK

    # 5) 关键词兜底
    if looks_like_network_failure(text):
        return TushareErrorKind.NETWORK
    if looks_like_auth_failure(text):
        return TushareErrorKind.AUTH_FAILED

    return TushareErrorKind.UNKNOWN


#: 归类 → 落库用的 error_code。便于在 `sync_records.error_code` 里一眼看出原因。
ERROR_CODES: dict[TushareErrorKind, str] = {
    TushareErrorKind.RATE_LIMITED: "TUSHARE_RATE_LIMITED",
    TushareErrorKind.NO_PERMISSION: "TUSHARE_NO_PERMISSION",
    TushareErrorKind.AUTH_FAILED: "TUSHARE_AUTH_FAILED",
    TushareErrorKind.NOT_PUBLISHED: "TUSHARE_DATA_NOT_PUBLISHED",
    TushareErrorKind.NETWORK: "TUSHARE_NETWORK_FAILED",
    TushareErrorKind.BAD_REQUEST: "TUSHARE_BAD_REQUEST",
    TushareErrorKind.UNKNOWN: "TUSHARE_UNKNOWN_FAILED",
}


def error_code_for(kind: TushareErrorKind | None) -> str:
    if kind is None:
        return "TUSHARE_UNKNOWN_FAILED"
    return ERROR_CODES.get(kind, "TUSHARE_UNKNOWN_FAILED")


# --------------------------------------------------------------------- 短路表


class UnauthorizedApiRegistry:
    """进程内记忆「哪些接口已确认无权限」。

    没有权限是**永久性**事实：同一个进程里再试一次、再试十次都不会变。
    所以第一次撞到就登记，之后 `TushareBulkClient` 直接短路抛错，
    一个请求都不发 —— 满足「无权限接口不得反复请求」。

    跨进程（每天一次的 CLI）由 `SyncOrchestrator` 读 `sync_records`
    里上一次的 `TUSHARE_NO_PERMISSION` 来决定是否跳过。
    """

    def __init__(self) -> None:
        self._apis: dict[str, str] = {}

    def mark(self, api_name: str, message: str = "") -> None:
        if api_name:
            self._apis.setdefault(api_name, message)

    def contains(self, api_name: str) -> bool:
        return api_name in self._apis

    def reason(self, api_name: str) -> str | None:
        return self._apis.get(api_name)

    def clear(self) -> None:
        self._apis.clear()

    def snapshot(self) -> dict[str, str]:
        return dict(self._apis)


#: 进程级默认登记表 —— `TushareBulkClient` 默认共享它。
UNAUTHORIZED_APIS = UnauthorizedApiRegistry()


__all__ = [
    "AUTH_ERROR_CODES",
    "BAD_REQUEST_CODES",
    "ERROR_CODES",
    "RATE_LIMIT_CODE",
    "RETRYABLE_KINDS",
    "TERMINAL_KINDS",
    "UNAUTHORIZED_APIS",
    "TushareErrorKind",
    "UnauthorizedApiRegistry",
    "classify_tushare_error",
    "error_code_for",
    "looks_like_auth_failure",
    "looks_like_network_failure",
    "looks_like_permission_denied",
    "looks_like_rate_limited",
]
