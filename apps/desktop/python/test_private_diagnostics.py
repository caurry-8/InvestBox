"""Private timing transparently forwards ASGI without logging payloads."""

import asyncio
import json

import pytest
from private_diagnostics import ScreeningTiming, _timing


@pytest.mark.parametrize("path", ["/screening/run", "/health"])
def test_transparent_and_redacted(path):
    messages, logs = [], []

    async def application(scope, receive, send):
        if _timing.get() is not None:
            _timing.get()["database_read_ms"] = 1.25
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"PRIVATE_BODY"})

    async def send(message):
        messages.append(message)

    asyncio.run(ScreeningTiming(application, lambda text, **kwargs: logs.append(text))(
        {"type": "http", "path": path}, None, send,
    ))
    assert messages[-1]["body"] == b"PRIVATE_BODY"
    assert _timing.get() is None
    if path == "/screening/run":
        value = json.loads(logs[0])
        assert value["database_read_ms"] == 1.25
        assert value["http_status"] == 200
        assert value["analysis_ms"] >= 0
        assert "PRIVATE_BODY" not in logs[0]
    else:
        assert not logs


def test_context_resets_on_failure():
    logs = []

    async def application(*args):
        raise RuntimeError("synthetic")

    with pytest.raises(RuntimeError, match="synthetic"):
        asyncio.run(ScreeningTiming(application, lambda text, **kwargs: logs.append(text))(
            {"type": "http", "path": "/screening/run"}, None, None,
        ))
    assert _timing.get() is None
    assert len(logs) == 1
