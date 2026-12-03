"""Comments and picks in either place, merged (item 39, 6 of 6; Brett, Nov 24: "I would like to be able to make updates
in either place and have them merge", his pick A on docs/mockups/pages-and-comments/): what Brett made on claude.ai
comes into askdnd when Claude checks in (rules.comments_in, rules.picks_in, POST /api/fft/docs/in, feedback.py sync), and
askdnd's go out for the page's own store (rules.doc_out); each copy keeps where it was made, so nothing comes in twice;
picked in both places, the newest wins."""

from datetime import UTC, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config
from app.db import get_db
from app.fft import rules
from app.fft.models import FftDocComment, FftEvent
from app.main import app

CLAUDE = "c" * 40
DOC = "docs/mockups/fft-round-2/index.html"


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_KEY", CLAUDE)
    monkeypatch.setenv("FFT_MINI_KEY", "m" * 40)
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def _asked(db):
    """The mockup's question, asked before the picks the tests bring in (picks older than a question never answer it:
    the review of #599)."""
    from datetime import datetime

    q = rules.ask(db, "claude", about="document", about_id=None, text="Which?", doc_path=DOC)
    q.created_at = datetime(2026, 11, 1, tzinfo=UTC)
    db.flush()
    return q


def _in(api, comments=(), picks=None, key=CLAUDE, doc=DOC):
    return api.post("/api/fft/docs/in", headers={"X-Fft-Key": key}, json={"doc": doc, "comments": list(comments), "picks": picks})


C1 = {"ext_id": "t1:1", "near": "Split into 3", "words": "Call it Approve.", "at": "2026-11-24T15:38:00Z"}
PICKS = {"picks": [{"name": "queue", "value": "quiet", "label": "1 A"}], "notes": "Looks right.", "at": "2026-11-24T15:47:00Z"}


def test_claude_ai_comments_come_in_once_and_go_with_the_picks_made_there(api, admin, db):
    q = _asked(db)
    db.flush()
    assert _in(api, [C1]).json()["comments"] == 1
    assert _in(api, [C1]).json()["comments"] == 0  # (claude.ai's mark: brought in once)
    c = db.scalar(select(FftDocComment))
    assert (c.origin, c.near, c.sent_at, c.user_id) == ("claude.ai", "Split into 3", None, None)
    rail = admin.get(f"/manage/testing/comments?doc={DOC}").text
    assert 'data-origin="claude.ai"' in rail and "data-comment-drop" not in rail  # (his, made elsewhere: shown, not taken back here)
    assert _in(api, picks=PICKS).json()["picks"] == "answered"
    db.refresh(q)
    db.refresh(c)
    assert q.answered_at.astimezone(UTC).isoformat()[:16] == "2026-11-24T15:47" and q.picks == PICKS["picks"]  # (when he made them)
    assert "(on claude.ai)" in q.answer_text and "Looks right." in q.answer_text and "Call it Approve." in q.answer_text
    assert c.sent_at is not None and c.question_id == q.id


def test_picks_in_askdnd_take_claude_ai_comments_along(admin, api, db):
    """Comments brought in from claude.ai wait with his own, and his Save my picks in askdnd sends them all."""
    q = _asked(db)
    db.flush()
    _in(api, [C1])
    admin.post("/manage/testing/comments", json={"doc": DOC, "x": 0.4, "y": 120, "near": "Round 2", "words": "Mine, in askdnd."})
    r = admin.post("/manage/testing/picks", json={"doc": DOC, "picks": PICKS["picks"], "notes": ""})
    assert r.json()["comments"] == 2
    db.refresh(q)
    assert "Pin 1 (on claude.ai) (near “Split into 3”): Call it Approve." in q.answer_text and "Mine, in askdnd." in q.answer_text


def test_picked_in_both_places_the_newest_wins(api, db):
    q = _asked(db)
    db.flush()
    rules.answer(db, "user:1", q, choice=None, text="Picks: 1 A", picks=PICKS["picks"])
    db.flush()
    changed = {"picks": [{"name": "queue", "value": "loud", "label": "1 B"}], "notes": "", "at": (rules.now() + timedelta(minutes=5)).isoformat()}
    older = changed | {"picks": [{"name": "queue", "value": "older", "label": "1 C"}], "at": (rules.now() - timedelta(days=1)).isoformat()}
    assert _in(api, picks=older).json()["picks"] == "older"
    assert _in(api, picks=PICKS | {"at": changed["at"]}).json()["picks"] == "same"
    assert _in(api, picks=changed).json()["picks"] == "changed"
    db.refresh(q)
    assert q.picks[0]["value"] == "loud" and "changed on claude.ai" in q.answer_text and "Before: Picks: 1 A" in q.answer_text
    assert db.query(FftEvent).filter_by(kind="picks_changed").count() == 1


