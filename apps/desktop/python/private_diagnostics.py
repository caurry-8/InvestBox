"""Private acceptance timing only: no request bodies, credentials or results."""

import json
from contextvars import ContextVar
from time import perf_counter

_timing = ContextVar("private_screening_timing", default=None)


class ScreeningTiming:
    def __init__(self, application, emit=print):
        self.application = application
        self.emit = emit

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") != "/screening/run":
            return await self.application(scope, receive, send)
        state = {"event": "private_screening_timing", "database_read_ms": 0.0,
                 "quote_load_ms": 0.0}
        token = _timing.set(state)
        start = perf_counter()

        async def observed_send(message):
            if message["type"] == "http.response.start":
                state["http_status"] = message["status"]
            await send(message)

        try:
            await self.application(scope, receive, observed_send)
        finally:
            state["analysis_ms"] = round((perf_counter() - start) * 1000, 3)
            self.emit(json.dumps(state), flush=True)
            _timing.reset(token)


def install():
    """Used solely by the generated private-build frozen entry point."""
    import uvicorn
    from app.datasource.sqlite.quote_provider import SqliteQuoteProvider

    original_read = SqliteQuoteProvider._read_quotes_many
    original_fetch = SqliteQuoteProvider.fetch_daily_quotes_many
    original_run = uvicorn.run

    def read(self, *args, **kwargs):
        start = perf_counter()
        try:
            return original_read(self, *args, **kwargs)
        finally:
            state = _timing.get()
            if state is not None:
                state["database_read_ms"] += round((perf_counter() - start) * 1000, 3)

    async def fetch(self, *args, **kwargs):
        start = perf_counter()
        try:
            return await original_fetch(self, *args, **kwargs)
        finally:
            state = _timing.get()
            if state is not None:
                state["quote_load_ms"] += round((perf_counter() - start) * 1000, 3)

    def run(application, *args, **kwargs):
        return original_run(ScreeningTiming(application), *args, **kwargs)

    SqliteQuoteProvider._read_quotes_many = read
    SqliteQuoteProvider.fetch_daily_quotes_many = fetch
    uvicorn.run = run
