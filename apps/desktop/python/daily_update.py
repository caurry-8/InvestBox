"""Daily-only family updater: authenticated HTTPS, local metadata, immutable versions.

Never imports developer settings or contacts stock_basic/trade_cal/daily_basic/suspend_d.
The selected original is read only; only new version files under the managed user root are written.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import statistics
import uuid
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from time import monotonic

import httpx
from app.datasource.sqlite.quote_provider import SqliteQuoteProvider
from app.indicators.models import CrossingWindow
from app.indicators.technical import compute_technical_metrics
from app.storage.connection import Database
from app.storage.repository import DailyQuoteRepository, SyncStateRepository
from app.sync.datasource import TushareApiError, fetch_with_retry
from app.sync.errors import TushareErrorKind, classify_tushare_error
from app.sync.ratelimit import AsyncRateLimiter, RateLimitPolicy
from app.sync.sync_quotes import _prepare_rows as prepare_quotes
from daily_plan import DailyPlan, reserve_request
from preflight import inspect_database
from update_worker import (
    ManagedStore,
    StageDatabase,
    UpdateError,
    atomic_json,
    digest,
    error_code,
    no_links,
    read_only,
)

ENDPOINT = "https://api.tushare.pro"
FIELDS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change",
    "pct_chg",
    "vol",
    "amount",
)
STORE_KIND = "investbox-daily-managed-v1"


async def test_token(store, source):
    """Read-only capability check even when today's local data already exists."""
    try:
        current = store.current()
        source.request_gate = lambda: reserve_request(store.root)
        day = current["latest_trade_date"]
        rows = await source.fetch(day)
        if not rows:
            raise UpdateError("SOURCE_UNAVAILABLE")
        validate_daily(rows, day)
        CoveragePolicy(store.version_path(current)).validate(rows, day)
        return {"state": "token_valid", "tls_verified": source.tls_verified}
    finally:
        await source.aclose()


class TushareDailySource:
    def __init__(self, token: str, *, transport=None, sleep=asyncio.sleep, single_date=None):
        self.single_date = single_date
        self.budget_events = []
        self._token = token
        self._transport = transport
        self._client = None
        self._probed = False
        self._limiter = AsyncRateLimiter(RateLimitPolicy(per_minute=45), sleep=sleep)
        self.tls_verified = False
        self.requests = 0
        self.request_gate = None

    async def fetch(self, day: str) -> list[dict]:
        if self.single_date is not None:
            if day != self.single_date:
                raise UpdateError("SINGLE_DATE_MISMATCH")
            if self.requests >= 1:
                self.budget_events.append("REQUEST_BUDGET_EXHAUSTED")
                raise UpdateError("REQUEST_BUDGET_EXHAUSTED")
        try:
            if self._client is None:
                self._client = httpx.AsyncClient(
                    verify=True,
                    follow_redirects=False,
                    timeout=httpx.Timeout(30, connect=10),
                    transport=self._transport,
                )
            if not self._probed:
                # No credentials are sent until a certificate/hostname-verified connection succeeds.
                probe = await self._client.head(ENDPOINT)
                if probe.is_redirect:
                    raise UpdateError("HTTPS_REDIRECT_BLOCKED")
                if probe.status_code >= 500:
                    raise UpdateError("SOURCE_UNAVAILABLE")
                self.tls_verified = self._transport is None
                self._probed = True
            await self._limiter.acquire()
            if self.request_gate is not None:
                await self.request_gate()
            if self.single_date is not None and self.requests >= 1:
                self.budget_events.append("REQUEST_BUDGET_EXHAUSTED")
                raise UpdateError("REQUEST_BUDGET_EXHAUSTED")
            # Consume before awaiting: timeouts and failures also spend the budget.
            self.requests += 1
            response = await self._client.post(
                ENDPOINT,
                json={
                    "api_name": "daily",
                    "token": self._token,
                    "params": {"trade_date": day.replace("-", "")},
                    "fields": ",".join(FIELDS),
                },
            )
            if response.is_redirect:
                raise UpdateError("HTTPS_REDIRECT_BLOCKED")
            try:
                body = response.json()
            except ValueError as error:
                raise UpdateError("INVALID_SOURCE_DATA") from error
            if not isinstance(body, dict):
                raise UpdateError("INVALID_SOURCE_DATA")
            if response.status_code != 200 or body.get("code") != 0:
                kind = classify_tushare_error(
                    code=body.get("code"),
                    message=str(body.get("msg", "")),
                    http_status=response.status_code,
                )
                # Never expose provider bodies/messages, which could echo request credentials.
                code = {
                    TushareErrorKind.NO_PERMISSION: "NO_PERMISSION",
                    TushareErrorKind.AUTH_FAILED: "AUTH_FAILED",
                    TushareErrorKind.RATE_LIMITED: "RATE_LIMITED",
                }.get(kind, "SOURCE_UNAVAILABLE")
                if code == "RATE_LIMITED":
                    raise TushareApiError(code, kind=TushareErrorKind.RATE_LIMITED)
                raise UpdateError(code)
            data = body.get("data")
            if not isinstance(data, dict):
                raise UpdateError("INVALID_SOURCE_DATA")
            fields, items = data.get("fields"), data.get("items")
            if (
                not isinstance(fields, list)
                or not all(isinstance(f, str) for f in fields)
                or len(fields) != len(set(fields))
                or not set(FIELDS) <= set(fields)
                or not isinstance(items, list)
                or any(not isinstance(row, list) or len(row) != len(fields) for row in items)
            ):
                raise UpdateError("INVALID_SOURCE_DATA")
            return [
                {f: v for f, v in zip(fields, row, strict=True) if f in FIELDS} for row in items
            ]
        except httpx.HTTPError as error:
            if "CERTIFICATE_VERIFY_FAILED" in str(error):
                raise UpdateError("TLS_ERROR") from None
            raise TushareApiError("NETWORK_TIMEOUT", kind=TushareErrorKind.NETWORK) from None

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
        self._token = ""


