"""Error reporting (VTT 0.9, app/errors.py): off without SENTRY_DSN; when on, what's sent is the error, never the
private things around it (request bodies, cookies, query strings, local variables, emails); pages' JavaScript errors
come back through askdnd, signed in, trimmed and rate-limited."""

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from app import errors
from tests.test_table_rolls import table


class Captured(Transport):
    """Stands in for Sentry's transport: keeps what would have been sent."""

    def __init__(self, options):
        super().__init__(options)
        self.events = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type in ("event", "error"):
                self.events.append(item.payload.json)


@pytest.fixture
def sentry(monkeypatch):
    """Sentry started as askdnd starts it, with the stand-in as its transport from the first moment: swapped in after
    the start, the real one had already queued what it would send, and sent it to the made-up address later, in some
    later test (Nov 13, found by mutation testing's other order)."""
    monkeypatch.setenv("SENTRY_DSN", "https://key@o0.ingest.sentry.io/0")
    sent = Captured(None)
    real_init = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda *a, **k: real_init(*a, **{**k, "transport": sent}))
    assert errors.setup()
    assert sentry_sdk.get_client().transport is sent
    yield sent
    sentry_sdk.get_client().close()
    real_init()  # no DSN: reporting off again
    errors._state["on"] = False
    errors._recent.clear()


def test_off_without_a_dsn(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert not errors.setup() and not errors.on()


def test_what_leaves_is_the_error_not_whats_around_it():
    event = {
        "request": {"url": "https://beta.askdnd.ai/characters/1/plan?q=secret#x", "method": "POST", "data": "transcript text",
                    "cookies": {"session": "abc"}, "query_string": "q=secret",
                    "headers": {"Cookie": "session=abc", "User-Agent": "Chrome", "Referer": "https://beta.askdnd.ai/?open=4"}},
        "user": {"email": "pat@example.com", "ip_address": "1.2.3.4"},
        "exception": {"values": [{"value": "(psycopg.errors.NotNullViolation) null value in column\nDETAIL:  Failing row contains (my secret plan).\n[SQL: INSERT]",
                                  "stacktrace": {"frames": [{"function": "f", "vars": {"notes": "my secret plan"}}]}}]},
    }
    out = errors._scrub(event)
    assert out["request"] == {"url": "https://beta.askdnd.ai/characters/1/plan", "method": "POST", "headers": {"User-Agent": "Chrome"}}
    assert out["user"] == {}
    assert out["exception"]["values"][0]["value"] == "(psycopg.errors.NotNullViolation) null value in column"
    assert "vars" not in out["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert errors._breadcrumb({"category": "query", "message": "SELECT notes"}) is None
    assert errors._breadcrumb({"type": "log", "category": "app.worker", "message": "Page error"}) is None
    assert errors._breadcrumb({"category": "httplib", "data": {"url": "https://x?y", "method": "GET", "status_code": 200}})["data"] == \
        {"method": "GET", "status_code": 200}


@pytest.mark.parametrize("sql", ["INSERT INTO campaigns (slug, name) VALUES ('my secret plan', NULL)", "SELECT 'my secret plan'::int",
                                 "SELECT '{\"term\": \"my secret plan'::jsonb", "SELECT secret_plan FROM campaigns"], ids=["row", "value", "json", "statement"])
def test_a_database_error_never_quotes_what_was_being_saved(db, sql):
    """A standing rule (CLAUDE.md › Privacy; the review of issue 258): Postgres quotes the row it refused, which went to
    Sentry, Railway's logs and Sync's failed jobs."""
    import traceback

    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from app import db as database

    with pytest.raises(DBAPIError) as failed, db.begin_nested():
        db.execute(text(sql))
    said = [str(failed.value.orig), str(failed.value.args[0])]
    assert all(said) and "secret plan" not in "".join(said) and "DETAIL" not in "".join(said)
    # (the statement itself is the code's own text: what's saved goes beside it, and that's hidden)
    assert "my secret plan" not in "".join(traceback.format_exception(failed.value)).replace(sql, "")
    assert all(e is None or e.hide_parameters for e in (database.engine, database.loop_engine))


def test_a_server_error_reaches_sentry_without_its_local_variables(sentry):
    def recap():
        notes = "my " + "secret plan"  # noqa: F841 - a local that must not be sent (the source line itself is public)
        raise ValueError("Couldn't draft the recap")

    try:
        recap()
    except ValueError:
        sentry_sdk.capture_exception()
    (event,) = sentry.events
    assert event["exception"]["values"][0]["value"] == "Couldn't draft the recap"
    frames = event["exception"]["values"][0]["stacktrace"]["frames"]
    assert frames and not any("vars" in f for f in frames)  # no local variables, so the plan stays here


def test_a_browser_that_went_away_isnt_an_error(sentry):
    """Sentry ASKDND-V2-E (Nov 2): a tab closed while its request was still being read showed up as askdnd's error."""
    from starlette.requests import ClientDisconnect

    try:
        raise ClientDisconnect()
    except ClientDisconnect:
        sentry_sdk.capture_exception()
    assert sentry.events == []


def test_a_pages_javascript_error_comes_home(table, sentry):
    from fastapi.testclient import TestClient

    from app.main import app

    error = {"message": "x is undefined", "source": "/static/app.js?v=1", "line": 120, "column": 7,
             "stack": "TypeError at /static/app.js:120:7", "page": "/characters/1/battle?open=3"}
    assert TestClient(app).post("/errors/page", json=error).status_code == 401  # signed in only
    assert table["dm"].post("/errors/page", json=error).status_code == 204
    (event,) = sentry.events
    assert event["message"] == "Page error: x is undefined" and event["tags"]["page"] == "/characters/1/battle"
    assert event["tags"]["source"] == "page" and event["extra"]["where"] == "/static/app.js?v=1:120:7"
    assert event["user"] == {"role": "DM"}  # the role, never the email
    assert event["tags"]["page_version"] == "unknown" and event["tags"]["old_page"] == "no"
    table["dm"].post("/errors/page", json={**error, "message": "z", "v": "0ld"})
    assert sentry.events[-1]["tags"]["old_page"] == "yes"  # a tab opened before a deploy runs the old app.js
    assert table["player"].post("/errors/page", json={**error, "message": "y" * 5000}).status_code == 204
    assert len(sentry.events[-1]["message"]) < 400  # trimmed
    for _ in range(errors.PAGE_LIMIT):
        table["player"].post("/errors/page", json=error)
    assert table["player"].post("/errors/page", json=error).status_code == 429  # a page erroring in a loop can't flood it
