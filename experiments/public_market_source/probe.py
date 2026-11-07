"""公开 A 股行情数据源可行性实验 —— 探针。

**这个脚本完全不接触 InvestBox 生产代码**：
- 只读本地 SQLite（`file:...?mode=ro` + `PRAGMA query_only=1`）；
- 只写自己目录下的 `raw/` 与 `results/`；
- 不 import `app.*`，不写任何数据库。

**不访问 Tushare**：全部请求指向公开行情站点，无 Token / 无 Cookie / 无登录。

子命令：
    universe  全市场实时快照（clist，分页）×3 次，测吞吐 / 稳定性 / 分页上限
    daily     指定交易日全 A 股日线（stock/kline/get），逐只取，测覆盖率
    analyze   覆盖率 / 字段完整性 / 随机抽样对比，并生成 REPORT.md

用法（在仓库根执行）：
    python experiments/public_market_source/probe.py universe
    python experiments/public_market_source/probe.py daily
    python experiments/public_market_source/probe.py analyze
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
import sqlite3
import statistics
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import httpx

# --------------------------------------------------------------------- 常量

HERE = pathlib.Path(__file__).resolve().parent
RAW_DIR = HERE / "raw"
RESULTS_DIR = HERE / "results"

#: 实验指定的交易日
TRADE_DATE = "2026-09-24"
TRADE_DATE_COMPACT = TRADE_DATE.replace("-", "")

#: 本地 InvestBox 数据库（仓库外，因 `default_database_path()` 的 off-by-one）
LOCAL_DB = pathlib.Path(r"D:\Users\PC\Desktop\database\investbox.db")

SOURCE_NAME = "东方财富（East Money）行情公开接口"

CLIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"

#: 沪深京 A 股：深主板 + 创业板 + 沪主板 + 科创板 + 北交所
MARKET_FILTER = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"

#: clist 字段：f12 代码 / f13 市场 / f14 名称 / f2 最新价 / f3 涨跌幅
#:           f5 成交量(手) / f6 成交额(元) / f8 换手率 / f15 最高 / f16 最低
#:           f17 开盘 / f18 昨收
CLIST_FIELDS = "f12,f13,f14,f2,f3,f5,f6,f8,f15,f16,f17,f18"

#: kline 字段：f51 日期 / f52 开 / f53 收 / f54 高 / f55 低
#:            f56 成交量(手) / f57 成交额(元) / f58 振幅
#:            f59 涨跌幅 / f60 涨跌额 / f61 换手率
KLINE_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
#: f1..f6 里带出 `name` 与 `preKPrice`（昨收）
KLINE_FIELDS1 = "f1,f2,f3,f4,f5,f6"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://quote.eastmoney.com/",
}

#: clist 分页上限 —— 实测 pz>200 时服务端直接断开连接，不再往上试探
PAGE_SIZE = 100
#: 逐只取日线的并发度：刻意保守，避免对公开站点造成压力
WORKERS = 8
#: 连续失败达到这个数就停手（判定为被限流 / 拒绝服务）
ABORT_AFTER_CONSECUTIVE_FAILURES = 30

_LOCK = threading.Lock()


# --------------------------------------------------------------------- 工具


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: pathlib.Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _client() -> httpx.Client:
    # 不自动重试：要观察服务端的**原始**行为（含限流 / 断连）
    return httpx.Client(headers=HEADERS, timeout=20.0, follow_redirects=True)


def _secid(ts_code: str) -> str:
    """`600519.SH` → `1.600519`（沪=1，深/北=0）。"""
    code, _, suffix = ts_code.partition(".")
    market = "1" if suffix.upper() == "SH" else "0"
    return f"{market}.{code}"


def load_local_stocks() -> list[dict[str, str]]:
    """只读读取本地股票列表（ts_code / symbol / name / exchange）。"""
    con = sqlite3.connect(f"file:{LOCAL_DB.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = 1")
    try:
        rows = con.execute(
            "SELECT ts_code, symbol, name, exchange FROM stocks ORDER BY ts_code"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        con.close()


def load_local_quotes(trade_date: str) -> dict[str, dict[str, Any]]:
    """只读读取本地某交易日的 daily_quotes。"""
    con = sqlite3.connect(f"file:{LOCAL_DB.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = 1")
    try:
        rows = con.execute(
            "SELECT ts_code, open, high, low, close, pre_close, volume, amount "
            "FROM daily_quotes WHERE trade_date = ?",
            (trade_date,),
        ).fetchall()
        return {str(row["ts_code"]): dict(row) for row in rows}
    finally:
        con.close()


class Recorder:
    """线程安全的请求统计。"""

    def __init__(self) -> None:
        self.n = 0
        self.ok = 0
        self.failed = 0
        self.statuses: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()
        self.latencies: list[float] = []
        self.bytes = 0

    def record(self, *, status: str, latency: float, nbytes: int, error: str = "") -> None:
        with _LOCK:
            self.n += 1
            self.statuses[status] += 1
            self.latencies.append(latency)
            self.bytes += nbytes
            if error:
                self.errors[error] += 1

    def as_dict(self) -> dict[str, Any]:
        lat = self.latencies or [0.0]
        return {
            "requests": self.n,
            "ok": self.statuses.get("200", 0),
            "failed": sum(v for k, v in self.statuses.items() if k != "200"),
            "statuses": dict(self.statuses),
            "errors": dict(self.errors.most_common(10)),
            "latency_seconds": {
                "min": round(min(lat), 3),
                "mean": round(statistics.fmean(lat), 3),
                "median": round(statistics.median(lat), 3),
                "max": round(max(lat), 3),
            },
            "response_bytes": self.bytes,
        }


# --------------------------------------------------------------------- universe


def cmd_universe(_args: argparse.Namespace) -> int:
    """全市场实时快照 ×3 次（分页），并留下分页上限的原始证据。"""
    print(f"[{_now()}] universe: 拉取全 A 股实时快照 ×3")

    runs: list[dict[str, Any]] = []
    first_page_raw: dict[str, Any] | None = None

    with _client() as client:
        for run_index in range(1, 4):
            recorder = Recorder()
            started = time.perf_counter()
            page = 1
            rows: list[dict[str, Any]] = []
            total: int | None = None
            page_latencies: list[float] = []

            while True:
                t0 = time.perf_counter()
                try:
                    response = client.get(
                        CLIST_URL,
                        params={
                            "pn": page,
                            "pz": PAGE_SIZE,
                            "po": 1,
                            "np": 1,
                            "fltt": 2,
                            "invt": 2,
                            "fid": "f12",
                            "fs": MARKET_FILTER,
                            "fields": CLIST_FIELDS,
                        },
                    )
                    latency = time.perf_counter() - t0
                    recorder.record(
                        status=str(response.status_code),
                        latency=latency,
                        nbytes=len(response.content),
                    )
                    page_latencies.append(latency)
                    if response.status_code != 200:
                        break
                    body = response.json()
                except Exception as exc:  # noqa: BLE001 — 实验要记录原始异常
                    recorder.record(
                        status="EXC",
                        latency=time.perf_counter() - t0,
                        nbytes=0,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    break

                data = body.get("data") or {}
                total = data.get("total")
                batch = data.get("diff") or []
                if page == 1 and run_index == 1:
                    first_page_raw = body
                if not batch:
                    break
                rows.extend(batch)
                if len(rows) >= (total or 0):
                    break
                page += 1

            elapsed = time.perf_counter() - started
            unique = len({str(r.get("f12")) for r in rows if r.get("f12")})
            runs.append(
                {
                    "run": run_index,
                    "started_at": _now(),
                    "elapsed_seconds": round(elapsed, 2),
                    "pages": page,
                    "reported_total": total,
                    "returned": len(rows),
                    "unique": unique,
                    "duplicates": len(rows) - unique,
                    "requests": recorder.as_dict(),
                    "page_latency_seconds": {
                        "mean": round(statistics.fmean(page_latencies), 3)
                        if page_latencies
                        else None,
                        "max": round(max(page_latencies), 3) if page_latencies else None,
                    },
                }
            )
            print(
                f"  第 {run_index} 次：{len(rows)} 行 / 去重 {unique} / "
                f"{page} 页 / {elapsed:.2f}s"
            )

            if run_index == 1:
                _write_json(RAW_DIR / "clist_page1_raw.json", first_page_raw)
                _write_json(RESULTS_DIR / "universe_rows.json", rows)

    # 分页上限的原始证据（一次性，不再往上试探）
    probe = {}
    with _client() as client:
        for pz in (100, 200, 500):
            t0 = time.perf_counter()
            try:
                response = client.get(
                    CLIST_URL,
                    params={
                        "pn": 1,
                        "pz": pz,
                        "po": 1,
                        "np": 1,
                        "fltt": 2,
                        "invt": 2,
                        "fid": "f12",
                        "fs": MARKET_FILTER,
                        "fields": "f12,f13,f14",
                    },
                )
                data = (response.json().get("data") or {})
                probe[str(pz)] = {
                    "http_status": response.status_code,
                    "returned": len(data.get("diff") or []),
                    "total": data.get("total"),
                    "elapsed_seconds": round(time.perf_counter() - t0, 3),
                }
            except Exception as exc:  # noqa: BLE001
                probe[str(pz)] = {
                    "error": f"{type(exc).__name__}: {exc}",
                    "elapsed_seconds": round(time.perf_counter() - t0, 3),
                }
            print(f"  pz={pz} → {probe[str(pz)]}")

    _write_json(
        RESULTS_DIR / "universe_stability.json",
        {
            "source": SOURCE_NAME,
            "endpoint": CLIST_URL,
            "market_filter": MARKET_FILTER,
            "page_size": PAGE_SIZE,
            "runs": runs,
            "page_size_probe": probe,
        },
    )
    print(f"[{_now()}] universe: 完成")
    return 0


# --------------------------------------------------------------------- daily


def _fetch_one(client: httpx.Client, ts_code: str, recorder: Recorder) -> dict[str, Any]:
    """取一只标的在 `TRADE_DATE` 的日线。返回原始解析结果（含错误信息）。"""
    secid = _secid(ts_code)
    t0 = time.perf_counter()
    try:
        response = client.get(
            KLINE_URL,
            params={
                "secid": secid,
                "fields1": KLINE_FIELDS1,
                "fields2": KLINE_FIELDS2,
                "klt": 101,  # 日线
                "fqt": 0,  # 不复权，与 Tushare daily 对齐
                "beg": TRADE_DATE_COMPACT,
                "end": TRADE_DATE_COMPACT,
            },
        )
        latency = time.perf_counter() - t0
        recorder.record(
            status=str(response.status_code), latency=latency, nbytes=len(response.content)
        )
        if response.status_code != 200:
            return {"ts_code": ts_code, "secid": secid, "status": response.status_code}
        body = response.json()
    except Exception as exc:  # noqa: BLE001
        recorder.record(
            status="EXC",
            latency=time.perf_counter() - t0,
            nbytes=0,
            error=f"{type(exc).__name__}",
        )
        return {"ts_code": ts_code, "secid": secid, "error": f"{type(exc).__name__}: {exc}"}

    data = body.get("data") or {}
    klines = data.get("klines") or []
    if not klines:
        return {
            "ts_code": ts_code,
            "secid": secid,
            "status": "no_kline_for_date",
            "name": data.get("name"),
            "rc": body.get("rc"),
        }
    parts = str(klines[0]).split(",")
    if len(parts) < 11:
        return {"ts_code": ts_code, "secid": secid, "status": "malformed_kline", "raw": klines[0]}

    def num(idx: int) -> float | None:
        text = parts[idx].strip()
        if text in ("", "-", "--"):
            return None
        try:
            return float(text)
        except ValueError:
            return None

    return {
        "ts_code": ts_code,
        "secid": secid,
        "market": data.get("market"),
        "name": data.get("name"),
        "trade_date": parts[0],
        "open": num(1),
        "close": num(2),
        "high": num(3),
        "low": num(4),
        "volume": num(5),  # 手
        "amount": num(6),  # 元
        "amplitude": num(7),
        "change_pct": num(8),
        "change_amount": num(9),
        "turnover_rate": num(10),
        "pre_close": data.get("preKPrice"),
        # 原始行留档，便于人工复核
        "raw_kline": klines[0],
    }


def _fetch_batch(
    codes: list[str], *, label: str, workers: int = WORKERS
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """并发取一批标的的日线，返回 (行, 统计)。连续失败过多会提前停手。"""
    recorder = Recorder()
    rows: list[dict[str, Any]] = []
    consecutive_failures = 0
    aborted = False
    started = time.perf_counter()

    with _client() as client:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_fetch_one, client, code, recorder): code for code in codes}
            for future in futures:
                row = future.result()
                rows.append(row)
                ok = "error" not in row and row.get("status") in (None, "no_kline_for_date")
                if ok:
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                    if consecutive_failures >= ABORT_AFTER_CONSECUTIVE_FAILURES:
                        aborted = True
                        for pending in futures:
                            pending.cancel()
                        break

    stats = {
        "label": label,
        "requested": len(codes),
        "completed": len(rows),
        "aborted_early": aborted,
        "wall_seconds": round(time.perf_counter() - started, 2),
        "requests": recorder.as_dict(),
    }
    return rows, stats


def cmd_daily(args: argparse.Namespace) -> int:
    """指定交易日：先小样探路，再全市场逐只拉取。"""
    stocks = load_local_stocks()
    codes = [s["ts_code"] for s in stocks]
    print(f"[{_now()}] daily: 本地 {len(codes)} 只 → 目标交易日 {TRADE_DATE}")

    # ---------- 1) 小样探路：先看速率与成功率 ----------
    pilot_codes = codes[: args.pilot] if args.pilot > 0 else []
    pilot_payload: dict[str, Any] = {}
    if pilot_codes:
        pilot_rows, pilot_stats = _fetch_batch(pilot_codes, label=f"pilot({len(pilot_codes)})")
        ok = sum(1 for r in pilot_rows if r.get("open") is not None)
        print(
            f"  探路 {len(pilot_rows)} 只 / 有数据 {ok} / "
            f"{pilot_stats['wall_seconds']}s / {pilot_stats['requests']['latency_seconds']}"
        )
        pilot_payload = {"stats": pilot_stats, "rows": pilot_rows}

    # ---------- 2) 全市场 ----------
    rows, stats = _fetch_batch(codes, label="full_market", workers=args.workers)
    print(
        f"  全市场 {stats['completed']}/{stats['requested']} 只 / "
        f"{stats['wall_seconds']}s / aborted={stats['aborted_early']}"
    )
    _write_json(
        RESULTS_DIR / "daily_quotes_source.json",
        {"trade_date": TRADE_DATE, "stats": stats, "rows": rows},
    )
    _write_json(RESULTS_DIR / "daily_pilot.json", pilot_payload)
    print(f"[{_now()}] daily: 完成")
    return 0


# --------------------------------------------------------------------- analyze

#: 对比字段 → (源字段, 本地字段, 单位换算系数)
COMPARE_FIELDS: list[tuple[str, str, str, float]] = [
    ("open", "open", "open", 1.0),
    ("high", "high", "high", 1.0),
    ("low", "low", "low", 1.0),
    ("close", "close", "close", 1.0),
    ("volume", "volume", "volume", 1.0),  # 手 vs 手
    ("amount", "amount", "amount", 0.001),  # 元 → 千元（Tushare amount 单位）
]

FIELD_NAMES = [
    "ts_code",
    "name",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "change_pct",
    "turnover_rate",
]


def _field_completeness(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ok_rows = [r for r in rows if r.get("open") is not None]
    for field in FIELD_NAMES:
        present = [r for r in ok_rows if r.get(field) not in (None, "")]
        values = [r[field] for r in present]
        types = Counter(type(v).__name__ for v in values)
        entry: dict[str, Any] = {
            "total": len(ok_rows),
            "non_null": len(present),
            "null": len(ok_rows) - len(present),
            "python_types": dict(types),
        }
        numeric = [v for v in values if isinstance(v, (int, float))]
        if numeric:
            entry["range"] = {"min": min(numeric), "max": max(numeric)}
            anomalies: list[str] = []
            if any(v < 0 for v in numeric):
                # 只有价格类字段为负才是异常；换手率/涨跌幅为负是正常现象
                if field in ("open", "high", "low", "close", "pre_close", "volume", "amount"):
                    anomalies.append("存在负值")
            if field in ("open", "high", "low", "close", "pre_close") and any(
                v == 0 for v in numeric
            ):
                anomalies.append("存在 0 值")
            entry["anomalies"] = anomalies
        out[field] = entry
    return out


def cmd_analyze(args: argparse.Namespace) -> int:
    """覆盖率 / 字段完整性 / 随机抽样对比。"""
    universe_runs = _read_json(RESULTS_DIR / "universe_stability.json")
    source_payload = _read_json(RESULTS_DIR / "daily_quotes_source.json")
    source_rows = source_payload["rows"]

    local_stocks = load_local_stocks()
    local_codes = {s["ts_code"] for s in local_stocks}
    local_quotes = load_local_quotes(TRADE_DATE)

    # ---------- 覆盖率 ----------
    with_data = [r for r in source_rows if r.get("open") is not None]
    source_codes = [str(r["ts_code"]) for r in with_data]
    source_unique = set(source_codes)
    no_data = [r for r in source_rows if r.get("open") is None]

    matched = sorted(source_unique & local_codes)
    missing = sorted(local_codes - source_unique)
    extra = sorted(source_unique - local_codes)

    coverage = {
        "trade_date": TRADE_DATE,
        "source_returned_rows": len(source_rows),
        "source_with_data": len(with_data),
        "source_unique_codes": len(source_unique),
        "source_duplicate_rows": len(source_codes) - len(source_unique),
        "source_without_data": len(no_data),
        "source_without_data_sample": no_data[:10],
        "local_stocks": len(local_codes),
        "local_quotes_rows": len(local_quotes),
        "matched": len(matched),
        "missing": len(missing),
        "missing_sample": missing[:20],
        "extra": len(extra),
        "extra_sample": extra[:20],
        "local_coverage_pct": round(len(matched) / len(local_codes) * 100, 2)
        if local_codes
        else None,
    }

    # ---------- 字段完整性 ----------
    completeness = _field_completeness(source_rows)

    # ---------- 随机抽样对比 ----------
    candidates = sorted(set(matched) & set(local_quotes))
    rng = random.Random(args.seed)
    sample = rng.sample(candidates, min(args.sample, len(candidates)))
    by_code = {str(r["ts_code"]): r for r in with_data}

    comparisons: list[dict[str, Any]] = []
    for code in sample:
        src = by_code[code]
        loc = local_quotes[code]
        fields: dict[str, Any] = {}
        for out_name, src_key, loc_key, scale in COMPARE_FIELDS:
            s = src.get(src_key)
            l = loc.get(loc_key)
            if s is None or l is None:
                fields[out_name] = {"source": s, "local": l, "match": None}
                continue
            s_scaled = float(s) * scale
            l_val = float(l)
            diff = s_scaled - l_val
            denom = abs(l_val) if l_val else 1.0
            fields[out_name] = {
                "source": s,
                "source_scaled": round(s_scaled, 6) if scale != 1.0 else s,
                "local": l,
                "diff": round(diff, 6),
                "rel_diff_pct": round(diff / denom * 100, 6),
                "match": abs(diff) <= max(abs(l_val) * 1e-4, 0.01),
            }
        comparisons.append({"ts_code": code, "source_name": src.get("name"), "fields": fields})

    # ---------- 汇总 ----------
    def field_match_rate(name: str) -> float:
        vals = [c["fields"][name]["match"] for c in comparisons if c["fields"][name]["match"] is not None]
        return round(sum(1 for v in vals if v) / len(vals) * 100, 2) if vals else 0.0

    match_rates = {out: field_match_rate(out) for out, *_ in COMPARE_FIELDS}

    payload = {
        "source": SOURCE_NAME,
        "trade_date": TRADE_DATE,
        "generated_at": _now(),
        "coverage": coverage,
        "field_completeness": completeness,
        "comparison_setting": {"seed": args.seed, "sample_size": len(sample)},
        "comparisons": comparisons,
        "match_rates": match_rates,
        "universe_runs": universe_runs["runs"],
        "page_size_probe": universe_runs["page_size_probe"],
        "daily_stats": source_payload["stats"],
    }
    _write_json(RESULTS_DIR / "analysis.json", payload)

    print(json.dumps(coverage, ensure_ascii=False, indent=2))
    print("字段匹配率:", json.dumps(match_rates, ensure_ascii=False))
    print(f"[{_now()}] analyze: 完成 → results/analysis.json")
    return 0


# --------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公开行情数据源可行性实验探针")
    sub = parser.add_subparsers(dest="command", required=True)

    p_universe = sub.add_parser("universe", help="全市场实时快照 ×3")
    p_universe.set_defaults(func=cmd_universe)

    p_daily = sub.add_parser("daily", help="指定交易日逐只取日线")
    p_daily.add_argument("--pilot", type=int, default=40, help="探路样本数（0 = 跳过）")
    p_daily.add_argument("--workers", type=int, default=WORKERS)
    p_daily.set_defaults(func=cmd_daily)

    p_analyze = sub.add_parser("analyze", help="覆盖率 / 完整性 / 抽样对比")
    p_analyze.add_argument("--sample", type=int, default=30, help="随机对比只数（≥10）")
    p_analyze.add_argument("--seed", type=int, default=20260924)
    p_analyze.set_defaults(func=cmd_analyze)

    args = parser.parse_args(argv)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