class CoveragePolicy:
    """Observed 20-day pool coverage; a three-sigma robust lower guard, not a fixed stock count.

    MAD estimates ordinary day-to-day changes. Binomial variance supplies a conservative
    missing-stock allowance when observed ratios are almost constant. This is an anomaly
    guard, not proof that every absent symbol is suspended.
    """

    def __init__(self, path: Path):
        with closing(read_only(path)) as connection:
            self.exchanges = dict(
                connection.execute(
                    "SELECT ts_code,exchange FROM stocks WHERE list_status='listed' "
                    "AND exchange IN ('SSE','SZSE','BSE')"
                )
            )
            self.pool = {
                row[0]: row[1]
                for row in connection.execute(
                    "SELECT ts_code,list_date FROM stocks "
                    "WHERE exchange IN ('SSE','SZSE','BSE') AND list_status='listed'"
                )
            }
            days = [
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT trade_date FROM daily_quotes ORDER BY trade_date DESC LIMIT 20"
                )
            ]
            ratios = []
            self.market_ratios = {market: [] for market in ("SSE", "SZSE", "BSE")}
            for day in days:
                eligible = self.eligible(day)
                present = {
                    row[0]
                    for row in connection.execute(
                        "SELECT ts_code FROM daily_quotes WHERE trade_date=?", (day,)
                    )
                }
                if eligible:
                    ratios.append(len(present & eligible) / len(eligible))
                for market, values in self.market_ratios.items():
                    pool = {c for c in eligible if self.exchanges[c] == market}
                    if pool:
                        values.append(len(present & pool) / len(pool))
        if len(ratios) < 5 or not self.pool:
            raise UpdateError("INSUFFICIENT_BASELINE")
        self.center = statistics.median(ratios)
        self.mad = statistics.median(abs(value - self.center) for value in ratios)
        self.sample_days = len(ratios)

    def eligible(self, day: str) -> set[str]:
        return {code for code, listed in self.pool.items() if not listed or listed <= day}

    def validate(self, rows: list[dict], day: str) -> dict:
        if len(rows) >= 6000:
            raise UpdateError("POSSIBLE_TRUNCATION")
        expected = self.eligible(day)
        actual = {row["ts_code"] for row in rows} & expected
        if not expected:
            raise UpdateError("INSUFFICIENT_BASELINE")
        sigma = math.sqrt(self.center * (1 - self.center) / len(expected))
        allowance = max(3 * 1.4826 * self.mad, 3 * sigma, 1 / len(expected))
        floor = max(0, self.center - allowance)
        ratio = len(actual) / len(expected)
        insufficient = ratio + 1e-12 < floor
        markets = {}
        for market, history in self.market_ratios.items():
            pool = {c for c in expected if self.exchanges[c] == market}
            if not pool:
                markets[market] = {"status": "not_applicable", "expected": 0}
                continue
            covered = len(actual & pool)
            center = statistics.median(history) if len(history) >= 5 else 1.0
            mad = statistics.median(abs(v - center) for v in history) if history else 0
            sigma = math.sqrt(center * (1 - center) / len(pool))
            minimum = max(0, center - max(3 * 1.4826 * mad, 3 * sigma, 1 / len(pool)))
            if not covered or covered / len(pool) + 1e-12 < minimum:
                insufficient = True
            markets[market] = {
                "status": "verified" if covered == len(pool) else "unknown",
                "expected": len(pool),
                "covered": covered,
                "missing": len(pool) - covered,
                "minimum_coverage": minimum,
            }
        if insufficient:
            error = UpdateError("INCOMPLETE_COVERAGE")
            error.coverage = {"trade_date": day, "markets": markets}
            raise error
        return {
            "markets": markets,
            "complete": all(
                v["status"] in ("verified", "not_applicable") for v in markets.values()
            ),
            "trade_date": day,
            "rows": len(rows),
            "pool_size": len(expected),
            "outside_pool_codes": sorted({row["ts_code"] for row in rows} - expected),
            "covered": len(actual),
            "missing": len(expected - actual),
            "coverage": ratio,
            "minimum_coverage": floor,
            "historical_median": self.center,
            "baseline_days": self.sample_days,
        }


