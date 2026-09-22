"""跨 Python 版本的兼容垫片。

本项目**同时**在 Python 3.10、3.11、3.12、3.13 上运行，但部分标准库 API
是 Python 3.11 才引入的。直接 `from enum import StrEnum` 或
`from datetime import UTC` 在 3.10 上会 `ImportError`。

为避免在每个使用点都写 try/except，这里集中提供**与 3.11+ 完全等价**
的 shim：

- `StrEnum` —— 3.11+ 标准库有；3.10 用 `class C(str, Enum)` 实现。
  行为差异对比：

  | 行为                | 3.11+ StrEnum        | 本模块 shim          |
  | ------------------- | -------------------- | -------------------- |
  | `isinstance(m, str)`| True                 | True                 |
  | `m == "FOO"`        | True                 | True                 |
  | `str(m)`            | `"FOO"`              | `"FOO"`              |
  | `m.value`           | `"FOO"`              | `"FOO"`              |
  | `repr(m)`           | 与具体实现有关       | 与具体实现有关       |

  `repr()` 的具体字面形式与 CPython 版本有关；本项目未基于 `repr()` 做
  任何判断，因此不影响业务。

- `UTC` —— 3.11+ `datetime.UTC`；3.10 用 `datetime.timezone.utc`。

注意：**不要**在 shim 中引入新行为 —— 只把 3.11+ 的语法降级到 3.10，
不修改任何业务逻辑、筛选规则、数据同步或 API 契约。
"""

from __future__ import annotations

import sys

if sys.version_info >= (3, 11):
    # `datetime.UTC` 同样是 3.11+ 才有的别名；这里统一导出，
    # 让调用方用 `from app._compat import UTC` 而不是 `from datetime import UTC`。
    from datetime import UTC  # noqa: F401
    from enum import StrEnum  # noqa: F401 —— 3.11+ 标准库原生 StrEnum
else:  # pragma: no cover —— 当前 CI 在 3.13，但保留 3.10 兼容路径
    from datetime import timezone
    from enum import Enum

    class StrEnum(str, Enum):
        """Python 3.10 下 StrEnum 的最小可用实现。

        - 成员同时是 `str` 与 `Enum`，`isinstance(Market.CN, str)` 为 True；
        - `Market.CN == "CN"` 为 True（str 比较语义）；
        - `Market.CN` 与 `Market.CN.value` 行为一致；
        - `str(Market.CN)` 返回 `"CN"`，与 3.11+ StrEnum 一致。
        """

        __slots__ = ()

        def __str__(self) -> str:
            # 显式委托给 str.__str__，避免 Enum 的默认 __str__ 在某些子类中
            # 改写成 "<ClassName.FOO>"。
            return str.__str__(self)

    UTC = timezone.utc

__all__ = ["StrEnum", "UTC"]
