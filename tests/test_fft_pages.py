"""Found, Fixed, Tried for people (app/fft/sending.py, app/fft/feedback_page.py, app/your_notes.py; screens 9–15 of
docs/mockups/found-fixed-tried/): sending a note, approving it, the Feedback page's issues, and Notes you sent, with
the standing rules on who sees what."""

import base64
import io
import re

import pytest
from PIL import Image
from sqlalchemy import select

from app import access, config
from app.fft import rules, sending
from app.fft.models import FftIdea, FftIssue, FftLine, FftNote, FftPicture
from app.importer import import_bundle
from tests import menu
from tests.roles import set_role
from tests.table_setup import BUNDLE


@pytest.fixture(autouse=True)
def table(db):
    import_bundle(db, BUNDLE)
    db.flush()


def png(colour=(200, 40, 40)) -> str:
    out = io.BytesIO()
    Image.new("RGB", (8, 6), colour).save(out, "PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


FULL, SAFE, ADDED = png((200, 40, 40)), png((40, 40, 40)), png((40, 200, 40))


def send(client, text="Rest wraps on a phone.", kind="problem", **more):
    body = {"text": text, "kind": kind, "url": "/characters/1/battle", "html": "<main data-private=\"emptied\"></main>",
            "context": {"page": "Cole · Battle", "who": "player@example.com"},
            "pictures": [{"kind": "page", "full": FULL, "safe": SAFE}, {"kind": "added", "full": ADDED, "safe": None}]}
    return client.post("/feedback", json=body | more)


@pytest.fixture
def sender(admin, player, db):
    """The player, switched on to send notes (Brett's test accounts, Nov 3)."""
    set_role(db, "player@example.com", "player")
    admin.post("/manage/accounts/feedback", data={"email": "player@example.com", "on": "1"})
    access.invalidate()
    return player


def _note(db) -> FftNote:
    return db.scalar(select(FftNote).order_by(FftNote.id.desc()))


# ------------------------------------------------------------------ sending (screen 9)


def test_only_admins_and_switched_on_accounts_send(admin, player, db):
    set_role(db, "player@example.com", "player")
    assert send(player).status_code == 404
    assert send(admin).status_code == 200
    assert send(admin, kind="").status_code == 400  # (what it is: picked each time, never for you)
    assert send(admin, text=" ").status_code == 400


def test_an_admins_note_is_filed_at_once_and_a_players_waits(admin, sender, db):
    """A standing rule (Brett, Nov 6; R1, T1): a player's note waits for an admin; an admin's is filed as it's sent."""
    r = send(admin)
    assert not r.json()["waits"] and _note(db).state == "filed" and db.get(FftIssue, _note(db).issue_id).state == "to_fix"
    r = send(sender)
    n = _note(db)
    assert r.json()["waits"] and n.state == "waiting" and n.first_name and "@" not in n.first_name
    assert "who" not in n.context  # (T2: no email kept)


def test_only_its_sender_sees_the_full_picture(admin, sender, dm, db):
    """A standing rule (CLAUDE.md › Visibility: character notes are visible to players but not the DM; T5): the page's
    picture comes as a full copy, its sender's alone, and a safe copy with their character notes covered, which an
    admin, the DM and Claude see. A picture they added is theirs to share."""
    send(sender)
    n = _note(db)
    page, added = db.scalars(select(FftPicture).where(FftPicture.note_id == n.id).order_by(FftPicture.id))
    assert page.key != page.safe_key and added.key == added.safe_key
    mine = sender.get(f"/your-notes/pictures/{page.id}")
    assert mine.status_code == 200 and mine.content == base64.b64decode(FULL.split(",")[1])
    theirs = admin.get(f"/manage/feedback/pictures/{page.id}")
    assert theirs.status_code == 200 and theirs.content == base64.b64decode(SAFE.split(",")[1])
    assert dm.get(f"/your-notes/pictures/{page.id}").status_code == 404 and dm.get(f"/manage/feedback/pictures/{page.id}").status_code in (303, 403, 404)
    assert f'data-row="n{n.id}"' in admin.get("/manage/feedback?tab=approve").text  # (To sort lists it; it reads in the item window)
    shown = admin.get(f"/manage/item/n{n.id}?from=feedback:approve::::").text
    assert f"/manage/feedback/pictures/{page.id}" in shown and "data-covered" in shown


def test_a_note_sent_viewing_as_someone_keeps_no_full_copy(admin, db):
    """Sent by an admin viewing as a player: the page was the player's, so its full copy is no one's to keep."""
    set_role(db, "player@example.com", "player")
    admin.post("/view-as", data={"email": "player@example.com"})
    assert send(admin).status_code == 200
    admin.post("/view-as/stop")
    n = _note(db)
    page = db.scalar(select(FftPicture).where(FftPicture.note_id == n.id, FftPicture.kind == "page"))
    assert page.key == page.safe_key and n.context["viewing_as"] and "@" not in n.context["viewing_as"]


def test_on_staging_a_note_goes_to_askdnd_ai_with_safe_copies_only(admin, db, monkeypatch):
    """A standing rule (the audit, Nov 17; T6): staging's note reaches askdnd.ai's relay with a first name, never an
    email, and the safe copies, never the full one."""
    sent = {}
    monkeypatch.setattr(config, "STAGING", True)
    monkeypatch.setenv("FFT_RELAY_KEY", "r" * 40)
    monkeypatch.setattr(sending, "SEND", lambda url, payload, key: sent.update(url=url, payload=payload, key=key) or {"id": 7})
    r = send(admin)
    assert r.json() == {"ok": True, "id": 7, "waits": True, "said": "Sent to askdnd.ai: an admin reads it first."}
    assert sent["url"].endswith("/api/fft/relay") and "@" not in str(sent["payload"]) and FULL not in sent["payload"]["pictures"]
    assert SAFE in sent["payload"]["pictures"] and "html" not in sent["payload"] and db.scalar(select(FftNote)) is None


def test_the_line_beside_send_is_true(admin, sender, db):
    assert sender.get("/feedback/line").json()["line"] == "An admin reads it first, then Claude."
    assert admin.get("/feedback/line").json()["line"] == "It waits for Claude's next session."
    li = rules.listener(db, "main")
    li.heard_at = rules.now()
    db.flush()
    assert admin.get("/feedback/line").json() == {"line": "Claude is listening: it reads it within a minute.", "listening": True}


# ------------------------------------------------------------------ approving (screens 10, 11)


def test_feedback_is_for_admins(admin, sender, dm, db):
    send(sender)
    n = _note(db)
    for client in (sender, dm):
        assert client.get("/manage/feedback").status_code in (303, 403, 404)
        client.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    assert db.get(FftNote, n.id).state == "waiting"


def test_approving_as_an_issue_with_undo(admin, sender, db):
    send(sender)
    n = _note(db)
    r = admin.post(f"/manage/feedback/notes/{n.id}?tab=approve", data={"do": "issue"}, follow_redirects=False)
    assert r.status_code == 303 and n.state == "filed" and db.get(FftIssue, n.issue_id).from_player
    page = admin.get(r.headers["location"]).text
    assert f'/manage/feedback/notes/{n.id}/undo' in page  # (the corner card's Undo)
    admin.post(f"/manage/feedback/notes/{n.id}/undo")
    db.refresh(n)
    assert n.state == "waiting" and n.issue_id is None


def test_same_as_joins_without_showing_the_other_notes(admin, sender, db):
    """R2: a note joins an issue already filed; its sender hears that issue's outcome, never another reporter's words or
    the issue's title."""
    first = rules.send_note(db, user_id=None, first_name="Trah", role="player", kind="problem", text="Trah's own words")
    issue = rules.file_issue(db, "user:1", first, title="The admins' title for it")
    send(sender, text="Same here after resting.")
    n = _note(db)
    window = admin.get(f"/manage/feedback/same?note={n.id}&q=title").text
    assert "The admins&#39; title for it" in window or "The admins' title for it" in window
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "same", "issue": issue.id})
    assert n.issue_id == issue.id
    rules.add_line(db, "claude", "To everyone who sent it", issue=issue, to="sender")
    rules.add_line(db, "claude", "Between Brett and Claude", issue=issue)
    db.flush()
    mine = sender.get("/your-notes?tab=askdnd").text
    assert "Same here after resting." in mine and "To everyone who sent it" in mine
    assert "Trah&#39;s own words" not in mine and "Trah's own words" not in mine and "admins" not in mine and "Between Brett and Claude" not in mine


