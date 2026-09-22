"""Python 3.10 兼容垫片的回归测试。

确保 `StrEnum` / `UTC` 在 3.10 上不存在 / 行为不同时，
`app._compat` 仍能提供等价的实现：

- `StrEnum`：成员同时是 `str` 和 `Enum`，`m == "FOO"` 为 True，
  `str(m)` 为 `"FOO"`（与 3.11+ 标准库 `StrEnum` 一致）。
- `UTC`：与 `datetime.timezone.utc` 是同一个对象。

注意：这些断言只覆盖「业务依赖的 4 个属性」（`== str`、`isinstance(str)`、
`str(m)`、`m.value`）。`repr()` 的具体字面形式与 CPython 版本有关，
本项目未基于 `repr()` 做任何业务判断，因此不强制对齐。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app._compat import UTC, StrEnum


class _Color(StrEnum):
    RED = "red"
    GREEN = "green"
    BLUE = "blue"


class TestStrEnumShim:
    def test_member_is_str_instance(self) -> None:
        """成员同时是 str 与 StrEnum —— 业务用 `isinstance(value, str)` 做序列化。"""
        red = _Color.RED
        assert isinstance(red, str)
        assert isinstance(red, StrEnum)

    def test_member_equals_string(self) -> None:
        """`M == "FOO"` 必须为 True —— 业务在多处直接拿枚举与字符串比较。"""
        assert _Color.RED == "red"
        assert _Color.GREEN == "green"
        assert _Color.BLUE != "purple"

    def test_str_returns_value(self) -> None:
        """`str(M.FOO)` 必须返回 "FOO"，不是 "<Color.FOO>"。

        API 契约里多处把 StrEnum 直接序列化为字符串。
        """
        assert str(_Color.RED) == "red"
        assert str(_Color.GREEN) == "green"

    def test_value_is_string(self) -> None:
        """`M.value` 必须等于声明的字符串。"""
        assert _Color.RED.value == "red"
        assert _Color.GREEN.value == "green"

    def test_lookup_by_value(self) -> None:
        """`_Color("red")` 必须能找到对应的成员。"""
        assert _Color("red") is _Color.RED
        with pytest.raises(ValueError):
            _Color("purple")

    def test_iteration_order_matches_definition(self) -> None:
        """迭代顺序与定义顺序一致（与 3.11+ 一致）。"""
        assert [m.value for m in _Color] == ["red", "green", "blue"]


class TestUTCShim:
    def test_utc_is_timezone_utc(self) -> None:
        """在两个 Python 版本上 `app._compat.UTC` 必须等价于 `timezone.utc`。"""
        assert UTC is timezone.utc

    def test_datetime_now_utc_works(self) -> None:
        """`datetime.now(UTC)` 必须能正确产生带时区的当前时间。"""
        now = datetime.now(UTC)
        assert now.tzinfo is not None
        assert now.utcoffset().total_seconds() == 0
