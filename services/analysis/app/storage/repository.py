"""Repository 层：每张事实表一个类。

设计原则：

1. **Repository 不直接暴露 SQL 字符串给上层**；它们封装常用 upsert / query，
   并把 `None ↔ NULL`、`date ↔ ISO 8601` 的转换统一在这里完成。
2. **upsert 优先**：所有事实表都用 `INSERT ... ON CONFLICT ... DO UPDATE`，
   重复同步同一交易日不会爆索引冲突，也不会产生重复行。
3. **同步边界查询**：每类同步都需要"本地最新交易日"作为增量起点，
   集中放在这里（`latest_trade_date`）而不是写散落在调用方。
4. **不做 JOIN / 不做应用层外的计算**。技术指标由同步层用
   `app.indicators.compute_technical_metrics` 算出后整行 upsert。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.storage.connection import DatabaseConnection

logger = logging.getLogger(__name__)

#: SQLite 不用真实 DATETIME 类型，全部用 ISO 8601 字符串（YYYY-MM-DD 或 YYYY-MM-DDTHH:MM:SS）
_DATE_FMT = "%Y-%m-%d"
_DATETIME_FMT = "%Y-%m-%dT%H:%M:%S"


def _iso(value: date | datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime(_DATETIME_FMT)
    if isinstance(value, date):
        return value.strftime(_DATE_FMT)
    text = str(value).strip()
    if not text:
        return None
    # 已是 ISO 字符串（YYYY-MM-DD 或更长），直接返回原样
    if text[:4].isdigit() and len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text
    return text


def _parse_date(value: object) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], _DATE_FMT).date()
    except ValueError:
        return None


def _parse_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in (_DATETIME_FMT, _DATE_FMT):
        try:
            return datetime.strptime(text[: len(fmt)], fmt)
        except ValueError:
            continue
    return None


def _now_iso() -> str:
    return datetime.utcnow().strftime(_DATETIME_FMT)


# ====================================================================== Stock


class StockTableRepository:
    """`stocks` 表。"""

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def upsert(self, rows: Sequence[dict[str, Any]]) -> int:
        """批量 upsert 股票基础信息。

        期望每行至少包含：ts_code, symbol, name, exchange, market, list_status。
        其余字段（fullname / list_date / curr_type / pinyin_initials）允许缺失。
        返回写入行数。
        """
        now = _now_iso()
        params: list[tuple[object, ...]] = []
        for row in rows:
            ts_code = str(row.get("ts_code") or "").strip()
            symbol = str(row.get("symbol") or "").strip()
            name = str(row.get("name") or "").strip()
            exchange = str(row.get("exchange") or "").strip()
            market = str(row.get("market") or "").strip()
            list_status = str(row.get("list_status") or "").strip()
            if not (ts_code and symbol and name and exchange and market and list_status):
                logger.warning("跳过非法股票行：%r", row)
                continue
            params.append(
                (
                    ts_code,
                    symbol,
                    name,
                    row.get("fullname"),
                    exchange,
                    market,
                    list_status,
                    _iso(row.get("list_date")),
                    row.get("curr_type"),
                    row.get("pinyin_initials"),
                    now,
                )
            )

        if not params:
            return 0

        self._conn.executemany(
            """
            INSERT INTO stocks(
              ts_code, symbol, name, fullname, exchange, market,
              list_status, list_date, curr_type, pinyin_initials, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ts_code) DO UPDATE SET
              symbol          = excluded.symbol,
              name            = excluded.name,
              fullname        = excluded.fullname,
              exchange        = excluded.exchange,
              market          = excluded.market,
              list_status     = excluded.list_status,
              list_date       = excluded.list_date,
              curr_type       = excluded.curr_type,
              pinyin_initials = excluded.pinyin_initials,
              updated_at      = excluded.updated_at
            """,
            params,
        )
        return len(params)

    def count(self) -> int:
        row = self._conn.query_one("SELECT COUNT(*) AS n FROM stocks")
        return int(row["n"]) if row else 0

    def list_all(self) -> list[dict[str, Any]]:
        rows = self._conn.query_all(
            "SELECT ts_code, symbol, name, fullname, exchange, market, list_status, list_date, "
            "curr_type, pinyin_initials FROM stocks ORDER BY ts_code"
        )
        return [dict(row) for row in rows]


# ====================================================================== Daily quote

#: `daily_quotes` 的读取列**顺序**。批量读全市场时按位置取值
#: （见 `SqliteQuoteProvider`），所以这里的顺序是一份对外契约，不要随意调整。
_QUOTE_COLUMNS: tuple[str, ...] = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
)

_QUOTE_SELECT = ", ".join(_QUOTE_COLUMNS)


class DailyQuoteRepository:
    """`daily_quotes` 表。"""

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def upsert(self, rows: Sequence[dict[str, Any]]) -> int:
        now = _now_iso()
        params: list[tuple[object, ...]] = []
        for row in rows:
            ts_code = str(row.get("ts_code") or "").strip()
            trade_date = _iso(row.get("trade_date"))
            if not ts_code or not trade_date:
                logger.warning("跳过非法日线行：%r", row)
                continue
            params.append(
                (
                    ts_code,
                    trade_date,
                    row.get("open"),
                    row.get("high"),
                    row.get("low"),
                    row.get("close"),
                    row.get("pre_close"),
                    row.get("pct_chg"),
                    row.get("volume"),
                    row.get("amount"),
                    now,
                )
            )
        if not params:
            return 0

        self._conn.executemany(
            """
            INSERT INTO daily_quotes(
              ts_code, trade_date, open, high, low, close,
              pre_close, pct_chg, volume, amount, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ts_code, trade_date) DO UPDATE SET
              open       = excluded.open,
              high       = excluded.high,
              low        = excluded.low,
              close      = excluded.close,
              pre_close  = excluded.pre_close,
              pct_chg    = excluded.pct_chg,
              volume     = excluded.volume,
              amount     = excluded.amount,
              updated_at = excluded.updated_at
            """,
            params,
        )
        return len(params)

    def latest_trade_date(self, ts_code: str | None = None) -> str | None:
        """返回数据库里日线行情的最新交易日（YYYY-MM-DD）；空表返回 None。"""
        if ts_code:
            row = self._conn.query_one(
                "SELECT MAX(trade_date) AS d FROM daily_quotes WHERE ts_code = ?",
                (ts_code,),
            )
        else:
            row = self._conn.query_one("SELECT MAX(trade_date) AS d FROM daily_quotes")
        if row is None or row["d"] is None:
            return None
        return str(row["d"])

    def count(self) -> int:
        row = self._conn.query_one("SELECT COUNT(*) AS n FROM daily_quotes")
        return int(row["n"]) if row else 0

    def list_for_symbol(
        self,
        ts_code: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """按 ts_code 读一段行情，按 trade_date 升序。"""
        return [
            dict(zip(_QUOTE_COLUMNS, row, strict=True))
            for row in self.list_rows_for_symbol(
                ts_code,
                start_date=start_date,
                end_date=end_date,
                limit=limit,
            )
        ]

    def list_rows_for_symbol(
        self,
        ts_code: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int | None = None,
    ) -> list[tuple[object, ...]]:
        """按 ts_code 读一段行情的**原始行**（元组），按 trade_date 升序。

        与 `list_for_symbol` 是**同一条 SQL**，只是省掉 `Row`/`dict` 包装：
        批量读全市场时那是几十万次对象构造与逐列取值，开销实打实
        （实测沪深 5222 只：其中 `dict` 转换一项 ≈ 0.68 s）。

        列顺序见模块级 `_QUOTE_COLUMNS` —— 按位置取值的调用方
        （`SqliteQuoteProvider`）必须与它保持一致。
        """
        sql = f"SELECT {_QUOTE_SELECT} FROM daily_quotes WHERE ts_code = ?"
        params: list[object] = [ts_code]
        if start_date:
            sql += " AND trade_date >= ?"
            params.append(start_date)
        if end_date:
            sql += " AND trade_date <= ?"
            params.append(end_date)
        sql += " ORDER BY trade_date"
        if limit is not None and limit > 0:
            sql += f" LIMIT {int(limit)}"
        return self._conn.query_all_tuples(sql, tuple(params))


# ====================================================================== Daily basic


class DailyBasicRepository:
    """`daily_basic` 表。"""

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def upsert(self, rows: Sequence[dict[str, Any]]) -> int:
        now = _now_iso()
        params: list[tuple[object, ...]] = []
        for row in rows:
            ts_code = str(row.get("ts_code") or "").strip()
            trade_date = _iso(row.get("trade_date"))
            if not ts_code or not trade_date:
                logger.warning("跳过非法 daily_basic 行：%r", row)
                continue
            params.append(
                (
                    ts_code,
                    trade_date,
                    row.get("close"),
                    row.get("pct_chg"),
                    row.get("turnover_rate"),
                    row.get("turnover_rate_f"),
                    row.get("volume_ratio"),
                    row.get("pe"),
                    row.get("pe_ttm"),
                    row.get("pb"),
                    row.get("ps"),
                    row.get("ps_ttm"),
                    row.get("total_share"),
                    row.get("float_share"),
                    row.get("free_share"),
                    row.get("total_mv"),
                    row.get("circ_mv"),
                    now,
                )
            )
        if not params:
            return 0

        self._conn.executemany(
            """
            INSERT INTO daily_basic(
              ts_code, trade_date, close, pct_chg, turnover_rate, turnover_rate_f,
              volume_ratio, pe, pe_ttm, pb, ps, ps_ttm,
              total_share, float_share, free_share, total_mv, circ_mv, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ts_code, trade_date) DO UPDATE SET
              close            = excluded.close,
              pct_chg          = excluded.pct_chg,
              turnover_rate    = excluded.turnover_rate,
              turnover_rate_f  = excluded.turnover_rate_f,
              volume_ratio     = excluded.volume_ratio,
              pe               = excluded.pe,
              pe_ttm           = excluded.pe_ttm,
              pb               = excluded.pb,
              ps               = excluded.ps,
              ps_ttm           = excluded.ps_ttm,
              total_share      = excluded.total_share,
              float_share      = excluded.float_share,
              free_share       = excluded.free_share,
              total_mv         = excluded.total_mv,
              circ_mv          = excluded.circ_mv,
              updated_at       = excluded.updated_at
            """,
            params,
        )
        return len(params)

    def latest_trade_date(self) -> str | None:
        row = self._conn.query_one("SELECT MAX(trade_date) AS d FROM daily_basic")
        if row is None or row["d"] is None:
            return None
        return str(row["d"])

    def count(self) -> int:
        row = self._conn.query_one("SELECT COUNT(*) AS n FROM daily_basic")
        return int(row["n"]) if row else 0

    def list_for_symbol(
        self,
        ts_code: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT ts_code, trade_date, close, pct_chg, turnover_rate, turnover_rate_f, "
            "volume_ratio, pe, pe_ttm, pb, ps, ps_ttm, total_share, float_share, "
            "free_share, total_mv, circ_mv FROM daily_basic WHERE ts_code = ?"
        )
        params: list[object] = [ts_code]
        if start_date:
            sql += " AND trade_date >= ?"
            params.append(start_date)
        if end_date:
            sql += " AND trade_date <= ?"
            params.append(end_date)
        sql += " ORDER BY trade_date"
        rows = self._conn.query_all(sql, tuple(params))
        return [dict(row) for row in rows]


# ====================================================================== Financial


class FinancialRepository:
    """`financial_metrics` 表。"""

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def upsert(self, rows: Sequence[dict[str, Any]]) -> int:
        now = _now_iso()
        params: list[tuple[object, ...]] = []
        for row in rows:
            ts_code = str(row.get("ts_code") or "").strip()
            ann_date = _iso(row.get("ann_date"))
            report_period = _iso(row.get("report_period"))
            if not (ts_code and ann_date and report_period):
                logger.warning("跳过非法 financial 行：%r", row)
                continue
            params.append(
                (
                    ts_code,
                    ann_date,
                    report_period,
                    row.get("revenue"),
                    row.get("revenue_growth"),
                    row.get("net_profit"),
                    row.get("net_profit_growth"),
                    row.get("roe"),
                    row.get("operating_cash_flow"),
                    row.get("debt_ratio"),
                    now,
                )
            )
        if not params:
            return 0

        self._conn.executemany(
            """
            INSERT INTO financial_metrics(
              ts_code, ann_date, report_period, revenue, revenue_growth,
              net_profit, net_profit_growth, roe, operating_cash_flow, debt_ratio, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ts_code, report_period) DO UPDATE SET
              ann_date            = excluded.ann_date,
              revenue             = excluded.revenue,
              revenue_growth      = excluded.revenue_growth,
              net_profit          = excluded.net_profit,
              net_profit_growth   = excluded.net_profit_growth,
              roe                 = excluded.roe,
              operating_cash_flow = excluded.operating_cash_flow,
              debt_ratio          = excluded.debt_ratio,
              updated_at          = excluded.updated_at
            """,
            params,
        )
        return len(params)

    def latest_for_symbol(self, ts_code: str) -> dict[str, Any] | None:
        """返回某只股票最新报告期的财务数据；没有则 None。"""
        row = self._conn.query_one(
            """
            SELECT ts_code, ann_date, report_period, revenue, revenue_growth,
                   net_profit, net_profit_growth, roe, operating_cash_flow, debt_ratio
              FROM financial_metrics
             WHERE ts_code = ?
             ORDER BY report_period DESC
             LIMIT 1
            """,
            (ts_code,),
        )
        return dict(row) if row else None

    def count(self) -> int:
        row = self._conn.query_one("SELECT COUNT(*) AS n FROM financial_metrics")
        return int(row["n"]) if row else 0


# ====================================================================== Valuation


class ValuationRepository:
    """`valuation_metrics` 表。

    估值字段本质上就是 `daily_basic` 的一个子集 + 股息率；
    这个表是为了让 valuation provider 走与 quote / financial 对称的结构。
    """

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def upsert(self, rows: Sequence[dict[str, Any]]) -> int:
        now = _now_iso()
        params: list[tuple[object, ...]] = []
        for row in rows:
            ts_code = str(row.get("ts_code") or "").strip()
            trade_date = _iso(row.get("trade_date"))
            if not ts_code or not trade_date:
                logger.warning("跳过非法 valuation 行：%r", row)
                continue
            params.append(
                (
                    ts_code,
                    trade_date,
                    row.get("pe"),
                    row.get("pb"),
                    row.get("ps"),
                    row.get("total_mv"),
                    row.get("circ_mv"),
                    row.get("dividend_yield"),
                    now,
                )
            )
        if not params:
            return 0

        self._conn.executemany(
            """
            INSERT INTO valuation_metrics(
              ts_code, trade_date, pe, pb, ps, total_mv, circ_mv, dividend_yield, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ts_code, trade_date) DO UPDATE SET
              pe             = excluded.pe,
              pb             = excluded.pb,
              ps             = excluded.ps,
              total_mv       = excluded.total_mv,
              circ_mv        = excluded.circ_mv,
              dividend_yield = excluded.dividend_yield,
              updated_at     = excluded.updated_at
            """,
            params,
        )
        return len(params)

    def latest_for_symbol(self, ts_code: str) -> dict[str, Any] | None:
        row = self._conn.query_one(
            """
            SELECT ts_code, trade_date, pe, pb, ps, total_mv, circ_mv, dividend_yield
              FROM valuation_metrics
             WHERE ts_code = ?
             ORDER BY trade_date DESC
             LIMIT 1
            """,
            (ts_code,),
        )
        return dict(row) if row else None

    def count(self) -> int:
        row = self._conn.query_one("SELECT COUNT(*) AS n FROM valuation_metrics")
        return int(row["n"]) if row else 0


# ====================================================================== Technical


class TechnicalRepository:
    """`technical_metrics` 表。"""

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def upsert(self, rows: Sequence[dict[str, Any]]) -> int:
        now = _now_iso()
        params: list[tuple[object, ...]] = []
        for row in rows:
            ts_code = str(row.get("ts_code") or "").strip()
            trade_date = _iso(row.get("trade_date"))
            if not ts_code or not trade_date:
                logger.warning("跳过非法 technical 行：%r", row)
                continue
            params.append(
                (
                    ts_code,
                    trade_date,
                    row.get("ma20"),
                    row.get("ma60"),
                    row.get("ma20_trend"),
                    row.get("ma60_trend"),
                    row.get("macd"),
                    row.get("macd_dif"),
                    row.get("macd_dea"),
                    row.get("macd_signal"),
                    row.get("rsi"),
                    row.get("volume"),
                    row.get("volume_ma20"),
                    row.get("bar_count"),
                    now,
                )
            )
        if not params:
            return 0

        self._conn.executemany(
            """
            INSERT INTO technical_metrics(
              ts_code, trade_date, ma20, ma60, ma20_trend, ma60_trend,
              macd, macd_dif, macd_dea, macd_signal, rsi,
              volume, volume_ma20, bar_count, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ts_code, trade_date) DO UPDATE SET
              ma20         = excluded.ma20,
              ma60         = excluded.ma60,
              ma20_trend   = excluded.ma20_trend,
              ma60_trend   = excluded.ma60_trend,
              macd         = excluded.macd,
              macd_dif     = excluded.macd_dif,
              macd_dea     = excluded.macd_dea,
              macd_signal  = excluded.macd_signal,
              rsi          = excluded.rsi,
              volume       = excluded.volume,
              volume_ma20  = excluded.volume_ma20,
              bar_count    = excluded.bar_count,
              updated_at   = excluded.updated_at
            """,
            params,
        )
        return len(params)

    def latest_for_symbol(self, ts_code: str) -> dict[str, Any] | None:
        row = self._conn.query_one(
            """
            SELECT ts_code, trade_date, ma20, ma60, ma20_trend, ma60_trend,
                   macd, macd_dif, macd_dea, macd_signal, rsi, volume, volume_ma20, bar_count
              FROM technical_metrics
             WHERE ts_code = ?
             ORDER BY trade_date DESC
             LIMIT 1
            """,
            (ts_code,),
        )
        return dict(row) if row else None

    def count(self) -> int:
        row = self._conn.query_one("SELECT COUNT(*) AS n FROM technical_metrics")
        return int(row["n"]) if row else 0


# ====================================================================== Sync state


@dataclass(frozen=True, slots=True)
class SyncStateRow:
    """`sync_state` 表的一行（read-only 视图）。

    三个时间字段的语义（**别混用**）：

    | 字段 | 含义 | 失败时写不写 |
    | --- | --- | --- |
    | `last_synced_at` | 最近一次同步**尝试**时间（历史遗留名，等价于 `last_attempted_at`） | 写 |
    | `last_attempted_at` | 最近一次同步**尝试**时间 | 写 |
    | `last_successful_sync_at` | 最近一次**真正成功**的同步时间 | **不写**（保留旧值） |

    前端展示的「同步时间」必须读 `last_successful_sync_at` ——
    读 `last_synced_at` 会把一次失败的尝试说成「刚同步过」。
    """

    data_type: str
    latest_trade_date: str | None
    last_synced_at: str | None
    last_attempted_at: str | None
    last_successful_sync_at: str | None
    sync_status: str
    records_synced: int
    notes: str | None


#: `sync_state` 的列清单（读路径与写路径共用，避免两处列顺序漂移）
_SYNC_STATE_COLUMNS = (
    "data_type, latest_trade_date, last_synced_at, "
    "last_attempted_at, last_successful_sync_at, "
    "sync_status, records_synced, notes"
)


class SyncStateRepository:
    """`sync_state` 表：每类数据源的最新同步状态。

    「尝试时间」与「成功时间」的语义**在这里集中维护**，调用方不需要（也不该）
    自己判断 —— 十个 `sync_*` 模块都只提供 `last_synced_at` + `sync_status`：

    - `last_attempted_at` 默认等于本次的 `last_synced_at`（每一次收尾都是一次尝试）；
    - `last_successful_sync_at` 只在 `sync_status = 'success'` 时前移，
      否则**保留旧值**（`NULL` 保持 `NULL`）。

    这样「一次失败把成功时间冲掉」在类型层面就不可能发生。
    """

    _VALID_STATUS = frozenset({"pending", "running", "success", "failed", "waiting_for_source"})

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def upsert(self, rows: Sequence[dict[str, Any]]) -> int:
        params: list[tuple[object, ...]] = []
        for row in rows:
            data_type = str(row.get("data_type") or "").strip()
            if not data_type:
                continue
            status = str(row.get("sync_status") or "pending").strip()
            if status not in self._VALID_STATUS:
                raise ValueError(f"非法 sync_status：{status!r}")
            synced_at = row.get("last_synced_at")
            attempted_at = row.get("last_attempted_at") or synced_at
            #: 只有成功的收尾才提供这个值；传 None 表示「不要动旧值」
            successful_at = row.get("last_successful_sync_at")
            if successful_at is None and status == "success":
                successful_at = synced_at
            params.append(
                (
                    data_type,
                    row.get("latest_trade_date"),
                    synced_at,
                    attempted_at,
                    successful_at,
                    status,
                    int(row.get("records_synced") or 0),
                    row.get("notes"),
                )
            )
        if not params:
            return 0

        self._conn.executemany(
            """
            INSERT INTO sync_state(
              data_type, latest_trade_date, last_synced_at,
              last_attempted_at, last_successful_sync_at,
              sync_status, records_synced, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(data_type) DO UPDATE SET
              latest_trade_date       = excluded.latest_trade_date,
              last_synced_at          = excluded.last_synced_at,
              last_attempted_at       = excluded.last_attempted_at,
              -- 失败/等待的收尾传 NULL：保留上一次成功的时间，绝不用失败时间覆盖
              last_successful_sync_at = COALESCE(
                  excluded.last_successful_sync_at, sync_state.last_successful_sync_at
              ),
              sync_status             = excluded.sync_status,
              records_synced          = excluded.records_synced,
              notes                   = excluded.notes
            """,
            params,
        )
        return len(params)

    def get(self, data_type: str) -> SyncStateRow | None:
        row = self._conn.query_one(
            f"SELECT {_SYNC_STATE_COLUMNS} FROM sync_state WHERE data_type = ?",
            (data_type,),
        )
        return _to_sync_state(row) if row else None

    def list_all(self) -> list[SyncStateRow]:
        rows = self._conn.query_all(
            f"SELECT {_SYNC_STATE_COLUMNS} FROM sync_state ORDER BY data_type"
        )
        return [_to_sync_state(row) for row in rows if row is not None]


def _to_sync_state(row: Any) -> SyncStateRow:
    return SyncStateRow(
        data_type=str(row["data_type"]),
        latest_trade_date=row["latest_trade_date"],
        last_synced_at=row["last_synced_at"],
        last_attempted_at=row["last_attempted_at"],
        last_successful_sync_at=row["last_successful_sync_at"],
        sync_status=str(row["sync_status"]),
        records_synced=int(row["records_synced"] or 0),
        notes=row["notes"],
    )


# ====================================================================== Sync records


@dataclass(frozen=True, slots=True)
class SyncRecordRow:
    """`sync_records` 表的一行（read-only 视图）。"""

    id: int
    sync_type: str
    trade_date: str | None
    started_at: str
    finished_at: str | None
    status: str
    records_count: int
    error_code: str | None
    error_message: str | None
    source: str | None
    metadata: dict[str, Any] | None


class SyncRecordRepository:
    """`sync_records` 表：同步审计日志。"""

    _VALID_STATUS = frozenset({"running", "success", "failed", "partial"})

    def __init__(self, connection: DatabaseConnection) -> None:
        self._conn = connection

    def start(
        self,
        sync_type: str,
        *,
        trade_date: str | None = None,
        source: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """插入一条 running 记录，返回新 id。"""
        started_at = _now_iso()
        metadata_json = json.dumps(metadata, ensure_ascii=False) if metadata else None
        cursor = self._conn.raw.execute(
            """
            INSERT INTO sync_records(
              sync_type, trade_date, started_at, status,
              records_count, source, metadata_json
            ) VALUES (?, ?, ?, 'running', 0, ?, ?)
            """,
            (sync_type, trade_date, started_at, source, metadata_json),
        )
        self._conn.raw.commit()
        return int(cursor.lastrowid)

    def finish(
        self,
        record_id: int,
        *,
        status: str,
        records_count: int,
        error_code: str | None = None,
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """收尾一条同步记录（写入 finished_at + status + 计数）。"""
        if status not in self._VALID_STATUS:
            raise ValueError(f"非法 sync_records.status：{status!r}")

        finished_at = _now_iso()
        if metadata is not None:
            metadata_json = json.dumps(metadata, ensure_ascii=False)
            self._conn.execute(
                """
                UPDATE sync_records
                   SET finished_at   = ?,
                       status        = ?,
                       records_count = ?,
                       error_code    = ?,
                       error_message = ?,
                       metadata_json = ?
                 WHERE id = ?
                """,
                (
                    finished_at,
                    status,
                    int(records_count),
                    error_code,
                    error_message,
                    metadata_json,
                    record_id,
                ),
            )
        else:
            self._conn.execute(
                """
                UPDATE sync_records
                   SET finished_at   = ?,
                       status        = ?,
                       records_count = ?,
                       error_code    = ?,
                       error_message = ?
                 WHERE id = ?
                """,
                (
                    finished_at,
                    status,
                    int(records_count),
                    error_code,
                    error_message,
                    record_id,
                ),
            )

    def list_recent(self, limit: int = 10) -> list[SyncRecordRow]:
        rows = self._conn.query_all(
            "SELECT id, sync_type, trade_date, started_at, finished_at, "
            "status, records_count, error_code, error_message, source, metadata_json "
            "FROM sync_records ORDER BY id DESC LIMIT ?",
            (int(limit),),
        )
        return [_to_sync_record(row) for row in rows]

    def latest_for_type(self, sync_type: str) -> SyncRecordRow | None:
        """取某一类同步**最近一次已收尾**的记录。

        跨进程复用同步结论用（进程内已有 `UnauthorizedApiRegistry`）：
        例如上一次 `financial` 已经因为无权限而失败，下一次 CLI 运行
        就不必再拿同一个接口去撞 40203。`running` 状态的残留记录不算数。
        """
        row = self._conn.query_one(
            "SELECT id, sync_type, trade_date, started_at, finished_at, "
            "status, records_count, error_code, error_message, source, metadata_json "
            "FROM sync_records "
            "WHERE sync_type = ? AND status != 'running' "
            "ORDER BY id DESC LIMIT 1",
            (sync_type,),
        )
        return _to_sync_record(row) if row else None


def _to_sync_record(row: Any) -> SyncRecordRow:
    metadata: dict[str, Any] | None = None
    raw_meta = row["metadata_json"]
    if raw_meta:
        try:
            metadata = json.loads(raw_meta)
        except (TypeError, ValueError):
            metadata = None
    return SyncRecordRow(
        id=int(row["id"]),
        sync_type=str(row["sync_type"]),
        trade_date=row["trade_date"],
        started_at=str(row["started_at"]),
        finished_at=row["finished_at"],
        status=str(row["status"]),
        records_count=int(row["records_count"] or 0),
        error_code=row["error_code"],
        error_message=row["error_message"],
        source=row["source"],
        metadata=metadata,
    )


# ====================================================================== Helpers


def as_dict(row: Any) -> dict[str, Any]:
    """把 sqlite3.Row 转成普通 dict（供上层用）。"""
    return {key: row[key] for key in row}


def quote_rows_to_dicts(rows: Iterable[Any]) -> list[dict[str, Any]]:
    return [as_dict(row) for row in rows]
