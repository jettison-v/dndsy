"""The worker: takes background jobs (app/jobs.py) one at a time per queue and runs them (Roadmap item 43; Brett's pick
LB1, Nov 25; docs/plans/2026-11-25-jobs-and-worker.md).

It runs two ways, from the same code:
- **its own process** (`uv run python -m app.worker`): the `askdnd-worker` service on Railway, so a deploy of the web
  app no longer stops work half done;
- **inside the web app** (`JOBS_RUNNER=inline`, the default locally, in tests and on staging): the same lanes on
  threads started at startup, never on the event loop.

Each queue is a lane on its own thread: it waits for a `pg_notify('askdnd_jobs', queue)` or a short poll, takes the
next job, beats every 15 seconds while it runs (on its own connection), and finishes or fails it, fenced on its
attempt. A queue whose jobs run alone (Claude's drafting) is taken only while the lane holds its advisory lock, kept
until the job ends, so two workers never draft at once: an old one draining through a deploy and the new one (issue
259), or a worker still running a draft that timed out and the next draft asked for (issue 179). One lane also gives up
on silent jobs and forgets old ones. On SIGTERM (a deploy) it stops taking jobs, lets the one running finish within the
drain, and otherwise puts it back for the next worker.

The worker never runs migrations: at startup it waits, however long, until the database has its migration (its head,
or a newer one this code doesn't know: a later deploy's, which only adds, issue 294).
"""

import logging
import os
import signal
import threading
import time
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app import jobs

log = logging.getLogger("askdnd.worker")
POLL_SECONDS = 5  # (a lane looks again this often even without a notify: a job due later, a notify missed)
HOUSEKEEP_SECONDS = 30  # (how often silent jobs are given up on; old ones are forgotten hourly)
DRAIN_SECONDS = int(os.getenv("RAILWAY_DEPLOYMENT_DRAINING_SECONDS", "300") or 300)


def runner() -> str:
    """Where jobs run: "inline" (threads in the web app) or "worker" (the separate service)."""
    return (os.getenv("JOBS_RUNNER") or "inline").strip().lower()


_serving: set[str] = set()  # (the queues this copy's lanes serve)


def serving(queue: str) -> bool:
    """Whether a lane of this copy serves the queue now."""
    return queue in _serving


