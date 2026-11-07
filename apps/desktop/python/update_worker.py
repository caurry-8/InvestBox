"""Desktop update worker with separate synthetic and daily-only managed stores.

All writes require an explicitly selected managed user store or synthetic sandbox. Existing sync
normalizers, incremental planning, retry classification and repositories are reused.
Versions are immutable after validation; Analysis never opens the writable staging file.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import sys
import uuid
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.storage.connection import Database
from app.storage.repository import (
    DailyBasicRepository,
    DailyQuoteRepository,
    StockTableRepository,
    SyncStateRepository,
)
from app.sync.base import pending_trade_dates
from app.sync.datasource import TushareApiError, fetch_with_retry
from app.sync.errors import TushareErrorKind
from app.sync.sync_basic import _prepare_rows as prepare_basic
from app.sync.sync_quotes import _prepare_rows as prepare_quotes
from preflight import PreflightError, inspect_database

SANDBOX_KIND = "investbox-synthetic-update-v1"


class UpdateError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def no_links(path: Path) -> Path:
    path = path.absolute()
    for part in (path, *path.parents):
        if part.exists():
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise UpdateError("UNSAFE_PATH")
    return path.resolve()


def atomic_json(path: Path, data: dict) -> None:
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temporary.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)  # Same volume; Windows sharing violations fail closed.


def read_only(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    connection.execute("PRAGMA query_only=ON")
    return connection


def inspect(path: Path) -> dict:
    inspect_database(path)
    with closing(read_only(path)) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise UpdateError("CORRUPT_DATABASE")
        latest = connection.execute("SELECT MAX(trade_date) FROM daily_quotes").fetchone()[0]
    return {"database_path": str(path), "latest_trade_date": latest}


class StageDatabase(Database):
    def initialize(self) -> None:
        # Never run the general initializer (DDL, migrations, backfills). Stage is schema v3.
        with self._lock:
            if not self._initialized:
                inspect_database(self.path)
                self._initialized = True


class FixtureSource:
    """Only explicit local synthetic fixtures. Empty responses never certify freshness."""

    def __init__(self, fixture: dict):
        if fixture.get("kind") != SANDBOX_KIND:
            raise UpdateError("INVALID_FIXTURE")
        self.fixture = fixture
        self.calls: list[tuple[str, str]] = []

    def check(self) -> None:
        error = self.fixture.get("error")
        if error:
            raise UpdateError(str(error) if error in ERROR_CODES else "SOURCE_UNAVAILABLE")
        if self.fixture.get("universe_complete") is not True:
            raise UpdateError("INCOMPLETE_UNIVERSE")

    async def fetch(self, table: str, day: str) -> list[dict]:
        self.calls.append((table, day))
        value = self.fixture["days"][day]
        if value.get("error"):
            kinds = {
                "NO_PERMISSION": TushareErrorKind.NO_PERMISSION,
                "RATE_LIMITED": TushareErrorKind.RATE_LIMITED,
                "NETWORK_TIMEOUT": TushareErrorKind.NETWORK,
            }
            kind = kinds.get(value["error"], TushareErrorKind.UNKNOWN)
            raise TushareApiError("Synthetic source failure", kind=kind)
        return value.get(table, [])


ERROR_CODES = {
    "NO_PERMISSION",
    "RATE_LIMITED",
    "NETWORK_TIMEOUT",
    "NOT_PUBLISHED",
    "INCOMPLETE_UNIVERSE",
    "INCOMPLETE_COVERAGE",
    "SOURCE_UNAVAILABLE",
}


class ManagedStore:
    def __init__(self, sandbox: Path, *, free_space=None):
        self.sandbox = no_links(sandbox)
        marker = json.loads(no_links(self.sandbox / "sandbox.json").read_text(encoding="utf-8"))
        if marker != {"kind": SANDBOX_KIND}:
            raise UpdateError("INVALID_SANDBOX")
        self.seed = no_links(self.sandbox / "seed.db")
        self.root = no_links(self.sandbox / "user" / "update-data")
        self.root.mkdir(parents=True, exist_ok=True)
        self.versions = no_links(self.root / "versions")
        self.versions.mkdir(exist_ok=True)
        self.manifest = no_links(self.root / "active.json")
        self.journal = no_links(self.root / "switch.json")
        self.free_space = free_space or (lambda: shutil.disk_usage(self.root).free)
        if not self.manifest.exists():
            self.validate_database(self.seed)

    @staticmethod
    def validate_database(path: Path) -> None:
        inspect(path)
        with closing(read_only(path)) as connection:
            row = connection.execute(
                "SELECT value FROM schema_meta WHERE key='desktop_synthetic_fixture'"
            ).fetchone()
            if row != ("1",):
                raise UpdateError("SYNTHETIC_DATABASE_REQUIRED")

    @contextmanager
    def lock(self):
        # Kernel-held lock is released even after terminate/crash; no stale PID deletion.
        path = no_links(self.root / "update.lock")
        with path.open("a+b") as file:
            if not file.tell():
                file.write(b"0")
                file.flush()
            file.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise UpdateError("UPDATE_BUSY") from error
            try:
                yield
            finally:
                if os.name == "nt":
                    file.seek(0)
                    msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(file, fcntl.LOCK_UN)

    def version_path(self, version: dict) -> Path:
        name = version.get("file", "")
        if not isinstance(name, str) or re.fullmatch(r"[0-9a-f]{32}\.db", name) is None:
            raise UpdateError("UNSAFE_PATH")
        return no_links(self.versions / name)

    def verify(self, version: dict) -> dict:
        path = self.version_path(version)
        if digest(path) != version.get("sha256"):
            raise UpdateError("VERSION_CHANGED")
        self.validate_database(path)
        return inspect(path)

    def current(self) -> dict:
        value = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.verify(value)
        return value

    def backup(self, source: Path) -> Path:
        # Include committed WAL via SQLite backup, never copy just the .db bytes.
        wal = Path(str(source) + "-wal")
        needed = source.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
        if self.free_space() < needed * 3 + 16 * 1024 * 1024:
            raise UpdateError("DISK_FULL")
        target = self.versions / (uuid.uuid4().hex + ".db")
        with target.open("xb"):
            pass
        with closing(read_only(source)) as original, closing(sqlite3.connect(target)) as copy:
            original.backup(copy, pages=256)
            copy.commit()
        return target

    def seal(self, path: Path) -> dict:
        with closing(sqlite3.connect(path)) as connection:
            checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if checkpoint[0] != 0:
                raise UpdateError("DATABASE_BUSY")
            if connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise UpdateError("DATABASE_BUSY")
        status = inspect(path)
        with path.open("r+b") as file:
            os.fsync(file.fileno())
        return {
            "file": path.name,
            "sha256": digest(path),
            "latest_trade_date": status["latest_trade_date"],
        }

    def bootstrap(self) -> dict:
        if not self.manifest.exists():
            atomic_json(self.manifest, self.seal(self.backup(self.seed)))
        self.recover()
        return self.verify(self.current())

    def recover(self) -> None:
        if self.journal.exists():
            journal = json.loads(self.journal.read_text(encoding="utf-8"))
            restore = journal["phase"] in ("prepared", "activating")
            if journal["phase"] == "committed":
                try:
                    self.current()
                except (UpdateError, sqlite3.Error, OSError, ValueError):
                    restore = True
            if restore:
                self.verify(journal["previous"])
                atomic_json(self.manifest, journal["previous"])
                atomic_json(self.journal, {**journal, "phase": "rolled_back"})

    async def prepare(self, source: FixtureSource, progress=lambda _event: None) -> dict:
        previous = self.current()
        if self.journal.exists():
            journal = json.loads(self.journal.read_text(encoding="utf-8"))
            if journal["phase"] in ("prepared", "activating"):
                raise UpdateError("UPDATE_BUSY")
        source.check()
        fixture = source.fixture
        today = date.fromisoformat(fixture["today"])
        latest = previous["latest_trade_date"]
        if latest is None or latest > today.isoformat():
            raise UpdateError("INVALID_LOCAL_DATE")
        calendar = fixture["calendar"]
        first = date.fromisoformat(latest)
        needed_days = {
            (first + timedelta(days=n)).isoformat() for n in range((today - first).days + 1)
        }
        if not needed_days <= set(calendar) or any(type(v) is not bool for v in calendar.values()):
            raise UpdateError("INCOMPLETE_CALENDAR")
        open_days = sorted(
            day for day in calendar if calendar[day] and latest <= day <= today.isoformat()
        )
        if not open_days or latest not in open_days:
            raise UpdateError("INCOMPLETE_CALENDAR")
        stocks = fixture["stocks"]
        codes = {row["ts_code"] for row in stocks}
        if not codes or len(codes) != len(stocks):
            raise UpdateError("INCOMPLETE_UNIVERSE")
        for row in stocks:
            if not all(
                row.get(key)
                for key in ("symbol", "name", "exchange", "market", "list_status", "list_date")
            ):
                raise UpdateError("INCOMPLETE_UNIVERSE")
        local_path = self.version_path(previous)
        with closing(read_only(local_path)) as connection:
            existing = {row[0] for row in connection.execute("SELECT ts_code FROM stocks")}
        if not existing <= codes:
            raise UpdateError("INCOMPLETE_UNIVERSE")
        # Revalidate the latest local day as well: a partially inserted date is not complete.
        complete = []
        for day in open_days:
            detail = fixture["days"].get(day)
            if detail is None or detail.get("suspensions_complete") is not True:
                raise UpdateError("INCOMPLETE_COVERAGE")
            if detail.get("published") is not True:
                raise UpdateError("NOT_PUBLISHED")
            expected = {
                row["ts_code"]
                for row in stocks
                if row["list_date"] <= day and row["list_status"] == "listed"
            } - set(detail.get("suspended", []))
            if not expected or not set(detail.get("suspended", [])) <= codes:
                raise UpdateError("INCOMPLETE_COVERAGE")
            with closing(read_only(local_path)) as connection:
                connection.row_factory = sqlite3.Row
                valid = True
                for table, source_table in (("daily_quotes", "quotes"), ("daily_basic", "basic")):
                    local_rows = [
                        dict(row)
                        for row in connection.execute(
                            f"SELECT * FROM {table} WHERE trade_date=?", (day,)
                        )
                    ]
                    for row in local_rows:
                        row["trade_date"] = row["trade_date"].replace("-", "")
                        if source_table == "quotes":
                            row["vol"] = row["volume"]
                    try:
                        self.validate_rows(local_rows, expected, day, source_table)
                    except UpdateError:
                        valid = False
            if valid:
                complete.append(day)
        pending, deferred = pending_trade_dates(window_dates=open_days, present=complete, limit=45)
        if deferred:
            raise UpdateError("WINDOW_TOO_LARGE")
        if not pending:
            return {"state": "current", **self.verify(previous), "simulation": True}
        progress({"state": "updating", "completed": 0, "total": len(pending)})
        stage = self.backup(local_path)
        database = StageDatabase(stage)
        records_written = {"daily_quote": 0, "daily_basic": 0}
        try:
            with database.connect() as connection:
                StockTableRepository(connection).upsert(stocks)
            for index, day in enumerate(pending):
                detail = fixture["days"][day]
                if detail.get("published") is not True:
                    raise UpdateError("NOT_PUBLISHED")
                expected = {
                    row["ts_code"]
                    for row in stocks
                    if row["list_date"] <= day and row["list_status"] == "listed"
                } - set(detail.get("suspended", []))
                fetched = []
                for table in ("quotes", "basic"):
                    rows = await fetch_with_retry(
                        lambda t=table, d=day: source.fetch(t, d),
                        max_attempts=2,
                        initial_backoff_seconds=0,
                        rate_limit_wait_seconds=0,
                    )
                    self.validate_rows(rows, expected, day, table)
                    fetched.append(rows)
                quote_closes = {row["ts_code"]: row["close"] for row in fetched[0]}
                if any(row["close"] != quote_closes[row["ts_code"]] for row in fetched[1]):
                    raise UpdateError("INVALID_SOURCE_DATA")
                with database.connect() as connection:
                    DailyQuoteRepository(connection).upsert(prepare_quotes(fetched[0]))
                    DailyBasicRepository(connection).upsert(prepare_basic(fetched[1]))
                records_written["daily_quote"] += len(fetched[0])
                records_written["daily_basic"] += len(fetched[1])
                progress(
                    {
                        "state": "updating",
                        "completed": index + 1,
                        "total": len(pending),
                        "trade_date": day,
                    }
                )
            # Intentionally no financial/valuation/technical refresh claim in this offline phase.
            with database.connect() as connection:
                for kind in ("daily_quote", "daily_basic"):
                    SyncStateRepository(connection).upsert(
                        [
                            {
                                "data_type": kind,
                                "latest_trade_date": open_days[-1],
                                "last_synced_at": datetime.now(timezone.utc)
                                .replace(tzinfo=None)
                                .isoformat(timespec="seconds"),
                                "sync_status": "success",
                                "records_synced": records_written[kind],
                                "notes": "Synthetic acceptance only; not a live source validation",
                            }
                        ]
                    )
            candidate = self.seal(stage)
            # Read back written coverage; do not trust an HTTP code or upsert count.
            with closing(read_only(stage)) as connection:
                for day in pending:
                    expected = {
                        row["ts_code"]
                        for row in stocks
                        if row["list_date"] <= day and row["list_status"] == "listed"
                    } - set(fixture["days"][day].get("suspended", []))
                    for table in ("daily_quotes", "daily_basic"):
                        actual = {
                            row[0]
                            for row in connection.execute(
                                f"SELECT ts_code FROM {table} WHERE trade_date=?", (day,)
                            )
                        }
                        if actual != expected:
                            raise UpdateError("INCOMPLETE_COVERAGE")
            if candidate["latest_trade_date"] != open_days[-1]:
                raise UpdateError("INVALID_SOURCE_DATE")
            ticket = uuid.uuid4().hex
            atomic_json(
                self.journal,
                {
                    "phase": "prepared",
                    "ticket": ticket,
                    "previous": previous,
                    "candidate": candidate,
                },
            )
            return {
                "state": "prepared",
                "ticket": ticket,
                **self.verify(candidate),
                "simulation": True,
            }
        finally:
            database.close()

    @staticmethod
    def validate_rows(rows: list[dict], expected: set[str], day: str, table: str) -> None:
        if not rows:
            raise UpdateError("NOT_PUBLISHED")
        if len(rows) != len(expected) or {row.get("ts_code") for row in rows} != expected:
            raise UpdateError("INCOMPLETE_COVERAGE")
        required = ("open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount")
        if table == "basic":
            required = ("close", "turnover_rate", "volume_ratio")
        for row in rows:
            if row.get("trade_date") != day.replace("-", ""):
                raise UpdateError("INVALID_SOURCE_DATE")
            if any(
                type(row.get(key)) not in (int, float) or not math.isfinite(row[key])
                for key in required
            ):
                raise UpdateError("INCOMPLETE_COVERAGE")
            if row["close"] <= 0 or (
                table == "quotes" and (row["low"] > row["high"] or row["vol"] < 0)
            ):
                raise UpdateError("INVALID_SOURCE_DATA")

    def switch(self, operation: str, ticket: str) -> dict:
        journal = json.loads(self.journal.read_text(encoding="utf-8"))
        if journal["ticket"] != ticket:
            raise UpdateError("INVALID_TICKET")
        if operation == "activate":
            if journal["phase"] != "prepared" or self.current() != journal["previous"]:
                raise UpdateError("INVALID_SWITCH_STATE")
            self.verify(journal["candidate"])
            atomic_json(self.journal, {**journal, "phase": "activating"})
            atomic_json(self.manifest, journal["candidate"])
        elif operation == "commit":
            if journal["phase"] != "activating" or self.current() != journal["candidate"]:
                raise UpdateError("INVALID_SWITCH_STATE")
            atomic_json(self.journal, {**journal, "phase": "committed"})
        elif operation == "rollback":
            if journal["phase"] not in ("prepared", "activating", "committed", "rolled_back"):
                raise UpdateError("INVALID_SWITCH_STATE")
            self.verify(journal["previous"])
            atomic_json(self.manifest, journal["previous"])
            atomic_json(self.journal, {**journal, "phase": "rolled_back"})
        else:
            raise UpdateError("INVALID_OPERATION")
        return self.verify(self.current())


def emit(value: dict) -> None:
    # Frozen Windows Python can use a legacy stdout code page despite
    # PYTHONIOENCODING. ASCII JSON escapes preserve Unicode paths when the
    # Electron reader decodes the protocol as UTF-8; on-disk JSON is unchanged.
    print(json.dumps(value, ensure_ascii=True), flush=True)


def error_code(error: Exception) -> str:
    if isinstance(error, UpdateError):
        return error.code
    if isinstance(error, TushareApiError):
        return {
            TushareErrorKind.NO_PERMISSION: "NO_PERMISSION",
            TushareErrorKind.RATE_LIMITED: "RATE_LIMITED",
            TushareErrorKind.NETWORK: "NETWORK_TIMEOUT",
        }.get(error.kind, "SOURCE_UNAVAILABLE")
    if isinstance(error, PreflightError):
        return "DATABASE_NOT_READY"
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        return {
            sqlite3.SQLITE_CORRUPT: "CORRUPT_DATABASE",
            sqlite3.SQLITE_NOTADB: "CORRUPT_DATABASE",
            sqlite3.SQLITE_FULL: "DISK_FULL",
            sqlite3.SQLITE_BUSY: "DATABASE_BUSY",
            sqlite3.SQLITE_LOCKED: "DATABASE_BUSY",
        }.get(code, "UPDATE_FAILED")
    if isinstance(error, PermissionError):
        return "FILE_PERMISSION"
    if isinstance(error, OSError) and (
        error.errno == 28 or getattr(error, "winerror", None) == 112
    ):
        return "DISK_FULL"
    return "UPDATE_FAILED"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--simulation-root")
    parser.add_argument("--inspect-database")
    parser.add_argument("--daily-root")
    parser.add_argument("--single-date")
    parser.add_argument("--request-budget", type=int)
    parser.add_argument("--credential-root")
    parser.add_argument("--import-database")
    parser.add_argument("--family-seed-directory")
    parser.add_argument("--history-directory")
    parser.add_argument("--token-stdin", action="store_true")
    parser.add_argument(
        "--operation",
        choices=["bootstrap", "inspect", "prepare", "prepare-history", "activate", "commit",
                 "rollback", "test-token"],
        default="inspect",
    )
    parser.add_argument("--ticket", default="")
    raw_args = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(raw_args)
    try:
        for key in ("--single-date", "--request-budget", "--credential-root", "--daily-root"):
            if sum(a == key or a.startswith(key + "=") for a in raw_args) > 1:
                raise UpdateError("INVALID_SINGLE_DATE")
        restricted = any(v is not None for v in
                         (args.single_date, args.request_budget, args.credential_root))
        if restricted:
            if (not args.daily_root or not args.credential_root or
                args.request_budget != 1 or args.operation != "prepare" or
                not args.token_stdin or args.simulation_root or args.inspect_database or
                args.family_seed_directory or args.history_directory or args.import_database or args.ticket or
                not args.single_date or not re.fullmatch(r"[0-9]{8}", args.single_date)):
                raise UpdateError("INVALID_SINGLE_DATE")
            try:
                selected = date.fromisoformat(args.single_date).isoformat()
            except ValueError:
                raise UpdateError("INVALID_SINGLE_DATE") from None
            data_root, credential_root = no_links(Path(args.daily_root)), no_links(Path(args.credential_root))
            if (not Path(args.daily_root).is_absolute() or
                not Path(args.credential_root).is_absolute() or
                data_root == credential_root or data_root in credential_root.parents or
                credential_root in data_root.parents):
                raise UpdateError("UNSAFE_PATH")
            if args.import_database and credential_root in no_links(Path(args.import_database)).parents:
                raise UpdateError("UNSAFE_PATH")
        if args.inspect_database:
            if args.simulation_root or args.daily_root or args.operation != "inspect":
                raise UpdateError("INVALID_OPERATION")
            emit({"result": inspect(no_links(Path(args.inspect_database)))})
            return
        if args.daily_root:
            if args.simulation_root or args.inspect_database:
                raise UpdateError("INVALID_OPERATION")
            from daily_update import DailyManagedStore, TushareDailySource

            if args.family_seed_directory:
                if args.operation != "bootstrap":
                    raise UpdateError("INVALID_OPERATION")
                from seed_bootstrap import bootstrap_family

                emit(
                    {
                        "result": bootstrap_family(
                            Path(args.daily_root), Path(args.family_seed_directory)
                        )
                    }
                )
                return

            store = DailyManagedStore(
                Path(args.daily_root), Path(args.import_database) if args.import_database else None
            )
            with store.lock():
                if args.operation == "bootstrap":
                    result = store.bootstrap()
                elif args.operation == "inspect":
                    result = store.verify(store.current())
                elif args.operation == "prepare-history":
                    if not args.history_directory or args.token_stdin:
                        raise UpdateError("INVALID_OPERATION")
                    from history_upgrade import prepare_history

                    result = prepare_history(store, Path(args.history_directory), emit)
                elif args.operation in ("prepare", "test-token"):
                    if not args.token_stdin:
                        raise UpdateError("TOKEN_NOT_CONFIGURED")
                    token = sys.stdin.buffer.read(513).decode("utf-8").strip()
                    if not re.fullmatch(r"[a-zA-Z0-9]{16,256}", token):
                        raise UpdateError("TOKEN_NOT_CONFIGURED")
                    if args.operation == "test-token":
                        from daily_update import test_token

                        result = asyncio.run(test_token(store, TushareDailySource(token)))
                    else:
                        result = asyncio.run(store.prepare_daily(
                            TushareDailySource(token, single_date=selected if restricted else None),
                            emit, single_date=selected if restricted else None))
                else:
                    result = store.switch(args.operation, args.ticket)
            emit({"result": result})
            return
        if not args.simulation_root:
            raise UpdateError("REAL_UPDATES_DISABLED")
        store = ManagedStore(Path(args.simulation_root))
        with store.lock():
            if args.operation == "bootstrap":
                result = store.bootstrap()
            elif args.operation == "inspect":
                result = store.verify(store.current())
            elif args.operation == "prepare":
                fixture = json.loads(no_links(store.sandbox / "fixture.json").read_text("utf-8"))
                result = asyncio.run(store.prepare(FixtureSource(fixture), emit))
            else:
                result = store.switch(args.operation, args.ticket)
        emit({"result": result})
    except Exception as error:  # noqa: BLE001 - sanitize all failures at the worker boundary
        # Never surface provider bodies, settings, paths or credential contents.
        emit({"error": error_code(error)})
        sys.exit(1)


if __name__ == "__main__":
    # The direct development entry and frozen imported entry must share error/class identities.
    sys.modules["update_worker"] = sys.modules[__name__]
    main()
