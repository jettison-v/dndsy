"""Database engine and per-request sessions."""

import re
import time
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app import config, timing


class Base(DeclarativeBase):
    pass


# 30 connections at most, one each for most of FastAPI's 40 worker threads (Sentry ASKDND-V2-7, 2026-11-02: the default
# 15 ran out while requests held theirs through a read of D&D Beyond, which now reads a class's spell lists once in 6
# hours). Beta's Postgres allows 100: room for a second copy while a deploy overlaps, the backup job and the listener.
engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, pool_size=10, max_overflow=20, hide_parameters=True) if config.DATABASE_URL else None
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
# The event loop's own way in (app/access.py, the sign-in check every page and middleware makes): a connection of its
# own each time, never one from the pool. Worker threads give pool connections back only through the loop, so the loop
# waiting for one froze the whole server for 37 seconds (Sentry ASKDND-V2-P, Nov 8). Nothing else may use it.
loop_engine = create_engine(config.DATABASE_URL, poolclass=NullPool, hide_parameters=True) if config.DATABASE_URL else None
LoopSession = sessionmaker(bind=loop_engine, expire_on_commit=False)


def _read_starts(conn, cursor, statement, parameters, context, executemany):
    conn.info.setdefault("askdnd_read_at", []).append(time.monotonic())


def _read_ends(conn, cursor, statement, parameters, context, executemany):
    starts = conn.info.get("askdnd_read_at")
    if starts:
        timing.read(time.monotonic() - starts.pop())


# Every read's time, to the request in hand (app/timing.py; outside a request it does nothing). On every engine, so the
# tests' own one counts too.
event.listen(Engine, "before_cursor_execute", _read_starts)
event.listen(Engine, "after_cursor_execute", _read_ends)


@event.listens_for(Engine, "handle_error")
def _read_failed(context) -> None:  # (a read that failed never leaves its start behind for the next one)
    conn = context.connection
    starts = conn.info.get("askdnd_read_at") if conn is not None else None
    if starts:
        starts.pop()


# Postgres quotes what it refused after its first line (DETAIL: the whole row; CONTEXT, LINE: a piece of it), or at the
# end of the first after a colon (a value that isn't a number): a recap, a note, an email.
QUOTED = re.compile(r"\n(?:DETAIL|CONTEXT|HINT|LINE \d+)\b.*|: \".*", re.S)


@event.listens_for(Engine, "handle_error")
def _never_quoted(context) -> None:
    """A database error says what went wrong, never the words being saved, wherever it's shown after (Sentry, Railway's
    logs, a job on Sync). `hide_parameters` does the same for SQLAlchemy's own line."""
    for e in (context.original_exception, context.sqlalchemy_exception):
        if e is not None and e.args and isinstance(e.args[0], str):
            e.args = (QUOTED.sub("", e.args[0]), *e.args[1:])


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one database session per request. Its connection is taken at once, timed, so a slow request
    says whether it waited for one (app/timing.py: the pool running out looks like a slow server with nothing to do)."""
    timing.started()
    with SessionLocal() as session:
        with timing.step("waiting for a database connection"):
            session.connection()
        yield session