def test_picks_as_claude_ais_store_keeps_them_come_in_with_the_pages_own_words(api, db):
    """The picks block saves answers/verdict on claude.ai as one value per question; brought in as it is, it answers the
    question with each option's words from the page itself (Roadmap item 50: 18 pages' picks were dropped as "none")."""
    q = _asked(db)
    db.flush()
    store = {"at": "2026-11-24T15:47:00Z", "shot": "browser", "queue": "quiet", "split": "", "notes": "Fine."}
    assert _in(api, picks=store).json()["picks"] == "answered"
    db.refresh(q)
    assert [p["name"] for p in q.picks] == ["queue", "split", "shot"]  # (the page's order)
    assert q.picks[0] == {"name": "queue", "value": "quiet", "label": "1 A · A quiet line, amber only when something waits too long"}
    assert q.picks[2]["label"] == "3 B · Take a screenshot lets the browser take the tab" and q.picks[1]["value"] == ""
    assert "my pick" not in q.answer_text and "Fine." in q.answer_text


def test_store_picks_without_the_page_still_read_as_their_values():
    from app.fft import store_picks

    got = store_picks.from_store({"n1": "workshop", "notes": "", "at": "2026-11-28T01:32:13Z"}, None)
    assert got == {"picks": [{"name": "n1", "value": "workshop", "label": ""}], "notes": "", "at": "2026-11-28T01:32:13Z"}
    assert store_picks.from_store(PICKS, "<p>") is PICKS and store_picks.from_store([], None) == {}
    odd = store_picks.from_store({"q": "gone"}, '<fieldset><legend>Q · Which</legend><label><input type="radio" name="q" value="kept"><span>A · Kept</span></label></fieldset>')
    assert odd["picks"] == [{"name": "q", "value": "gone", "label": ""}]  # (a value the page no longer offers: its bare value)


def test_askdnds_side_goes_out_for_claude_ai_and_only_its_own_comments(api, admin, db):
    q = _asked(db)
    db.flush()
    _in(api, [C1])
    admin.post("/manage/testing/comments", json={"doc": DOC, "x": 0.4, "y": 120, "near": "Round 2", "words": "Mine, in askdnd."})
    admin.post("/manage/testing/picks", json={"doc": DOC, "picks": PICKS["picks"], "notes": "A note."})
    out = api.get(f"/api/fft/docs/out?doc={DOC}", headers={"X-Fft-Key": CLAUDE}).json()
    assert [c["words"] for c in out["comments"]] == ["Mine, in askdnd."]  # (claude.ai's own stay there)
    assert out["picks"]["picks"] == PICKS["picks"] and out["picks"]["notes"] == "A note." and out["picks"]["at"]
    q.answer_text = "Picks: 1 A\n\nComments on the mockup:\nPin 1: x"
    db.flush()
    assert api.get(f"/api/fft/docs/out?doc={DOC}", headers={"X-Fft-Key": CLAUDE}).json()["picks"]["notes"] == ""  # (no notes: none)
    db.refresh(q)
    checked = api.get("/api/fft/docs/check", headers={"X-Fft-Key": CLAUDE}).json()["docs"]
    assert [d["doc"] for d in checked] == [DOC] and checked[0]["link"].startswith("https://claude.ai/")


def test_a_standing_rule_only_claudes_key_brings_things_in(api, db):
    """A standing rule (T6, a key per actor): no key, or the Mac Mini's, brings nothing in; a page not in Documents is
    turned away."""
    assert _in(api, [C1], key="").status_code == 404
    assert _in(api, [C1], key="m" * 40).status_code == 403
    assert _in(api, [C1], doc="docs/nowhere.html").status_code == 400
    assert db.scalar(select(FftDocComment)) is None


