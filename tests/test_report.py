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


def test_the_command_itself_runs_read_only(db, monkeypatch):
    """main() reads on a connection the database holds read-only for every transaction: a write is refused, even after
    a commit inside it (the independent review of #624)."""
    url = db.get_bind().engine.url.render_as_string(hide_password=False)
    monkeypatch.setattr(report, "_url", lambda: url)
    monkeypatch.setattr(sys, "argv", ["report"])

    def writes(s):
        s.commit()  # (a commit somewhere inside: the next transaction is read-only too)
        s.execute(text("CREATE TEMP TABLE report_probe (x int)"))
        return []

    monkeypatch.setattr(report, "lines", writes)
    with pytest.raises(DBAPIError):
        report.main()
    monkeypatch.setattr(report, "lines", lambda s: ["fine"])
    assert report.main() == 0


def test_a_failed_job_says_only_its_kind():
    assert report._error_kind("Timed out") == "Timed out" and report._error_kind("Interrupted") == "Interrupted"
    assert report._error_kind("httpx.ReadTimeout: read timed out at https://x.test") == "httpx.ReadTimeout"
    assert report._error_kind("ValueError: no sheet for lee@example.com") == "ValueError"
    assert report._error_kind("Cole: no sheet") == "an error (its kind not said)"  # (a name before a colon never shows)
    assert report._error_kind("") == "(no error kept)"


def test_it_takes_no_arguments(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["report", "--anything"])
    assert report.main() == 2
