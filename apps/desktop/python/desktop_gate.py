"""Desktop-owned Analysis drain gate, outside the screening engine and DSL."""

from __future__ import annotations

import asyncio
import secrets

from starlette.responses import JSONResponse


class DesktopGate:
    def __init__(self, app, token: str, database: str, *, paused=False, timeout=20):
        self.app = app
        self.token = token
        self.database = database
        self.paused = paused
        self.timeout = timeout
        self.active = 0
        self.changed = asyncio.Condition()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path.startswith("/_desktop/update/"):
            authorization = (
                dict(scope["headers"]).get(b"authorization", b"").decode("ascii", "ignore")
            )
            if not secrets.compare_digest(authorization, "Bearer " + self.token):
                response = JSONResponse({"error": "forbidden"}, status_code=403)
            elif path == "/_desktop/update/state" and scope["method"] == "GET":
                response = JSONResponse({"database_path": self.database, "paused": self.paused})
            elif path == "/_desktop/update/resume" and scope["method"] == "POST":
                async with self.changed:
                    self.paused = False
                response = JSONResponse({"status": "ok"})
            elif path == "/_desktop/update/pause" and scope["method"] == "POST":
                async with self.changed:
                    self.paused = True
                    try:
                        await asyncio.wait_for(
                            self.changed.wait_for(lambda: self.active == 0), timeout=self.timeout
                        )
                        response = JSONResponse({"status": "drained"})
                    except TimeoutError:
                        response = JSONResponse({"error": "queries_busy"}, status_code=409)
            else:
                response = JSONResponse({"error": "not_found"}, status_code=404)
            await response(scope, receive, send)
            return
        if path == "/health":
            await self.app(scope, receive, send)
            return
        async with self.changed:
            if self.paused:
                blocked = True
            else:
                blocked = False
                self.active += 1
        if blocked:
            await JSONResponse({"error": "desktop_database_switch_in_progress"}, status_code=503)(
                scope, receive, send
            )
            return
        try:
            await self.app(scope, receive, send)
        finally:
            async with self.changed:
                self.active -= 1
                self.changed.notify_all()
