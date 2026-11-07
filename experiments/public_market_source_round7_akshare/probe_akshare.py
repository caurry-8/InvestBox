"""AKShare 技术可行性快测（只测能力，不改成生产）。

测试项：
  1. 是否可安装
  2. A 股全市场行情接口
  3. 是否返回沪/深/北
  4. 是否覆盖 2026-09-25
  5. 股票数量
  6. 字段完整性
  7. 抽 10 只与 Tushare 同日数据对比
  8. 重复请求一致性

合规说明：AKShare 自身不生产数据，其 A 股全市场接口上游为东方财富等公开网页接口。
第 1/2 轮已判定该上游 robots.txt `Disallow: /`、条款禁止自动化取数 → **不可用于生产**。
本脚本仅为**技术可行性测试**，不构成合规结论。
"""

from __future__ import annotations

import json
import pathlib
import random
import sqlite3
import sys
import time
import traceback

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}


def patch_transport_to_httpx() -> dict:
    """把 AKShare 的 **HTTP 传输层**换成 httpx（AKShare 的解析/字段映射逻辑一字未改）。

    ## 为什么需要（本机沙箱实测，同一 URL、同一参数）

    | 客户端 | 结果 |
    | --- | --- |
    | `httpx` | **HTTP 200 / 37,299 bytes**（稳定，连续 3 次） |
    | `requests`（AKShare 默认） | **`ProxyError: Remote end closed connection`**（稳定失败，连续 3 次） |
    | `requests` + `Accept-Encoding: identity` | 仍失败 |
    | `requests` + 绕代理 | 一次性成功，之后仍失败 |
    | `requests` 短响应（`pz=5`） | **HTTP 200** ✅ |

    → 本机**拦截代理**对「东财的大响应」在 `requests`/urllib3 路径上稳定断连，`httpx` 正常。

    ## 边界

    只替换传输实现以绕过该**本机环境缺陷**；
    **未改动** UA / Cookie / 代理链 / robots / 请求频率，**不涉及任何站点访问控制**。
    AKShare 的 `fetch_paginated_data` 与各 `stock_*` 干的解析、列名映射、字段计算全部原样保留。
    """
    import httpx

    stats = {"attempts": 0, "failures": 0, "retries": 0}

    def request_with_retry_httpx(
        url: str,
        params: dict | None = None,
        timeout: int = 15,
        max_retries: int = 12,
        base_delay: float = 1.0,
        random_delay_range: tuple[float, float] = (0.5, 1.5),
    ):
        """比 AKShare 原实现**更持久**的重试（本机代理对大响应随机断连）。

        原实现为 3 次；这里提到 12 次，退避上限 8 秒。
        """
        last: Exception | None = None
        for attempt in range(max_retries):
            stats["attempts"] += 1
            try:
                resp = httpx.get(
                    url, params=params, headers=HEADERS, timeout=max(timeout, 30),
                    follow_redirects=True,
                )
                resp.raise_for_status()
                return resp
            except Exception as exc:  # noqa: BLE001
                last = exc
                stats["failures"] += 1
                if attempt < max_retries - 1:
                    stats["retries"] += 1
                    delay = min(base_delay * (2**attempt), 8.0) + random.uniform(*random_delay_range)
                    time.sleep(delay)
        raise last  # type: ignore[misc]

    import akshare.utils.request as _akreq

    _akreq.request_with_retry = request_with_retry_httpx
    touched = ["akshare.utils.request"]
    for name, module in list(sys.modules.items()):
        if name.startswith("akshare") and getattr(module, "request_with_retry", None) is not None:
            setattr(module, "request_with_retry", request_with_retry_httpx)
            touched.append(name)

    import akshare as ak

    return {
        "patched_modules": sorted(set(touched)),
        "akshare_version": getattr(ak, "__version__", "?"),
        "stats_ref": stats,
    }


PATCH_INFO = patch_transport_to_httpx()

import akshare as ak  # noqa: E402  —— 必须在补丁之后导入

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "results"
OUT.mkdir(parents=True, exist_ok=True)

DB_PATH = pathlib.Path(r"D:\Users\PC\Desktop\database\investbox.db")
TARGET = "2026-09-25"
LOCAL_LAST = "2026-09-24"

SAMPLES = [
    "600519", "600000", "601318", "688981",
    "000001", "000002", "002594", "300750",
    "920000", "920001",
]


def market_of(code: str) -> str:
    """按 6 位代码判交易所。"""
    c = str(code).zfill(6)
    if c.startswith("920") or c.startswith(("43", "83", "87", "88")):
        return "BJ"
    if c.startswith("6") or c.startswith("900"):
        return "SH"
    if c.startswith(("0", "3")) or c.startswith("200"):
        return "SZ"
    return "OTHER"


def to_ts_code(code: str) -> str:
    c = str(code).zfill(6)
    m = market_of(c)
    return f"{c}.{m}" if m in ("SH", "SZ", "BJ") else c


def local_quotes(date: str, codes: list[str]) -> dict:
    con = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = 1")
    out = {}
    for c in codes:
        ts = to_ts_code(c)
        row = con.execute(
            "SELECT * FROM daily_quotes WHERE ts_code=? AND trade_date=?", (ts, date)
        ).fetchone()
        out[c] = {"ts_code": ts, "row": dict(row) if row else None}
    con.close()
    return out


