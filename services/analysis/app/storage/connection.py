"""SQLite 连接管理。

设计原则：

1. **每次操作独立短连接**。SQLite 本身不支持连接池，长连接反而会被异步代码
   跨线程复用引发 `ProgrammingError`。本模块每个 `Database` 实例持有一个
   `check_same_thread=False` 的"种子连接"用于初始化与版本检查；
   真正读写通过 `Database.connect()` 按需创建短连接、用完即关。
2. **WAL 模式 + synchronous=NORMAL**：并发读不会被单写阻塞，且仍能保证崩溃时不丢已提交事务。
3. **row_factory = Row**：默认返回类字典对象，便于 Repository 直接 `row["field"]`。
4. **busy_timeout = 5s**：避免偶发的 `database is locked`。
5. **不依赖任何第三方包**：sqlite3 是 Python 标准库。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from app.storage.schema import (
    COLUMN_BACKFILLS,
    COLUMN_MIGRATIONS,
    SCHEMA_DDL,
    SCHEMA_VERSION,
)

logger = logging.getLogger(__name__)

#: 默认数据库路径（相对仓库根）
DEFAULT_DB_RELATIVE_PATH: Final[str] = "database/investbox.db"


def default_database_path(*, create_directory: bool = True) -> Path:
    """返回默认数据库文件的绝对路径。

    - 若 `INVESTBOX_DB_PATH` 环境变量已设置，使用它；
    - 否则使用 `<仓库根>/database/investbox.db`；
    - 父目录不存在会自动创建。
    """
    import os

    override = os.environ.get("INVESTBOX_DB_PATH", "").strip()
    if override:
        path = Path(override).expanduser().resolve()
    else:
        # 仓库根：本文件路径是 services/analysis/app/storage/connection.py
        # 向上 5 层即仓库根
        repo_root = Path(__file__).resolve().parents[5]
        path = (repo_root / DEFAULT_DB_RELATIVE_PATH).resolve()

    if create_directory:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _apply_pragmas(connection: sqlite3.Connection) -> None:
    """对单个连接应用项目级 PRAGMA。

    每个新连接都要重设一遍 —— PRAGMA 是连接级的，不是数据库级的。
    """
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA temp_store = MEMORY")


def _create_schema(connection: sqlite3.Connection) -> None:
    """初始化所有表（幂等）。"""
    for ddl in SCHEMA_DDL:
        connection.execute(ddl)


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    """列出表已有的列名（表不存在时返回空集合）。"""
    rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {str(row[1]) for row in rows}


def _migrate_columns(connection: sqlite3.Connection) -> list[str]:
    """给已存在的表追加缺失的列（幂等、向后兼容）。

    `CREATE TABLE IF NOT EXISTS` 对已存在的表什么都不做，所以历史库需要
    单独补列。这里**只做追加可空列**：不删除数据、不重建表、不改已有行 ——
    旧行的新列为 NULL，语义是「这一列当时还没采集」，而不是 0。

    返回本次真正执行的迁移描述（已是最新则返回空列表）。
    """
    applied: list[str] = []
    for table, column, column_type in COLUMN_MIGRATIONS:
        existing = _table_columns(connection, table)
        if not existing:
            # 表还没建出来（正常情况下 DDL 已经建过）—— 交给 DDL，跳过
            continue
        if column in existing:
            continue
        connection.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {column_type}')
        applied.append(f"{table}.{column} {column_type}")
    return applied


def _backfill_columns(connection: sqlite3.Connection) -> int:
    """跑 `COLUMN_BACKFILLS` 里的幂等回填语句，返回受影响的行数合计。

    每条语句自带 `WHERE ... IS NULL` 条件，所以重复执行是安全的
    （已经填过的行不会被再改一次）。
    """
    changed = 0
    for sql in COLUMN_BACKFILLS:
        cursor = connection.execute(sql)
        changed += cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
    return changed


class DatabaseConnection:
    """单次会话内的 SQLite 连接封装。

    不要跨线程持有 `DatabaseConnection`。每次 `Database.connect()` 都会新建一个；
    Repository 接收这个连接并在同一个线程内完成事务。
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @property
    def raw(self) -> sqlite3.Connection:
        """返回底层 sqlite3.Connection；测试或维护脚本偶尔需要。"""
        return self._connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """事务上下文。

        用法：

        ```python
        with db.connect() as conn:
            with conn.transaction() as raw:
                raw.execute(...)
        ```
        """
        try:
            yield self._connection
            self._connection.commit()
        except sqlite3.Error:
            self._connection.rollback()
            raise

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
        """执行一条写 SQL（INSERT / UPDATE / DELETE / DDL），自动提交。"""
        self._connection.execute(sql, params)
        self._connection.commit()

    def executemany(self, sql: str, seq_of_params: list[tuple[object, ...]]) -> None:
        """批量执行写 SQL，自动提交。"""
        self._connection.executemany(sql, seq_of_params)
        self._connection.commit()

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        """查一行；不存在时返回 None。"""
        cursor = self._connection.execute(sql, params)
        return cursor.fetchone()

    def query_all(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        """查多行；空结果返回空列表。"""
        cursor = self._connection.execute(sql, params)
        return list(cursor.fetchall())

    def query_all_tuples(
        self, sql: str, params: tuple[object, ...] = ()
    ) -> list[tuple[object, ...]]:
        """查多行并按**位置**返回元组（不做 `sqlite3.Row` 包装）。

        批量读几十万行时 `Row` 的构造与取值都比元组贵（实测 5.5 万行：
        按下标取值 2.2 ms vs 1.5 ms）。调用方只需要"某一列在第几位"、
        且列顺序由 SQL 自己写死时用它 —— 换来的是实打实的读放大下降。

        `row_factory` 设在 **cursor** 上而不是连接上，所以不会影响
        同一个连接上的其它查询。
        """
        cursor = self._connection.cursor()
        cursor.row_factory = None
        try:
            return list(cursor.execute(sql, params).fetchall())
        finally:
            cursor.close()

    def close(self) -> None:
        """关闭连接。"""
        self._connection.close()

    def __enter__(self) -> DatabaseConnection:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


class Database:
    """SQLite 数据库的顶层封装。

    生命周期：

    ```python
    db = Database(path)        # 不实际打开连接
    db.initialize()            # 应用 schema、检查 schema_version
    with db.connect() as conn: # 每次操作拿一个连接
        ...
    ```

    `initialize()` 与 `connect()` 都**不是**线程安全的，调用方需自行保证顺序；
    Repository 内部假设已经 `initialize()` 过。
    """

    def __init__(self, path: Path | None = None, *, read_only: bool = False) -> None:
        self._path = path or default_database_path(create_directory=not read_only)
        self._read_only = read_only
        # 种子连接：仅用于 initialize 时的 DDL 串行执行；不参与业务读写
        self._seed: sqlite3.Connection | None = None
        self._initialized = False
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """数据库文件绝对路径。"""
        return self._path

    @property
    def is_initialized(self) -> bool:
        """schema 是否已经应用过。"""
        return self._initialized

    def initialize(self) -> None:
        """创建数据库文件（如不存在）并应用 schema。幂等。"""
        with self._lock:
            if self._initialized:
                return

            if self._read_only:
                connection = self._open_read_only()
                try:
                    version = connection.execute(
                        "SELECT value FROM schema_meta WHERE key='schema_version'"
                    ).fetchone()
                    if version is None or version[0] != str(SCHEMA_VERSION):
                        raise sqlite3.DatabaseError(
                            "SQLite schema version mismatch in read-only mode"
                        )
                    self._initialized = True
                finally:
                    connection.close()
                return

            self._path.parent.mkdir(parents=True, exist_ok=True)
            # check_same_thread=False：种子连接只用于 DDL 串行执行；
            # 业务连接走 Database.connect()，不共享这个对象。
            seed = sqlite3.connect(str(self._path), check_same_thread=False)
            try:
                _apply_pragmas(seed)
                _create_schema(seed)
                applied = _migrate_columns(seed)
                if applied:
                    logger.info(
                        "SQLite schema 迁移：追加列 %s（%s）", ", ".join(applied), self._path
                    )
                backfilled = _backfill_columns(seed)
                if backfilled:
                    logger.info("SQLite schema 迁移：回填 %d 行（%s）", backfilled, self._path)

                # 写 schema_version（独立事务，避免被外层事务回滚）
                seed.execute(
                    """
                    INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (str(SCHEMA_VERSION),),
                )
                seed.commit()
                self._seed = seed
                self._initialized = True
                logger.info("SQLite schema 初始化完成：%s (version=%s)", self._path, SCHEMA_VERSION)
            except sqlite3.Error:
                seed.close()
                self._seed = None
                raise

    def connect(self) -> DatabaseConnection:
        """开一个新的业务连接（应用 PRAGMA + row_factory）。

        调用方负责 `close()`；推荐用 `with db.connect() as conn:`。
        """
        if not self._initialized:
            self.initialize()

        # check_same_thread=False 让 Repository 可以在 `asyncio.to_thread` 内自由使用；
        # SQLite 在这种模式下本身是线程安全的（每个连接独立），只要不跨连接共享游标。
        if self._read_only:
            connection = self._open_read_only()
        else:
            connection = sqlite3.connect(str(self._path), check_same_thread=False)
            _apply_pragmas(connection)
        connection.row_factory = sqlite3.Row
        return DatabaseConnection(connection)

    def _open_read_only(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._path.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False
        )
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA temp_store=MEMORY")
        return connection

    def close(self) -> None:
        """释放种子连接（业务连接应该都已 close）。"""
        with self._lock:
            if self._seed is not None:
                self._seed.close()
                self._seed = None
            self._initialized = False

    def __enter__(self) -> Database:
        self.initialize()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()
