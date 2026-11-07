"""Round 5 · BaoStock 技术可行性探针（严格 ≤15 次数据请求）。

设计原则
--------
* 只使用 BaoStock **官方 Python API**（`baostock` 包），不抓网页、不绕访问控制。
* 每次数据请求都计时、记录成功/失败/异常，落盘到 `results/`，便于复盘。
* 任何一步若发现接口行为与预期不同 → **记录并停止该分支**，不自行扩大范围。
* 只读本地 SQLite（`mode=ro` + `PRAGMA query_only=1`），**不写入任何生产数据**。

请求预算（数据请求）
--------------------
  1  query_trade_dates          交易日历（验证 2026-09-24）
  2  query_all_stock            2026-09-24 全量证券
  3  query_stock_basic          证券基本信息
  4-13 query_history_k_data_plus  ×10 只（沪3 深3 京2 科创1 创业1）
  14,15 query_history_k_data_plus ×2（同一只重复，验证幂等）
  ---- 合计 15
`bs.login()` / `bs.logout()` 是会话握手，单独计数，不计入数据请求。
"""

from __future__ import annotations

import json
import pathlib
import sqlite3
import time

import baostock as bs

HERE = pathlib.Path(__file__).resolve().parent
RESULTS = HERE / "results"
RESULTS.mkdir(parents=True, exist_ok=True)

DB_PATH = pathlib.Path(r"D:\Users\PC\Desktop\database\investbox.db")
TRADE_DATE = "2026-09-24"

#: 目标样本：沪 3 / 深 3 / 京 2 / 科创板 1 / 创业板 1
SAMPLE = [
    ("600519.SH", "贵州茅台", "sh.600519", "沪主板"),
    ("600000.SH", "浦发银行", "sh.600000", "沪主板"),
    ("601318.SH", "中国平安", "sh.601318", "沪主板"),
    ("688981.SH", "中芯国际", "sh.688981", "科创板"),
    ("000001.SZ", "平安银行", "sz.000001", "深主板"),
    ("000002.SZ", "万科A", "sz.000002", "深主板"),
    ("002594.SZ", "比亚迪", "sz.002594", "深主板"),
    ("300750.SZ", "宁德时代", "sz.300750", "创业板"),
    ("920000.BJ", "北交所样本A", "bj.920000", "北交所"),
    ("920001.BJ", "北交所样本B", "bj.920001", "北交所"),
]

#: 重复请求的目标（取样本中第 1 只）
REPEAT_CODE = "sh.600519"

#: 与 Tushare `query_history_k_data_plus` 会一起请求的字段
K_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,"
    "adjustflag,turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST"
)

REQUESTS: list[dict] = []
SESSION: list[dict] = []


def record(kind: str, label: str, seconds: float, ok: bool, error: str | None, **extra) -> None:
    REQUESTS.append(
        {
            "seq": len(REQUESTS) + 1,
            "kind": kind,
            "label": label,
            "seconds": round(seconds, 3),
            "ok": ok,
            "error": error,
            **extra,
        }
    )


def run_query(label: str, factory) -> dict:
    """执行一次数据请求，计时 + 收集 fields/rows + 错误兜底。"""
    started = time.perf_counter()
    fields: list[str] = []
    rows: list[list[str]] = []
    ok = True
    error: str | None = None
    try:
        rs = factory()
        fields = list(getattr(rs, "fields", []) or [])
        code = str(getattr(rs, "error_code", ""))
        if code != "0":
            ok = False
            error = f"error_code={code} error_msg={getattr(rs, 'error_msg', None)}"
        else:
            while rs.next():
                rows.append(rs.get_row_data())
    except Exception as exc:  # noqa: BLE001 — 探针需要兜住一切
        ok = False
        error = f"{type(exc).__name__}: {exc}"
    elapsed = time.perf_counter() - started
    record("query", label, elapsed, ok, error, fields=fields, rows=len(rows))
    return {"label": label, "ok": ok, "error": error, "fields": fields, "rows": rows,
            "seconds": round(elapsed, 3)}


