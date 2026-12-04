"""The read-only report (app/report.py): the one command Brett allows Claude on askdnd.ai's database."""

import sys

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import report


def test_it_counts_the_outbox_and_never_says_what_anyone_wrote(db):
    """A standing rule (Brett, Dec 3: one narrow, read-only way in): counts and times, never a note's words, a name or
    an email."""
    from app.fft import rules

    rules.send_note(db, user_id=None, first_name="Lee", role="player", kind="problem", text="Secret words about Cole",
                    context={"who": "lee@example.com"})
    db.flush()
    from app.models import Job

    db.add(Job(kind="ddb_refresh", queue="ddb", state="failed", error="ValueError: no sheet for lee@example.com (Cole)", label="x"))
    db.add(Job(kind="ddb_refresh", queue="ddb", state="failed", error="Couldn't read Lee's sheet at https://x.test/7", label="y"))
    db.flush()
    said = "\n".join(report.lines(db))
    assert "failed ddb_refresh" in said and "ValueError" in said and "Cole" not in said and "x.test" not in said
    assert "notes held to send: 1" in said and "notes refused: 0" in said and "Jobs, the last day" in said
    assert "Secret" not in said and "Lee" not in said and "@" not in said


def test_its_transaction_refuses_any_write(db):
    """The database itself holds the report's transaction read-only: a write inside it fails."""
    conn = db.get_bind().engine.connect()
    try:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        with pytest.raises(DBAPIError):
            conn.execute(text("CREATE TEMP TABLE report_probe (x int)"))
    finally:
        conn.rollback()
        conn.close()


def test_the_command_itself_runs_read_only(db, monkeypatch):
    """main() holds its own transaction read-only before it reads anything: a write inside it is refused."""
    from sqlalchemy.orm import sessionmaker

    from app import db as app_db

    monkeypatch.setattr(app_db, "SessionLocal", sessionmaker(bind=db.get_bind().engine))
    monkeypatch.setattr(sys, "argv", ["report"])
    monkeypatch.setattr(report, "lines", lambda s: [str(s.execute(text("CREATE TEMP TABLE report_probe (x int)")))])
    with pytest.raises(DBAPIError):
        report.main()
    monkeypatch.setattr(report, "lines", lambda s: ["fine"])
    assert report.main() == 0


def test_it_takes_no_arguments(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["report", "--anything"])
    assert report.main() == 2