class Lane:
    """One queue, served one job at a time on its own thread."""

    def __init__(self, queue: str, session_factory, stop: threading.Event, who: str, beats: bool = True):
        self.queue, self.factory, self.stop, self.who = queue, session_factory, stop, who
        self.beats = beats  # (off where the lane runs on a request's own session: one Session is never shared with a beat
        # thread, issue 156; such a job is short, well inside the lease)
        self.wake = threading.Event()
        self.current: dict | None = None
        self.last: tuple[str, str] | None = None  # (the last job's kind and how it ended: the loop's gap or rest)

    def run_once(self) -> bool:
        """Take and run one job; False when there was none (or, on a queue that runs alone, another worker has it)."""
        lock = jobs.alone(self.queue)
        if not lock:
            return self._take()
        with self.factory() as db:
            engine = db.get_bind().engine
        from app import single

        with single.held(engine, lock) as mine:  # (held until its job ends: issues 179 and 259)
            if not mine:
                return False
            ran = self._take()
        if ran:  # (let go: a lane on another worker waiting for the queue takes the next now, not at its next look)
            try:
                with self.factory() as db:
                    db.execute(text("SELECT pg_notify('askdnd_jobs', :queue)"), {"queue": self.queue})
                    db.commit()
            except Exception:
                log.warning("Couldn't say the %s queue is free", self.queue, exc_info=True)
        return ran

    def _take(self) -> bool:
        with self.factory() as db:
            job = jobs.claim(db, self.queue, self.who)
        if job is None:
            return False
        self.current = job
        kind = jobs.KINDS.get(job["kind"])
        beating = threading.Event()
        if self.beats:
            threading.Thread(target=self._beat, args=(job, beating), daemon=True).start()
        try:
            try:
                with self.factory() as db:
                    result = kind.run(db, job["payload"] or {})
                    db.commit()
            except Exception as e:  # (any failure is the job's, recorded on it; the lane goes on)
                log.warning("Job %s (%s) failed: %s", job["id"], job["kind"], e, exc_info=not isinstance(e, jobs.Expected))
                with self.factory() as db:
                    jobs.fail(db, job["id"], job["attempts"], str(e) if isinstance(e, jobs.Expected | jobs.Final) else f"{type(e).__name__}: {e}",
                              retry=not isinstance(e, jobs.Final))
                self.last = (job["kind"], "failed")
                return True
            # (done: saying so is tried again, never taken for the job failing, which would run it, and pay for it, twice;
            # issue 154)
            self._finish(job, result)
            self.last = (job["kind"], "done")
        finally:
            beating.set()
            self.current = None
        return True

    def _finish(self, job: dict, result: dict | None, tries: int = 7) -> None:
        """Done saved, tried for about a minute (its beat goes on meanwhile, so it isn't given up on and run again)."""
        for n in range(tries):
            try:
                with self.factory() as db:
                    try:
                        jobs.finish(db, job["id"], job["attempts"], result)
                    except Exception:
                        db.rollback()  # (the session is fit for the next try: the review of Nov 27)
                        raise
                return
            except Exception:
                log.warning("Job %s ran, but saying so didn't save (try %s of %s)", job["id"], n + 1, tries, exc_info=n == tries - 1)
                if not self.beats and n >= 1:  # (a request's own session: one more try, never a minute's wait inside a request)
                    return
                if n < tries - 1:
                    time.sleep(min(2 ** n, 20))  # (1, 2, 4, 8, 16, 20 seconds)

    def _beat(self, job: dict, done: threading.Event) -> None:
        while not done.wait(jobs.BEAT_SECONDS):
            try:
                with self.factory() as db:
                    if not jobs.beat(db, job["id"], job["attempts"]):
                        return
            except Exception:
                log.warning("A heartbeat for job %s didn't save", job["id"], exc_info=True)

    def loop(self) -> None:
        _serving.add(self.queue)
        try:
            broken = 0  # (looks in a row that couldn't reach the queue: the database away, or a deploy's migration not run yet)
            while not self.stop.is_set():
                try:
                    if self.run_once():
                        broken = 0
                        self.stop.wait(self.pause())
                        continue
                    broken = 0
                except Exception:
                    broken += 1
                    if broken == 1:  # (said once, not every look: Sentry hears it once)
                        log.exception("The %s lane couldn't take a job", self.queue)
                self.wake.wait(min(POLL_SECONDS * 2 ** min(broken, 4), 60) if broken else POLL_SECONDS)
                self.wake.clear()
        finally:
            _serving.discard(self.queue)

    def pause(self) -> float:
        """After a job: its kind's rest when it failed, else its gap (D&D Beyond asked at most once a second)."""
        kind = jobs.KINDS.get(self.last[0]) if self.last else None
        if kind is None:
            return 0
        return kind.rest if self.last[1] == "failed" else kind.gap


_STUCK_SAID: dict[str, float] = {}  # (a queue that runs alone, and when its wait was last said: once an hour at most)


def housekeep(session_factory) -> None:
    with session_factory() as db:
        jobs.reap(db)
        if datetime.now(UTC).minute == 0:
            jobs.sweep(db)
        stuck(db)