def _script(monkeypatch, tmp_path, looked_ago: float | None):
    import importlib.util
    import os
    import time
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("feedback", Path(__file__).resolve().parent.parent / "scripts" / "feedback.py")
    fb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fb)
    monkeypatch.setattr(fb, "CHECKED", tmp_path / ".claude-ai-checked")
    from app.fft import quiet

    monkeypatch.setattr(quiet, "FROM", 24)  # (no quiet hours, whatever the clock says: they have their own test)
    monkeypatch.setattr(quiet, "TO", 0)
    if looked_ago is not None:
        fb.CHECKED.touch()
        os.utime(fb.CHECKED, (time.time() - looked_ago,) * 2)
    monkeypatch.setattr(fb.time, "sleep", lambda s: None)
    return fb


def _args(**kw):
    return type("A", (), {"hours": 8, "wake": 10, "base": "", "listener": "", "every": 30, **kw})()


def test_the_listener_wakes_claude_to_check_claude_ai(monkeypatch, capsys, tmp_path):
    """claude.ai can't wake Claude for a plain comment, so the listener ends once --wake minutes (10 by default) have
    passed since Claude last looked there (`sync list`)."""
    fb = _script(monkeypatch, tmp_path, looked_ago=0)
    clock = iter([0.0, 0.0, 601.0, 601.0])
    monkeypatch.setattr(fb.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(fb, "_peek", lambda base, listener: {"items": []})
    fb.wait(_args())
    assert "claude.ai is due a look" in capsys.readouterr().out


def test_busy_askdnd_never_puts_off_the_look_at_claude_ai(monkeypatch, capsys, tmp_path):
    """Issue 132 (Nov 25): Brett's notes came every few minutes, each ending a wait before its 10 minutes, so his
    claude.ai comment waited an afternoon. The look is counted from the last one: overdue, a wait says so at once, and a
    wait that ends with news says it's due too."""
    fb = _script(monkeypatch, tmp_path, looked_ago=3600)
    monkeypatch.setattr(fb, "_peek", lambda base, listener: {"items": []})
    fb.wait(_args())
    assert "claude.ai is due a look" in capsys.readouterr().out
    monkeypatch.setattr(fb, "_event", lambda e: "  a note")
    now = [1_000_000.0]

    def news(base, listener):  # (a note arrives two minutes into the wait)
        now[0] += 120
        return {"items": [{"at": "2026-11-25T17:38:00Z"}]}

    monkeypatch.setattr(fb, "_peek", news)
    monkeypatch.setattr(fb.time, "time", lambda: now[0])
    monkeypatch.setattr(fb, "_checked_at", lambda: 1_000_000.0 - 9 * 60)  # (looked 9 minutes before the wait began)
    fb.wait(_args())
    out = capsys.readouterr().out
    assert "new in askdnd" in out and "claude.ai is due a look" in out
    monkeypatch.setattr(fb, "_checked_at", lambda: 1_000_000.0)  # (looked as the wait began: news alone)
    fb.wait(_args())
    assert "due a look" not in capsys.readouterr().out


def test_the_quiet_hours_look_at_claude_ai_once_an_hour():
    """Brett, Nov 28: overnight, a look every 10 minutes found nothing and cost his plan. From 11 PM to 7 AM (the table's
    time) claude.ai is looked at once an hour, the first look of the morning comes at 7, and the day keeps --wake. The
    listener asks the same rule Handoffs does (app/fft/quiet.py)."""
    import importlib.util
    from datetime import datetime
    from pathlib import Path

    from app.config import TABLE_TIME

    spec = importlib.util.spec_from_file_location("fb_quiet", Path(__file__).resolve().parent.parent / "scripts" / "feedback.py")
    fb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fb)

    def at(h, m, day=28):
        return datetime(2026, 11, day, h, m, tzinfo=TABLE_TIME).timestamp()

    assert fb._next_look(at(14, 0), 10) == at(14, 10)  # (the day: every 10 minutes)
    assert fb._next_look(at(22, 40), 10) == at(22, 50)  # (still the day when it is due)
    assert fb._next_look(at(22, 50), 10) == at(23, 50)  # (due at 11 PM: the quiet hours)
    assert fb._next_look(at(23, 30), 10) == at(0, 30, day=29)  # (across midnight)
    assert fb._next_look(at(2, 0), 10) == at(3, 0)
    assert fb._next_look(at(6, 30), 10) == at(7, 0)  # (never past 7 AM)
    assert fb._next_look(at(6, 55), 10) == at(7, 5)  # (due after 7: the day again)
    assert fb._next_look(at(2, 0), 90) == at(3, 30)  # (a longer --wake is kept)


