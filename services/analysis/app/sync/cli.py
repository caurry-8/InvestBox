"""`python -m app.sync.cli <command>` 入口。

子命令：

- `bootstrap` —— 首次运行：拉全部 universe + 历史行情 + 财务 + 估值 + 技术指标
- `sync` —— 增量同步：只补缺失交易日
- `sync --type=<name>` —— 单类同步
  (universe / daily_quote / daily_basic / financial / valuation / technical)
- `status` —— 打印当前数据库状态（股票数 / 各表记录数 / sync_state / 最近 sync_records）
- `verify` —— 校验数据库一致性与数据是否真的存在
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from app.config import Settings, get_settings
from app.storage.connection import Database
from app.sync.orchestrator import VALID_SYNC_NAMES, SyncOrchestrator
from app.sync.sync_state import build_data_status


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.sync.cli",
        description=(
            "InvestBox 数据同步 CLI：把 Tushare 真实数据按需增量落地到本地 SQLite，供筛选引擎使用。"
        ),
    )
    parser.add_argument(
        "--db-path",
        type=str,
        default=None,
        help=(
            "SQLite 数据库路径；不传则使用默认路径（INVESTBOX_DB_PATH 或 "
            "<仓库根>/database/investbox.db）。"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "bootstrap",
        help="首次运行：拉全部 universe / 行情 / 财务 / 估值 / 技术指标",
    )
    inc = sub.add_parser(
        "sync",
        help="增量同步：只补缺失交易日；不传 --type 则跑全链路",
    )
    inc.add_argument(
        "--type",
        dest="type",
        choices=VALID_SYNC_NAMES,
        default=None,
        help="只跑某一类同步（默认全链路）",
    )

    sub.add_parser(
        "status",
        help="打印当前数据库状态（stock_count / 各表记录数 / sync_state / 最近 sync_records）",
    )
    sub.add_parser(
        "verify",
        help="校验数据库是否存在、与 sync_state 是否一致",
    )
    return parser


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    database = Database(path=_resolve_db_path(args.db_path, settings))
    orchestrator = SyncOrchestrator.from_settings(settings=settings, database=database)

    cmd = args.command
    if cmd == "bootstrap":
        report = await orchestrator.bootstrap_all()
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0 if report.ok else 2

    if cmd == "sync":
        if args.type is None:
            report = await orchestrator.incremental_sync()
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            return 0 if report.ok else 2
        outcome = await orchestrator.sync_one(args.type)
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0 if outcome.status != "failed" else 2

    if cmd == "status":
        status = build_data_status(database)
        print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
        if not status.is_ready:
            print(f"\n[注] {status.reason}", file=sys.stderr)
            return 3
        return 0

    if cmd == "verify":
        return _verify(database)

    print(f"未知子命令：{cmd}", file=sys.stderr)
    return 1


def _verify(database: Database) -> int:
    status = build_data_status(database)
    issues: list[str] = []
    if status.stock_count <= 0:
        issues.append("stocks 表为空")
    if status.counts.get("daily_quotes", 0) <= 0:
        issues.append("daily_quotes 表为空")
    if status.counts.get("daily_basic", 0) <= 0:
        issues.append("daily_basic 表为空")
    if not status.latest_trade_date:
        issues.append("无任何行情交易日")
    for state in status.states:
        if state["sync_status"] == "failed":
            issues.append(f"{state['data_type']} 上次同步失败：{state.get('notes')}")
    if issues:
        print("校验发现问题：", file=sys.stderr)
        for issue in issues:
            print(f"  - {issue}", file=sys.stderr)
        print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
        return 4
    print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
    print("数据库状态正常。", file=sys.stderr)
    return 0


def _resolve_db_path(arg: str | None, settings: Settings) -> Path | None:
    """决定同步写哪个 SQLite 文件。

    优先级：`--db-path` > `SQLITE_PATH`（settings）> 默认路径
    （`INVESTBOX_DB_PATH`，否则 `<仓库根>/database/investbox.db`）。

    `SQLITE_PATH` 必须与 `app.deps._resolve_database`（服务端读库）保持一致，
    否则会出现「sync 确实同步成功，但筛选时读的是另一个空库」这种极难排查的问题。
    """
    if arg:
        return Path(arg).expanduser().resolve()
    if settings.sqlite_path:
        return Path(settings.sqlite_path).expanduser().resolve()
    return None


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return asyncio.run(_run(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
