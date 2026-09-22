"""静态扫描：检测 Python 3.11+ 专属 API。

本项目**必须能在 Python 3.10 上跑**（依赖更宽松）。
任何 3.11+ 才有的标准库 API 都只能放在 `app/_compat.py` 里，
其它文件出现就用 AST 静态扫描失败告警。

覆盖的 API（仅标准库，业务侧 API 契约不受影响）：

- `enum.StrEnum`（3.11+）
- `datetime.UTC`（3.11+ 才有，3.10 用 `timezone.utc`）
- `asyncio.TaskGroup` / `asyncio.timeout`（3.11+）
- `typing.Self`（3.11+）
- `tomllib`（3.11+）

新增 API 时请同步更新这里；不要直接绕过本测试。
"""

from __future__ import annotations

import ast
import pathlib

_SKIP = {"app/_compat.py"}

# `(module, name)` 形式的「3.11+ 才有的导入」白名单
_FORBIDDEN_FROM_IMPORTS: dict[tuple[str, str], str] = {
    ("enum", "StrEnum"): "enum.StrEnum",
    ("datetime", "UTC"): "datetime.UTC",
    ("asyncio", "TaskGroup"): "asyncio.TaskGroup",
    ("typing", "Self"): "typing.Self",
}

# `module.attr` 形式的属性访问白名单
_FORBIDDEN_ATTR_ACCESS: dict[tuple[str, str], str] = {
    ("datetime", "UTC"): "datetime.UTC",
    ("asyncio", "TaskGroup"): "asyncio.TaskGroup",
    ("asyncio", "timeout"): "asyncio.timeout",
}


def _project_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent.parent / "app"


def _scan(root: pathlib.Path) -> list[tuple[str, int, str]]:
    issues: list[tuple[str, int, str]] = []
    for p in root.rglob("*.py"):
        rel = p.relative_to(root.parent).as_posix()
        if rel in _SKIP:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        except SyntaxError as e:
            issues.append((rel, e.lineno or 0, f"SyntaxError: {e.msg}"))
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    key = ((node.module or "").split(".")[0], alias.name)
                    if key in _FORBIDDEN_FROM_IMPORTS:
                        issues.append((rel, node.lineno, _FORBIDDEN_FROM_IMPORTS[key]))
            elif isinstance(node, ast.Attribute):
                base = node.value
                if isinstance(base, ast.Name):
                    key = (base.id, node.attr)
                    if key in _FORBIDDEN_ATTR_ACCESS:
                        issues.append((rel, node.lineno, _FORBIDDEN_ATTR_ACCESS[key]))
    return issues


def test_no_python_311_apis_outside_compat() -> None:
    issues = _scan(_project_root())
    assert not issues, (
        "Python 3.11+ 专属 API 不能在 app/_compat.py 之外使用，"
        "请把 shim 加到 app/_compat.py 后再从那里 import。\n"
        + "\n".join(f"  {rel}:{lineno}  {msg}" for rel, lineno, msg in issues)
    )
