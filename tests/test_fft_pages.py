"""The note path for people (app/fft/sending.py, app/your_notes.py; screens 9 and 15 of docs/mockups/found-fixed-tried/):
sending a note (kept here as askdnd's outbox, forwarded to Workshop Vibes, which files it), and Notes you sent, where
what Workshop Vibes wrote back shows, with the standing rules on who sees what. What Workshop Vibes writes back is
put on the rows directly here (app/fft/wv.py's own tests bring it back through its answer)."""

import base64
import io

import pytest
from PIL import Image
from sqlalchemy import select

from app import access, config
from app.fft import sending, wv
from app.fft.models import NoteIssue, NoteLine, NotePicture, SentNote
from app.importer import import_bundle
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


def _note(db) -> SentNote:
    return db.scalar(select(SentNote).order_by(SentNote.id.desc()))


def _filed(db, n: SentNote, state: str = "to_fix", **issue) -> NoteIssue:
    """What Workshop Vibes writes back once an admin files the note there as an issue (app/fft/wv.py `apply_changes`)."""
    i = NoteIssue(id=500 + n.id, state=state, **issue)
    db.add(i)
    db.flush()
    n.state, n.filed_as, n.issue_id = "filed", "issue", i.id
    db.flush()
    return i


def _reply(db, n: SentNote, words: str, place: int = 1) -> NoteLine:
    """A line Workshop Vibes wrote back for the note's sender."""
    line = NoteLine(note_id=n.id, who="claude", to="sender", text=words, approved=True, context={wv.KEY: f"note:{n.id}:{place}"})
    db.add(line)
    db.flush()
    return line


# ------------------------------------------------------------------ sending (screen 9)


def test_only_admins_and_switched_on_accounts_send(admin, player, db):
    set_role(db, "player@example.com", "player")
    assert send(player).status_code == 404 and player.get("/feedback/line").status_code == 404
    assert send(admin).status_code == 200
    assert send(admin, kind="").status_code == 400  # (what it is: picked each time, never for you)
    assert send(admin, text=" ").status_code == 400


def test_every_note_is_held_for_workshop_vibes_and_keeps_no_email(admin, sender, db):
    """A standing rule (Brett, Nov 6; R1, T1, T2): a note is kept here as the outbox and goes to Workshop Vibes, where a
    player's waits for an admin; nothing about it keeps an email or a full name."""
    r = send(sender)
    n = _note(db)
    assert r.status_code == 200 and r.json()["waits"] and n.state == "waiting" and n.issue_id is None
    assert n.first_name and "@" not in n.first_name and " " not in n.first_name and "who" not in n.context  # (T2)
    assert wv.outbox(db) == [n.id]
    assert r.json()["said"] == "Sent: an admin reads it first, then Claude."


def test_only_its_sender_sees_the_full_picture(admin, sender, dm, db):
    """A standing rule (CLAUDE.md › Visibility: character notes are visible to players but not the DM; T5): the page's
    picture comes as a full copy, its sender's alone, and a safe copy with their character notes covered, which is all
    an admin viewing as them, Workshop Vibes and Claude ever see. A picture they added is theirs to share."""
    send(sender)
    n = _note(db)
    page, added = db.scalars(select(NotePicture).where(NotePicture.note_id == n.id).order_by(NotePicture.id))
    assert page.key != page.safe_key and added.key == added.safe_key
    mine = sender.get(f"/your-notes/pictures/{page.id}")
    assert mine.status_code == 200 and mine.content == base64.b64decode(FULL.split(",")[1])
    assert dm.get(f"/your-notes/pictures/{page.id}").status_code == 404 and admin.get(f"/your-notes/pictures/{page.id}").status_code == 404
    admin.post("/view-as", data={"email": "player@example.com"})
    seen = admin.get(f"/your-notes/pictures/{page.id}")
    assert seen.status_code == 200 and seen.content == base64.b64decode(SAFE.split(",")[1])
    admin.post("/view-as/stop")
    assert wv.picture(page)["safe"] and wv.picture(page)["data"] == SAFE.split(",")[1]  # (only the safe copy goes there)


