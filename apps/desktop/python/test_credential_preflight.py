"""Only synthetic stdin; forbid database, network and dotenv access in the child."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "value,state",
    [
        (b"SyntheticPreflightOnly2026", "CREDENTIAL_OK"),
        (b"", "CONFIG_NOT_FOUND"),
        (b"short", "CREDENTIAL_FORMAT_INVALID"),
        (b"SyntheticPreflightOnly2026\n", "CREDENTIAL_FORMAT_INVALID"),
        (b"x" * 257, "CREDENTIAL_FORMAT_INVALID"),
        (b"x" * 600, "CREDENTIAL_FORMAT_INVALID"),
        (b"\xff", "CREDENTIAL_FORMAT_INVALID"),
    ],
)
@pytest.mark.parametrize("entry_name,flags", [
    ("credential_preflight.py", []),
    ("portable_entry.py", ["--credential-preflight"]),
])
def test_stdin_only_and_no_side_effects(tmp_path, value, state, entry_name, flags):
    entry = Path(__file__).with_name(entry_name)
    script = """
import sys,runpy
from pathlib import Path
def guard(event,args):
    if event.startswith(('sqlite3.','socket.')):
        raise AssertionError('SIDE_EFFECT_BLOCKED')
    if event=='open':
        p=str(args[0]).lower()
        if p.endswith('.env') or p.endswith('.db') or p.endswith('.sqlite'):
            raise AssertionError('SIDE_EFFECT_BLOCKED')
        if len(args)>1 and isinstance(args[1],str) and any(c in args[1] for c in 'wax+'):
            raise AssertionError('WRITE_BLOCKED')
sys.addaudithook(guard)
path=sys.argv[1]
sys.path.insert(0,str(Path(path).parent))
sys.argv=[path,*sys.argv[2:]]
runpy.run_path(path,run_name='__main__')
for k in ('sqlite3','httpx','daily_update','update_worker','app.config'):
    assert k not in sys.modules
"""
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(entry), *flags],
        input=value, capture_output=True, cwd=tmp_path, env=env, timeout=10, check=False,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"result": {"state": state}}
    assert result.stderr == b""
    if len(value) >= 16:
        assert value not in result.stdout
    assert list(tmp_path.iterdir()) == []


def test_stdin_read_failure_is_sanitized(monkeypatch, capsys):
    from types import SimpleNamespace

    import credential_preflight

    def failed_read(_size):
        raise OSError("sensitive synthetic exception")

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=SimpleNamespace(read=failed_read)))
    credential_preflight.main([])
    assert json.loads(capsys.readouterr().out) == {
        "result": {"state": "CREDENTIAL_READ_FAILED"}
    }
