"""scripts/restore_db.py's guards: a backup never lands on beta's database by accident, and --into-staging only works
on staging's own server (Nov 6, the staging environment)."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "restore_db.py"


def run(monkeypatch, *args: str, env: dict | None = None) -> str:
    spec = importlib.util.spec_from_file_location("restore_db", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(sys, "argv", ["restore_db.py", *args])
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as stop:
        mod.main()
    return str(stop.value)


def test_a_railway_database_needs_saying_so(monkeypatch):
    assert "looks like the Railway database" in run(monkeypatch, "--into", "postgresql://x@postgres.railway.internal/db", "--file", "x")


def test_into_staging_refuses_anywhere_but_staging(monkeypatch):
    assert "only on staging's own server" in run(monkeypatch, "--into-staging", "--file", "x")
    assert "only on staging's own server" in run(monkeypatch, "--into-staging", "--file", "x", env={"RAILWAY_ENVIRONMENT_NAME": "production"})


def test_fresh_empties_a_database_only_on_staging(monkeypatch):
    """--fresh (refresh_staging.sh) drops everything first, so it never runs with --into: only on staging's own server."""
    assert "only with --into-staging" in run(monkeypatch, "--into", "postgresql://localhost/x", "--fresh", "--file", "x")
    assert "only on staging's own server" in run(monkeypatch, "--into-staging", "--fresh", "--url", "https://x")


def load():
    spec = importlib.util.spec_from_file_location("restore_db", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_backup_newer_than_the_code_empties_nothing(monkeypatch):
    """Staging running older code than prod: the refresh stops before staging is emptied, not after (Dec 4: it emptied
    staging, then couldn't build the backup's tables)."""
    mod = load()
    monkeypatch.setattr(mod, "create_engine", lambda *a, **k: pytest.fail("staging was touched"))
    with pytest.raises(SystemExit) as stop:
        mod.empty("postgresql://staging/x", "0000deadbeef")
    assert "Nothing was emptied" in str(stop.value)


def test_the_codes_own_versions_are_known():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    mod = load()
    head = ScriptDirectory.from_config(Config(str(SCRIPT.parent.parent / "alembic.ini"))).get_current_head()
    assert mod.known(head) and mod.known("f4c8a1d6e927")


def test_a_kept_copy_is_refused_before_staging_is_emptied(monkeypatch, tmp_path):
    """A kept copy of some tables (backup.workshop_copy) given to a refresh: refused before staging is emptied (issue 325)."""
    from app import backup

    f = tmp_path / "kept.json.gz"
    f.write_bytes(backup.to_bytes({"format": backup.FORMAT, "kind": "workshop-tables", "alembic": "f4c8a1d6e927", "tables": {}}))
    mod = load()
    monkeypatch.setattr(mod, "empty", lambda *a: pytest.fail("staging was emptied"))
    monkeypatch.setattr(sys, "argv", ["restore_db.py", "--into-staging", "--fresh", "--file", str(f)])
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "staging")
    with pytest.raises(SystemExit) as stop:
        mod.main()
    assert "kept copy" in str(stop.value) and "Nothing was emptied" in str(stop.value)