def test_an_idea_a_question_answered_and_declined_with_why(admin, sender, db):
    send(sender, kind="idea", text="A dice tray.")
    idea = _note(db)
    admin.post(f"/manage/feedback/notes/{idea.id}", data={"do": "idea"})
    assert idea.filed_as == "idea" and db.get(FftIdea, idea.idea_id)
    send(sender, kind="question", text="Can I roll for an NPC?")
    q = _note(db)
    admin.post(f"/manage/feedback/notes/{q.id}", data={"do": "answer", "words": "Only the DM can."})
    send(sender, text="Not a bug.")
    no = _note(db)
    admin.post(f"/manage/feedback/notes/{no.id}", data={"do": "decline", "words": "It's how the 2024 rules work."})
    assert (q.filed_as, no.state) == ("answered", "declined")
    mine = sender.get("/your-notes?tab=askdnd").text
    assert "Only the DM can." in mine and "the 2024 rules work" in mine and 'data-turn="closed"' in mine


def test_a_question_an_admin_sends_waits_on_open_for_claude_then_its_answer_comes_back(admin, db):
    """Issue 27 (Brett's round, Nov 18): an admin's question is filed for Claude to answer, but it showed nowhere in
    Feedback and its sender read it as Closed. It waits on Open under Questions for Claude, Claude's turn, and its
    sender reads that it's with Claude; once answered, the answer is theirs to read and it moves to Closed."""
    admin.post("/feedback", json={"text": "How do I end a round?", "kind": "question", "url": "/manage/testing", "html": "<main></main>",
                                  "context": {"page": "Testing"}, "pictures": []})
    q = _note(db)
    assert q.filed_as == "question"
    page = admin.get("/manage/feedback?tab=open").text
    assert 'data-group="questions"' in page and f'data-row="n{q.id}"' in page
    assert f'data-note="f{q.id}"' in admin.get("/your-notes?tab=askdnd").text
    mine = admin.get(f"/your-notes?tab=askdnd&note=f{q.id}").text
    assert 'data-turn="claude"' in mine and 'data-turn="closed"' not in mine
    rules.answer_note(db, "claude", q, "Press End round on the round's card.")
    db.flush()
    assert "data-ls-finished" in re.search(rf'<tr[^>]*data-row="n{q.id}"[^>]*>', admin.get("/manage/feedback?tab=open").text).group(0)  # (answered: finished)
    assert f'data-row="n{q.id}"' in admin.get("/manage/feedback?tab=closed").text
    assert "Press End round on the round" in admin.get(f"/your-notes?tab=askdnd&note=f{q.id}").text