def dump(name: str, payload) -> None:
    (RESULTS / name).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


# ------------------------------------------------------------------ 本地只读

def local_snapshot() -> dict:
    """只读打开本地 SQLite，取对比所需的行情行与字段名。"""
    if not DB_PATH.exists():
        return {"available": False, "reason": f"not found: {DB_PATH}"}
    con = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = 1")
    quote_cols = [r["name"] for r in con.execute("PRAGMA table_info(daily_quotes)")]
    basic_cols = [r["name"] for r in con.execute("PRAGMA table_info(daily_basic)")]
    out: dict = {"available": True, "db": str(DB_PATH),
                 "daily_quotes_columns": quote_cols,
                 "daily_basic_columns": basic_cols, "quotes": {}, "basic": {}}
    for ts_code, *_ in SAMPLE:
        row = con.execute(
            "SELECT * FROM daily_quotes WHERE ts_code=? AND trade_date=?", (ts_code, TRADE_DATE)
        ).fetchone()
        out["quotes"][ts_code] = dict(row) if row else None
        brow = con.execute(
            "SELECT * FROM daily_basic WHERE ts_code=? AND trade_date=?", (ts_code, TRADE_DATE)
        ).fetchone()
        out["basic"][ts_code] = dict(brow) if brow else None
    out["basic_dates"] = [
        dict(r) for r in con.execute(
            "SELECT trade_date, COUNT(*) n FROM daily_basic GROUP BY trade_date ORDER BY trade_date"
        )
    ]
    con.close()
    return out


# ------------------------------------------------------------------ 各步骤

def step_a_login() -> dict:
    started = time.perf_counter()
    try:
        lg = bs.login()
        elapsed = time.perf_counter() - started
        info = {"error_code": str(lg.error_code), "error_msg": str(lg.error_msg)}
        ok = info["error_code"] == "0"
        SESSION.append({"action": "login#1", "ok": ok, "seconds": round(elapsed, 3), **info})
        return {"ok": ok, "seconds": round(elapsed, 3), **info}
    except Exception as exc:  # noqa: BLE001
        elapsed = time.perf_counter() - started
        SESSION.append({"action": "login#1", "ok": False, "seconds": round(elapsed, 3),
                        "error": f"{type(exc).__name__}: {exc}"})
        return {"ok": False, "seconds": round(elapsed, 3), "error": f"{type(exc).__name__}: {exc}"}


def step_b_trade_cal() -> dict:
    res = run_query(
        "trade_cal 2026-09-01..2026-09-30",
        lambda: bs.query_trade_dates(start_date="2026-09-01", end_date="2026-09-30"),
    )
    rows = res["rows"]
    open_days = [r[0] for r in rows if len(r) > 1 and r[1] == "1"]
    res["summary"] = {
        "returned_rows": len(rows),
        "open_days": len(open_days),
        "target_is_open": TRADE_DATE in open_days,
        "window_first": open_days[0] if open_days else None,
        "window_last": open_days[-1] if open_days else None,
    }
    return res


def step_c_all_stock() -> dict:
    res = run_query(f"all_stock {TRADE_DATE}", lambda: bs.query_all_stock(day=TRADE_DATE))
    rows = res["rows"]
    idx = {name: i for i, name in enumerate(res["fields"])}
    ci, ti, ni = idx.get("code"), idx.get("tradeStatus"), idx.get("code_name")
    prefix = {"sh": 0, "sz": 0, "bj": 0, "other": 0}
    open_flag = {"1": 0, "0": 0, "other": 0}
    bj_codes: list[str] = []
    for r in rows:
        code = r[ci] if ci is not None else ""
        p = code.split(".")[0] if "." in code else "other"
        prefix[p if p in prefix else "other"] += 1
        if p == "bj":
            bj_codes.append(code)
        ts = r[ti] if ti is not None else ""
        open_flag[ts if ts in open_flag else "other"] += 1
    res["summary"] = {"returned_rows": len(rows), "by_prefix": prefix,
                      "trade_status": open_flag, "bj_sample": bj_codes[:15],
                      "bj_count": len(bj_codes), "name_index_ok": ni is not None}
    return res


