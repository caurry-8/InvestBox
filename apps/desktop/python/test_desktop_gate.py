import asyncio

import httpx
from desktop_gate import DesktopGate
from starlette.responses import JSONResponse


def test_drain_blocks_new_queries_waits_existing_and_rejects_unauthorized_controls():
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        async def application(scope, receive, send):
            if scope["path"] == "/screening/run":
                entered.set()
                await release.wait()
            await JSONResponse({"status": "ok"})(scope, receive, send)

        gate = DesktopGate(application, "synthetic-control", "synthetic.db", timeout=1)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gate), base_url="http://synthetic.local"
        ) as client:
            existing = asyncio.create_task(client.post("/screening/run"))
            await entered.wait()
            headers = {"Authorization": "Bearer synthetic-control"}
            assert (await client.post("/_desktop/update/pause")).status_code == 403
            pause = asyncio.create_task(client.post("/_desktop/update/pause", headers=headers))
            await asyncio.sleep(0)
            assert (await client.post("/screening/run")).status_code == 503
            assert (await client.get("/health")).status_code == 200
            assert not pause.done()
            release.set()
            assert (await existing).status_code == 200
            assert (await pause).status_code == 200
            assert (await client.get("/_desktop/update/state", headers=headers)).json() == {
                "database_path": "synthetic.db",
                "paused": True,
            }
            assert (
                await client.post("/_desktop/update/resume", headers=headers)
            ).status_code == 200
            assert (await client.post("/screening/run")).status_code == 200

    asyncio.run(run())


def test_drain_timeout_does_not_claim_safe_to_stop():
    async def run():
        async def application(scope, receive, send):
            await JSONResponse({"ok": True})(scope, receive, send)

        gate = DesktopGate(application, "test", "fixture.db", timeout=0.001)
        gate.active = 1
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gate), base_url="http://synthetic.local"
        ) as client:
            response = await client.post(
                "/_desktop/update/pause", headers={"Authorization": "Bearer test"}
            )
            assert response.status_code == 409
            assert gate.paused

    asyncio.run(run())