def test_a_note_that_only_moved_on_says_updated_and_one_with_a_reply_says_new_reply(admin, sender, db):
    """Issue 25 (Brett's round, Nov 18): a note whose status had only moved on said "new reply" in Notes you sent. It
    says updated until someone writes to its sender; then new reply. (Opening the tab shows what's new, then clears it.)"""
    send(sender, text="Rest wraps on a phone.")
    n = _note(db)
    assert "data-new-reply" not in sender.get("/your-notes?tab=askdnd").text  # (just sent: nothing new to its sender)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})  # (approved: it moved on, nobody wrote)
    assert 'data-new-reply="moved"' in sender.get("/your-notes?tab=askdnd").text
    rules.add_line(db, "claude", "Thanks: it's being fixed.", issue=db.get(FftIssue, n.issue_id), to="sender")
    db.flush()
    assert 'data-new-reply="reply"' in sender.get("/your-notes?tab=askdnd").text


def test_a_reply_to_a_sender_is_a_new_reply_never_a_question_and_the_list_has_its_filters(admin, sender, db):
    """Issues 30 to 32 on askdnd.ai (Brett's round, Nov 18): Claude's reply on a note read "Claude is fixing it, and asked
    you something" and its box "Your answer", though the reply asked nothing (a line isn't marked a question, and its
    words never decide); and About askdnd's list had no search or filters, only a Counted line."""
    send(sender, text="The page's picture leaves out the menu bar.")
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    rules.add_line(db, "claude", "Thanks: I'll fix it after your round.", issue=db.get(FftIssue, n.issue_id), to="sender")
    db.flush()
    page = sender.get("/your-notes?tab=askdnd").text
    assert "asked you something" not in page and "Your answer" not in page and "Something to add" in page
    assert 'data-new-reply="reply"' in page
    assert 'data-list="notes-askdnd"' in page and "data-ls-above" in page and "data-ls-row" in page
    assert "Counted:" not in page


# ------------------------------------------------------------------ an issue (screens 13, 14)


def test_an_issue_moves_closes_with_a_reason_its_senders_read_and_reopens(admin, sender, db):
    send(sender)
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    i = db.get(FftIssue, n.issue_id)
    page = admin.get(f"/manage/item/i{i.id}").text
    assert f'data-fft-issue="{i.id}"' in page and "/manage/feedback/close?issue=" in page
    assert "Close it: why?" in admin.get(f"/manage/feedback/close?issue={i.id}").text
    admin.post(f"/manage/feedback/issues/{i.id}", data={"do": "close", "reason": "wont", "words": "It's as designed.", "seen": "to_fix"})
    assert i.state == "closed" and i.close_reason == "wont"
    assert "It&#39;s as designed." in sender.get("/your-notes?tab=askdnd").text or "It's as designed." in sender.get("/your-notes?tab=askdnd").text
    admin.post(f"/manage/feedback/issues/{i.id}", data={"do": "reopen"})
    assert i.state == "to_fix" and i.reopened
    r = admin.post(f"/manage/feedback/issues/{i.id}", data={"do": "close", "reason": "wont", "seen": "closed"})
    assert r.status_code == 409 and i.state == "to_fix"  # (R14: a stale page's change is refused)


def test_a_fix_a_player_prompted_asks_no_second_ok(admin, sender, db):
    """Brett's pick 5 (Nov 19; R17 retired): approving a player's note is the OK for its fix, so its issue offers no
    OK to merge and may merge."""
    send(sender)
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    i = db.get(FftIssue, n.issue_id)
    rules.fix_ready(db, "claude", i, "https://github.com/x/y/pull/1")
    db.flush()
    assert 'data-do="ok_merge"' not in admin.get(f"/manage/item/i{i.id}").text
    assert rules.may_merge(db, i)[0]