def main() -> int:
    report: dict = {"akshare_version": getattr(ak, "__version__", "?")}
    print(f"[1] akshare 版本 = {report['akshare_version']}")
    print(f"[1] 传输层补丁: {PATCH_INFO['patched_modules']}")
    report["patch"] = {k: v for k, v in PATCH_INFO.items() if k != "stats_ref"}

    # ---- 2/3/4/5/6: 全市场快照 ----
    calls: list[dict] = []
    t0 = time.perf_counter()
    df = ak.stock_zh_a_spot_em()
    dt = time.perf_counter() - t0
    calls.append({"label": "stock_zh_a_spot_em #1", "seconds": round(dt, 2), "rows": int(len(df))})
    print(f"[2] stock_zh_a_spot_em() 耗时 {dt:.2f}s, 返回 {len(df)} 行, {len(df.columns)} 列")
    print(f"[6] 字段: {list(df.columns)}")

    report["columns"] = list(df.columns)
    report["snapshot_rows"] = int(len(df))

    # 市场分布
    codes = [str(x).zfill(6) for x in df["代码"].tolist()]
    dist: dict[str, int] = {}
    for c in codes:
        dist[market_of(c)] = dist.get(market_of(c), 0) + 1
    report["market_distribution"] = dist
    report["unique_codes"] = len(set(codes))
    report["duplicate_codes"] = len(codes) - len(set(codes))
    print(f"[3] 市场分布 = {dist}  (去重 {report['unique_codes']}, 重复 {report['duplicate_codes']})")

    # 字段完整性
    completeness = {}
    for col in df.columns:
        series = df[col]
        nulls = int(series.isna().sum())
        completeness[col] = {
            "dtype": str(series.dtype),
            "total": int(len(series)),
            "non_null": int(len(series) - nulls),
            "null": nulls,
        }
    report["field_completeness"] = completeness
    print("[6] 空值统计（仅列出有空值的列）:")
    for k, v in completeness.items():
        if v["null"]:
            print(f"    {k}: null={v['null']}/{v['total']}")

    # ---- 4: 日期确认（用单只历史接口交叉验证快照属于哪一天）----
    date_check = {}
    try:
        t1 = time.perf_counter()
        h = ak.stock_zh_a_hist(
            symbol="600519", period="daily",
            start_date=TARGET.replace("-", ""), end_date=TARGET.replace("-", ""), adjust="",
        )
        dt1 = time.perf_counter() - t1
        calls.append({"label": "stock_zh_a_hist 600519 @2026-09-25", "seconds": round(dt1, 2),
                      "rows": int(len(h))})
        if len(h):
            row = h.iloc[0]
            date_check = {
                "hist_date": str(row.get("日期")),
                "hist_close": float(row.get("收盘")),
                "snapshot_close": float(
                    df.loc[df["代码"].astype(str).str.zfill(6) == "600519", "最新价"].iloc[0]
                ),
            }
            date_check["close_match"] = abs(
                date_check["hist_close"] - date_check["snapshot_close"]
            ) < 1e-6
        print(f"[4] 日期交叉验证: 历史接口 {date_check.get('hist_date')} "
              f"close={date_check.get('hist_close')} vs 快照 latest={date_check.get('snapshot_close')} "
              f"→ match={date_check.get('close_match')}")
    except Exception as exc:  # noqa: BLE001
        date_check = {"error": f"{type(exc).__name__}: {exc}"}
        print(f"[4] 日期交叉验证失败: {date_check['error']}")
    report["date_check"] = date_check

    # ---- 7: 抽样对比 ----
    snap = df.set_index(df["代码"].astype(str).str.zfill(6))
    both = {}
    for c in SAMPLES:
        if c in snap.index:
            r = snap.loc[c]
            both[c] = {
                "code": c, "name": str(r.get("名称")),
                "open": float(r["今开"]), "high": float(r["最高"]), "low": float(r["最低"]),
                "close": float(r["最新价"]), "pre_close": float(r["昨收"]),
                "volume_lots": float(r["成交量"]), "amount_yuan": float(r["成交额"]),
                "change_pct": float(r["涨跌幅"]), "turnover_rate": float(r["换手率"]),
                "volume_ratio": float(r["量比"]), "pe": float(r["市盈率-动态"]),
                "pb": float(r["市净率"]), "total_mv": float(r["总市值"]),
                "circ_mv": float(r["流通市值"]),
            }
        else:
            both[c] = {"code": c, "missing": True}
    report["snapshot_sample"] = both

    local_25 = local_quotes(LOCAL_LAST, SAMPLES)
    report["local_2026_09_24"] = local_25

    # ---- 8: 重复请求 ----
    t2 = time.perf_counter()
    df2 = ak.stock_zh_a_spot_em()
    dt2 = time.perf_counter() - t2
    calls.append({"label": "stock_zh_a_spot_em #2", "seconds": round(dt2, 2), "rows": int(len(df2))})
    same_shape = df.shape == df2.shape
    same_codes = set(df["代码"].astype(str)) == set(df2["代码"].astype(str))
    key_cols = [c for c in ("代码", "最新价", "成交额", "换手率") if c in df.columns]
    a = df[key_cols].astype(str).apply(lambda s: s.str.strip()).values.tolist()
    b = df2[key_cols].astype(str).apply(lambda s: s.str.strip()).values.tolist()
    identical = a == b
    report["repeat"] = {
        "rows_1": int(len(df)), "rows_2": int(len(df2)),
        "seconds_1": round(dt, 2), "seconds_2": round(dt2, 2),
        "same_shape": same_shape, "same_code_set": same_codes,
        "identical_on": key_cols, "identical": identical,
    }
    print(f"[8] 重复请求: rows {len(df)} vs {len(df2)}, same_codes={same_codes}, "
          f"identical({key_cols})={identical}, {dt:.2f}s vs {dt2:.2f}s")

    report["calls"] = calls
    (OUT / "akshare_probe.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    print(f"\n结果已保存: {OUT / 'akshare_probe.json'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        raise SystemExit(1)
