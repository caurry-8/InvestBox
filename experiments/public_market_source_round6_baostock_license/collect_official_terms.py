"""Round 6 · BaoStock 官方授权材料采集器（只读官方站点，不调用任何数据接口）。

只做三件事：
1. 从官方 SPA 外壳里解析「路由 → 懒加载 chunk → 页面标题」映射；
2. 下载与条款相关的官方 chunk（`/terms`、`/agreement`、`/privacy`、`/disclaimer` 等）并抽取纯文本；
3. 把结果落盘到 `raw/`，供人工核对。

**不调用 `baostock` 的任何数据接口**（不 login、不 query）。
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
    )
}

TERMS_KEYWORDS = (
    "term",
    "agreement",
    "privacy",
    "disclaimer",
    "blacklist",
    "about",
    "contact",
    "rule",
    "protocol",
    "license",
)


def fetch(url: str) -> str:
    resp = httpx.get(url, headers=HEADERS, timeout=30.0, follow_redirects=True)
    resp.raise_for_status()
    return resp.text


def extract_text(js: str) -> str:
    """从 Vue 编译产物里抽出可读中文/英文片段（够用于核对条款文字）。"""
    chunks = re.findall(r'"((?:[^"\\]|\\.){6,})"', js)
    out: list[str] = []
    for chunk in chunks:
        piece = chunk.encode("utf-8").decode("unicode_escape", errors="ignore")
        if re.search(r"[\u4e00-\u9fff]", piece) or re.search(r"[A-Za-z]{4,}\s+[A-Za-z]{4,}", piece):
            out.append(piece)
    return "\n".join(dict.fromkeys(out))


def main() -> int:
    shell = fetch(f"{BASE}/disclaimer")
    (RAW / "shell_disclaimer.html").write_text(shell, encoding="utf-8")

    js_path = re.search(r'src="(/assets/index-[^"]+\.js)"', shell)
    if not js_path:
        print("!! 未能定位官方 JS bundle")
        return 1
    bundle_url = BASE + js_path.group(1)
    print("bundle:", js_path.group(1))
    bundle = fetch(bundle_url)

    routes: list[dict] = []
    pattern = (
        r'path:"(/[A-Za-z\-]*)"\s*,\s*name:"([A-Za-z]+)"\s*,\s*component:\(\)=>'
        r'[A-Za-z_$]*\(\(\)=>import\("\./([A-Za-z0-9_\-]+\.js)"\)'
    )
    for m in re.finditer(pattern, bundle):
        title = re.search(
            r'import\("\./%s"\).*?meta:\{title:"([^"]+)"\}' % re.escape(m.group(3)), bundle
        )
        routes.append(
            {
                "path": m.group(1),
                "name": m.group(2),
                "chunk": m.group(3),
                "title": title.group(1) if title else None,
            }
        )
    (RAW / "routes.json").write_text(
        json.dumps(routes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"解析到 {len(routes)} 条路由")
    for r in routes:
        print(f"  {r['path']:24s} title={r['title']}")

    interesting = [
        r for r in routes
        if any(k in (r["chunk"] + (r["title"] or "")).lower() for k in TERMS_KEYWORDS)
        or any(k in (r["title"] or "") for k in ("条款", "协议", "政策", "声明", "规则"))
    ]
    print(f"\n条款相关页面 {len(interesting)} 个：")
    collected: dict[str, str] = {}
    for r in interesting:
        url = f"{BASE}/assets/{r['chunk']}"
        try:
            js = fetch(url)
        except Exception as exc:  # noqa: BLE001
            print(f"  [失败] {r['path']}: {type(exc).__name__}: {exc}")
            continue
        text = extract_text(js)
        (RAW / f"chunk_{r['chunk']}.txt").write_text(text, encoding="utf-8")
        collected[r["path"]] = text
        print(f"  [OK] {r['path']:22s} title={r['title']} 文本 {len(text)} 字符 -> raw/chunk_{r['chunk']}.txt")

    (RAW / "terms_text.json").write_text(
        json.dumps(collected, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