def step_c2_stock_basic() -> dict:
    res = run_query("stock_basic (all)", lambda: bs.query_stock_basic())
    rows = res["rows"]
    idx = {name: i for i, name in enumerate(res["fields"])}
    types: dict[str, int] = {}
    statuses: dict[str, int] = {}
    bj = 0
    for r in rows:
        t = r[idx["type"]] if "type" in idx else "?"
        s = r[idx["status"]] if "status" in idx else "?"
        types[t] = types.get(t, 0) + 1
        statuses[s] = statuses.get(s, 0) + 1
        if "code" in idx and str(r[idx["code"]]).startswith("bj."):
            bj += 1
    res["summary"] = {"returned_rows": len(rows), "by_type": types,
                      "by_status": statuses, "bj_rows": bj}
    return res


def step_de_kline(sample: list[tuple[str, str, str, str]]) -> dict:
    per_stock = []
    for ts_code, label, bs_code, board in sample:
        res = run_query(
            f"kline {bs_code} {TRADE_DATE}",
            lambda c=bs_code: bs.query_history_k_data_plus(
                c, K_FIELDS,
                start_date=TRADE_DATE, end_date=TRADE_DATE,
                frequency="d", adjustflag="3",
            ),
        )
        per_stock.append({
            "ts_code": ts_code, "name": label, "bs_code": bs_code, "board": board,
            "ok": res["ok"], "error": res["error"], "seconds": res["seconds"],
            "fields": res["fields"], "rows": res["rows"], "row_count": len(res["rows"]),
        })
    return {"per_stock": per_stock}


def step_f_repeat() -> dict:
    runs = []
    for i in (1, 2):
        res = run_query(
            f"kline repeat#{i} {REPEAT_CODE} {TRADE_DATE}",
            lambda: bs.query_history_k_data_plus(
                REPEAT_CODE, K_FIELDS,
                start_date=TRADE_DATE, end_date=TRADE_DATE,
                frequency="d", adjustflag="3",
            ),
        )
        runs.append({"run": i, "ok": res["ok"], "error": res["error"],
                     "seconds": res["seconds"], "rows": res["rows"]})
    identical = (
        len(runs) == 2 and runs[0]["rows"] == runs[1]["rows"] and runs[0]["rows"] != []
    )
    return {"code": REPEAT_CODE, "runs": runs, "identical": identical}


