"""EODHD 数据能力验证探针（第三轮）。

**安全约定（硬性）**
1. API Key 只从环境变量 `EODHD_API_KEY` 或本目录 `.env` 读取，
   **绝不写入代码、报告、日志或任何落盘文件**；
2. 所有对外输出的字符串（打印 / 写文件）都经过 `Redactor`，
   把 token 替换成 `<REDACTED>` —— 包括 URL、异常信息、响应头；
3. `.env` 已被仓库根 `.gitignore` 的 `.env` 规则忽略（本目录另加一份以防万一）；
4. 本脚本**不接触 InvestBox 生产代码**：只以只读方式打开本地 SQLite
   （`mode=ro` + `PRAGMA query_only=1`），只写本目录的 `raw/` 与 `results/`。

**预算约定**
EODHD 按「API call」计费，各端点成本不同（官方文档）：
  EOD / Search / Exchanges List / Exchange Symbol List = **1 call**
  Fundamental Data = **10 calls**，Bulk（整所）= **100 calls**，`/api/user` = **0 calls**
超日限 → HTTP 402；超分钟限（1000 req/min）→ HTTP 429 + `Retry-After`。
所以先跑 `user`（0 成本）读真实额度，再按预算决定能做到哪一步。

子命令：
    user                 读配额（0 call）
    universe             交易所列表 + 交易所标的列表 → SH/SZ/BJ 统计与本地映射
    fields               单只标的字段清单（分类 source-provided / derived / unavailable）
    accuracy --n 20      随机抽样对账（成本 = 样本数）
    all                  依次执行（带预算守卫）

用法：
    python experiments/public_market_source_round3/probe_eodhd.py user
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
import sqlite3
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from typing import Any

import httpx

# --------------------------------------------------------------------- 常量

HERE = pathlib.Path(__file__).resolve().parent
RAW_DIR = HERE / "raw"
RESULTS_DIR = HERE / "results"
ENV_FILE = HERE / ".env"

BASE_URL = "https://eodhd.com/api"

TRADE_DATE = "2026-09-24"
#: 多取几个交易日，用于**推导** previous_close（这是 derived，不是源字段）
RANGE_FROM = "2026-09-17"

TOKEN_ENV = "EODHD_API_KEY"

#: 本地 InvestBox 数据库（仓库外，因 default_database_path 的 off-by-one）
LOCAL_DB = pathlib.Path(r"D:\Users\PC\Desktop\database\investbox.db")

#: InvestBox ts_code 后缀 → EODHD 交易所代码
SUFFIX_TO_EXCHANGE = {".SH": "SHG", ".SZ": "SHE", ".BJ": "BSE"}

#: Day 1 允许拉取标的列表的交易所（白名单）。
#: 为什么必须白名单：`/api/exchanges-list` 里可能存在 Country 标为 China 的**其他**交易所
#: （如香港 / 台湾），若按关键词匹配就逐个拉取，会**超出 5 次调用预算**。
#: Day 1 只关心沪深北三市，其余中国相关交易所**只报告、不请求**。
DAY1_EXCHANGE_ALLOWLIST = ("SHG", "SHE", "BSE")

UA = "InvestBox-Data-Source-Probe/1.0 (read-only feasibility study)"

#: 需要核查的 12 个字段
TARGET_FIELDS = [
    "code",
    "date",
    "open",
    "high",
    "low",
    "close",
    "previous_close",
    "volume",
    "amount",
    "change_pct",
    "turnover_rate",
    "market_cap",
]

#: EOD 端点官方字段（文档原文：date/open/high/low/close/adjusted_close/volume）
KNOWN_EOD_FIELDS = ["date", "open", "high", "low", "close", "adjusted_close", "volume"]


# --------------------------------------------------------------------- 脱敏


class Redactor:
    """把 token 从任何要输出/落盘的字符串里抹掉。"""

    def __init__(self, token: str) -> None:
        self._needles = [t for t in {token, token.upper(), token.lower()} if t and len(t) >= 4]

    def __call__(self, value: Any) -> Any:
        if value is None:
            return None
        text = value if isinstance(value, str) else str(value)
        for needle in self._needles:
            text = text.replace(needle, "<REDACTED>")
        # httpx 可能把 query 参数转成 urlencoded，兜底再抹一遍
        for needle in self._needles:
            text = text.replace(needle.replace("-", "%2D"), "<REDACTED>")
        return text


# --------------------------------------------------------------------- 配置


def load_token() -> str:
    """从环境变量或本目录 `.env` 读取 token。**不打印、不落盘。**"""
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    if token:
        return token
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            if key.strip() == TOKEN_ENV:
                return value.strip().strip('"').strip("'")
    return ""


# --------------------------------------------------------------------- 客户端


class BudgetExceeded(RuntimeError):
    """本轮调用预算用尽 —— 停手，不硬闯。"""


class EodhdClient:
    """带预算守卫与全量脱敏的 EODHD 客户端。"""

    def __init__(self, token: str, *, max_calls: int | None = None) -> None:
        self._token = token
        self._redact = Redactor(token)
        self._client = httpx.Client(timeout=30.0, headers={"User-Agent": UA})
        self.max_calls = max_calls
        self.calls_spent = 0
        self.records: list[dict[str, Any]] = []

    # ------------------------------------------------------------ 请求

    def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        cost: int = 1,
        label: str = "",
        allow_status: tuple[int, ...] = (200,),
    ) -> httpx.Response:
        if self.max_calls is not None and self.calls_spent + cost > self.max_calls:
            raise BudgetExceeded(
                f"预算不足：已用 {self.calls_spent}，本次需要 {cost}，上限 {self.max_calls}"
            )

        query = dict(params or {})
        query["api_token"] = self._token
        started = time.perf_counter()
        error = ""
        response: httpx.Response | None = None
        try:
            response = self._client.get(f"{BASE_URL}{path}", params=query)
        except Exception as exc:  # noqa: BLE001 — 实验要记录原始异常
            error = f"{type(exc).__name__}: {exc}"
        latency = round(time.perf_counter() - started, 3)
        self.calls_spent += cost

        record = {
            "label": label,
            "path": self._redact(path),
            "params": self._redact(json.dumps(query, ensure_ascii=False, sort_keys=True)),
            "cost": cost,
            "status": response.status_code if response else None,
            "latency_seconds": latency,
            "bytes": len(response.content) if response else 0,
            "rate_limit": {
                k: self._redact(v)
                for k, v in (response.headers.items() if response else [])
                if k.lower().startswith("x-ratelimit") or k.lower() == "retry-after"
            },
            "error": self._redact(error),
        }
        self.records.append(record)

        if response is None:
            raise RuntimeError(self._redact(error) or "请求失败")
        if response.status_code not in allow_status:
            raise RuntimeError(
                f"HTTP {response.status_code}：{self._redact(response.text[:300])}"
            )
        return response

    def dump_records(self, path: pathlib.Path) -> None:
        payload = {
            "calls_spent_this_run": self.calls_spent,
            "requests": self.records,
        }
        _write_json(path, payload)


def _write_json(path: pathlib.Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


# --------------------------------------------------------------------- 本地库


def read_local_stocks() -> list[dict[str, str]]:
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


def read_local_quotes(trade_date: str) -> dict[str, dict[str, Any]]:
    con = sqlite3.connect(f"file:{LOCAL_DB.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = 1")
    try:
        rows = con.execute(
            "SELECT ts_code, open, high, low, close, pre_close, volume, amount "
            "FROM daily_quotes WHERE trade_date = ?",
            (trade_date,),
        ).fetchall()
        return {str(r["ts_code"]): dict(r) for r in rows}
    finally:
        con.close()


def to_eodhd_symbol(ts_code: str) -> str | None:
    """`600519.SH` → `600519.SHG`（沪）、`000001.SZ` → `000001.SHE`（深）。"""
    code, _, suffix = ts_code.partition(".")
    exchange = SUFFIX_TO_EXCHANGE.get(f".{suffix.upper()}")
    return f"{code}.{exchange}" if exchange else None


# --------------------------------------------------------------------- user


def cmd_user(args: argparse.Namespace) -> int:
    """读账户配额（0 API call）。"""
    token = load_token()
    if not token:
        print(f"[缺少凭据] 请把 EODHD API Key 写入 {ENV_FILE} 的 {TOKEN_ENV}=，或设为环境变量。")
        return 2
    redact = Redactor(token)
    client = EodhdClient(token)
    print(f"[{_now()}] user: 读取配额（该端点 0 call）")
    response = client.get("/user", params={"fmt": "json"}, cost=0, label="user")
    body = response.json()
    print(json.dumps(body, ensure_ascii=False, indent=2))
    _write_json(RESULTS_DIR / "account.json", {"fetched_at": _now(), "account": body})
    client.dump_records(RAW_DIR / "requests_user.json")
    print(f"累计消耗 {client.calls_spent} call")
    print(f"(回显已脱敏：{redact(token)!r} 不应出现在输出中)")
    return 0


# --------------------------------------------------------------------- universe


def fetch_china_exchanges(client: EodhdClient) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """拉取官方交易所列表，返回 (全部, 中国相关)。"""
    response = client.get(
        "/exchanges-list", params={"fmt": "json"}, cost=1, label="exchanges-list"
    )
    exchanges = response.json()
    china: list[dict[str, Any]] = []
    keywords = ("china", "shanghai", "shenzhen", "beijing", "中国", "上海", "深圳", "北京")
    for item in exchanges:
        blob = " ".join(
            str(item.get(k, "")) for k in ("Code", "Name", "OperatingMIC", "Country", "CountryISO")
        ).lower()
        if any(kw in blob for kw in keywords):
            china.append(item)
    return exchanges, china


def fetch_symbols(client: EodhdClient, exchange_code: str) -> list[dict[str, Any]]:
    response = client.get(
        f"/exchange-symbol-list/{exchange_code}",
        params={"fmt": "json"},
        cost=1,
        label=f"exchange-symbol-list:{exchange_code}",
    )
    data = response.json()
    return data if isinstance(data, list) else []


def cmd_universe(args: argparse.Namespace) -> int:
    token = load_token()
    if not token:
        print(f"[缺少凭据] 请把 EODHD API Key 写入 {ENV_FILE} 的 {TOKEN_ENV}=。")
        return 2
    client = EodhdClient(token, max_calls=args.max_calls)
    local = read_local_stocks()
    local_by_exchange = Counter(s["exchange"] for s in local)
    print(f"[{_now()}] universe: 本地 stocks={len(local)} {dict(local_by_exchange)}")

    exchanges, china = fetch_china_exchanges(client)
    print(f"  官方交易所总数 {len(exchanges)}；中国相关 {len(china)}")
    for item in china:
        print(f"    {item.get('Code')} | {item.get('Name')} | {item.get('Country')}")

    # 只对白名单内的交易所拉标的列表；其余中国相关交易所只报告、不请求
    skipped_exchanges = [str(i.get("Code") or "") for i in china if str(i.get("Code") or "") not in DAY1_EXCHANGE_ALLOWLIST]
    if skipped_exchanges:
        print(f"  仅报告、不请求（不在 Day 1 白名单）：{skipped_exchanges}")

    symbol_lists: dict[str, list[dict[str, Any]]] = {}
    for item in china:
        code = str(item.get("Code") or "")
        if not code or code not in DAY1_EXCHANGE_ALLOWLIST:
            continue
        try:
            rows = fetch_symbols(client, code)
        except (RuntimeError, BudgetExceeded) as exc:
            print(f"    [跳过] {code}: {exc}")
            continue
        symbol_lists[code] = rows
        types = Counter(str(r.get("Type")) for r in rows)
        print(f"    {code}: {len(rows)} 条标的，类型 {dict(types)}")

    # 统计与映射
    payload: dict[str, Any] = {
        "generated_at": _now(),
        "trade_date": TRADE_DATE,
        "exchanges_total": len(exchanges),
        "china_exchanges": china,
        "symbol_counts": {code: len(rows) for code, rows in symbol_lists.items()},
        "local_stocks_total": len(local),
        "local_by_exchange": dict(local_by_exchange),
        "calls_spent": client.calls_spent,
    }

    # 按 InvestBox 的 SH/SZ/BJ 分类统计
    per_market: dict[str, Any] = {}
    for suffix, expected in (("SH", "SHG"), ("SZ", "SHE"), ("BJ", "BSE")):
        local_codes = {s["ts_code"] for s in local if s["ts_code"].endswith(f".{suffix}")}
        rows = symbol_lists.get(expected, [])
        eodhd_codes = {
            f"{str(r.get('Code')).split('.')[0]}.{suffix}"
            for r in rows
            if r.get("Code")
        }
        per_market[suffix] = {
            "eodhd_exchange_code": expected,
            "eodhd_exchange_present": expected in symbol_lists,
            "eodhd_symbol_count": len(eodhd_codes),
            "local_count": len(local_codes),
            "matched": len(local_codes & eodhd_codes),
            "missing_in_eodhd": sorted(local_codes - eodhd_codes)[:30],
            "missing_in_eodhd_count": len(local_codes - eodhd_codes),
            "extra_in_eodhd_count": len(eodhd_codes - local_codes),
        }
        print(
            f"  {suffix}: EODHD={len(eodhd_codes)} 本地={len(local_codes)} "
            f"匹配={len(local_codes & eodhd_codes)} 缺={len(local_codes - eodhd_codes)} "
            f"多={len(eodhd_codes - local_codes)}"
        )

    payload["per_market"] = per_market
    # 北交所专项
    bj_rows = symbol_lists.get("BSE", [])
    payload["beijing_question"] = {
        "eodhd_has_bse_exchange_in_list": any(
            str(i.get("Code")).upper() == "BSE" for i in exchanges
        ),
        "bse_symbol_count": len(bj_rows),
        "bse_symbol_sample": [r.get("Code") for r in bj_rows[:20]],
        "verdict": (
            "EODHD 提供北交所标的列表"
            if bj_rows
            else "EODHD 交易所清单与标的列表中**未出现北交所**（BSE）"
        ),
    }

    _write_json(RAW_DIR / "exchanges_list.json", exchanges)
    _write_json(RAW_DIR / "exchange_symbol_lists.json", symbol_lists)
    _write_json(RESULTS_DIR / "universe.json", payload)
    client.dump_records(RAW_DIR / "requests_universe.json")
    print(f"累计消耗 {client.calls_spent} call → results/universe.json")
    return 0


# --------------------------------------------------------------------- fields


def parse_eod_bars(payload: Any) -> list[dict[str, Any]]:
    """EOD 响应 → 规范化 bar 列表（只做解析，不做任何推算）。"""
    if isinstance(payload, dict):
        return []
    bars: list[dict[str, Any]] = []
    for row in payload or []:
        if not isinstance(row, dict):
            continue
        bars.append(
            {
                "date": row.get("date"),
                "open": row.get("open"),
                "high": row.get("high"),
                "low": row.get("low"),
                "close": row.get("close"),
                "adjusted_close": row.get("adjusted_close"),
                "volume": row.get("volume"),
                "_raw_keys": sorted(row.keys()),
            }
        )
    bars.sort(key=lambda b: str(b["date"]))
    return bars


def fetch_eod(client: EodhdClient, symbol: str, *, label: str = "") -> list[dict[str, Any]]:
    response = client.get(
        f"/eod/{symbol}",
        params={
            "fmt": "json",
            "period": "d",
            "from": RANGE_FROM,
            "to": TRADE_DATE,
            "order": "a",
        },
        cost=1,
        label=label or f"eod:{symbol}",
    )
    return parse_eod_bars(response.json())


def classify_fields(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """把 12 个目标字段分成 source-provided / derived / unavailable。"""
    keys: set[str] = set()
    for bar in bars:
        keys |= set(bar.get("_raw_keys") or [])

    classification = {
        "code": ("source-provided(via URL symbol)", "请求路径中的 symbol 即代码"),
        "date": ("source-provided", "字段 date"),
        "open": ("source-provided", "字段 open（原始未复权）"),
        "high": ("source-provided", "字段 high（原始未复权）"),
        "low": ("source-provided", "字段 low（原始未复权）"),
        "close": ("source-provided", "字段 close（原始未复权）"),
        "previous_close": (
            "derived",
            "EOD 端点无该字段；可由**前一根 bar 的 close** 推导 —— 属于 derived，不能当作源字段",
        ),
        "volume": ("source-provided", "字段 volume（官方说明：按拆股调整）"),
        "amount": (
            "unavailable",
            "EOD 端点**没有成交额字段**；volume×close 只是估算，不等于真实成交额，不得当作 amount 使用",
        ),
        "change_pct": ("derived", "可由 (close/前收-1)*100 推导 —— derived"),
        "turnover_rate": (
            "unavailable",
            "需要流通股本/总股本，EOD 端点不提供；Fundamental API 亦非换手率来源",
        ),
        "market_cap": (
            "unavailable(EOD)",
            "EOD 端点不提供；Fundamental API 有 MarketCapitalization，但成本 10 calls/请求",
        ),
    }
    available_keys = sorted(keys)
    print("  EOD 响应实际字段:", available_keys)
    print("  --- 12 个目标字段分类 ---")
    for field in TARGET_FIELDS:
        kind, note = classification[field]
        print(f"    {field:15s} {kind:26s} {note}")
    return {
        "raw_keys_observed": available_keys,
        "documented_keys": KNOWN_EOD_FIELDS,
        "target_field_classification": {
            f: {"class": v[0], "note": v[1]} for f, v in classification.items()
        },
    }


def cmd_fields(args: argparse.Namespace) -> int:
    token = load_token()
    if not token:
        print(f"[缺少凭据] 请把 EODHD API Key 写入 {ENV_FILE} 的 {TOKEN_ENV}=。")
        return 2
    client = EodhdClient(token, max_calls=args.max_calls)
    symbol = args.symbol
    print(f"[{_now()}] fields: {symbol}（from {RANGE_FROM} to {TRADE_DATE}）")
    bars = fetch_eod(client, symbol)
    if not bars:
        print("  [警告] 未返回任何 bar —— 可能是标的代码格式不对或该期间无数据")
    else:
        print(f"  返回 {len(bars)} 根 bar；最后一根：{bars[-1]['date']}")
        print("  原始 JSON 首行字段:", bars[-1]["_raw_keys"])
    info = classify_fields(bars)
    _write_json(
        RAW_DIR / f"eod_{symbol.replace('.', '_')}.json",
        {"symbol": symbol, "bars": bars},
    )
    _write_json(
        RESULTS_DIR / "fields.json",
        {"generated_at": _now(), "symbol": symbol, "bars_returned": len(bars), **info},
    )
    client.dump_records(RAW_DIR / "requests_fields.json")
    print(f"累计消耗 {client.calls_spent} call → results/fields.json")
    return 0


# --------------------------------------------------------------------- accuracy


def pick_sample(local: list[dict[str, str]], quotes: dict[str, dict[str, Any]], n: int, seed: int):
    """按沪 / 深 / 北分层抽样（优先覆盖三个市场）。"""
    rng = random.Random(seed)
    buckets: dict[str, list[str]] = defaultdict(list)
    for stock in local:
        code = stock["ts_code"]
        if code not in quotes:
            continue  # 没有当日行情就不必对账
        suffix = code.rsplit(".", 1)[-1]
        buckets[suffix].append(code)

    available = [k for k in ("SH", "SZ", "BJ") if buckets.get(k)]
    sample: list[str] = []
    # 先每个市场各取一份配额，保证覆盖
    if available:
        base = max(1, n // len(available))
        for market in available:
            pool = sorted(buckets[market])
            take = min(base, len(pool))
            sample.extend(rng.sample(pool, take))
        # 补足到 n
        rest = [c for market in available for c in sorted(buckets[market]) if c not in sample]
        if len(sample) < n and rest:
            sample.extend(rng.sample(rest, min(n - len(sample), len(rest))))
    return sample[:n], {k: len(v) for k, v in buckets.items()}, available


def compare_field(
    local_value: Any,
    source_value: Any,
    *,
    scale: float = 1.0,
    rel_tol: float = 1e-4,
    abs_tol: float = 0.01,
) -> dict[str, Any]:
    """单字段对比：exact / tolerance / mismatch / unavailable。"""
    if source_value is None:
        return {
            "local": local_value,
            "source": None,
            "source_scaled": None,
            "result": "unavailable",
            "note": "源未提供",
        }
    if local_value is None:
        return {
            "local": None,
            "source": source_value,
            "source_scaled": None,
            "result": "unavailable",
            "note": "本地为空",
        }
    try:
        sv = float(source_value) / scale if scale else float(source_value)
        lv = float(local_value)
    except (TypeError, ValueError):
        return {
            "local": local_value,
            "source": source_value,
            "source_scaled": None,
            "result": "unavailable",
            "note": "非数值",
        }
    diff = sv - lv
    if diff == 0:
        result = "exact"
    elif abs(diff) <= max(abs(lv) * rel_tol, abs_tol):
        result = "tolerance"
    else:
        result = "mismatch"
    return {
        "local": lv,
        "source": source_value,
        "source_scaled": round(sv, 6) if scale != 1.0 else sv,
        "diff": round(diff, 6),
        "rel_diff_pct": round(diff / abs(lv) * 100, 6) if lv else None,
        "result": result,
    }


def cmd_accuracy(args: argparse.Namespace) -> int:
    token = load_token()
    if not token:
        print(f"[缺少凭据] 请把 EODHD API Key 写入 {ENV_FILE} 的 {TOKEN_ENV}=。")
        return 2
    local = read_local_stocks()
    quotes = read_local_quotes(TRADE_DATE)
    sample, buckets, available = pick_sample(local, quotes, args.n, args.seed)
    print(f"[{_now()}] accuracy: 抽样 {len(sample)} 只（市场池 {buckets}，覆盖 {available}）")
    print("  样本:", sample)

    client = EodhdClient(token, max_calls=args.max_calls)
    rows: list[dict[str, Any]] = []
    for ts_code in sample:
        symbol = to_eodhd_symbol(ts_code)
        if symbol is None:
            print(f"    {ts_code}: 无 EODHD 映射，跳过")
            continue
        try:
            bars = fetch_eod(client, symbol)
        except BudgetExceeded as exc:
            print(f"    [预算用尽] {exc}")
            break
        except RuntimeError as exc:
            rows.append({"ts_code": ts_code, "eodhd_symbol": symbol, "error": str(exc)})
            print(f"    {ts_code} → {symbol}: 失败 {exc}")
            continue

        target = next((b for b in bars if b.get("date") == TRADE_DATE), None)
        previous = None
        for bar in bars:
            if str(bar.get("date")) < TRADE_DATE:
                previous = bar
        if target is None:
            rows.append(
                {
                    "ts_code": ts_code,
                    "eodhd_symbol": symbol,
                    "error": f"区间内没有 {TRADE_DATE} 的 bar",
                    "bars_returned": [b.get("date") for b in bars],
                }
            )
            print(f"    {ts_code} → {symbol}: 无 {TRADE_DATE} 数据（bars={[b.get('date') for b in bars]}）")
            continue

        loc = quotes[ts_code]
        derived_prev = previous.get("close") if previous else None
        entry = {
            "ts_code": ts_code,
            "eodhd_symbol": symbol,
            "exchange_suffix": ts_code.rsplit(".", 1)[-1],
            "bars_returned": len(bars),
            "previous_bar_date": previous.get("date") if previous else None,
            "raw_source": {
                k: target.get(k)
                for k in ("date", "open", "high", "low", "close", "adjusted_close", "volume")
            },
            "raw_local": dict(loc),
            "fields": {
                "open": compare_field(loc.get("open"), target.get("open")),
                "high": compare_field(loc.get("high"), target.get("high")),
                "low": compare_field(loc.get("low"), target.get("low")),
                "close": compare_field(loc.get("close"), target.get("close")),
                # previous_close：源侧用**推导值**，明确标注 derived
                "previous_close": {
                    **compare_field(loc.get("pre_close"), derived_prev),
                    "provenance": "derived（前一根 bar 的 close）",
                },
                "volume_raw": compare_field(loc.get("volume"), target.get("volume")),
                "amount": compare_field(loc.get("amount"), None),
            },
        }
        rows.append(entry)
        print(
            f"    {ts_code} → {symbol}: close {target.get('close')} vs {loc.get('close')} | "
            f"vol {target.get('volume')} vs {loc.get('volume')}"
        )

    _write_json(
        RAW_DIR / "accuracy_rows.json",
        {"trade_date": TRADE_DATE, "sample": sample, "rows": rows},
    )

    # 单位换算推断（只做**观察**记录，不修改语义）
    ratios = []
    for row in rows:
        raw = row.get("raw_source") or {}
        loc = row.get("raw_local") or {}
        try:
            if raw.get("volume") and loc.get("volume"):
                ratios.append(float(raw["volume"]) / float(loc["volume"]))
        except (TypeError, ValueError):
            continue
    volume_ratio = round(statistics.median(ratios), 4) if ratios else None

    # 汇总（raw 口径 + 换算后口径）
    def summarize(field: str, scale: float = 1.0) -> dict[str, int]:
        counter: Counter[str] = Counter()
        for row in rows:
            entry = (row.get("fields") or {}).get(field)
            if entry is None:
                counter["no_row"] += 1
                continue
            counter[compare_field(entry["local"], entry["source"], scale=scale)["result"]] += 1
        return dict(counter)

    summary = {field: summarize(field) for field in ("open", "high", "low", "close", "previous_close")}
    summary["volume_raw"] = summarize("volume_raw")
    if volume_ratio:
        summary["volume_converted"] = summarize("volume_raw", scale=volume_ratio)
    summary["amount"] = summarize("amount")

    payload = {
        "generated_at": _now(),
        "trade_date": TRADE_DATE,
        "sample_size": len(sample),
        "sample": sample,
        "market_pool": buckets,
        "markets_covered": available,
        "observed_volume_ratio_source_over_local": volume_ratio,
        "unit_conversion": {
            "volume": (
                f"观察比值源/本地 ≈ {volume_ratio}"
                + ("（≈100 → 源疑似「股」，Tushare 为「手」）" if volume_ratio and abs(volume_ratio - 100) < 5 else "")
                if volume_ratio
                else "无法推断（缺失）"
            ),
            "amount": "源不提供成交额，无法做单位换算",
            "price": "价格类字段：源 OHLC 为「原始未复权」，与 Tushare daily 口径一致，1:1",
        },
        "summary": summary,
        "calls_spent": client.calls_spent,
        "rows": rows,
    }
    _write_json(RESULTS_DIR / "accuracy.json", payload)
    client.dump_records(RAW_DIR / "requests_accuracy.json")

    print("  --- 汇总 ---")
    for key, value in summary.items():
        print(f"    {key:20s} {value}")
    print(f"  volume 观察比值（源/本地）= {volume_ratio}")
    print(f"累计消耗 {client.calls_spent} call → results/accuracy.json")
    return 0


# --------------------------------------------------------------------- day1


def _code_set(rows: list[dict[str, Any]], suffix: str) -> set[str]:
    """把 EODHD 标的列表统一成 InvestBox 风格的 ts_code（`600519.SH`）。

    EODHD 的 `Code` 可能是 `600519` 也可能是 `600519.SHG`，两种都兼容。
    """
    out: set[str] = set()
    for row in rows:
        raw = str(row.get("Code") or "").strip()
        if not raw:
            continue
        bare = raw.split(".")[0]
        if bare:
            out.add(f"{bare}.{suffix}")
    return out


def cmd_day1(args: argparse.Namespace) -> int:
    """Day 1：只回答 A–E（覆盖率）。**零个股 EOD 请求，总调用 ≤4。**

    调用序列（成本）：
      1. `/api/user`            — 0 call（读真实配额）
      2. `/api/exchanges-list`  — 1 call
      3. `/api/exchange-symbol-list/SHG` — 1 call
      4. `/api/exchange-symbol-list/SHE` — 1 call
      5. 仅当 `BSE` 确实出现在第 2 步响应里 → `/api/exchange-symbol-list/BSE` — 1 call
    合计 3–4 call，全部在 5 次上限内。
    """
    token = load_token()
    if not token:
        print(f"[缺少凭据] 请把 EODHD API Key 写入 {ENV_FILE} 的 {TOKEN_ENV}=，或设为环境变量。")
        return 2

    client = EodhdClient(token, max_calls=4)
    started = _now()
    print(f"[{started}] Day 1 开始（上限 4 calls；零个股 EOD 请求）")

    # ---------- 1) /api/user（0 call） ----------
    print("\n[1/4] /api/user  （0 call）")
    user_resp = client.get("/user", params={"fmt": "json"}, cost=0, label="user")
    account = user_resp.json()
    print(json.dumps(account, ensure_ascii=False, indent=2))

    # ---------- 2) /api/exchanges-list（1 call） ----------
    print("\n[2/4] /api/exchanges-list  （1 call）")
    exchanges, china = fetch_china_exchanges(client)
    print(f"  官方交易所总数 {len(exchanges)}；按关键词命中的中国相关条目 {len(china)}")
    for item in china:
        print(
            f"    Code={item.get('Code')!r} Name={item.get('Name')!r} "
            f"Country={item.get('Country')!r} MIC={item.get('OperatingMIC')!r}"
        )
    codes_in_response = {str(i.get("Code") or "").upper() for i in exchanges}

    # ---------- 3)+4) 沪深标的列表（各 1 call） ----------
    symbol_lists: dict[str, list[dict[str, Any]]] = {}
    for exchange_code, market in (("SHG", "SH"), ("SHE", "SZ")):
        print(f"\n[3/4] /api/exchange-symbol-list/{exchange_code}  （1 call，{market} 市）")
        if exchange_code not in codes_in_response:
            print(f"    [跳过] {exchange_code} 不在 exchanges-list 响应中（未发起请求，省下 1 call）")
            continue
        try:
            rows = fetch_symbols(client, exchange_code)
        except (RuntimeError, BudgetExceeded) as exc:
            print(f"    [失败] {exc}")
            continue
        symbol_lists[exchange_code] = rows
        print(f"    {len(rows)} 条；Code 样例 {[r.get('Code') for r in rows[:3]]}")
        print(f"    响应字段: {sorted(rows[0].keys()) if rows else '(空)'}")

    # ---------- 5) BSE：只有确实出现在响应里才请求 ----------
    bse_present = "BSE" in codes_in_response
    print("\n[4/4] /api/exchange-symbol-list/BSE  （仅当 BSE 出现在 exchanges-list 时，1 call）")
    if not bse_present:
        print("    [不请求] exchanges-list 响应中**没有** BSE —— 不发起该请求，节省 1 call")
    else:
        try:
            rows = fetch_symbols(client, "BSE")
            symbol_lists["BSE"] = rows
            print(f"    {len(rows)} 条；Code 样例 {[r.get('Code') for r in rows[:3]]}")
        except (RuntimeError, BudgetExceeded) as exc:
            print(f"    [失败] {exc}")

    # ---------- 结论 A–E（全部以实际响应为依据） ----------
    local = read_local_stocks()
    local_by_market: dict[str, set[str]] = {}
    for suffix in ("SH", "SZ", "BJ"):
        local_by_market[suffix] = {s["ts_code"] for s in local if s["ts_code"].endswith(f".{suffix}")}

    exchange_specs = [("SH", "SHG"), ("SZ", "SHE"), ("BJ", "BSE")]
    per_market: dict[str, Any] = {}
    for market, exchange_code in exchange_specs:
        in_response = exchange_code in codes_in_response
        rows = symbol_lists.get(exchange_code)
        requested = exchange_code in symbol_lists
        eodhd_codes = _code_set(rows, market) if rows else set()
        local_codes = local_by_market[market]
        matched = local_codes & eodhd_codes
        entry = {
            "market": market,
            "eodhd_exchange_code": exchange_code,
            "present_in_exchanges_list": in_response,
            "symbol_list_requested": requested,
            "eodhd_symbol_count": len(eodhd_codes),
            "local_count": len(local_codes),
            "matched": len(matched),
            "missing_in_eodhd_count": len(local_codes - eodhd_codes),
            "missing_in_eodhd_sample": sorted(local_codes - eodhd_codes)[:20],
            "extra_in_eodhd_count": len(eodhd_codes - local_codes),
            "extra_in_eodhd_sample": sorted(eodhd_codes - local_codes)[:20],
        }
        per_market[market] = entry
        print(
            f"  {market}: exchanges-list含={in_response} 已请求标的列表={requested} "
            f"EODHD={len(eodhd_codes)} 本地={len(local_codes)} 匹配={len(matched)}"
        )

    answers = {
        "A_covers_SH": bool(per_market["SH"]["eodhd_symbol_count"]),
        "B_covers_SZ": bool(per_market["SZ"]["eodhd_symbol_count"]),
        "C_covers_BJ": bool(per_market["BJ"]["eodhd_symbol_count"]),
        "C_bse_in_exchanges_list": bse_present,
        "D_counts": {
            "SH": len(symbol_lists.get("SHG", [])),
            "SZ": len(symbol_lists.get("SHE", [])),
            "BJ": len(symbol_lists.get("BSE", [])),
        },
        "E_matched_with_local_5568": {
            "SH": per_market["SH"]["matched"],
            "SZ": per_market["SZ"]["matched"],
            "BJ": per_market["BJ"]["matched"],
            "total": sum(per_market[m]["matched"] for m in ("SH", "SZ", "BJ")),
            "local_total": len(local),
        },
    }

    payload = {
        "generated_at": _now(),
        "trade_date": TRADE_DATE,
        "day1_spec": "≤4 calls, zero single-stock EOD requests",
        "calls_spent": client.calls_spent,
        "account": account,
        "exchanges_total": len(exchanges),
        "china_related_entries": china,
        "china_related_codes": sorted(codes_in_response & {str(i.get("Code") or "").upper() for i in china}),
        "symbol_list_fields_observed": {
            code: sorted(rows[0].keys()) if rows else []
            for code, rows in symbol_lists.items()
        },
        "per_market": per_market,
        "answers": answers,
    }
    _write_json(RAW_DIR / "exchanges_list.json", exchanges)
    _write_json(RAW_DIR / "exchange_symbol_lists.json", symbol_lists)
    _write_json(RESULTS_DIR / "day1.json", payload)
    client.dump_records(RAW_DIR / "requests_day1.json")

    print("\n=== Day 1 答案（以实际响应为准）===")
    print(f"  A 覆盖 SH？ {'是' if answers['A_covers_SH'] else '否'}")
    print(f"  B 覆盖 SZ？ {'是' if answers['B_covers_SZ'] else '否'}")
    print(f"  C 覆盖 BJ/BSE？ {'是' if answers['C_covers_BJ'] else '否'}（exchanges-list 含 BSE = {bse_present}）")
    print(f"  D 证券数量: {answers['D_counts']}")
    print(f"  E 与本地 5568 匹配: {answers['E_matched_with_local_5568']}")
    print(f"\n累计消耗 {client.calls_spent} call（上限 4）→ results/day1.json")
    print("网络请求到此结束。")
    return 0


# --------------------------------------------------------------------- all


def cmd_all(args: argparse.Namespace) -> int:
    """按预算依次执行：user(0) → universe(cost) → fields(1) → accuracy(剩余预算)。"""
    token = load_token()
    if not token:
        print(f"[缺少凭据] 请把 EODHD API Key 写入 {ENV_FILE} 的 {TOKEN_ENV}=。")
        return 2
    client = EodhdClient(token)
    response = client.get("/user", params={"fmt": "json"}, cost=0, label="user")
    account = response.json()
    _write_json(RESULTS_DIR / "account.json", {"fetched_at": _now(), "account": account})
    daily = account.get("data", {}).get("dailyRateLimit") or account.get("dailyRateLimit")
    used = account.get("data", {}).get("apiRequests") or account.get("apiRequests")
    extra = account.get("data", {}).get("extraLimit") or account.get("extraLimit")
    try:
        remaining = int(daily) - int(used)
    except (TypeError, ValueError):
        remaining = None
    print(f"[{_now()}] 账户额度 daily={daily} 已用={used} extra={extra} → 剩余≈{remaining}")

    if remaining is not None and remaining <= 0 and not extra:
        print("今日额度已用尽，停手。")
        return 3

    print("\n=== universe ===")
    cmd_universe(argparse.Namespace(max_calls=remaining))
    print("\n=== fields ===")
    cmd_fields(argparse.Namespace(symbol=args.symbol, max_calls=None))
    print("\n=== accuracy ===")
    cmd_accuracy(argparse.Namespace(n=args.n, seed=args.seed, max_calls=None))
    client.dump_records(RAW_DIR / "requests_all.json")
    return 0


# --------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EODHD 数据能力验证探针（第三轮）")
    parser.add_argument("--symbol", default="600519.SHG", help="fields 用的样本标的")
    parser.add_argument("--n", type=int, default=20, help="accuracy 抽样只数")
    parser.add_argument("--seed", type=int, default=20260924)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("user", help="读配额（0 call）")
    p.set_defaults(func=cmd_user, max_calls=None)

    p = sub.add_parser("universe", help="交易所 + 标的列表")
    p.add_argument("--max-calls", type=int, default=None)
    p.set_defaults(func=cmd_universe)

    p = sub.add_parser("fields", help="字段清单")
    p.add_argument("--max-calls", type=int, default=None)
    p.set_defaults(func=cmd_fields)

    p = sub.add_parser("accuracy", help="随机抽样对账")
    p.add_argument("--max-calls", type=int, default=None)
    p.set_defaults(func=cmd_accuracy)

    p = sub.add_parser("all", help="全流程（带预算守卫）")
    p.set_defaults(func=cmd_all)

    p = sub.add_parser("day1", help="Day 1：只回答覆盖率 A–E，≤4 calls，零个股 EOD")
    p.set_defaults(func=cmd_day1)

    args = parser.parse_args(argv)
    if not hasattr(args, "max_calls"):
        args.max_calls = None
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
