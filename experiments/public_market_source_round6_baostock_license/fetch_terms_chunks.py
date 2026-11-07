"""Round 6 · 下载官方条款 chunk 并抽取可读文本（只读官方站点资产）。"""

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
    )
}

TARGETS = {
    "agreement": "Agreement-cBGG14GA.js",
    "disclaimer": "Disclaimer-g1HSkr2p.js",
    "privacy": "Privacy-BdjOGKTh.js",
    "trade_rule": "TradeRule-Dn3vgQTl.js",
    "flow_points": "FlowGoodsPoints-B4Kqjpde.js",
    "flow_statistics": "flowStatistics-lk0qZB-Z.js",
    "apikey": "ApiKey-CoLSG1K4.js",
    "blacklist": "blackList-uZoKXbUL.js",
    "blacklist_new": "BlacklistViewNew-DoRCYbpM.js",
    "about": "About-aKMu837C.js",
    "contract_list": "ContractList-Ds_7Zsfx.js",
    "realname": "RealNameAuth-BQnZFczB.js",
}


def pull_text(js: str) -> str:
    """抽出中文段落与英文句子（去重、保序）。"""
    found: list[str] = []
    for raw in re.findall(r'"((?:[^"\\\n]|\\.){4,})"', js):
        try:
            piece = raw.encode("utf-8").decode("unicode_escape")
        except Exception:  # noqa: BLE001
            piece = raw
        if re.search(r"[\u4e00-\u9fff]{2,}", piece):
            found.append(piece.strip())
    seen: dict[str, None] = {}
    for item in found:
        if len(item) >= 4:
            seen[item] = None
    return "\n".join(seen)


def main() -> int:
    summary: dict[str, dict] = {}
    for name, chunk in TARGETS.items():
        url = f"{BASE}/assets/{chunk}"
        try:
            resp = httpx.get(url, headers=HEADERS, timeout=30.0, follow_redirects=True)
            js = resp.text
        except Exception as exc:  # noqa: BLE001
            print(f"[失败] {name}: {type(exc).__name__}: {exc}")
            continue
        (RAW / f"{name}__{chunk}").write_text(js, encoding="utf-8")
        text = pull_text(js)
        (RAW / f"{name}.txt").write_text(text, encoding="utf-8")
        summary[name] = {"chunk": chunk, "js_bytes": len(js), "text_chars": len(text)}
        print(f"[OK] {name:16s} {chunk:34s} js={len(js):>7}B text={len(text):>6}chars")
    (RAW / "collect_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
