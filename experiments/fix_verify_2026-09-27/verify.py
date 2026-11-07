"""真实验收：修复后用当前真实库（不重新同步）直接跑筛选。

只读：只发 HTTP 请求，不写库、不改配置。
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import httpx

OUT = Path(__file__).parent

ANALYSIS = "http://127.0.0.1:8000"
API = "http://127.0.0.1:4000"

#: 客户端侧超时给足，避免把「验收脚本自己超时」误读成服务端问题。
CLIENT_TIMEOUT = 300.0

CASES = [
    ("change_pct > 3", {"field": "change_pct", "operator": ">", "value": 3}),
    ("turnover_rate > 5", {"field": "turnover_rate", "operator": ">", "value": 5}),
    ("ma20 > 0", {"field": "ma20", "operator": ">", "value": 0}),
]


def _post(base: str, condition: dict[str, object], limit: int) -> dict[str, object]:
    payload = {"universe": "a_share", "logic": "and", "limit": limit, "conditions": [condition]}
    start = datetime.now()
    t0 = time.monotonic()
    response = httpx.post(
        f"{base}/screening/run",
        json=payload,
        timeout=CLIENT_TIMEOUT,
        trust_env=False,  # 绕开本机沙箱代理
    )
    elapsed = time.monotonic() - t0
    end = datetime.now()
    return {
        "start": start.strftime("%H:%M:%S.%f")[:-3],
        "end": end.strftime("%H:%M:%S.%f")[:-3],
        "elapsed": round(elapsed, 3),
        "status": response.status_code,
        "body": response.json(),
    }


def _report(label: str, result: dict[str, object]) -> None:
    body = result["body"]
    print(f"  {label}")
    print(f"    开始 {result['start']}  结束 {result['end']}  HTTP {result['status']}"
          f"  耗时 {result['elapsed']}s")
    if "universe_size" not in body:
        print(f"    响应体: {json.dumps(body, ensure_ascii=False)[:300]}")
        return
    for key in (
        "universe",
        "capabilities",
        "universe_size",
        "evaluated_count",
        "skipped_count",
        "data_unavailable_count",
        "matched_count",
        "returned_count",
        "truncated",
    ):
        print(f"    {key:<24} {body[key]}")
    print(f"    data_source.message      {body['data_source']['message'][:110]}")


def main() -> None:
    print("=" * 78)
    print("真实验收：Analysis 直连（:8000）")
    print("=" * 78)
    for name, condition in CASES:
        for attempt in (1, 2):
            result = _post(ANALYSIS, condition, limit=5)
            _report(f"[Analysis] {name}  第 {attempt} 次", result)
            (OUT / f"analysis_{name.split()[0]}_{attempt}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        print()

    print("=" * 78)
    print("真实验收：API（:4000，5 秒超时那一层）")
    print("=" * 78)
    for name, condition in CASES:
        for attempt in (1, 2):
            result = _post(API, condition, limit=5)
            _report(f"[API] {name}  第 {attempt} 次", result)
            (OUT / f"api_{name.split()[0]}_{attempt}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        print()


if __name__ == "__main__":
    main()
