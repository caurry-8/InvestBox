"""筛选相关的错误码 / 提示码。

这些取值会直接出现在 API 响应里，属于对外契约的一部分，
前端与测试都按它们做分支判断，因此集中定义、不要散落成魔法字符串。
"""

from __future__ import annotations

__all__ = [
    "CODE_EMPTY_CONDITIONS",
    "CODE_EXTRA_VALUE",
    "CODE_INVALID_LOGIC",
    "CODE_INVALID_RANGE",
    "CODE_INVALID_RULE",
    "CODE_INVALID_STRUCTURE",
    "CODE_INVALID_VALUE_TYPE",
    "CODE_MISSING_VALUE",
    "CODE_NOT_ARITY",
    "CODE_OPERATOR_NOT_ALLOWED",
    "CODE_TOO_DEEP",
    "CODE_TOO_MANY_CONDITIONS",
    "CODE_UNKNOWN_FIELD",
    "CODE_UNKNOWN_OPERATOR",
    "CODE_UNSUPPORTED_CONDITION",
    "CODE_UNSUPPORTED_DATA_CAPABILITY",
    "CODE_UNSUPPORTED_MARKET",
    "CODE_UNSUPPORTED_UNIVERSE",
    "CODE_UNIVERSE_UNAVAILABLE",
    "CODE_VALIDATION_ERROR",
    "CODE_VALUE_NOT_ALLOWED",
    "CODE_VALUE_OUT_OF_RANGE",
    "WARN_MOCK_DATA",
]

# ---------------------------------------------------------------- 结构类
#: 节点既不是条件也不是逻辑组，或字段类型不对
CODE_INVALID_STRUCTURE = "INVALID_STRUCTURE"
#: logic 不是 and / or / not
CODE_INVALID_LOGIC = "INVALID_LOGIC"
#: 条件列表为空（根或某个组）
CODE_EMPTY_CONDITIONS = "EMPTY_CONDITIONS"
#: NOT 必须恰好包含一个子节点
CODE_NOT_ARITY = "NOT_ARITY"
#: 条件总数超过上限
CODE_TOO_MANY_CONDITIONS = "TOO_MANY_CONDITIONS"
#: 嵌套层级超过上限
CODE_TOO_DEEP = "TOO_DEEP"

# ---------------------------------------------------------------- 字段类
#: 字段不存在
CODE_UNKNOWN_FIELD = "UNKNOWN_FIELD"
#: operator 本身无法识别（拼写错误等）
CODE_UNKNOWN_OPERATOR = "UNKNOWN_OPERATOR"
#: 该 operator 不能用在当前字段上
CODE_OPERATOR_NOT_ALLOWED = "OPERATOR_NOT_ALLOWED"
#: 缺少 value
CODE_MISSING_VALUE = "MISSING_VALUE"
#: 不需要 value 的 operator 却传了 value（提示级）
CODE_EXTRA_VALUE = "EXTRA_VALUE"
#: value 类型不对
CODE_INVALID_VALUE_TYPE = "INVALID_VALUE_TYPE"
#: 数值超出字段允许范围
CODE_VALUE_OUT_OF_RANGE = "VALUE_OUT_OF_RANGE"
#: 枚举取值不在允许集合内
CODE_VALUE_NOT_ALLOWED = "VALUE_NOT_ALLOWED"
#: between 的区间非法（不是两个数 / 下界大于上界）
CODE_INVALID_RANGE = "INVALID_RANGE"

# ---------------------------------------------------------------- 可执行性
#: 字段语法合法，但当前阶段无法执行（支撑位 / 压力位等尚无算法）
CODE_UNSUPPORTED_CONDITION = "UNSUPPORTED_CONDITION"
#: 字段本身可执行，但当前股票池不提供该字段所需的数据能力
#: （例如 `universe=a_share` 上的财务条件）。与 UNSUPPORTED_CONDITION 刻意分开：
#: 前者换一个股票池就能执行，后者换哪个股票池都一样。
CODE_UNSUPPORTED_DATA_CAPABILITY = "UNSUPPORTED_DATA_CAPABILITY"
#: 请求了当前阶段未启用的市场
CODE_UNSUPPORTED_MARKET = "UNSUPPORTED_MARKET"
#: 请求了当前阶段未提供的股票池
CODE_UNSUPPORTED_UNIVERSE = "UNSUPPORTED_UNIVERSE"
#: 规则本身不合法（/screening/run 的 400 出口）
CODE_INVALID_RULE = "INVALID_RULE"
#: 请求参数不合法（缺少必填参数、参数超出允许范围等）
CODE_VALIDATION_ERROR = "VALIDATION_ERROR"
#: 筛选数据不可用
CODE_UNIVERSE_UNAVAILABLE = "SCREENING_DATA_UNAVAILABLE"

# ---------------------------------------------------------------- 提示类
#: 数据来源为模拟数据
WARN_MOCK_DATA = "MOCK_DATA"