def test_your_picks_show_beside_the_scope_you_ok(api, admin, db):
    """Brett, Nov 24: "I cannot even see my answers during the final approval": a Roadmap item that points to a mockup
    shows your latest picks on it, in its window from For you (where you OK the scope), saying where you saved them, and in
    a line on its page's Mockups tab (The Roadmap Module, Dec 1)."""
    it = rules.new_item(db, "claude", "Our Work", section="now")
    db.flush()
    rules.set_item(db, "claude", it, why_from=f"From your picks on {DOC}")
    rules.write_scope(db, "claude", it, what="w", inside=["i"])
    q = _asked(db)
    db.flush()
    _in(api, picks=PICKS | {"notes": "Looks right."})
    window = admin.get(f"/manage/item/r{it.id}").text
    assert f'data-page-answer="{q.id}"' in window and "1 A" in window and "on claude.ai" in window and "Looks right." in window
    page = admin.get(f"/manage/roadmap/{it.id}?tab=mockups").text
    row = page[page.index(f'data-page-answer="{q.id}"'):]
    assert "Your picks: 1 A" in row[:row.index("</div>")]


def test_a_question_with_a_mockup_says_its_picks_are_the_answer(admin, db):
    q = _asked(db)
    db.flush()
    window = admin.get(f"/manage/item/q{q.id}").text
    assert "data-picks-answer" in window and "Nothing to type" in window


def test_pages_in_play_are_read_every_time_and_a_skipped_one_is_a_gap(api, db, monkeypatch):
    """Roadmap item 50, scope v5: the sweep reads the pages in play (a question, a version or a comment of Brett's in the
    last 14 days) every time and the rest once a day; askdnd keeps when each was read, and a page in play unread for 30
    minutes is a gap in Claude's hands."""
    from app.fft import quiet, views

    monkeypatch.setattr(quiet, "quiet", lambda at: False)
    monkeypatch.setattr(quiet, "next_look", lambda last, every: last + every)
    monkeypatch.setattr(rules, "UNREAD_GAPS", True)
    _asked(db)
    db.flush()
    checked = api.get("/api/fft/docs/check", headers={"X-Fft-Key": CLAUDE}).json()["docs"]
    assert [(d["doc"], d["in_play"], d["read_at"]) for d in checked] == [(DOC, True, None)]
    every = api.get("/api/fft/docs/check?every=true", headers={"X-Fft-Key": CLAUDE}).json()["docs"]
    assert len(every) > 1 and sum(d["in_play"] for d in every) == 1  # (the decided ones too, for the nightly look)
    assert not any(g["kind"] == "unread_page" for g in views.gaps(db))  # (nothing read yet since this began: no gap before the first look)
    _in(api)
    assert rules.doc_reads(db)[DOC] and not any(g["kind"] == "unread_page" for g in views.gaps(db))
    monkeypatch.setattr(rules, "now", lambda: __import__("datetime").datetime.now(UTC) + rules.READ_LATE + timedelta(minutes=1))
    assert any(g["kind"] == "unread_page" for g in views.gaps(db))  # (unread past the hourly sweep's slack)


def test_a_comment_brought_in_keeps_a_decided_page_in_play(api, db):
    other = "docs/mockups/tidy-up/index.html"
    assert other not in [d["doc"] for d in rules.docs_to_check(db)]
    _in(api, [C1], doc=other)
    assert other in [d["doc"] for d in rules.docs_to_check(db)]


def test_picks_from_before_a_question_never_answer_it(api, db):
    """The review of #599: last week's picks in claude.ai's store don't answer a question asked since; picks with no
    time never win."""
    q = rules.ask(db, "claude", about="document", about_id=None, text="Which?", doc_path=DOC)
    db.flush()
    assert _in(api, picks=PICKS).json()["picks"] == "older" and q.answered_at is None
    assert _in(api, picks=PICKS | {"at": None}).json()["picks"] == "older"


