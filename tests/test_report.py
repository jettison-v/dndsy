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
    said = "\n".join(report.lines(db))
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


def test_it_takes_no_arguments(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["report", "--anything"])
    assert report.main() == 2
