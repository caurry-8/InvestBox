"""`STOCK_PROVIDER=sqlite` 与 sync CLI 的配置一致性测试。

覆盖两类问题：

1. **配置/实现脱节**：`Settings.stock_provider` 的 Literal 一度漏掉 `sqlite`，
   导致 `python -m app.sync.cli status` 直接 `ValidationError` ——
   即便 `deps.create_*_provider` 早就实现了 `sqlite` 分支。
2. **读写不同库**：sync CLI 与服务端必须解析出**同一个** SQLite 文件，
   否则会出现「同步成功但筛不出来」这种极难排查的问题。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings, get_settings
from app.deps import _resolve_database
from app.sync.cli import _resolve_db_path, main


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {"_env_file": None}
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class TestResolveDbPath:
    def test_cli_argument_wins(self, tmp_dir: Path) -> None:
        settings = _settings(sqlite_path=str(tmp_dir / "from-settings.db"))
        arg_path = tmp_dir / "from-arg.db"

        resolved = _resolve_db_path(str(arg_path), settings)

        assert resolved == arg_path.resolve()

    def test_sqlite_path_from_settings_is_used(self, tmp_dir: Path) -> None:
        """`.env` 里配了 SQLITE_PATH 时，sync 必须写到那个文件。"""
        settings = _settings(sqlite_path=str(tmp_dir / "from-settings.db"))

        assert _resolve_db_path(None, settings) == (tmp_dir / "from-settings.db").resolve()

    def test_falls_back_to_default_when_unset(self) -> None:
        """都没配时返回 None，由 `Database` 走默认路径（含 INVESTBOX_DB_PATH）。"""
        assert _resolve_db_path(None, _settings()) is None

    def test_cli_and_service_resolve_the_same_file(self, tmp_dir: Path) -> None:
        """写库（CLI）与读库（服务端）必须是同一个文件。"""
        settings = _settings(sqlite_path=str(tmp_dir / "inv.db"))

        cli_path = _resolve_db_path(None, settings)
        service_path = _resolve_database(settings).path

        assert cli_path == service_path


class TestCliAcceptsSqliteProvider:
    """直接复现用户报的那条命令：`STOCK_PROVIDER=sqlite` + `status`。"""

    def test_status_does_not_raise_validation_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("STOCK_PROVIDER", "sqlite")
        monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "inv.db"))
        # `INVESTBOX_DB_PATH` 优先级低于 settings.sqlite_path，但显式清掉更干净
        monkeypatch.delenv("INVESTBOX_DB_PATH", raising=False)
        get_settings.cache_clear()

        try:
            code = main(["status"])
        finally:
            # 不要让改写过的环境变量泄漏到其它测试
            get_settings.cache_clear()

        # 空库 → 未就绪：返回 3（而不是因为 ValidationError 崩掉）
        assert code == 3

        payload = json.loads(capsys.readouterr().out)
        assert payload["stock_count"] == 0
        assert payload["is_ready"] is False

    def test_status_uses_sqlite_path_from_env(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """CLI 落地的库文件路径必须与 `SQLITE_PATH` 一致。

        用 `tmp_path` 而非自管理目录：`Database` 的种子连接会锁住 .db 文件，
        其 `-wal` / `-shm` 同伴文件同样会被 Windows 拒绝删除。
        """
        db_path = tmp_path / "custom" / "inv.db"
        monkeypatch.setenv("STOCK_PROVIDER", "sqlite")
        monkeypatch.setenv("SQLITE_PATH", str(db_path))
        get_settings.cache_clear()

        try:
            main(["status"])
        finally:
            get_settings.cache_clear()

        assert db_path.exists()
