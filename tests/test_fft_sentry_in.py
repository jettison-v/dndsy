"""Errors at the table, sent on (app/fft/sentry_in.py; Roadmap item 42, Brett's pick 4A on Talking both ways, Nov 24): once
a day askdnd asks Sentry for new unresolved errors and sends each to Workshop Vibes as a note from askdnd, once each,
where an admin files it; Sentry not answering is a quiet run, never a crash."""

from datetime import timedelta

from sqlalchemy import select

from app import config
from app.fft import rules, sentry_in, wv
from app.fft.models import NoteIssue, SentNote

ERR = {"id": "501", "title": "KeyError: 'hp'", "culprit": "app/hit_points.py in window", "count": "7", "userCount": 2,
       "firstSeen": "2026-11-24T18:02:11Z", "permalink": "https://sentry.example/issues/501/"}


def test_new_errors_are_sent_once_each_as_notes(db, monkeypatch):
    monkeypatch.setattr(sentry_in, "FETCH", lambda: [ERR])
    made = sentry_in.run(db)
    n = db.get(SentNote, made[0])
    assert n.text.startswith("Error: KeyError: 'hp'") and n.context["app"] == "sentry" and n.page == "Sentry"
    assert "7 times, 2 people" in n.text and ERR["permalink"] in n.text and n.context[wv.OUTBOX] is True
    assert wv.person(n) == {"external_id": "app:sentry", "first_name": "Sentry"} and db.scalar(select(NoteIssue)) is None
    assert sentry_in.run(db) == []  # (once a day)
    assert sentry_in.run(db, now=rules.now() + timedelta(days=1)) == []  # (the same error isn't sent twice)


def test_sentry_not_answering_sends_nothing_and_waits_a_day(db, monkeypatch):
    def down():
        raise TimeoutError

    monkeypatch.setattr(sentry_in, "FETCH", down)
    assert sentry_in.run(db) == [] and db.scalar(select(SentNote)) is None
    monkeypatch.setattr(sentry_in, "FETCH", lambda: [ERR])
    assert sentry_in.run(db) == []  # (its look counted: tomorrow's tries again)
    assert len(sentry_in.run(db, force=True)) == 1


def test_off_without_its_key_and_on_staging(monkeypatch):
    for k in ("SENTRY_READ_TOKEN", "SENTRY_ORG", "SENTRY_PROJECT"):
        monkeypatch.delenv(k, raising=False)
    assert not sentry_in.enabled()
    for k in ("SENTRY_READ_TOKEN", "SENTRY_ORG", "SENTRY_PROJECT"):
        monkeypatch.setenv(k, "x")
    assert sentry_in.enabled()
    monkeypatch.setattr(config, "STAGING", True)
    assert not sentry_in.enabled()


def test_the_live_tests_misses_are_left_out(monkeypatch):
    """The Mac Mini's live test reports its misses to Sentry (environment live-test); they reach Claude on their issue
    already, so the daily look asks Sentry without them (Brett, Dec 9, issue 356)."""
    import io
    import json
    import urllib.parse

    for k in ("SENTRY_READ_TOKEN", "SENTRY_ORG", "SENTRY_PROJECT"):
        monkeypatch.setenv(k, "x")
    asked = []

    def answer(req, timeout=None):
        asked.append(req.full_url)
        return io.BytesIO(json.dumps([ERR]).encode())

    monkeypatch.setattr(sentry_in.urllib.request, "urlopen", answer)
    assert sentry_in._fetch() == [ERR]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(asked[0]).query)["query"][0]
    assert "!environment:live-test" in query.split() and "is:unresolved" in query.split()
