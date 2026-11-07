"""Round 6 · 正确解码官方 chunk + 拉取官方「用户服务协议」正文（只读官方站点）。

* 修正上一版的编码问题（响应未声明 charset → 用 UTF-8 显式解码）。
* 从 index bundle 里定位 `userContract` 接口，拉取官方《用户服务协议》正文。
* **不调用 baostock 的任何行情数据接口**。
"""

from __future__ import annotations

import json
import pathlib
import re

import httpx

HERE = pathlib.Path(__file__).resolve().parent
RAW = HERE / "raw"
RAW.mkdir(parents=True, exist_ok=True)
BASE = "https://www.baostock.com"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": f"{BASE}/",
}


def get_text(url: str) -> str:
    """显式按 UTF-8 解码（官方静态资源未声明 charset）。"""
    resp = httpx.get(url, headers=HEADERS, timeout=30.0, follow_redirects=True)
    resp.raise_for_status()
    return resp.content.decode("utf-8", errors="replace")


def chinese_pieces(js: str, min_len: int = 4) -> list[str]:
    seen: dict[str, None] = {}
    for raw in re.findall(r'"((?:[^"\\\n]|\\.)*)"', js):
        piece = raw.replace('\\"', '"').replace("\\n", "\n").replace("\\/", "/")
        if re.search(r"[\u4e00-\u9fff]{%d,}" % 2, piece) and len(piece.strip()) >= min_len:
            seen[piece.strip()] = None
    return list(seen)


def main() -> int:
    report: dict[str, object] = {}

    # ---------- 1) 平台访问规则（黑名单页）----------
    for name, chunk in (
        ("blacklist_new", "BlacklistViewNew-DoRCYbpM.js"),
        ("blacklist", "blackList-uZoKXbUL.js"),
    ):
        js = get_text(f"{BASE}/assets/{chunk}")
        (RAW / f"{name}.utf8.js").write_text(js, encoding="utf-8")
        text = "\n".join(chinese_pieces(js))
        (RAW / f"{name}.rules.txt").write_text(text, encoding="utf-8")
        report[name] = {"chars": len(text), "file": f"{name}.rules.txt"}

    # ---------- 2) 流量相关页（可能含频率说明）----------
    for name, chunk in (
        ("flow_points", "FlowGoodsPoints-B4Kqjpde.js"),
        ("flow_statistics", "flowStatistics-lk0qZB-Z.js"),
        ("apikey", "ApiKey-CoLSG1K4.js"),
    ):
        js = get_text(f"{BASE}/assets/{chunk}")
        (RAW / f"{name}.utf8.js").write_text(js, encoding="utf-8")
        text = "\n".join(chinese_pieces(js))
        (RAW / f"{name}.text.txt").write_text(text, encoding="utf-8")
        report[name] = {"chars": len(text), "file": f"{name}.text.txt"}

    # ---------- 3) 定位官方条款接口 ----------
    bundle = get_text(f"{BASE}/assets/index-DUQ-MKvt.js")
    (RAW / "index.bundle.js").write_text(bundle, encoding="utf-8")
    endpoints = sorted(set(re.findall(r"[\"'](/articleMall/api/[A-Za-z0-9_\-/]+)[\"']", bundle)))
    print("=== 官方接口清单（/articleMall/api/*）===")
    for ep in endpoints:
        print("  ", ep)
    report["endpoints"] = endpoints

    ctx = re.search(r".{280}userContract.{280}", bundle)
    if ctx:
        (RAW / "userContract_context.txt").write_text(ctx.group(0), encoding="utf-8")

    # ---------- 4) 拉取官方《用户服务协议》正文 ----------
    for ep in ("/articleMall/api/userContract", "/articleMall/api/contracts"):
        url = BASE + ep
        try:
            resp = httpx.post(url, headers=HEADERS, json={}, timeout=30.0)
            if resp.status_code >= 400:
                resp = httpx.get(url, headers=HEADERS, timeout=30.0)
            body = resp.content.decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            print(f"[失败] {ep}: {type(exc).__name__}: {exc}")
            continue
        fname = ep.rsplit("/", 1)[-1] + ".json"
        (RAW / fname).write_text(body, encoding="utf-8")
        print(f"[OK] {ep} -> HTTP {resp.status_code}, {len(body)} bytes -> raw/{fname}")
        try:
            parsed = json.loads(body)
            contracts = parsed.get("contracts") if isinstance(parsed, dict) else None
            if isinstance(contracts, list) and contracts:
                for c in contracts[:5]:
                    title = c.get("contractName") or c.get("name") or c.get("title")
                    content = str(c.get("contractContent") or "")
                    print(f"     - 条款名: {title} | 正文 {len(content)} 字符")
                    if content:
                        safe = re.sub(r"[^A-Za-z0-9_\-]", "_", str(title))[:40]
                        (RAW / f"contract_{safe}.md").write_text(content, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            print("     解析失败:", exc)

    (RAW / "collect2_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