def validate_daily(rows: list[dict], day: str, *, stored=False) -> None:
    keys = []
    for row in rows:
        if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", str(row.get("ts_code", ""))):
            raise UpdateError("INVALID_SOURCE_DATA")
        if row.get("trade_date") != day.replace("-", ""):
            raise UpdateError("INVALID_SOURCE_DATE")
        required = [field for field in FIELDS[2:] if not stored or field != "change"]
        if any(
            type(row.get(field)) not in (int, float) or not math.isfinite(row[field])
            for field in required
        ):
            raise UpdateError("INVALID_SOURCE_DATA")
        if (
            row["low"] <= 0
            or not row["low"] <= row["open"] <= row["high"]
            or not row["low"] <= row["close"] <= row["high"]
            or row["pre_close"] < 0
            or row["vol"] < 0
            or row["amount"] < 0
        ):
            raise UpdateError("INVALID_SOURCE_DATA")
        keys.append((row["ts_code"], row["trade_date"]))
    if len(keys) != len(set(keys)):
        raise UpdateError("DUPLICATE_SOURCE_KEYS")


async def validate_indicators(path: Path, codes: set[str]) -> int:
    database = Database(path, read_only=True)
    provider = SqliteQuoteProvider(database)
    checked = 0
    try:
        for code in sorted(codes)[:20]:
            bars = await provider.fetch_daily_quotes(code, days=120)
            if len(bars) < 65:
                continue
            metrics = compute_technical_metrics(
                bars,
                crossing_windows=(
                    CrossingWindow(
                        "ma5", "ma20", "crosses_above", 5, "acceptance_cross", "acceptance_coverage"
                    ),
                ),
            )
            values = (
                metrics.ma5,
                metrics.ma10,
                metrics.ma20,
                metrics.ma60,
                metrics.macd_dif,
                metrics.macd_dea,
            )
            if any(value is None or not math.isfinite(value) for value in values):
                raise UpdateError("INDICATOR_VALIDATION_FAILED")
            checked += 1
            if checked == 3:
                return checked
        raise UpdateError("INDICATOR_VALIDATION_FAILED")
    finally:
        database.close()


