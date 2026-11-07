"""数据状态路由。

`GET /data/status` —— 返回本地 SQLite 的同步状态快照（前端展示 + 运维排查共用）。

公开响应结构（与 `app.sync.sync_state.DataStatus.to_dict()` 保持一致）：

```json
{
  "database_path": "...",
  "is_ready": true,
  "reason": null,
  "stock_count": 5123,
  "latest_trade_date": "2026-09-22",
  "counts": {"stocks": ..., "daily_quotes": ..., ...},
  "sync_states": [
    {"data_type": "universe", "latest_trade_date": "...",
     "last_synced_at": "...", "sync_status": "success", ...}
  ],
  "recent_sync_records": [...]
}
```
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.sync.sync_state import build_data_status

router = APIRouter(tags=["data"])


@router.get("/data/status", summary="本地数据底座同步状态")
async def data_status(request: Request) -> dict[str, object]:
    """读取本地 SQLite 的同步状态。

    不修改任何数据；纯只读。如果本地尚未初始化或同步，
    `is_ready=false` 且 `reason` 会告诉调用方下一步该做什么
    （如 "请先运行 python -m app.sync.cli bootstrap"）。
    """
    from app.config import get_settings
    from app.deps import _resolve_database

    settings = get_settings()
    database = _resolve_database(settings)
    status = build_data_status(database, require_daily_basic=not settings.desktop_daily_only)
    payload = status.to_dict()
    # 把 reason 顺手嵌到 response 顶层 —— 前端只需要一个字符串来展示
    payload["hint"] = status.reason or (
        "数据底座已就绪；最近一次同步时间见 sync_states.last_synced_at。"
    )
    if settings.desktop_daily_only and status.is_ready:
        payload["hint"] = (
            "家庭版技术筛选已就绪；仅更新 daily 日线，股票池沿用导入库，"
            "估值、换手率和财务数据未随本次更新。"
        )
    return payload