def test_where_it_stands_shows_each_plans_lane_and_the_freeze_switch(admin, player, db):
    """The work flow's slice 3 (Nov 19): each area's lane, changed by Brett either way; the game-night freeze switch."""
    item = rules.new_item(db, "claude", "Items that bring a creature", "now", False)
    a = rules.new_area(db, "claude", item, "Battle")
    rules.new_issue(db, "claude", "The Count wraps", area_id=a.id)
    rules.set_lane(db, "claude", a, "careful", "It touches sign-in")
    db.flush()
    page = admin.get("/manage/work?tab=queue").text
    assert 'data-lane-tag="careful"' in page and 'data-mode="independent"' in page and 'data-mode-pick="frozen"' in page
    assert f'data-area="{a.id}" data-panel-url="/manage/item/a{a.id}" data-stage="next"' in page  # (Claude's next: its row stands out)
    admin.post(f"/manage/testing/areas/{a.id}", data={"do": "lane", "lane": "look"})
    assert rules.lane_of(a) == "look"  # (Brett's word moves it down)
    admin.post("/manage/for-you/mode", data={"mode": "frozen", "back": "work"})
    assert rules.frozen(db) and 'data-mode="frozen"' in admin.get("/manage/work?tab=queue").text
    player.post("/manage/for-you/mode", data={"mode": "independent"})
    assert rules.frozen(db)  # (admins only)
    admin.post("/manage/for-you/mode", data={"mode": "independent"})
    assert not rules.frozen(db)


def test_pausing_deploys_says_why_in_the_bar(admin, db):
    """Brett's pick A on docs/mockups/deploy-controls/ (Nov 19): Deploys is labelled, pausing asks why (optional), and the bar says it."""
    page = admin.get("/manage/for-you").text
    assert 'data-mode-menu' in page and 'data-modal-url="#w-fft-pause-why"' in page and 'id="fft-pause-why"' in page
    admin.post("/manage/for-you/mode", data={"mode": "frozen", "why": "a demo tomorrow"})
    assert rules.frozen(db) and rules.freeze_state(db)["why"] == "a demo tomorrow"
    page = admin.get("/manage/for-you").text
    assert "Paused: a demo tomorrow" in page and 'data-do="pause">Change the reason' in page
    since = rules.freeze_state(db)["since"]
    admin.post("/manage/for-you/mode", data={"mode": "frozen", "why": "game night"})
    assert rules.freeze_state(db)["why"] == "game night" and rules.freeze_state(db)["since"] == since  # (a new reason only: still paused since then)
    admin.post("/manage/for-you/mode", data={"mode": "frozen"})
    assert rules.frozen(db) and "Paused:" not in admin.get("/manage/for-you").text  # (the reason is optional)


def test_lines_to_claude_stay_between_you_and_claude(admin, sender, db):
    send(sender)
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    i = db.get(FftIssue, n.issue_id)
    admin.post(f"/manage/feedback/issues/{i.id}", data={"do": "line", "to": "claude", "words": "Check the Wizard too."})
    admin.post(f"/manage/feedback/issues/{i.id}", data={"do": "line", "to": "senders", "words": "Thanks: it's being fixed."})
    mine = sender.get("/your-notes?tab=askdnd").text
    assert "it&#39;s being fixed" in mine and "Check the Wizard" not in mine


# ------------------------------------------------------------------ Notes you sent (screen 15)


def test_a_players_reply_waits_and_does_it_work_now(admin, sender, db):
    """T1: what a player adds waits for approval before Claude reads it. R5: the player whose note prompted a fix says
    whether it works now."""
    send(sender)
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    sender.post(f"/your-notes/notes/{n.id}", data={"text": "It also happens on Battle."})
    line = db.scalar(select(FftLine).where(FftLine.note_id == n.id, FftLine.who == "sender"))
    assert line is not None and not line.approved
    i = db.get(FftIssue, n.issue_id)
    assert 'data-do="approve-line"' in admin.get(f"/manage/item/i{i.id}").text
    admin.post(f"/manage/feedback/lines/{line.id}")
    assert line.approved
    rules.start_fixing(db, "claude", i)
    rules.fix_live(db, "askdnd", i, "abc")
    db.flush()
    page = sender.get("/your-notes?tab=askdnd").text
    assert 'data-works="yes"' in page and 'data-turn="yours"' in page
    sender.post(f"/your-notes/notes/{n.id}/works", data={"answer": "yes"})
    assert i.state == "closed" and i.close_reason == "works"


def test_new_reply_is_counted_once_and_cleared_by_reading(admin, sender, db):
    send(sender)
    n = _note(db)
    assert sender.get("/your-notes/news").json()["tabs"]["askdnd"] == 0
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    news = sender.get("/your-notes/news").json()
    assert news["tabs"]["askdnd"] == 1 and len(news["cards"]) == 1
    assert sender.get("/your-notes/news").json()["cards"] == []  # (one card per change)
    sender.get("/your-notes?tab=askdnd")
    assert sender.get("/your-notes/news").json()["tabs"]["askdnd"] == 0


def test_someone_elses_note_is_never_yours(admin, sender, db):
    send(admin, text="Brett's own note")
    n = _note(db)
    assert "Brett&#39;s own note" not in sender.get("/your-notes?tab=askdnd").text
    assert sender.post(f"/your-notes/notes/{n.id}", data={"text": "x"}).status_code == 404
    pic = db.scalar(select(FftPicture).where(FftPicture.note_id == n.id))
    assert sender.get(f"/your-notes/pictures/{pic.id}").status_code == 404