class DailyManagedStore(ManagedStore):
    def __init__(self, user_dir: Path, imported: Path | None = None, *, free_space=None):
        self.root = no_links(user_dir / "update-data")
        self.root.mkdir(parents=True, exist_ok=True)
        marker = no_links(self.root / "daily-store.json")
        self.versions = no_links(self.root / "versions")
        self.manifest = no_links(self.root / "active.json")
        self.journal = no_links(self.root / "switch.json")
        if marker.exists():
            if json.loads(marker.read_text("utf-8")).get("kind") != STORE_KIND:
                raise UpdateError("INVALID_STORE")
        elif self.manifest.exists():
            raise UpdateError("INVALID_STORE")
        else:
            if imported is None:
                raise UpdateError("IMPORT_REQUIRED")
            self.validate_database(no_links(imported))
            atomic_json(marker, {"kind": STORE_KIND, "scope": "daily_only"})
        self.versions.mkdir(exist_ok=True)
        self.seed = no_links(imported) if imported else None
        if not self.manifest.exists() and self.seed is None:
            raise UpdateError("IMPORT_REQUIRED")
        import shutil

        self.free_space = free_space or (lambda: shutil.disk_usage(self.root).free)

    @staticmethod
    def validate_database(path: Path):
        inspect_database(path)  # No migrations/backfills; full integrity runs once at seal.

    def verify(self, version: dict) -> dict:
        # Sealed versions already passed full integrity_check. Recheck the SHA before use;
        # repeating a full B-tree traversal at every pointer operation adds no integrity.
        path = self.version_path(version)
        if digest(path) != version.get("sha256"):
            raise UpdateError("VERSION_CHANGED")
        self.validate_database(path)
        with closing(read_only(path)) as connection:
            latest = connection.execute("SELECT MAX(trade_date) FROM daily_quotes").fetchone()[0]
        if latest != version.get("latest_trade_date"):
            raise UpdateError("VERSION_CHANGED")
        return {"database_path": str(path), "latest_trade_date": latest}

    def seal(self, path):
        candidate = super().seal(path)
        if self.manifest.exists():
            previous = self.current()
            if "daily_receipts" in previous:
                candidate["daily_receipts"] = previous["daily_receipts"]
        return candidate

    def switch(self, operation, ticket):
        result = super().switch(operation, ticket)
        plan_file = self.root / "daily-plan.json"
        if plan_file.exists() and operation in ("commit", "rollback"):
            plan = json.loads(plan_file.read_text("utf-8"))
            receipts = self.current().get("daily_receipts", {})
            for day, entry in plan["dates"].items():
                if receipts.get(day, {}).get("complete"):
                    entry["state"] = "verified"
                elif entry["state"] == "verified":
                    entry["state"] = "pending"
            atomic_json(plan_file, plan)
        return result

    async def prepare_daily(
        self, source, progress=lambda _event: None, *, as_of: date | None = None,
        single_date: str | None = None
    ):
        if single_date is not None:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", single_date):
                raise UpdateError("INVALID_SINGLE_DATE")
            try:
                selected = date.fromisoformat(single_date)
            except ValueError:
                raise UpdateError("INVALID_SINGLE_DATE") from None
            if as_of is not None or getattr(source, "single_date", None) != single_date:
                raise UpdateError("INVALID_SINGLE_DATE")
            as_of = selected
        previous = self.current()
        if self.journal.exists() and json.loads(self.journal.read_text("utf-8"))["phase"] in (
            "prepared",
            "activating",
        ):
            raise UpdateError("UPDATE_BUSY")
        today = as_of or datetime.now(timezone(timedelta(hours=8))).date()
        if date.fromisoformat(previous["latest_trade_date"]) > today:
            raise UpdateError("INVALID_LOCAL_DATE")
        plan = DailyPlan(self, previous, today, single_date=single_date)
        days = plan.pending(today.isoformat())[:45]
        if not days:
            await source.aclose()
            return {
                "state": "current",
                "scope": "single-date" if single_date else "daily",
                "remaining_dates": 0,
                **self.verify(previous),
            }
        policy = CoveragePolicy(self.version_path(previous))
        if isinstance(source, TushareDailySource):
            source.request_gate = lambda: reserve_request(self.root)
        stage = database = None
        audits = []
        receipts = dict(plan.receipts)
        written = 0
        codes = set()
        deadline = monotonic() + 60
        try:
            for index, day in enumerate(days):
                if index and monotonic() >= deadline:
                    break
                progress(
                    {"state": "updating", "completed": index, "total": len(days), "trade_date": day}
                )
                try:
                    rows = plan.cached(day)
                    if rows is None:
                        rows = (await source.fetch(day) if single_date is not None else
                                await fetch_with_retry(lambda d=day: source.fetch(d), max_attempts=2))
                    if not rows:
                        plan.record(day, "empty_unknown")
                        progress(
                            {
                                "state": "updating",
                                "completed": index + 1,
                                "total": len(days),
                                "trade_date": day,
                            }
                        )
                        continue
                    validate_daily(rows, day)
                    audit = policy.validate(rows, day)
                    plan.downloaded(day, rows, audit)
                except Exception as error:
                    plan.record(
                        day,
                        "failed",
                        error=error_code(error),
                        coverage=getattr(error, "coverage", {"status": "unknown"}),
                    )
                    raise
                if stage is None:
                    stage = self.backup(self.version_path(previous))
                    database = StageDatabase(stage)
                normalized = prepare_quotes(rows)
                with database.connect() as connection:
                    existing = {
                        r["ts_code"]: dict(r)
                        for r in connection.query_all(
                            "SELECT * FROM daily_quotes WHERE trade_date=?", (day,)
                        )
                    }
                    missing = [r for r in normalized if r["ts_code"] not in existing]
                    conflicts = sum(
                        1
                        for row in normalized
                        if row["ts_code"] in existing
                        and any(
                            existing[row["ts_code"]][k] != row.get(k)
                            for k in (
                                "open",
                                "high",
                                "low",
                                "close",
                                "pre_close",
                                "pct_chg",
                                "volume",
                                "amount",
                            )
                        )
                    )
                    # Missing keys only; existing values, NULLs and timestamps are immutable.
                    DailyQuoteRepository(connection).upsert(missing)
                audit["conflicts"] = conflicts
                audit["complete"] = audit["complete"] and conflicts == 0
                receipts[day] = {
                    "complete": audit["complete"],
                    "coverage": audit,
                    "response_sha256": plan.data["dates"][day]["download_sha256"],
                }
                audits.append(audit)
                written += len(missing)
                codes.update(row["ts_code"] for row in rows if row["ts_code"] in policy.pool)
                progress(
                    {
                        "state": "updating",
                        "completed": index + 1,
                        "total": len(days),
                        "trade_date": day,
                        "found_date": day,
                    }
                )
            summary = plan.summary(receipts)
            if stage is None:
                return {
                    "state": "no_new_data",
                    "scope": "single-date" if single_date else "daily",
                    **summary,
                    "checked_through": today.isoformat(),
                    "tls_verified": source.tls_verified,
                    **self.verify(previous),
                }
            progress({"state": "validating", "completed": len(audits), "total": len(days)})
            with database.connect() as connection:
                for audit in audits:
                    stored = [
                        dict(r)
                        for r in connection.query_all(
                            "SELECT * FROM daily_quotes WHERE trade_date=?", (audit["trade_date"],)
                        )
                    ]
                    expected = {r["ts_code"] for r in plan.cached(audit["trade_date"])}
                    if not {r["ts_code"] for r in stored} >= expected:
                        raise UpdateError("INCOMPLETE_COVERAGE")
                    policy.validate(stored, audit["trade_date"])
                latest = connection.query_one("SELECT MAX(trade_date) AS day FROM daily_quotes")[
                    "day"
                ]
                SyncStateRepository(connection).upsert(
                    [
                        {
                            "data_type": "daily_quote",
                            "latest_trade_date": latest,
                            "last_synced_at": datetime.now(timezone.utc)
                            .replace(tzinfo=None)
                            .isoformat(timespec="seconds"),
                            "sync_status": "pending" if single_date or summary["remaining_dates"] else "success",
                            "records_synced": written,
                            "notes": "存在待核实日期或市场，本地可用不代表完整更新"
                            if summary["remaining_dates"]
                            else ("Single date verified; other dates not assessed" if single_date
                                  else "Daily coverage verified"),
                        }
                    ]
                )
            samples = await validate_indicators(stage, codes)
            candidate = self.seal(stage)
            if "history_upgrades" in previous:
                candidate["history_upgrades"] = previous["history_upgrades"]
            candidate["daily_receipts"] = receipts
            ticket = uuid.uuid4().hex
            atomic_json(
                self.journal,
                {
                    "phase": "prepared",
                    "ticket": ticket,
                    "previous": previous,
                    "candidate": candidate,
                    "scope": "single-date" if single_date else "daily",
                    "coverage": audits,
                    **summary,
                    "checked_through": today.isoformat(),
                },
            )
            return {
                "state": "prepared",
                "scope": "single-date" if single_date else "daily",
                "ticket": ticket,
                "coverage": audits,
                **summary,
                "indicator_samples": samples,
                "tls_verified": source.tls_verified,
                **self.verify(candidate),
            }
        finally:
            if database:
                database.close()
            await source.aclose()