def test_a_stray_field_in_the_store_is_never_a_pick():
    from app.fft import store_picks

    page = '<fieldset><legend>Q · Which</legend><label><input type="radio" name="q" value="a"><span>A · Keep it <em>mine</em></span></label></fieldset>'
    got = store_picks.from_store({"q": "a", "from": "askdnd", "at": "2099-01-01T00:00:00Z"}, page)
    assert got["picks"] == [{"name": "q", "value": "a", "label": "Q A · Keep it"}]  # (no stray field; the words before the mark)


def _late(db):
    from app.fft import views

    return [g for g in views.gaps(db) if g["kind"] == "unread_page"]


def test_a_page_newly_in_play_is_due_a_look_from_when_it_came_into_play(api, db, monkeypatch):
    """Issue 282: a page never read was counted from the oldest read of any page, so it was late the moment a question
    was asked on it; now from when it came into play."""
    from datetime import datetime

    monkeypatch.setattr(rules, "UNREAD_GAPS", True)
    t = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)  # (10 AM at the table: not the quiet hours)
    monkeypatch.setattr(rules, "now", lambda: t - timedelta(hours=3))
    rules.doc_read(db, "docs/mockups/tidy-up/index.html")  # (another page read three hours before: the sweep began then)
    q = rules.ask(db, "claude", about="document", about_id=None, text="Which?", doc_path=DOC)
    q.created_at = t
    db.flush()
    monkeypatch.setattr(rules, "now", lambda: t + timedelta(minutes=1))
    assert not _late(db)  # (asked a minute ago: not late yet)
    monkeypatch.setattr(rules, "now", lambda: t + rules.READ_LATE + timedelta(minutes=1))
    assert [g for g in _late(db) if DOC in str(g)]  # (unread READ_LATE after it came into play)


def test_a_page_back_in_play_counts_from_then_not_its_old_read(api, db, monkeypatch):
    from datetime import datetime

    monkeypatch.setattr(rules, "UNREAD_GAPS", True)
    t = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    monkeypatch.setattr(rules, "now", lambda: t - timedelta(days=20))
    rules.doc_read(db, DOC)  # (read long ago, before its question)
    q = rules.ask(db, "claude", about="document", about_id=None, text="Which?", doc_path=DOC)
    q.created_at = t
    db.flush()
    monkeypatch.setattr(rules, "now", lambda: t + timedelta(minutes=5))
    assert not _late(db)
    assert datetime.fromisoformat(rules.docs_to_check(db)[0]["in_play_at"]) == t


def test_in_the_quiet_hours_a_page_is_late_after_ninety_minutes(api, db, monkeypatch):
    """Issue 282: overnight the hourly look and its slack (READ_LATE, 75 minutes since the sweep runs hourly: Dec 1), not
    the look's hour alone, so pages no longer flap late each night hour."""
    from datetime import datetime

    monkeypatch.setattr(rules, "UNREAD_GAPS", True)
    _asked(db)
    t = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)  # (1 AM at the table)
    monkeypatch.setattr(rules, "now", lambda: t)
    rules.doc_read(db, DOC)
    db.flush()
    monkeypatch.setattr(rules, "now", lambda: t + timedelta(minutes=65))
    assert not _late(db)  # (past the hourly look, inside its slack)
    monkeypatch.setattr(rules, "now", lambda: t + 2 * rules.READ_LATE + timedelta(minutes=1))
    assert _late(db)


def test_ongoing_work_on_a_page_never_puts_its_look_off(api, db, monkeypatch):
    """The review of #608: counted from the newest thing on a page, a page worked on every 20 minutes was never late;
    it counts from the first thing after its read."""
    from datetime import datetime

    from app.fft.models import FftDocComment

    monkeypatch.setattr(rules, "UNREAD_GAPS", True)
    _asked(db)
    t = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    monkeypatch.setattr(rules, "now", lambda: t)
    rules.doc_read(db, DOC)
    for m in (20, 45):
        db.add(FftDocComment(doc=DOC, n=m, x=0.5, y=0.5, words=f"at {m}", origin="askdnd", created_at=t + timedelta(minutes=m)))
    db.flush()
    monkeypatch.setattr(rules, "now", lambda: t + timedelta(minutes=20) + rules.READ_LATE - timedelta(minutes=1))
    assert not _late(db)  # (READ_LATE from the first comment after the read, not the newest)
    monkeypatch.setattr(rules, "now", lambda: t + timedelta(minutes=20) + rules.READ_LATE + timedelta(minutes=1))
    assert _late(db)
