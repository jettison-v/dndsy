"""One copy of the app at a time (app/single.py; the backend look-back's LB4): each loop's look runs only where its
advisory lock is held, and no two loops share a lock number (one would silently skip the other's look)."""

from sqlalchemy import func, select, text

from app import digest, drafts, single, speed, unwatched
from app.fft import sentry_in, wv


def test_every_loop_has_its_own_lock():
    locks = [digest.LOCK, unwatched.LOCK, sentry_in.LOCK, speed.LOCK, wv.LOCK, drafts.LOCK]  # (drafts: the queue that runs alone)
    assert len(set(locks)) == len(locks)


def test_a_look_runs_only_where_its_lock_is_held(db):
    from app.db import engine

    with engine.connect() as other:
        assert other.execute(select(func.pg_try_advisory_lock(sentry_in.LOCK))).scalar()
        other.commit()
        try:
            assert single.alone(sentry_in.LOCK, lambda db: "ran", "elsewhere") == "elsewhere"
        finally:
            other.execute(select(func.pg_advisory_unlock(sentry_in.LOCK)))
            other.commit()
    assert single.alone(sentry_in.LOCK, lambda db: "ran", "elsewhere") == "ran"


def gone(engine, pid: int) -> None:
    """Waits until the database's process for connection `pid` has ended (it ends a moment after the client lets go)."""
    import time

    for _ in range(200):
        with engine.connect() as c:
            if not c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE pid = :p"), {"p": pid}).scalar():
                return
        time.sleep(0.05)
    raise AssertionError(f"the database's process {pid} never ended")


def test_a_holder_that_dies_lets_go_and_a_lock_is_never_handed_back_held(db):
    """`single.held` (the draft queue holds it while a draft runs, issues 179 and 259): a worker that dies lets go with
    its connection; one whose let-go doesn't save drops that connection rather than return it to the pool still holding
    the lock (the next to borrow it would hold the drafts' queue without knowing)."""
    from app.db import engine

    holder = engine.connect()
    assert holder.execute(select(func.pg_try_advisory_lock(drafts.LOCK))).scalar()
    pid = holder.execute(select(func.pg_backend_pid())).scalar()
    holder.commit()
    with single.held(engine, drafts.LOCK) as got:
        assert not got
    holder.invalidate()  # (its worker died: the connection is gone)
    holder.close()
    gone(engine, pid)  # (Postgres lets go of its locks once that connection's own process has ended, a moment later)
    with single.held(engine, drafts.LOCK) as got:
        assert got
    said = []

    class Conn:
        def execute(self, q):
            if "unlock" in str(q):
                raise RuntimeError("the database blinked")
            return type("R", (), {"scalar": lambda self: True})()

        def commit(self):
            pass

        def invalidate(self):
            said.append("invalidated")

        def close(self):
            said.append("closed")

    with single.held(type("E", (), {"connect": lambda self: Conn()})(), drafts.LOCK) as got:
        assert got
    assert said == ["invalidated", "closed"]


def test_one_way_to_send_an_email(monkeypatch):
    """app/mail.py: every email is sent the same way; one a person can stop carries the one-click unsubscribe headers,
    one that can't carries none."""
    import json

    from app import mail

    sent = []

    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(mail.urllib.request, "urlopen", lambda req, timeout: (sent.append(json.loads(req.data)), Answer())[1])
    base = {"subject": "s", "html": "<p>h</p>", "text": "h"}
    assert mail.send("someone@example.com", base | {"stop": "https://askdnd.test/stop/1"})
    assert mail.send("someone@example.com", base)
    assert sent[0]["headers"]["List-Unsubscribe"] == "<https://askdnd.test/stop/1>" and "headers" not in sent[1]
    assert digest.SEND is mail.send
