"""The website's first step on every start (Procfile): bring the database up to this code's version.

    python scripts/migrate.py

A database at a version this code doesn't know was moved on by newer code, so this start is a way back: Railway's
Rollback, or a revert of the change that brought it (docs/undo.md). `alembic upgrade head` fails on such a database
("Can't locate revision"), so the way back never started (issue 351). Database changes only add
(tests/test_migrations_add_only.py), and a column they add has a default the older code needn't fill, so this code runs
on the newer database as it is: it starts without migrating, and says so in the deploy log and to Sentry. Until newer
code that knows that version runs again, no migration runs on a start (docs/undo.md › What Claude does).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _config():
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def unknown_versions(url: str) -> list[str]:
    """The database's versions this code's migrations don't include: none for an empty database or one this code can
    bring up to date."""
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from alembic.util import CommandError
    from sqlalchemy import create_engine

    script = ScriptDirectory.from_config(_config())
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_heads()
    finally:
        engine.dispose()
    out = []
    for version in current:
        try:
            if script.get_revision(version) is None:
                out.append(version)
        except CommandError:
            out.append(version)
    return out


def main() -> int:
    from alembic import command

    from app import config, errors

    unknown = unknown_versions(config.DATABASE_URL)
    if not unknown:
        command.upgrade(_config(), "head")
        return 0
    words = (f"The database is at version {', '.join(unknown)}, which this code doesn't know: newer code moved it on, so "
             "this is a way back (docs/undo.md). Starting without migrating: database changes only add, so this code "
             "runs on it as it is.")
    print(words, flush=True)
    if errors.setup("start"):
        import sentry_sdk

        sentry_sdk.capture_message("Started on a newer database: a way back (docs/undo.md)", level="warning")
        sentry_sdk.flush(5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