def test_a_page_with_a_nul_character_still_sends(admin, db):
    """Sentry ASKDND-V2-F (Nov 4): a page's text carried a NUL character, which Postgres refuses: every JSON body drops it."""
    assert send(admin, html="<main>Bag\u0000 of Holding</main>", context={"page": "Cole\u0000"}).status_code == 200
    n = _note(db)
    assert n.html == "<main>Bag of Holding</main>" and n.context["page"] == "Cole"


# ------------------------------------------------------------------ the reader in sections (Brett's pick A, issue 4)


def test_an_issue_reads_in_sections_its_new_lines_marked_until_opened(admin, sender, db):
    """Issues 4, 31, 32 (Brett's round, Nov 18): the reader "all just blends together". An issue reads in sections, Where
    it stands, What was found, Conversation, then History folded; a note's words come before its pictures, in a part of
    their own; each line says when, and what was said since you last opened the issue is marked New (never your own
    words), until you open it."""
    from datetime import timedelta

    from app.fft.models import FftSeen
    from app.models import User

    send(sender)
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    issue = db.get(FftIssue, n.issue_id)
    me = db.scalar(select(User).where(User.email == "admin@example.com"))
    if me is None:
        me = User(email="admin@example.com", name="Dev Admin")
        db.add(me)
        db.flush()
    old = rules.add_line(db, "claude", "Seen this one already.", issue=issue)
    old.created_at = rules.now() - timedelta(hours=3)
    seen = db.scalar(select(FftSeen).where(FftSeen.user_id == me.id, FftSeen.issue_id == issue.id))  # (approving it opened it)
    if seen is None:
        seen = FftSeen(user_id=me.id, issue_id=issue.id, at=rules.now())
        db.add(seen)
    seen.at = rules.now() - timedelta(hours=1)
    newer = rules.add_line(db, "claude", "Something new since then.", issue=issue)
    mine = rules.add_line(db, "user:1", "My own words.", issue=issue, user_id=me.id)
    db.flush()
    page = admin.get(f"/manage/item/i{issue.id}").text
    order = [page.index(f'data-sec="{k}"') for k in ("stands", "found", "talk", "history")]
    assert order == sorted(order)  # (in that order)
    report = page[page.index(f'data-report="{n.id}"'):]
    assert report.index('class="fft-words"') < report.index('class="fft-thumbs"')  # (words first, its pictures apart)
    assert f'data-line="{newer.id}" data-new' in page and f'data-line="{old.id}" data-new' not in page
    assert f'data-line="{mine.id}" data-new' not in page  # (never your own words)
    assert 'data-clock="when"' in page  # (each line says when)
    again = admin.get(f"/manage/item/i{issue.id}").text
    assert "data-new" not in again  # (opened: seen)


def test_found_on_a_check_lists_what_a_checks_try_turned_up(admin, db):
    """Issue 33 (Brett's question, Nov 18: "What does From checks mean?"): the chip said neither of the two things it
    showed. Found on a check lists the issues a check's try turned up; an issue a check is only written for isn't one."""
    from app.fft.models import FftCheck, FftTry, FftTryIssue

    found = rules.new_issue(db, "claude", "Turned up by a check")
    written_for = rules.new_issue(db, "claude", "A check was written for it")
    db.flush()
    c = rules.write_check(db, "claude", title="A check", steps=["Look."], expect="It shows.", issue_ids=[written_for.id])
    db.flush()
    t = FftTry(check_id=c.id, version=1, device="laptop", result="failed")
    db.add(t)
    db.flush()
    db.add(FftTryIssue(try_id=t.id, issue_id=found.id))
    db.flush()
    page = admin.get("/manage/feedback?tab=open&chip=checks").text  # (the chip filters in place: each row says what it matches)
    assert "Found on a check" in page and menu.forced(page) == {"found": ["checks"]}
    assert "checks" in menu.row_filters(page, f"i{found.id}")["found"] and "checks" not in menu.row_filters(page, f"i{written_for.id}")["found"]
    assert db.get(FftCheck, c.id)  # (still there: it just isn't what the chip lists)


def test_claudes_addresses_are_links_a_senders_are_not(admin, sender, db):
    """Brett's note 105 (Nov 17), carried into Found, Fixed, Tried: Claude's words show their https:// addresses as
    links, in Feedback and on Notes you sent; a sender's words never become links."""
    send(sender, text="See https://example.com/mine please.")
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    issue = db.get(FftIssue, n.issue_id)
    rules.add_line(db, "claude", "The mockup: https://claude.ai/artifact/abc.", issue=issue, to="sender")
    db.flush()
    page = admin.get(f"/manage/item/i{issue.id}").text
    assert '<a href="https://claude.ai/artifact/abc" target="_blank" rel="noopener">' in page
    assert 'href="https://example.com/mine' not in page  # (the sender's own words stay words)
    assert '<a href="https://claude.ai/artifact/abc"' in sender.get("/your-notes?tab=askdnd").text