def test_a_note_sent_viewing_as_someone_keeps_no_full_copy(admin, db):
    """Sent by an admin viewing as a player: the page was the player's, so its full copy is no one's to keep."""
    set_role(db, "player@example.com", "player")
    admin.post("/view-as", data={"email": "player@example.com"})
    assert send(admin).status_code == 200
    admin.post("/view-as/stop")
    n = _note(db)
    page = db.scalar(select(NotePicture).where(NotePicture.note_id == n.id, NotePicture.kind == "page"))
    assert page.key == page.safe_key and n.context["viewing_as"] and "@" not in n.context["viewing_as"]


def test_on_staging_a_note_goes_to_askdnd_ai_with_safe_copies_only(admin, db, monkeypatch):
    """A standing rule (the audit, Nov 17; T6): staging's note reaches askdnd.ai's relay with a first name, never an
    email, and the safe copies, never the full one; askdnd.ai forwards it to Workshop Vibes. Staging never sends to
    Workshop Vibes itself, even with its address set."""
    sent = {}
    monkeypatch.setattr(config, "STAGING", True)
    monkeypatch.setenv("FFT_RELAY_KEY", "r" * 40)
    monkeypatch.setenv("WV_URL", "https://wv.test")
    monkeypatch.setattr(sending, "SEND", lambda url, payload, key: sent.update(url=url, payload=payload, key=key) or {"id": 7})
    r = send(admin)
    assert r.json() == {"ok": True, "id": 7, "waits": True, "said": "Sent to askdnd.ai: an admin reads it first."}
    assert sent["url"].endswith("/api/fft/relay") and "@" not in str(sent["payload"]) and FULL not in sent["payload"]["pictures"]
    assert SAFE in sent["payload"]["pictures"] and "html" not in sent["payload"] and db.scalar(select(SentNote)) is None
    assert not wv.enabled()


def test_on_staging_a_note_askdnd_ai_didnt_take_stays_there_saying_why(admin, db, monkeypatch):
    monkeypatch.setattr(config, "STAGING", True)
    monkeypatch.delenv("FFT_RELAY_KEY", raising=False)
    r = send(admin)
    n = _note(db)
    assert r.status_code == 200 and n.staging and "FFT_RELAY_KEY" in n.context["not_relayed"]
    assert db.execute(select(SentNote.id)).all() and not wv.enabled()


def test_the_line_beside_send_is_true(admin, sender, db, monkeypatch):
    """In Workshop Vibes the owner's own notes go straight in; everyone else's, another admin's too, wait for an admin."""
    assert sender.get("/feedback/line").json() == {"line": "An admin reads it first, then Claude."}
    assert admin.get("/feedback/line").json()["line"] == "It goes straight to Claude."  # (the owner)
    assert send(admin).json()["said"] == "Sent: it goes straight to Claude."
    monkeypatch.setattr(sending.host, "is_owner", lambda email: False)
    assert admin.get("/feedback/line").json()["line"] == "An admin reads it first, then Claude."


def test_a_page_with_a_nul_character_still_sends(admin, db):
    """Sentry ASKDND-V2-F (Nov 4): a page's text carried a NUL character, which Postgres refuses: every JSON body drops it."""
    assert send(admin, html="<main>Bag\u0000 of Holding</main>", context={"page": "Cole\u0000"}).status_code == 200
    n = _note(db)
    assert n.html == "<main>Bag of Holding</main>" and n.context["page"] == "Cole"


def test_a_standing_rule_the_page_as_drawn_never_keeps_a_players_private_parts(admin, sender, db):
    """A standing rule (Brett, 2026-10-17: character notes are visible to players but NOT the DM; T5): the page as drawn
    is kept (and sent to Workshop Vibes) with every [data-private] part emptied, whatever the browser sent (the review of
    PR #417: only app.js emptied them; an older app.js in a tab left open would have sent them)."""
    page = ('<html><body><aside class="peek"><div data-private class="nt"><p>My secret plan</p><img src="x"></div>'
            '<p>The party</p><input data-private value="hidden words"></aside></body></html>')
    send(sender, html=page)
    n = _note(db)
    assert "My secret plan" not in n.html and "hidden words" not in n.html and "The party" in n.html
    assert n.html.count('data-private="emptied"') == 2
    assert "My secret plan" not in wv.payload(db, n)["html"]


