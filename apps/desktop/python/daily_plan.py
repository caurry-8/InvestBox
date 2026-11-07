"""Durable daily receipts. Downloads are not successes until their version is active."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import closing
from datetime import date, timedelta

from update_worker import UpdateError, atomic_json, digest, no_links, read_only


async def reserve_request(root, *, now=time.time, sleep=asyncio.sleep):
    """The existing store kernel lock serializes this credential-free cross-worker throttle."""
    path = no_links(root / "daily-rate.json")
    previous = json.loads(path.read_text("utf-8")) if path.exists() else {}
    current = now()
    scheduled = max(current, float(previous.get("next", current)))
    if scheduled - current > 60:
        raise UpdateError("RATE_LIMITED")
    atomic_json(path, {"next": scheduled + 60 / 45})
    if scheduled > current:
        await sleep(scheduled - current)


class DailyPlan:
    def __init__(self, store, previous, today, *, single_date=None):
        self.single_date = single_date
        self.store = store
        self.today = today.isoformat()
        self.latest = previous["latest_trade_date"]
        self.file = no_links(store.root / "daily-plan.json")
        self.cache = no_links(store.root / "daily-responses")
        self.cache.mkdir(exist_ok=True)
        with closing(read_only(store.version_path(previous))) as c:
            first = c.execute("SELECT MIN(trade_date) FROM daily_quotes").fetchone()[0]
        # Legacy rows are local data, not evidence of a successful online verification.
        self.data = (
            json.loads(self.file.read_text("utf-8"))
            if self.file.exists()
            else {
                "kind": "daily-date-plan-v1",
                "dates": {},
                "sequence": 0,
            }
        )
        if self.data.get("kind") != "daily-date-plan-v1" or not isinstance(
            self.data.get("dates"), dict
        ):
            raise UpdateError("INVALID_PLAN")
        try:
            for day, entry in self.data["dates"].items():
                if date.fromisoformat(day).isoformat() != day or not isinstance(entry, dict):
                    raise ValueError
                if type(entry.get("attempt")) is not int or entry.get("state") not in (
                    "pending",
                    "downloaded",
                    "verified",
                    "failed",
                    "empty_unknown",
                ):
                    raise ValueError
            if type(self.data["sequence"]) is not int:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise UpdateError("INVALID_PLAN") from None
        self.receipts = dict(previous.get("daily_receipts", {}))
        start = date.fromisoformat(first)
        for day in ([single_date] if single_date else
                    [(start + timedelta(days=n)).isoformat() for n in range((today - start).days + 1)]):
            receipt = self.receipts.get(day, {})
            entry = self.data["dates"].setdefault(day, {"state": "pending", "attempt": 0})
            if receipt.get("complete"):
                entry["state"] = "verified"
            else:
                if entry["state"] == "verified":
                    entry["state"] = "pending"
                if receipt.get("response_sha256") == entry.get("download_sha256"):
                    entry.pop("download_sha256", None)
        self.save()

    def save(self):
        atomic_json(self.file, self.data)

    def pending(self, today):
        # Fair retries: unresolved empty days cannot starve unattempted or new dates.
        return sorted(
            (d for d, e in self.data["dates"].items() if d <= today and e["state"] != "verified"
             and (self.single_date is None or d == self.single_date)),
            key=lambda d: (
                self.data["dates"][d].get("attempt", 0),
                0 if d > self.latest else 1,
                d,
            ),
        )

    def cached(self, day):
        entry = self.data["dates"][day]
        checksum = entry.get("download_sha256")
        if not checksum:
            return None
        file = no_links(self.cache / (day + ".json"))
        if not file.is_file() or file.stat().st_size > 8 * 1024 * 1024 or digest(file) != checksum:
            raise UpdateError("INVALID_PLAN")
        return json.loads(file.read_text("utf-8"))

    def downloaded(self, day, rows, audit):
        file = no_links(self.cache / (day + ".json"))
        atomic_json(file, rows)
        self.record(day, "downloaded", download_sha256=digest(file), coverage=audit)

    def record(self, day, state, **extra):
        self.data["sequence"] += 1
        self.data["dates"][day].update(state=state, attempt=self.data["sequence"], **extra)
        self.save()

    def summary(self, receipts):
        entries = self.data["dates"]
        unresolved = [
            day
            for day in entries
            if day <= self.today and not receipts.get(day, {}).get("complete")
        ]
        return {
            "remaining_dates": len(unresolved),
            "unverified_dates": unresolved,
            "empty_dates": [d for d in unresolved if entries[d]["state"] == "empty_unknown"],
        }
