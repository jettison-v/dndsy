"""Where the database stands against this code's migrations and models: the website's start (scripts/migrate.py) and
the worker's wait (app/worker.py `wait_for_migrations`) read it (issue 351).

A database at a version this code's migrations don't include was moved on by other code. Usually that's newer code and
this start is a way back (Railway's Rollback, or a revert: docs/undo.md): database changes only add, so this code runs on
it as it is. But it can also be migrations on another line (a revert took migration A's file away and a later change
added B after A's parent; staging with two branches' migrations), and then this code's own migrations were never run
there. So it runs on such a database only when nothing this code's models need is missing from it (`missing`): every
table and column; what the database has besides (what the newer code added) doesn't count.
"""

from pathlib import Path

from sqlalchemy import Connection

ROOT = Path(__file__).resolve().parent.parent


def config():
    """Alembic's config for this checkout, wherever it's run from."""
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def head() -> str:
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(config()).get_current_head()


def unknown(conn: Connection) -> list[str]:
    """The database's versions this code's migrations don't include: none for an empty database or one this code can
    bring up to date."""
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from alembic.util import CommandError

    script = ScriptDirectory.from_config(config())
    out = []
    for version in MigrationContext.configure(conn).get_current_heads():
        try:
            if script.get_revision(version) is None:
                out.append(version)
        except CommandError:
            out.append(version)
    return out


def missing(conn: Connection) -> list[str]:
    """What this code's models need that the database lacks: a table ("name") or a column ("table.column"). Only what's
    missing counts: a table, column or index the database has besides, or one it keeps differently, doesn't."""
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    import app.models  # noqa: F401  (registers every table)
    from app.db import Base

    context = MigrationContext.configure(conn, opts={"compare_type": False, "compare_server_default": False})
    out = []
    for diff in compare_metadata(context, Base.metadata):
        if isinstance(diff, tuple) and diff[0] == "add_table":
            out.append(diff[1].name)
        elif isinstance(diff, tuple) and diff[0] == "add_column":
            out.append(f"{diff[2]}.{diff[3].name}")
    return sorted(out)


def runs_on(conn: Connection) -> bool:
    """Whether this code runs on the database as it is though it can't migrate it: it's at a version this code doesn't
    know, and nothing this code needs is missing (a way back, docs/undo.md)."""
    return bool(unknown(conn)) and not missing(conn)
