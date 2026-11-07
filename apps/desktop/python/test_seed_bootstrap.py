"""First-run safety on synthetic copies only; no real data source or developer DB."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from build_seed import generate
from seed_bootstrap import bootstrap_family, validate_seed
from test_daily_update import seed as seed
from update_worker import UpdateError, digest, read_only


@pytest.fixture
def bundled(seed, tmp_path):
    output = tmp_path / "bundle/seed/investbox-seed.db"
    generate(seed, output, screening=False)
    return output.parent


def test_seed_reconstructs_only_public_rows(seed, tmp_path):
    secret = "PRIVATE_TEST_MARKER_DO_NOT_SHIP"
    with closing(sqlite3.connect(seed)) as connection:
        connection.execute("INSERT INTO schema_meta VALUES ('machine',?)", (secret,))
        connection.execute(
            "INSERT INTO sync_records(sync_type,started_at,status,error_message) "
            "VALUES ('test','2026-08-18','failed',?)",
            (secret,),
        )
        connection.commit()
    before = digest(seed)
    output = tmp_path / "clean/investbox-seed.db"
    metadata = generate(seed, output, screening=False)
    assert validate_seed(output.parent) == output
    assert secret.encode() not in output.read_bytes() and digest(seed) == before
    assert metadata["stocks"] == 100 and metadata["indicator_samples"] == 3
    with closing(read_only(output)) as connection:
        assert connection.execute("SELECT count(*) FROM sync_records").fetchone()[0] == 0


def test_first_run_second_run_and_missing_seed_do_not_replace_user(bundled, tmp_path):
    user = tmp_path / "user"
    original_seed = digest(bundled / "investbox-seed.db")
    first = bootstrap_family(user, bundled)
    assert first["initialized"] is True
    path = user / "update-data/active.json"
    pointer = path.read_bytes()
    version = digest(Path(first["database_path"]))
    second = bootstrap_family(user, tmp_path / "missing-seed")
    assert second["initialized"] is False and first["database_path"] == second["database_path"]
    assert path.read_bytes() == pointer and digest(Path(first["database_path"])) == version
    assert digest(bundled / "investbox-seed.db") == original_seed


def test_missing_seed_does_not_create_empty_database(tmp_path):
    with pytest.raises(UpdateError, match="SEED_MISSING"):
        bootstrap_family(tmp_path / "user", tmp_path / "bundle")
    assert not list((tmp_path / "user").glob("**/*.db"))


def test_corrupt_seed_and_corrupt_user_are_never_replaced(bundled, tmp_path):
    seed = bundled / "investbox-seed.db"
    original = seed.read_bytes()
    seed.write_bytes(b"broken")
    with pytest.raises(UpdateError, match="SEED_INVALID"):
        bootstrap_family(tmp_path / "first", bundled)
    seed.write_bytes(original)
    user = tmp_path / "existing"
    result = bootstrap_family(user, bundled)
    from pathlib import Path

    active = Path(result["database_path"])
    active.write_bytes(b"broken user data")
    with pytest.raises(UpdateError, match="VERSION_CHANGED"):
        bootstrap_family(user, bundled)
    assert active.read_bytes() == b"broken user data"


def test_legacy_settings_preserved_without_seed(seed, tmp_path):
    user = tmp_path / "legacy"
    user.mkdir()
    (user / "settings.json").write_text(json.dumps({"databasePath": str(seed)}), "utf-8")
    before = digest(seed)
    result = bootstrap_family(user, tmp_path / "missing-seed")
    assert result["initialized"] is False and digest(seed) == before


def test_missing_legacy_database_blocks_seed_fallback(bundled, tmp_path):
    user = tmp_path / "legacy"
    user.mkdir()
    (user / "settings.json").write_text(
        json.dumps({"databasePath": str(user / "lost.db")}), "utf-8"
    )
    with pytest.raises(UpdateError, match="EXISTING_DATA_INVALID"):
        bootstrap_family(user, bundled)


def test_unknown_existing_data_directory_is_preserved(bundled, tmp_path):
    root = tmp_path / "user/update-data"
    root.mkdir(parents=True)
    (root / "unknown.db").write_bytes(b"protect me")
    with pytest.raises(UpdateError, match="EXISTING_DATA_INVALID"):
        bootstrap_family(tmp_path / "user", bundled)
    assert (root / "unknown.db").read_bytes() == b"protect me"


def test_interrupted_initial_copy_resumes_without_overwriting_partial_file(bundled, tmp_path):
    root = tmp_path / "user/update-data"
    versions = root / "versions"
    versions.mkdir(parents=True)
    partial = versions / ("a" * 32 + ".db")
    partial.write_bytes(b"interrupted candidate")
    (root / "seed-origin.json").write_text(json.dumps({"phase": "initializing"}), "utf-8")
    result = bootstrap_family(tmp_path / "user", bundled)
    assert result["initialized"] is True and result["database_path"] != str(partial)
    assert partial.read_bytes() == b"interrupted candidate"


def test_token_check_uses_latest_day_and_never_writes(seed, tmp_path):
    import asyncio

    from daily_update import DailyManagedStore
    from daily_update import test_token as check_token
    from test_daily_update import Source, row

    store = DailyManagedStore(tmp_path / "user", seed)
    store.bootstrap()
    current = store.current()
    path = store.version_path(current)
    before = digest(path)
    day = current["latest_trade_date"]
    source = Source({day: [row(f"{n:06d}.SZ", day) for n in range(99)]})
    assert asyncio.run(check_token(store, source))["state"] == "token_valid"
    assert source.calls == [day] and digest(path) == before and store.current() == current