def test_a_standing_rule_the_page_as_drawn_keeps_nothing_that_wasnt_on_screen():
    """A standing rule (issue 323: the DM's scene notes are hers alone, Brett Nov 6; hidden World entries are as if they
    didn't exist, CLAUDE.md): what the person never saw on screen isn't kept either, a <template> (a closed window's)
    and anything [hidden] (a closed menu, another tab), however deep, with no attribute that could carry its words;
    and a DM's scene note, drawn [data-private], is emptied as a player's note is. What was on screen stays."""
    page = ('<html><body><main><h1>Shownmark</h1>'
            '<template id="w-x" data-window-tpl><div class="peek-head"><h2>Templatemark</h2></div><p>Tplwords</p></template>'
            '<div class="tab" hidden data-name="Hidattrmark"><section><p>Hiddenmark</p><img src="x" alt="Altmark"></section></div>'
            '<details class="tbl-scenes"><summary>Scenes</summary><div class="menu"><button type="button" data-private>Scenemenumark</button>'
            '<button type="button">+ A scene with no pin</button></div></details>'
            '<button type="button" class="tmap-pin" data-pin="1" title="Pintitlemark" data-private><span>Pinmark</span></button>'
            '<div class="peek-head" data-window data-private><h2 id=peek-title>Scenetitlemark</h2></div>'
            '<div class="peek-body scene-panel" data-private><div class=readaloud>Readaloudmark</div></div>'
            '<input type="hidden" name="place" value="1"><p>Aftermark</p></main></body></html>')
    kept = sending.safe_html(page)
    for gone in ("Templatemark", "Tplwords", "Hidattrmark", "Hiddenmark", "Altmark", "Scenemenumark", "Pintitlemark",
                 "Pinmark", "Scenetitlemark", "Readaloudmark"):
        assert gone not in kept, gone
    assert "Shownmark" in kept and "Aftermark" in kept and "+ A scene with no pin" in kept
    assert '<template data-private="emptied"></template>' in kept and '<div hidden data-private="emptied"></div>' in kept
    assert kept.count('data-private="emptied"') == 6  # (the template, the hidden tab, the menu's scene, the pin, the window's head and body)
    assert '<input type="hidden" name="place" value="1">' in kept  # (a form's hidden field is no [hidden] part)


def test_a_standing_rule_the_page_as_drawn_keeps_no_windows_label_and_no_corner_card():
    """A standing rule (issue 323, the reviews of #630): a side panel and a window's head are labelled with the window's
    title (app.js), which may be a scene's or a hidden entry's, so the copy keeps neither their `aria-label` nor their
    `title`, whatever an older app.js sent; and the corner cards ("<a scene> is gone.", a merge's word) are never what a
    note is about, so the copy keeps none. Every other label stays, and what's in the window stays."""
    page = ('<html><body><main><p title="Keptmark">a</p></main>'
            '<aside class="peek open" id="peek" aria-label="Labelmark Vault" tabindex="-1" data-url="/x">'
            '<div class="peek-head" data-window title="Titlemark &amp; co"><div><h2 id=peek-title>Windowmark</h2></div></div></aside>'
            '<div class="cards" id="cards" aria-live="polite"><div class=card><p>Cardmark Vault is gone.</p></div></div></body></html>')
    kept = sending.safe_html(page)
    assert "Labelmark" not in kept and "Titlemark" not in kept and "Cardmark" not in kept
    assert 'title="Keptmark"' in kept and "Windowmark" in kept  # (any other label; the window's own words)
    assert '<aside class="peek open" id="peek" tabindex="-1" data-url="/x">' in kept and '<div id="cards" data-private="emptied"></div>' in kept


