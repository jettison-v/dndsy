"""One copy of the app at a time: the loops that start with the app (the Inbox digest, nobody's-listening, the Sentry
look, unwatched sheets) each run their look only where it holds a Postgres advisory lock, so two copies (during a
deploy, or a second replica) never send the same email twice or read the same sheet twice (the backend look-back's LB4,
Brett's pick Nov 25: one way to do it, not four copies).

The lock is held on its own connection and outlives the transaction, so nothing stays open while the look waits on
D&D Beyond, Sentry or the mail service. Each loop keeps its own lock number (`LOCK` in its module); tests/test_single.py
keeps them apart. The jobs queue that runs one job at a time across every worker (Claude's drafting) holds its lock the
same way, `held`, for as long as its job runs (app/worker.py; issues 179 and 259).
"""

import asyncio
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import func, select
from sqlalchemy.orm import Session

log = logging.getLogger("askdnd.single")


@contextmanager
def held(engine, lock: int) -> Iterator[bool]:
    """Whether this copy holds `lock` (True) or another does (False), for as long as the block runs: on a connection of
    its own, outliving every transaction, let go at the end. A copy that dies lets go with its connection, so a lock is
    never left behind; one that can't say it let go drops that connection rather than hand it back holding the lock.
    (A connection cut while it holds the lock lets go too, unnoticed: on Railway's private network, with nothing between
    the worker and Postgres to end an idle connection, that's a database restart, which ends the job's own work as well.)"""
    hold = engine.connect()
    try:
        got = bool(hold.execute(select(func.pg_try_advisory_lock(lock))).scalar())
        hold.commit()  # (the lock outlives the transaction: nothing stays open while the work runs)
    except Exception:  # (perhaps after taking it: never handed back to the pool holding it, where the lock's reentrant)
        hold.invalidate()
        hold.close()
        raise
    try:
        yield got
    finally:
        if got:
            try:
                hold.execute(select(func.pg_advisory_unlock(lock)))
                hold.commit()
            except Exception:
                log.warning("Letting go of lock %s didn't save: its connection is dropped instead", lock, exc_info=True)
                hold.invalidate()
        hold.close()


def alone[T](lock: int, work: Callable[[Session], T], otherwise: T) -> T:
    """Run `work` with a session of its own while this copy holds `lock`; `otherwise` when another copy does."""
    from app.db import SessionLocal, engine

    with held(engine, lock) as got:
        if not got:
            return otherwise
        with SessionLocal() as db:
            return work(db)


async def every(seconds: float, run_once: Callable[[], object], what: str) -> None:
    """A look every `seconds`, on a worker thread (never the event loop), never stopping on an error."""
    while True:
        await asyncio.sleep(seconds)
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            log.warning("%s failed this time", what, exc_info=True)