def step_g_compare(klines: dict, local: dict) -> dict:
    """BaoStock vs 本地 Tushare 逐字段对比。"""
    qcols = set(local.get("daily_quotes_columns") or [])
    bcols = set(local.get("daily_basic_columns") or [])
    # Tushare `daily.vol` 单位=手；本地落库列名为 volume；`amount`=千元
    vol_col = "volume" if "volume" in qcols else ("vol" if "vol" in qcols else None)
    amt_col = "amount" if "amount" in qcols else None
    pct_col = "pct_chg" if "pct_chg" in qcols else None
    pre_col = "pre_close" if "pre_close" in qcols else None

    comparisons = []
    for item in klines["per_stock"]:
        ts_code = item["ts_code"]
        row = item["rows"][0] if item["rows"] else None
        bs_vals: dict[str, object] = {}
        if row and item["fields"]:
            for k, v in zip(item["fields"], row):
                bs_vals[k] = v
        loc = (local.get("quotes") or {}).get(ts_code)
        locv = loc or {}
        loc_basic = (local.get("basic") or {}).get(ts_code)

        def fnum(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return None

        pairs: dict[str, dict] = {}
        # 价格类：直接可比
        for bs_key, loc_key in (("open", "open"), ("high", "high"),
                                ("low", "low"), ("close", "close"),
                                ("preclose", pre_col)):
            bsv = fnum(bs_vals.get(bs_key))
            lv = fnum(locv.get(loc_key)) if loc_key else None
            pairs[bs_key] = {"baostock": bsv, "tushare": lv,
                             "tushare_column": loc_key,
                             "delta": None if bsv is None or lv is None else round(bsv - lv, 6)}
        # volume：BaoStock 单位疑为「股」，Tushare 为「手」→ 同时给 ×100 换算
        bsv = fnum(bs_vals.get("volume"))
        lv = fnum(locv.get(vol_col)) if vol_col else None
        pairs["volume"] = {"baostock": bsv, "tushare": lv, "tushare_column": vol_col,
                           "delta": None if bsv is None or lv is None else round(bsv - lv, 6),
                           "ratio_bs_over_ts": (round(bsv / lv, 4) if bsv and lv else None),
                           "baostock_over_100": (round(bsv / 100, 4) if bsv is not None else None),
                           "delta_after_div100": (round(bsv / 100 - lv, 6)
                                                  if bsv is not None and lv is not None else None)}
        # amount：BaoStock 单位疑为「元」，Tushare 为「千元」→ 同时给 ÷1000
        bsa = fnum(bs_vals.get("amount"))
        la = fnum(locv.get(amt_col)) if amt_col else None
        pairs["amount"] = {"baostock": bsa, "tushare": la, "tushare_column": amt_col,
                           "delta": None if bsa is None or la is None else round(bsa - la, 6),
                           "ratio_bs_over_ts": (round(bsa / la, 4) if bsa and la else None),
                           "baostock_div_1000": (round(bsa / 1000, 6) if bsa is not None else None),
                           "delta_after_div1000": (round(bsa / 1000 - la, 6)
                                                   if bsa is not None and la is not None else None)}
        # pctChg
        bsp = fnum(bs_vals.get("pctChg"))
        lp = fnum(locv.get(pct_col)) if pct_col else None
        pairs["pctChg"] = {"baostock": bsp, "tushare": lp, "tushare_column": pct_col,
                           "delta": None if bsp is None or lp is None else round(bsp - lp, 6)}
        # turn vs daily_basic.turnover_rate
        bst = fnum(bs_vals.get("turn"))
        lt = fnum(loc_basic.get("turnover_rate")) if loc_basic and "turnover_rate" in bcols else None
        pairs["turn"] = {"baostock": bst, "tushare": lt, "tushare_column": "turnover_rate",
                         "delta": None if bst is None or lt is None else round(bst - lt, 6),
                         "tushare_trade_date": (loc_basic or {}).get("trade_date")}

        comparisons.append({
            "ts_code": ts_code, "name": item["name"], "board": item["board"],
            "row_count": item["row_count"],
            "baostock_all_fields": item["fields"],
            "baostock_row": row,
            "local_quote": locv, "local_basic": loc_basic,
            "pairs": pairs,
        })
    return {"target_trade_date": TRADE_DATE,
            "local_tushare_columns": {
                "daily_quotes": sorted(qcols), "daily_basic": sorted(bcols),
                "volume_column": vol_col, "amount_column": amt_col,
                "pct_chg_column": pct_col, "pre_close_column": pre_col,
            },
            "comparisons": comparisons}


def step_h_stats() -> dict:
    q = [r for r in REQUESTS if r["kind"] == "query"]
    secs = [r["seconds"] for r in q]
    fails = [r for r in q if not r["ok"]]
    suspicious = [r for r in q if r["seconds"] > 20]
    return {
        "data_requests": len(q),
        "session_calls": len(SESSION),
        "session_detail": SESSION,
        "succeeded": len(q) - len(fails),
        "failed": len(fails),
        "failed_labels": [f["label"] for f in fails],
        "seconds_total": round(sum(secs), 3),
        "seconds_avg": round(sum(secs) / len(secs), 3) if secs else None,
        "seconds_max": max(secs) if secs else None,
        "seconds_min": min(secs) if secs else None,
        "slow_over_20s": [s["label"] for s in suspicious],
        "rate_limited": any("限频" in (r.get("error") or "") or "超限" in (r.get("error") or "")
                            for r in q),
        "disconnected": any(k in (r.get("error") or "").lower()
                            for r in q for k in ("disconnect", "broken pipe", "connection",
                                                 "timed out", "timeout", "reset")),
        "relogin_needed": False,
        "requests": REQUESTS,
    }


def main() -> int:
    print("=" * 78)
    print("Round 5 · BaoStock 技术可行性探针")
    print("=" * 78)

    local = local_snapshot()
    dump("local_snapshot.json", local)
    print(f"[local] db={local.get('available')} "
          f"quotes_cols={len(local.get('daily_quotes_columns') or [])} "
          f"basic_cols={len(local.get('daily_basic_columns') or [])}")

    login = step_a_login()
    print(f"[A] login ok={login['ok']} code={login.get('error_code')} "
          f"msg={login.get('error_msg')} {login['seconds']}s")
    if not login["ok"]:
        dump("login.json", login)
        dump("stats.json", step_h_stats())
        print("!! 登录失败 → 停止后续分支（不扩大实验范围）")
        return 2

    cal = step_b_trade_cal()
    print(f"[B] trade_cal ok={cal['ok']} rows={len(cal['rows'])} "
          f"{cal['seconds']}s target_open={cal.get('summary', {}).get('target_is_open')}")

    allstock = step_c_all_stock()
    s = allstock.get("summary", {})
    print(f"[C1] all_stock ok={allstock['ok']} rows={len(allstock['rows'])} "
          f"prefix={s.get('by_prefix')} bj_count={s.get('bj_count')} {allstock['seconds']}s")

    basic = step_c2_stock_basic()
    bs_sum = basic.get("summary", {})
    print(f"[C2] stock_basic ok={basic['ok']} rows={len(basic['rows'])} "
          f"types={bs_sum.get('by_type')} bj_rows={bs_sum.get('bj_rows')} {basic['seconds']}s")

    klines = step_de_kline(SAMPLE)
    got = sum(1 for x in klines["per_stock"] if x["rows"])
    print(f"[D/E] kline 10 只：有数据 {got}/10")
    for x in klines["per_stock"]:
        print(f"      {x['ts_code']:12s} {x['board']:5s} rows={x['row_count']} "
              f"{x['seconds']}s ok={x['ok']} {x['error'] or ''}")

    repeat = step_f_repeat()
    print(f"[F] repeat identical={repeat['identical']} "
          f"t1={repeat['runs'][0]['seconds']}s t2={repeat['runs'][1]['seconds']}s")

    compare = step_g_compare(klines, local)

    stats = step_h_stats()
    print(f"[H] data_requests={stats['data_requests']} ok={stats['succeeded']} "
          f"failed={stats['failed']} avg={stats['seconds_avg']}s max={stats['seconds_max']}s")

    logout_started = time.perf_counter()
    try:
        bs.logout()
        SESSION.append({"action": "logout", "ok": True,
                        "seconds": round(time.perf_counter() - logout_started, 3)})
    except Exception as exc:  # noqa: BLE001
        SESSION.append({"action": "logout", "ok": False,
                        "seconds": round(time.perf_counter() - logout_started, 3),
                        "error": f"{type(exc).__name__}: {exc}"})

    dump("login.json", login)
    dump("trade_cal.json", cal)
    dump("all_stock.json", allstock)
    dump("stock_basic.json", basic)
    dump("kline_10_stocks.json", klines)
    dump("kline_repeat.json", repeat)
    dump("comparison.json", compare)
    dump("stats.json", step_h_stats())

    print()
    print(f"结果目录: {RESULTS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