def test_hidden_mark_marks_a_hidden_entry_and_nothing_a_page_doesnt_have():
    """`hidden_mark` (issue 323): an entry not published, or any in a list, is marked; a published one, None and what a
    template doesn't have (Jinja's Undefined: an inbox item that's no entry's) are not."""
    from types import SimpleNamespace

    from app.models import Status
    from app.templating import hidden_mark, templates

    hid, shown = SimpleNamespace(status=Status.DRAFT), SimpleNamespace(status=Status.PUBLISHED)
    assert hidden_mark(hid) == " data-private" and hidden_mark([shown, hid]) == " data-private"
    assert hidden_mark(shown) == hidden_mark(None) == hidden_mark([]) == ""
    tpl = templates.env.from_string("<i{{ hidden_mark(it.entity) }}>")
    assert tpl.render(it={"type": "session"}) == "<i>" and tpl.render(it={"entity": hid}) == "<i data-private>"


# ------------------------------------------------------------------ Notes you sent (screen 15)


def test_a_note_that_only_moved_on_says_updated_and_one_with_a_reply_says_new_reply(admin, sender, db):
    """Issue 25 (Brett's round, Nov 18): a note whose status had only moved on said "new reply" in Notes you sent. It
    says updated until someone writes to its sender; then new reply. (Opening the tab shows what's new, then clears it.)"""
    send(sender, text="Rest wraps on a phone.")
    n = _note(db)
    assert "data-new-reply" not in sender.get("/your-notes?tab=askdnd").text  # (just sent: nothing new to its sender)
    _filed(db, n)  # (filed in Workshop Vibes: it moved on, nobody wrote)
    assert 'data-new-reply="moved"' in sender.get("/your-notes?tab=askdnd").text
    _reply(db, n, "Thanks: it's being fixed.")
    assert 'data-new-reply="reply"' in sender.get("/your-notes?tab=askdnd").text


def test_a_reply_to_a_sender_is_a_new_reply_never_a_question_and_the_list_has_its_filters(admin, sender, db):
    """Issues 30 to 32 on askdnd.ai (Brett's round, Nov 18): Claude's reply on a note read "Claude is fixing it, and asked
    you something" and its box "Your answer", though the reply asked nothing (a line isn't marked a question, and its
    words never decide); and About askdnd's list had no search or filters, only a Counted line."""
    send(sender, text="The page's picture leaves out the menu bar.")
    n = _note(db)
    _filed(db, n)
    _reply(db, n, "Thanks: I'll fix it after your round.")
    page = sender.get("/your-notes?tab=askdnd").text
    assert "asked you something" not in page and "Your answer" not in page and "Something to add" in page
    assert 'data-new-reply="reply"' in page
    assert 'data-list="notes-askdnd"' in page and "data-ls-above" in page and "data-ls-row" in page
    assert "Counted:" not in page


def test_lines_to_claude_stay_between_you_and_claude(admin, sender, db):
    """A standing rule (R2): a sender reads only the lines meant for them: never Brett and Claude's to each other."""
    send(sender)
    n = _note(db)
    i = _filed(db, n)
    db.add(NoteLine(issue_id=i.id, who="admin", to="claude", text="Check the Wizard too.", approved=True))
    db.add(NoteLine(issue_id=i.id, who="claude", to="sender", text="Thanks: it's being fixed.", approved=True))
    db.flush()
    mine = sender.get("/your-notes?tab=askdnd").text
    assert "it&#39;s being fixed" in mine and "Check the Wizard" not in mine