def test_a_standing_rule_the_page_as_drawn_never_keeps_a_players_private_parts(admin, sender, db):
    """A standing rule (Brett, 2026-10-17: character notes are visible to players but NOT the DM; T5): the page as drawn
    is kept with every [data-private] part emptied, whatever the browser sent (the review of PR #417: only app.js
    emptied them; an older app.js in a tab left open would have sent them). An admin reading it sees the emptied copy."""
    page = ('<html><body><aside class="peek"><div data-private class="nt"><p>My secret plan</p><img src="x"></div>'
            '<p>The party</p><input data-private value="hidden words"></aside></body></html>')
    send(sender, html=page)
    n = _note(db)
    assert "My secret plan" not in n.html and "hidden words" not in n.html and "The party" in n.html
    assert n.html.count('data-private="emptied"') == 2
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    drawn = admin.get(f"/manage/feedback/notes/{n.id}/page").text
    assert "My secret plan" not in drawn and "The party" in drawn


def test_every_picture_added_to_a_note_shows_and_one_without_a_safe_copy_is_never_served_viewing_as(admin, sender, db):
    """The review of PR #417: Add to it takes up to four screenshots, and Notes you sent showed only the last; and a
    carried-over picture with no safe copy made the page fail for an admin viewing as its sender."""
    send(sender)
    n = _note(db)
    shots = [("pics", (f"s{i}.png", base64.b64decode(ADDED.split(",")[1]), "image/png")) for i in range(3)]
    assert sender.post(f"/your-notes/notes/{n.id}", data={"text": "Three more"}, files=shots).status_code in (200, 303)
    mine = sender.get(f"/your-notes?tab=askdnd&note=f{n.id}").text
    line_pics = db.scalars(select(FftPicture).where(FftPicture.line_id.isnot(None))).all()
    assert len(line_pics) == 3 and all(f"/your-notes/pictures/{p.id}" in mine for p in line_pics)
    page = db.scalar(select(FftPicture).where(FftPicture.note_id == n.id, FftPicture.kind == "page"))
    page.safe_key = None  # (as carry.py keeps a player's carried-over page picture)
    db.flush()
    set_role(db, "player@example.com", "player")
    admin.post("/view-as", data={"email": "player@example.com"})
    assert admin.get(f"/your-notes/pictures/{page.id}").status_code == 404
    admin.post("/view-as/stop")


def test_an_idea_goes_on_the_roadmap_is_built_or_declined_with_why(admin, sender, db):
    """The review of PR #417: an idea's changes were untested (and made outside the rules)."""
    from app.fft.models import FftEvent

    send(sender, kind="idea", text="A dice tray.")
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "idea"})
    idea = db.get(FftIdea, n.idea_id)
    for to in ("roadmap", "shipped"):
        admin.post(f"/manage/feedback/ideas/{idea.id}", data={"do": to})
        db.refresh(idea)
        assert idea.state == to
    admin.post(f"/manage/feedback/ideas/{idea.id}", data={"do": "declined", "words": "Out of scope."})
    db.refresh(idea)
    assert idea.state == "declined" and idea.reason == "Out of scope."
    assert admin.post(f"/manage/feedback/ideas/{idea.id}", data={"do": "lost"}).status_code == 400
    assert list(db.scalars(select(FftEvent.kind).where(FftEvent.thing == "idea", FftEvent.thing_id == idea.id).order_by(FftEvent.id)))[-3:] == ["idea_roadmap", "idea_shipped", "idea_declined"]


def test_the_available_switch_and_a_local_try_in_for_you(admin, player, db):
    """Brett, Nov 19 (docs/mockups/available/): the Available switch in the status bar on For you and Where it stands;
    a change waiting for his try on his Mac comes first in For you, with its link, Looks good and Something's off."""
    page = admin.get("/manage/for-you").text
    assert 'data-mode="independent"' in page and 'data-mode-pick="available"' in page  # (the default: Work independently)
    admin.post("/manage/for-you/mode", data={"mode": "available"})
    assert rules.available_state(db)["on"]
    assert 'data-mode="available"' in admin.get("/manage/work?tab=queue").text
    lt = rules.new_local_try(db, "claude", "Battle: the Count pill", None, ["The Count is a pill beside the turn."], "A fight running.", "/party")
    db.flush()
    page = admin.get("/manage/for-you").text
    assert 'data-group="local"' in page and f'data-row="l{lt.id}"' in page and "1 to try locally" in page  # (Try's first group: issue 111)
    window = admin.get(f"/manage/item/l{lt.id}?from=foryou").text
    assert f'data-fft-local="{lt.id}"' in window and "localhost:8004/dev/login?next=/party" in window and "The Count is a pill" in window
    player.post(f"/manage/for-you/local/{lt.id}", data={"answer": "good"})
    assert lt.answer == ""  # (admins only)
    admin.post(f"/manage/for-you/local/{lt.id}", data={"answer": "off", "words": "The pill wraps on a phone."})
    assert lt.answer == "off" and lt.words == "The pill wraps on a phone."
    player.post("/manage/for-you/mode", data={"mode": "independent"})
    assert rules.available_state(db)["on"]
    admin.post("/manage/for-you/mode", data={"mode": "frozen", "back": "work"})  # (Frozen ends Available: one at a time)
    assert not rules.available_state(db)["on"] and rules.frozen(db) and rules.mode_of(db) == "frozen"
    page = admin.get("/manage/for-you").text
    assert 'data-mode-menu' in page and 'fft-bar-help' not in page  # (each choice says what it does in Deploys' menu: no Help, issue 42)
    assert page.count('data-mode-pick="') == 3 and page.count('<small>', page.index('data-mode-menu')) >= 3
    assert "Local tries ended" not in page  # (he chose it: nothing to explain)


