"""The website's first step on every start (Procfile): bring the database up to this code's version.

    python scripts/migrate.py

A database at a version this code doesn't know was moved on by other code (app/db_version.py). `alembic upgrade head`
fails on such a database ("Can't locate revision"), so a Rollback after a deploy that migrated never started (issue
351). Now, when nothing this code's models need is missing from it, it's a way back (docs/undo.md): database changes
only add, and a column they add has a default the older code needn't fill, so this code starts on the database as it
is, without migrating, and says so in the deploy log and to Sentry. When something this code needs is missing (its own
migrations were never run there: another line of migrations), it refuses to start, and says what's missing.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def tell_sentry(words: str) -> None:
    """An error in Sentry, which alerts Brett and Claude (never on your own computer: no SENTRY_DSN)."""
    from app import errors

    if errors.setup("start"):
        import sentry_sdk

        sentry_sdk.capture_message(words, level="error")
        sentry_sdk.flush(5)


def main() -> int:
    from alembic import command
    from sqlalchemy import create_engine

    from app import config, db_version

    engine = create_engine(config.DATABASE_URL)
    try:
        with engine.connect() as conn:
            unknown = db_version.unknown(conn)
            lacks = db_version.missing(conn) if unknown else []
    finally:
        engine.dispose()
    if not unknown:
        command.upgrade(db_version.config(), "head")
        return 0
    at = ", ".join(unknown)
    if lacks:
        words = (f"The database is at version {at}, which this code doesn't know, and it lacks what this code needs "
                 f"({', '.join(lacks[:10])}{'…' if len(lacks) > 10 else ''}): its own migrations were never run there "
                 "(another line of migrations). Not starting: put the missing migration back (docs/undo.md).")
        print(words, file=sys.stderr, flush=True)
        tell_sentry(f"Not started: the database is at version {at}, which this code doesn't know, and lacks what it needs")
        return 1
    print(f"The database is at version {at}, which this code doesn't know: other code moved it on, and it has everything "
          "this code needs, so this is a way back (docs/undo.md). Starting without migrating.", flush=True)
    tell_sentry(f"Started without migrating: the database is at version {at}, which this code doesn't know (a way back, docs/undo.md)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