def test_add_to_it_goes_on_to_workshop_vibes_and_does_it_work_now(admin, sender, db):
    """T1: what a player adds waits for an admin (in Workshop Vibes); it's held here to go there. R5: the player whose
    note prompted a fix says whether it works now, from the steps Workshop Vibes sent with its reply."""
    send(sender)
    n = _note(db)
    i = _filed(db, n)
    sender.post(f"/your-notes/notes/{n.id}", data={"text": "It also happens on Battle."})
    line = db.scalar(select(NoteLine).where(NoteLine.note_id == n.id, NoteLine.who == "sender"))
    assert line is not None and not line.approved and line.context[wv.HELD] is True
    me = db.scalar(select(SentNote.user_id).where(SentNote.id == n.id))
    i.state, i.confirm_by = "ready", me
    n.context = {**n.context, wv.TRYING: {"issue": i.id, "steps": ["Open Battle on a phone."], "expect": "Rest on one line."}}
    db.flush()
    page = sender.get("/your-notes?tab=askdnd").text
    assert 'data-works="yes"' in page and 'data-turn="yours"' in page and "Open Battle on a phone." in page
    sender.post(f"/your-notes/notes/{n.id}/works", data={"answer": "yes"})
    assert i.state == "closed" and i.close_reason == "works"
    said = db.scalars(select(NoteLine).where(NoteLine.note_id == n.id).order_by(NoteLine.id.desc())).first()
    assert said.text == "It works now." and said.context[wv.WORKS] is True


def test_new_reply_is_counted_once_and_cleared_by_reading(admin, sender, db):
    send(sender)
    n = _note(db)
    assert sender.get("/your-notes/news").json()["tabs"]["askdnd"] == 0
    _filed(db, n)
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
    pic = db.scalar(select(NotePicture).where(NotePicture.note_id == n.id))
    assert sender.get(f"/your-notes/pictures/{pic.id}").status_code == 404


def test_claudes_addresses_are_links_a_senders_are_not(admin, sender, db):
    """Brett's note 105 (Nov 17): Claude's words show their https:// addresses as links on Notes you sent; a sender's
    words never become links."""
    send(sender, text="See https://example.com/mine please.")
    n = _note(db)
    _filed(db, n)
    _reply(db, n, "The mockup: https://claude.ai/artifact/abc.")
    page = sender.get("/your-notes?tab=askdnd").text
    assert '<a href="https://claude.ai/artifact/abc"' in page and 'href="https://example.com/mine' not in page


def test_every_picture_added_to_a_note_shows_and_one_without_a_safe_copy_is_never_served_viewing_as(admin, sender, db):
    """The review of PR #417: Add to it takes up to four screenshots, and Notes you sent showed only the last; and a
    carried-over picture with no safe copy made the page fail for an admin viewing as its sender."""
    send(sender)
    n = _note(db)
    shots = [("pics", (f"s{i}.png", base64.b64decode(ADDED.split(",")[1]), "image/png")) for i in range(3)]
    assert sender.post(f"/your-notes/notes/{n.id}", data={"text": "Three more"}, files=shots).status_code in (200, 303)
    mine = sender.get(f"/your-notes?tab=askdnd&note=f{n.id}").text
    line_pics = db.scalars(select(NotePicture).where(NotePicture.line_id.isnot(None))).all()
    assert len(line_pics) == 3 and all(f"/your-notes/pictures/{p.id}" in mine for p in line_pics)
    page = db.scalar(select(NotePicture).where(NotePicture.note_id == n.id, NotePicture.kind == "page"))
    page.safe_key = None  # (as the old carry-over kept a player's carried-over page picture)
    db.flush()
    set_role(db, "player@example.com", "player")
    admin.post("/view-as", data={"email": "player@example.com"})
    assert admin.get(f"/your-notes/pictures/{page.id}").status_code == 404
    admin.post("/view-as/stop")


def test_a_closed_note_says_why_and_a_declined_one_is_done(admin, sender, db):
    send(sender, text="The coins don't add up.")
    n = _note(db)
    _filed(db, n, state="closed", close_reason="wont", close_words="It's how D&D Beyond counts them.")
    page = sender.get(f"/your-notes?tab=askdnd&note=f{n.id}").text
    assert "It&#39;s how D&amp;D Beyond counts them." in page and 'data-turn="closed"' in page
    send(sender, text="Another one.")
    m = _note(db)
    m.state = "declined"
    db.flush()
    assert sender.get("/your-notes").status_code == 200