def test_split_makes_each_part_an_issue_with_the_note_and_its_sender_hears_each(admin, sender, db):
    """A standing rule (R2; issue 22, Brett's pick 2A, Nov 21): Split… makes each part its own issue with the note as its
    evidence; the sender reads how each part turns out, never a part's title or another sender's words."""
    send(sender, text="Three things: the arrow, the paste, the button.")
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "issue"})
    db.refresh(n)
    issue = db.get(FftIssue, n.issue_id)
    window = admin.get(f"/manage/feedback/split?issue={issue.id}").text
    assert "data-split-form" in window and 'name="part_title"' in window
    admin.post(f"/manage/feedback/issues/{issue.id}", data={"do": "split", "words": "The arrow is too small", "feature": "",
                                                            "part_title": ["Pasting replaced the picture", "", "A button to take a screenshot"],
                                                            "part_feature": ["", "", ""]})
    parts = list(db.scalars(select(FftIssue).where(FftIssue.id != issue.id).order_by(FftIssue.id)))
    assert [p.title for p in parts] == ["Pasting replaced the picture", "A button to take a screenshot"] and issue.title == "The arrow is too small"
    assert all(n.id in [x.id for x in db.scalars(select(FftNote).where(rules.on_issue(p.id)))] for p in parts)
    part = admin.get(f"/manage/item/i{parts[0].id}").text
    assert "Three things: the arrow" in part
    rules.add_line(db, "claude", "Fixed the paste for you", issue=parts[0], to="sender")
    rules.close(db, "user:1", parts[1], "wont", "Not now.")
    db.flush()
    mine = sender.get("/your-notes?tab=askdnd").text
    assert mine.count("data-part=") == 3 and "Fixed the paste for you" in mine
    assert "Pasting replaced" not in mine and "A button to take" not in mine and "The arrow is too small" not in mine
    r = admin.post(f"/manage/feedback/issues/{issue.id}", data={"do": "split", "words": issue.title, "part_title": ["", ""]}, follow_redirects=False)
    assert r.status_code == 400  # (no part with a title: nothing made)


def test_a_split_parts_reporter_confirms_it_and_same_as_carries_the_note(db):
    """A player who sent a split note confirms each part (R5); a part closed as the same as another takes the note along."""
    note = rules.send_note(db, user_id=None, first_name="Trah", role="player", kind="problem", text="Two things")
    issue = rules.file_issue(db, "user:1", note, title="One")
    two, = rules.split_issue(db, "claude", issue, [("Two", "")])
    other = rules.new_issue(db, "claude", "Elsewhere")
    rules.close(db, "claude", two, "same", same_as=other)
    db.flush()
    assert note.id in [x.id for x in db.scalars(select(FftNote).where(rules.on_issue(other.id)))]
    assert note.id not in [x.id for x in db.scalars(select(FftNote).where(rules.on_issue(two.id)))]


def test_a_reply_on_a_split_part_shows_as_new(db):
    """A split note's marker stays short enough to hold its newest reply (it keeps 40 characters), so a reply on any
    part reads as new to its sender."""
    from app.fft import views

    note = rules.send_note(db, user_id=None, first_name="Trah", role="player", kind="problem", text="Many things")
    issue = rules.file_issue(db, "user:1", note, title="One")
    parts = rules.split_issue(db, "claude", issue, [(f"Part {n}", "") for n in range(2, 8)])
    db.flush()
    before = views.marker(db, note, None)
    rules.add_line(db, "claude", "Fixed this part", issue=parts[-1], to="sender")
    db.flush()
    after = views.marker(db, note, None)
    assert after != before and len(after) <= 40


def test_ask_back_waits_for_bretts_send_before_its_sender_sees_it(admin, sender, db):
    """R10's slice 5 (Brett's OK on its scope, Nov 27, with Claude's suggested answer: every question to a player waits
    for his Send): Claude writes one question for a vague note's sender; it's in For you's Decide; its sender sees
    nothing until Brett sends it, and Don't send keeps it from them for good."""
    from app.fft import views

    send(sender, text="Something is off with the rest thing.")
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "fix"})
    db.refresh(n)
    line = rules.ask_back(db, "claude", n, "Which rest: the Short Rest window, or Long Rest's dice?")
    db.commit()
    with pytest.raises(rules.RuleError):
        rules.ask_back(db, "claude", n, "A second question")  # (one at a time)
    assert line not in views.sender_lines(db, n)  # (not theirs until it's sent)
    assert f"/manage/item/n{n.id}" in admin.get("/manage/for-you").text
    assert 'data-do="ask-send"' in admin.get(f"/manage/item/n{n.id}").text
    admin.post(f"/manage/feedback/lines/{line.id}", data={"do": "send"})
    db.refresh(line)
    assert line in views.sender_lines(db, n) and "Which rest" in sender.get("/your-notes?tab=askdnd").text
    other = rules.ask_back(db, "claude", n, "And on which page?")
    db.commit()
    admin.post(f"/manage/feedback/lines/{other.id}", data={"do": "drop"})
    db.refresh(other)
    assert other not in views.sender_lines(db, n) and other.to == "" and other.approved


