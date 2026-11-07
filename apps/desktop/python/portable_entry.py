"""Frozen read-only Analysis entry point. No development .env or Python installation required."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main() -> None:
    if sys.argv[1:2] == ["--credential-preflight"]:
        from credential_preflight import main as credential_main

        credential_main(sys.argv[2:])
        return
    if sys.argv[1:2] == ["--update-worker"]:
        from update_worker import main as update_main

        update_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--database")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--runtime-info", action="store_true")
    parser.add_argument("--desktop-start-paused", action="store_true")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.runtime_info:
        print(
            json.dumps(
                {
                    "frozen": bool(getattr(sys, "frozen", False)),
                    "executable": sys.executable,
                    "prefix": sys.prefix,
                    "module_paths": sys.path,
                }
            )
        )
        return
    if not args.database:
        raise ValueError("An existing SQLite database must be selected")
    from app.config import Settings, get_settings

    # Construct settings explicitly; never load any developer/user .env in the portable runtime.
    settings = Settings(
        _env_file=None,
        stock_provider="sqlite",
        sqlite_path=args.database,
        sqlite_read_only=True,
        desktop_daily_only=True,
        stock_enable_fallback=False,
        app_env="production",
        screening_parser="mock",
        tushare_token="",
        llm_api_key="",
    )
    get_settings.cache_clear()
    # All app modules call this same cached function. Cache the explicit configuration.
    import app.config

    app.config.get_settings = lambda: settings
    from preflight import inspect_database

    path = Path(args.database).resolve()
    checked = inspect_database(path)
    if args.check:
        print(json.dumps({"provider": "sqlite", "database_path": str(path), **checked}))
        return
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    import uvicorn
    from app.main import create_app

    application = create_app()
    control = os.environ.get("INVESTBOX_DESKTOP_CONTROL", "")
    if control:
        from desktop_gate import DesktopGate

        application = DesktopGate(application, control, str(path), paused=args.desktop_start_paused)
    elif args.desktop_start_paused:
        raise ValueError("Desktop control is required")
    uvicorn.run(
        application,
        host="127.0.0.1",
        port=args.port,
        loop="asyncio",
        http="h11",
        ws="none",
        access_log=False,
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Fixed error classes; never echo Settings validation inputs or secrets.
        print(
            json.dumps(
                {
                    "error": str(error)
                    if type(error).__name__ == "PreflightError"
                    else type(error).__name__
                }
            ),
            flush=True,
        )
        sys.exit(1)