def stuck(db, now: float | None = None) -> list[str]:
    """A queue that runs one job at a time (`Kind.alone`: drafts) whose next job has waited a whole time limit past its
    time: its lock is still held, most likely by a job that went on past its own limit on some worker, and drafting
    stops until that ends or its worker restarts. Said to Sentry (an error), once an hour (the review of #640)."""
    now = time.monotonic() if now is None else now
    said = []
    for queue in {k.queue for k in jobs.KINDS.values() if k.alone}:
        limit = max(k.timeout.total_seconds() for k in jobs.KINDS.values() if k.queue == queue)
        if jobs.due(db, queue, waited=limit) and now - _STUCK_SAID.get(queue, -1e9) >= 3600:
            _STUCK_SAID[queue] = now
            log.error("The %s queue has waited over %d minutes: a job past its time limit still holds it on a worker "
                      "(restart askdnd-worker if it doesn't end)", queue, limit // 60)
            said.append(queue)
    return said


def start(session_factory, stop: threading.Event, who: str | None = None) -> list[Lane]:
    """Start a lane per queue the registered kinds use, and the housekeeping, on threads. Returns the lanes."""
    jobs.load_kinds()
    if not jobs.KINDS:
        return []  # (no kind of job yet: nothing to run)
    who = who or jobs.me()
    lanes = [Lane(q, session_factory, stop, who) for q in sorted({k.queue for k in jobs.KINDS.values()})]
    for lane in lanes:
        threading.Thread(target=lane.loop, name=f"jobs-{lane.queue}", daemon=True).start()

    def keep() -> None:
        while not stop.wait(HOUSEKEEP_SECONDS):
            try:
                housekeep(session_factory)
            except Exception:
                log.warning("Housekeeping the jobs failed", exc_info=True)

    threading.Thread(target=keep, name="jobs-housekeeping", daemon=True).start()
    threading.Thread(target=_listen, args=(lanes, stop), name="jobs-listen", daemon=True).start()
    return lanes


def _listen(lanes: list[Lane], stop: threading.Event) -> None:
    """Wake a lane as soon as a job is added to its queue (LISTEN askdnd_jobs), rather than at its next poll."""
    try:
        import psycopg

        from app import config

        url = config.DATABASE_URL.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("LISTEN askdnd_jobs")
            by_queue = {lane.queue: lane for lane in lanes}
            while not stop.is_set():
                for note in conn.notifies(timeout=POLL_SECONDS, stop_after=1):
                    lane = by_queue.get(note.payload)
                    if lane:
                        lane.wake.set()
    except Exception:
        log.warning("The jobs listener stopped; lanes poll instead", exc_info=True)


def heartbeat(session_factory, waiting: str | None = None, now: datetime | None = None) -> None:
    """The worker is alive: when and which version (Backstage and /health read it). `waiting`: it has started but
    can't take jobs yet (the deploy's migration): it keeps the last working beat's time, so the web app still covers
    for it, and says why and when, so the web app's Watch holds its error meanwhile (issue 133)."""
    import json

    from app.models import ToolSetting

    at = (now or datetime.now(UTC)).isoformat()
    with session_factory() as db:
        if waiting:
            seen = worker_seen(db) or {}
            since = seen.get("waiting_since") if seen.get("waiting") == waiting else None
            said = json.dumps({**{k: seen[k] for k in ("at", "version", "who") if k in seen}, "waiting": waiting,
                               "waiting_at": at, "waiting_since": since or at})
        else:
            said = json.dumps({"at": at, "version": jobs.version(), "who": jobs.me()})
        row = db.get(ToolSetting, "jobs_worker")
        if row is None:
            db.add(ToolSetting(key="jobs_worker", value=said))
        else:
            row.value = said
        db.commit()


def worker_seen(db: Session) -> dict | None:
    """When the worker last beat, and its version (None if it never has)."""
    import json

    from app.models import ToolSetting

    row = db.get(ToolSetting, "jobs_worker")
    try:
        return json.loads(row.value) if row and row.value else None
    except ValueError:
        return None


FALLBACK_QUEUES = ("ddb",)  # (what the web app runs itself while the worker is away: sheets can't wait; drafts can)
QUIET_SECONDS = 90  # (a worker not heard from for this long is away)
TELL_AFTER = 300  # (away this long: an error for Sentry, once)
WAIT_BELIEVED = 900  # (a worker waiting for a migration this long is away after all: the web app's deploy didn't migrate)


def quiet_for(seen: dict | None, now: datetime | None = None) -> float:
    """Seconds since the worker last beat (infinite when it never has)."""
    if not seen or not seen.get("at"):
        return float("inf")
    try:
        at = datetime.fromisoformat(seen["at"])
    except ValueError:
        return float("inf")
    return ((now or datetime.now(UTC)) - at).total_seconds()


class Watch:
    """The web app's eye on the worker, where jobs run in it (`JOBS_RUNNER=worker`): while it's away (quiet for
    QUIET_SECONDS) the web app serves the D&D Beyond reads itself, so the table never waits on a worker; drafts wait for
    it (they spend, and they'd only be cut off by the web app's own deploys). Away TELL_AFTER: one error for Sentry."""

    def __init__(self, session_factory, who: str | None = None):
        self.factory, self.who = session_factory, (who or jobs.me()) + ":fallback"
        self.covering: threading.Event | None = None
        self.told = False

    def look(self, now: datetime | None = None) -> str:
        """One look: "covering" (the web app serves the reads), "worker" (the worker does), or "same"."""
        with self.factory() as db:
            seen = worker_seen(db)
        quiet = quiet_for(seen, now)
        waiting = (bool(seen and seen.get("waiting")) and quiet_for({"at": seen.get("waiting_at")}, now) <= QUIET_SECONDS
                   and quiet_for({"at": seen.get("waiting_since")}, now) <= WAIT_BELIEVED)
        if quiet > QUIET_SECONDS and self.covering is None:
            self.covering = threading.Event()
            for q in FALLBACK_QUEUES:
                lane = Lane(q, self.factory, self.covering, self.who)
                threading.Thread(target=lane.loop, name=f"jobs-{q}-fallback", daemon=True).start()
            log.warning("The worker hasn't been heard from for %s seconds: the web app reads D&D Beyond itself meanwhile", int(min(quiet, 10**9)))
            changed = "covering"
        elif quiet <= QUIET_SECONDS and self.covering is not None:
            self.covering.set()
            self.covering, self.told = None, False
            log.info("The worker is back: it reads D&D Beyond again")
            changed = "worker"
        else:
            changed = "same"
        if self.covering is not None and quiet > TELL_AFTER and not self.told and not waiting:  # (a deploy's migration: not away)
            self.told = True
            log.error("The jobs worker has been away for over %s minutes (askdnd-worker on Railway): drafts wait for it", TELL_AFTER // 60)
        return changed

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(30):
            try:
                self.look()
                if self.covering is not None:  # (the worker away: its silent jobs are given up on here too, so a read it
                    housekeep(self.factory)  # held isn't left running for good, blocking that sheet's next; issue 152)
            except Exception:
                log.warning("Looking for the worker failed this time", exc_info=True)
        if self.covering is not None:
            self.covering.set()


def wait_for_migrations(engine, head: str, beat=None, runs_on=None) -> None:
    """The worker never migrates: it waits until the web app's deploy has (the database's head is its own), saying so
    with `beat` meanwhile (issue 133: a deploy with a migration read as the worker gone for five minutes). It waits as
    long as that takes, never giving up (issue 294: after ten minutes it stopped, and Railway started it again to wait
    from the start); the web app's Watch says when a wait is too long to believe. After a way back (docs/undo.md), or
    while the web app's newer deploy is ahead of it, the database stays at a version this code doesn't know: it goes on
    then, as the web app's start does, when nothing this code needs is missing (`runs_on`, app/db_version.py; issue
    351)."""
    if runs_on is None:
        from app import db_version

        runs_on = db_version.runs_on
    beaten = None
    while True:
        with engine.connect() as conn:
            now = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            if now == head:
                return
            if runs_on(conn):
                log.warning("The database is at %s, which this code doesn't know, and has all it needs: a way back. Going on.", now)
                return
        if beat is not None and (beaten is None or time.monotonic() - beaten >= jobs.BEAT_SECONDS):
            beaten = time.monotonic()
            try:
                beat()
            except Exception:
                log.warning("Saying the worker waits for the migration didn't save", exc_info=True)
        time.sleep(5)


def main() -> None:  # pragma: no cover  (the service's own start; its parts are tested)
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app import realtime
    from app.db import SessionLocal, engine

    logging.basicConfig(level=logging.INFO)
    realtime.NOTIFY_ALWAYS = True  # (no listener here: its announcements go through Postgres to the web app's pages)
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    wait_for_migrations(engine, head, beat=lambda: heartbeat(SessionLocal, waiting="migration"))
    stop = threading.Event()
    lanes = start(lambda: Session(engine) if SessionLocal is None else SessionLocal(), stop)

    def stopping(*_):
        log.info("Stopping: no new jobs; the one running has %ss", DRAIN_SECONDS)
        stop.set()

    signal.signal(signal.SIGTERM, stopping)
    signal.signal(signal.SIGINT, stopping)
    while not stop.is_set():
        try:
            heartbeat(SessionLocal)
        except Exception:  # (a short database outage: the beat is missed, the worker goes on; issue 151: it ended main()
            log.warning("The worker's heartbeat didn't save", exc_info=True)  # without putting its job back)
        stop.wait(jobs.BEAT_SECONDS)
    deadline = time.monotonic() + max(DRAIN_SECONDS - 10, 0)
    while any(lane.current for lane in lanes) and time.monotonic() < deadline:
        time.sleep(1)
    for lane in lanes:  # (still running at the drain's end: back to the queue for the next worker)
        if lane.current:
            with SessionLocal() as db:
                jobs.put_back(db, lane.current["id"], lane.current["attempts"])


if __name__ == "__main__":  # pragma: no cover
    main()