def test_approving_a_note_never_sends_claudes_question_with_it(admin, sender, db):
    """A standing rule (R10's slice 5: every question to a player waits for Brett's Send; the review of Nov 27): a note
    approved again after an Undo approves its sender's own lines, never Claude's question waiting for Send."""
    from app.fft import views

    send(sender, text="Something is off with the rest thing.")
    n = _note(db)
    admin.post(f"/manage/feedback/notes/{n.id}", data={"do": "fix"})
    db.refresh(n)
    line = rules.ask_back(db, "claude", n, "Which rest?")
    rules._approve_lines(db, n)  # (what approving the note again does)
    db.commit()
    db.refresh(line)
    assert not line.approved and line not in views.sender_lines(db, n)


def test_a_split_or_unjoined_issue_keeps_where_it_came_from_and_not_doing_ships_only_from_the_roadmap(db):
    """The review of Nov 27: a player's issue split in two, a note unjoined, an idea made an issue and Brett's finding on
    a check were filed under Claude; and an item shipped straight from Not doing left its ideas declined."""
    issue = rules.new_issue(db, "claude", "Two things in one", feature="feedback", source="note")
    db.flush()
    parts = rules.split_issue(db, "claude", issue, [("The first thing", ""), ("The second thing", "")])
    assert {rules.source_of(p) for p in parts} == {"note"}
    item = rules.new_item(db, "claude", "Not now")
    db.flush()
    rules.ship_item(db, "claude", item, not_doing=True)
    with pytest.raises(rules.RuleError):
        rules.ship_item(db, "claude", item, result="Built after all")


def test_a_shipped_item_marked_not_doing_takes_its_ideas_with_it(db):
    """Issue 180: an item shipped, then marked Not doing, left its ideas reading built for whoever sent them."""
    from app.fft.models import FftIdea

    idea = FftIdea(title="Dice that glow")
    db.add(idea)
    db.flush()
    item = rules.idea_to_roadmap(db, "claude", idea)
    rules.ship_item(db, "claude", item, result="Built")
    assert idea.state == "shipped"
    rules.ship_item(db, "claude", item, not_doing=True, result="Taken out again")
    assert idea.state == "declined" and idea.reason


def test_a_filtered_address_reaches_past_the_newest_and_the_window_walks_what_shows(admin, db, monkeypatch):
    """The review of #613: Feedback filters in place over the newest rows the server drew (CAP), so a link filtered to an
    older issue's chip (?chip=, ?pa=, ?feature=) missed it; and the item window's ↑ ↓ walked the whole list, not the
    rows the filters showed."""
    from app.fft import feedback_page

    monkeypatch.setattr(feedback_page, "CAP", 2)
    old = rules.new_issue(db, "claude", "An old improvement", kind="improvement", feature="hp")
    hp_fix = rules.new_issue(db, "claude", "A fix to hit points", feature="hp")
    newer = [rules.new_issue(db, "claude", f"A newer fix {n}", feature="cast") for n in range(2)]
    db.flush()
    assert f'data-row="i{old.id}"' not in admin.get("/manage/feedback?tab=open").text  # (the newest CAP only)
    page = admin.get("/manage/feedback?tab=open&chip=improvement").text
    assert f'data-row="i{old.id}"' in page and menu.forced(page) == {"kind": ["improvement"]}
    page = admin.get("/manage/feedback?tab=open&pa=battle&feature=hp").text
    assert f'data-row="i{old.id}"' in page and f'data-row="i{hp_fix.id}"' in page and f'data-row="i{newer[0].id}"' in page
    # (the window walks the filtered rows, sent by app.js as ?sel=)
    sel = '{"feature": ["hp"]}'
    assert feedback_page.listed_keys(db, "open", sel=feedback_page.selection(sel)) == [f"i{hp_fix.id}", f"i{old.id}"]
    w = admin.get(f"/manage/item/i{hp_fix.id}", params={"from": "feedback:open::::", "sel": sel}).text
    assert f"/manage/item/i{old.id}?" in w and f"/manage/item/i{newer[1].id}?" not in w and "sel=" in w
    assert f"/manage/item/i{newer[0].id}?" in admin.get(f"/manage/item/i{newer[1].id}", params={"from": "feedback:open::::"}).text
    assert feedback_page.selection("not json") == {} and feedback_page.selection('["x"]') == {}
