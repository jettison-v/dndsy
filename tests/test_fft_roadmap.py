"""The Roadmap in askdnd (Brett's picks, Nov 20, docs/mockups/roadmap-in-askdnd/): ideas that need discussion, each with
its scope as versions, Brett's additions and Claude's answers, his one OK, steps his or Claude's, and the plans
building it; done is History. Claude writes it from chat through the API; only Brett says a scope looks right."""

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config
from app.db import get_db
from app.fft import roadmap_page, rules, testing_page
from app.fft.models import FftAddition, FftEvent, FftIdea, FftItem, FftNote
from app.importer import import_bundle
from app.main import app
from tests import menu
from tests.table_setup import BUNDLE

CLAUDE = "c" * 40


@pytest.fixture(autouse=True)
def table(db):
    import_bundle(db, BUNDLE)
    db.flush()


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_KEY", CLAUDE)
    before = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides[get_db] = before


H = {"X-Fft-Key": CLAUDE}


def _scoped(db, title="The Roadmap in askdnd"):
    it = rules.new_idea(db, "claude", title, "Record items and work them.", where="chat")
    rules.write_scope(db, "claude", it, what="Roadmap items inside askdnd.", inside=["Items by section", "Steps"], not_now=["Players"])
    db.flush()
    return it


def test_an_idea_is_scoped_in_versions_and_brett_says_it_looks_right(db, admin):
    it = _scoped(db)
    add = rules.add_to_item(db, "user:1", it, "Make it its own page.", user_id=None)
    rules.write_scope(db, "claude", it, what="Roadmap items inside askdnd.", inside=["Its own page"], changed="Its own page, from your addition")
    rules.answer_addition(db, "claude", add, "in", "Its own page in Our work.", scope_version=2)
    db.flush()
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert 'data-version="2"' in page and 'data-ver="1"' in page and "data-changed" in page and 'data-answer="in"' in page
    assert 'data-do="agree"' in page
    assert "v1" in admin.get(f"/manage/roadmap/{it.id}?ver=1").text
    r = admin.post(f"/manage/roadmap/{it.id}", data={"do": "agree", "seen": 1}, follow_redirects=False)  # (read an old version: refused)
    assert r.status_code == 303 and rules.latest_scope(db, it).agreed_at is None
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "agree", "seen": 2})
    assert rules.latest_scope(db, it).agreed_at is not None
    assert 'data-do="agree"' not in admin.get(f"/manage/roadmap/{it.id}").text


def test_the_roadmap_lists_open_items_by_section_and_done_behind_show_finished(db, admin):
    """Done leaves the list (Brett, Nov 20), now behind Show finished in the same table (issue 174, his pick F1 A)."""
    now = rules.new_idea(db, "claude", "Found, Fixed, Tried", section="now")
    later = rules.new_idea(db, "claude", "The component library", section="later")
    shipped = rules.new_idea(db, "claude", "The menu bar")
    rules.ship_item(db, "claude", shipped)
    db.flush()
    page = admin.get("/manage/roadmap").text
    assert page.index(f'data-item="{now.id}"') < page.index(f'data-item="{later.id}"') < page.index(f'data-item="{shipped.id}"')
    assert 'data-section="now"' in page and 'data-stage-word="idea"' in page and "data-ls-finished-toggle" in page
    done = re.search(rf'<tr[^>]*data-item="{shipped.id}"[^>]*>', page).group(0)
    assert "data-ls-finished" in done and "data-ls-finished" not in re.search(rf'<tr[^>]*data-item="{now.id}"[^>]*>', page).group(0)
    admin.post(f"/manage/roadmap/{later.id}", data={"do": "move", "section": "paused"})
    assert later.section == "paused"
    assert "data-move" in admin.get(f"/manage/roadmap/{now.id}").text


def test_new_idea_and_additions_from_askdnd(db, admin):
    assert 'name="title"' in admin.get("/manage/roadmap/new").text
    r = admin.post("/manage/roadmap", data={"title": "A weekly digest", "words": "Email the table's notes weekly.", "section": "next"}, follow_redirects=False)
    it = db.scalar(select(FftItem).where(FftItem.title == "A weekly digest"))
    assert r.headers["location"] == f"/manage/roadmap/{it.id}"
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "add", "words": "Only for admins."})
    words = [a.words for a in db.scalars(select(FftAddition).where(FftAddition.item_id == it.id).order_by(FftAddition.id))]
    assert words == ["Email the table's notes weekly.", "Only for admins."]
    assert admin.post("/manage/roadmap", data={"title": " ", "section": "next"}).status_code == 400


def test_steps_carry_it_out_and_bretts_wait_in_for_you(db, admin):
    it = _scoped(db)
    db.flush()
    rows = [r for g in testing_page.for_you(db, "laptop") for r in g["rows"]]
    assert any(r["key"] == f"r{it.id}" and r["kind"] == "scope" for r in rows)  # (a scope waiting for his OK)
    win = admin.get(f"/manage/item/r{it.id}").text
    assert 'data-do="agree"' in win
    rules.agree_scope(db, "user:1", it)
    mine = rules.add_step(db, "claude", it, "Try it on askdnd.ai", whose="brett")
    rules.add_step(db, "claude", it, "Build the pages")
    db.flush()
    assert it.next_whose == "brett"  # (its next step is Brett's: R15 skips it)
    rows = [r for g in testing_page.for_you(db, "laptop") for r in g["rows"]]
    assert any(r["key"] == f"r{it.id}" and r["kind"] == "roadmap" for r in rows)
    assert 'data-step="' in admin.get(f"/manage/roadmap/{it.id}?tab=steps").text
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "tick", "step": mine.id})
    assert mine.done_at is not None and it.next_whose == "claude"
    rows = [r for g in testing_page.for_you(db, "laptop") for r in g["rows"]]
    assert not any(r["key"] == f"r{it.id}" for r in rows)


def test_a_note_becomes_a_roadmap_idea_and_undo_takes_it_back(db, admin):
    note = rules.send_note(db, user_id=None, first_name="Trah", role="player", kind="idea", text="Could the dice make a sound?")
    db.flush()
    assert "A Roadmap idea" in admin.get(f"/manage/item/n{note.id}").text
    admin.post(f"/manage/feedback/notes/{note.id}", data={"do": "idea"})
    idea = db.get(FftIdea, note.idea_id)
    it = db.get(FftItem, idea.item_id)
    assert idea.state == "roadmap" and it.title and db.scalar(select(FftAddition.words).where(FftAddition.item_id == it.id)) == note.text
    assert 'data-tab="ideas"' not in admin.get("/manage/feedback?tab=open").text  # (no Ideas tab: ideas are the Roadmap's)
    admin.post(f"/manage/feedback/notes/{note.id}/undo")
    assert db.get(FftNote, note.id).state == "waiting" and db.get(FftItem, it.id) is None


def test_claude_writes_the_roadmap_from_chat_and_never_agrees(db, api):
    made = api.post("/api/fft/roadmap", headers=H, json={"title": "Scheduled jobs report", "words": "Wire the jobs to Work.", "size": "M"}).json()
    iid = made["id"]
    assert made["stage"] == "idea" and made["size"] == "M"
    got = api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "scope", "what": "Each job reports its run.", "inside": ["The Mini", "GitHub"], "changed": ""}).json()
    assert got["stage"] == "scoping" and got["scope_version"] == 1
    assert api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "agree"}).status_code == 403  # (only Brett)
    api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "add", "words": "Backups too."})
    whole = api.get(f"/api/fft/roadmap/{iid}", headers=H).json()
    add = whole["additions"][-1]
    assert add["where"] == "chat" and add["words"]["by"] == "Brett" and whole["unanswered"] == 2
    api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "answer", "addition": add["id"], "answer": "in", "words": "Backups too.", "version": 2})
    api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "step", "text": "Report from the Mini"})
    step = api.get(f"/api/fft/roadmap/{iid}", headers=H).json()["steps"][0]
    assert api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "tick", "step": step["id"]}).json()["steps"] == [1, 1]
    assert [x["id"] for x in api.get("/api/fft/roadmap", headers=H).json()["items"]] == [iid]
    assert api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "move", "section": "sideways"}).status_code == 400
    assert api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "ship"}).status_code == 400  # (no result: Brett, Nov 20)
    api.post(f"/api/fft/roadmap/{iid}", headers=H, json={"do": "ship", "result": "Every job reports its run.\nBackups too."})
    assert api.get("/api/fft/roadmap", headers=H).json()["items"] == [] and api.get("/api/fft/roadmap?history=1", headers=H).json()["items"]
    assert api.get("/api/fft/roadmap").status_code == 404  # (no key)


def test_ideas_from_before_are_placed_on_the_roadmap_or_as_an_improvement(db, api):
    a = rules.send_note(db, user_id=None, first_name="Trah", role="player", kind="idea", text="A dice sound.")
    b = rules.send_note(db, user_id=None, first_name="Trah", role="player", kind="idea", text="Show temp HP beside the total.")
    ia, ib = rules.file_idea(db, "user:1", a), rules.file_idea(db, "user:1", b)
    db.flush()
    assert {x["id"] for x in api.get("/api/fft/ideas", headers=H).json()["items"]} == {ia.id, ib.id}
    item = api.post(f"/api/fft/ideas/{ia.id}", headers=H, json={"do": "roadmap"}).json()["item"]
    issue = api.post(f"/api/fft/ideas/{ib.id}", headers=H, json={"do": "improvement"}).json()["issue"]
    assert db.get(FftItem, item).title and db.get(FftNote, b.id).issue_id == issue and api.get("/api/fft/ideas", headers=H).json()["items"] == []


def test_the_one_order_puts_now_before_later_however_dragged(db):
    later = rules.new_idea(db, "claude", "Later one", section="later")
    now = rules.new_idea(db, "claude", "Now one", section="now")
    rules.order_items(db, "user:1", [later.id, now.id])  # (dragged in the Later section: its place is first)
    db.flush()
    got = list(db.scalars(select(FftItem.id).where(FftItem.id.in_([later.id, now.id])).order_by(rules.item_rank(), FftItem.place)))
    assert got == [now.id, later.id]


def test_a_standing_rule_the_roadmap_is_for_admins_only(db, dm, player):
    """A standing rule (Brett, Nov 16: the tool is admins'): the DM and a player get no Roadmap and change nothing."""
    it = _scoped(db)
    for who in (dm, player):
        for path in ("/manage/roadmap", f"/manage/roadmap/{it.id}", "/manage/roadmap/new"):
            r = who.get(path)
            assert r.status_code in (303, 403, 404) or "data-fft-page" not in r.text, path
        who.post(f"/manage/roadmap/{it.id}", data={"do": "agree", "seen": 1})
        who.post("/manage/roadmap", data={"title": "Theirs", "section": "next"})
    assert rules.latest_scope(db, it).agreed_at is None and db.scalar(select(FftItem).where(FftItem.title == "Theirs")) is None


def test_a_shipped_item_says_what_it_changed_with_its_numbers(db, admin, api):
    """Brett, Nov 20: "do you write a result after each item is completed? It should include results, such as how much
    performance improved": the first line the headline, a line per result; on its page and in History; a shipped item
    without one is a gap of Claude's (Claude missed)."""
    from app.fft import views

    it = rules.new_idea(db, "claude", "Performance: the whole tool", section="now")
    db.flush()
    api.post(f"/api/fft/roadmap/{it.id}", headers=H, json={"do": "set", "result": "Pages about 74% quicker\nTool corrections 5.8 s → 0.8 s"})
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert 'data-result="so-far"' in page and "Tool corrections 5.8 s → 0.8 s" in page
    other = rules.new_idea(db, "claude", "The menu bar")
    rules.ship_item(db, "user:1", other)  # (Brett's own Shipped press: no result yet)
    db.flush()
    assert any(g["kind"] == "no_result" and g["id"] == other.id for g in views.gaps(db))
    assert 'data-result="none"' in admin.get(f"/manage/roadmap/{other.id}").text
    api.post(f"/api/fft/roadmap/{other.id}", headers=H, json={"do": "set", "result": "One bar, one way to show where you are"})
    rules.ship_item(db, "claude", it, result="Pages about 74% quicker\nTool corrections 5.8 s → 0.8 s")
    db.flush()
    assert not any(g["kind"] == "no_result" for g in views.gaps(db))
    hist = admin.get("/manage/roadmap").text  # (its finished rows say what each shipped item changed)
    assert "Pages about 74% quicker" in hist and "One bar, one way to show where you are" in hist
    assert 'data-result="done"' in admin.get(f"/manage/roadmap/{it.id}").text


def test_comments_on_a_scope_reach_claude_at_once_then_needs_changes_is_claudes_turn(db, admin, api):
    """Issue 54 (Brett, Nov 20: "There is no place for me to say the scope isn't OK or to add additional comments"; his
    picks on docs/mockups/roadmap-scope-review/): a comment on a line or the whole reaches Claude as he writes it (Roadmap
    item 51, his scope v4, Nov 30: a comment held until he answered sat unsent); Needs changes… makes it Claude's turn to
    answer each one and write the next version."""
    from app.fft import views

    it = _scoped(db)
    db.flush()
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert 'data-line="in:0"' in page and 'data-do="changes"' in page and 'data-do="agree"' in page and "data-general" in page
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Sections, or one long list?"})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "words": "Keep it small."})
    sent = list(db.scalars(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.where == "askdnd")))  # (sent as he writes them: Roadmap item 51, scope v4)
    assert len(sent) == 2 and {a.on_line for a in sent} == {"in:0", ""} and sent[0].on_version == 1 and not any(a.held for a in sent)
    assert any(a["words"]["quoted"] == "Keep it small." for a in api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["additions"])  # (Claude's at once)
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert 'data-line="in:0"' in page and 'class="rm-line has"' in page
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "changes", "seen": 1})  # (his comments already say what: Needs changes needs no more)
    assert not db.scalar(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.held.is_(True)))
    assert rules.latest_scope(db, it).changes_at is not None
    whole = api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()
    assert whole["stage"] == "revising" and whole["changes_asked"] and {a["on"] for a in whole["additions"]} >= {"in:0", ""}
    rows = [r for g in testing_page.for_you(db, "laptop") for r in g["rows"]]
    assert not any(r["key"] == f"r{it.id}" for r in rows)  # (Claude's turn: off his For you)
    assert any(g["kind"] == "scope_changes" and g["id"] == it.id for g in views.gaps(db))
    assert 'data-turn="claude"' in admin.get(f"/manage/roadmap/{it.id}").text  # (Claude's turn: the pill at the top says so)
    rules.write_scope(db, "claude", it, what="Smaller.", inside=["Items by section"], changed="From your comments")
    db.flush()
    assert not any(g["kind"] == "scope_changes" for g in views.gaps(db)) and 'data-do="changes"' in admin.get(f"/manage/roadmap/{it.id}").text


def test_a_scopes_open_questions_are_decisions_on_the_item_answered_under_needs_you(db, admin, api):
    """Roadmap item 55 (Brett's picks: one decision per ask, owned by its item; Needs you first): a scope's open questions
    become decisions on the item, shown first under Needs you with Claude's suggestion marked and an answer in words;
    an answer comes back to the item and shows under Why's Decided; a new version supersedes those still open."""
    from app.fft.models import FftQuestion

    it = rules.new_idea(db, "claude", "Usage limits", section="now")
    api.post(f"/api/fft/roadmap/{it.id}", headers=H, json={"do": "scope", "what": "Stop before a limit.", "inside": ["A setting"],
                                                           "questions": ["Which limit?", "Pause or stop?"], "suggest": ["85% of the week", ""]})
    ds = rules.decisions(db, it)
    assert [(d.text, d.from_scope, [c["label"] for c in d.choices], d.mine) for d in ds] == [("Which limit?", 1, ["85% of the week"], 0), ("Pause or stop?", 1, [], None)]
    page = admin.get(f"/manage/roadmap/{it.id}").text
    needs = page[page.index("data-needs"):page.index("</section>", page.index("data-needs"))]
    assert f'data-decision="{ds[0].id}"' in needs and f'data-decision="{ds[1].id}"' in needs and 'data-decision="scope"' in needs
    assert needs.count("data-mine") == 1 and needs.count("data-in-words") == 2 and 'data-owed="3"' in page
    r = admin.post(f"/manage/testing/questions/{ds[0].id}", data={"choice": "0", "back": f"/manage/roadmap/{it.id}"}, follow_redirects=False)
    assert r.headers["location"] == f"/manage/roadmap/{it.id}"  # (back to the item it was answered on)
    admin.post(f"/manage/testing/questions/{ds[1].id}", data={"text": "Pause", "back": "/elsewhere"}, follow_redirects=False)
    db.expire_all()
    assert rules.decisions(db, it) == [] and db.get(FftQuestion, ds[1].id).answer_text == "Pause"
    why = admin.get(f"/manage/roadmap/{it.id}?tab=why").text
    decided = why[why.index("data-decided"):]
    assert "85% of the week" in decided and "Pause" in decided
    rules.write_scope(db, "claude", it, what="Stop before a limit.", inside=["A setting"], questions=["Warn first?"])
    rules.write_scope(db, "claude", it, what="Stop before a limit.", inside=["A setting"], questions=["Warn at 80%?"])
    db.flush()
    assert [d.text for d in rules.decisions(db, it)] == ["Warn at 80%?"]  # (the earlier version's open one superseded)
    got = api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()
    assert got["scopes"][0]["suggested"] == ["85% of the week", ""]


def test_a_question_about_a_builds_area_is_a_decision_on_its_item_but_not_fixes_and_polish(db):
    """Roadmap item 55: a question about a Roadmap build's area is a decision on that item; one about a Product Area's
    batch (the standing Fixes and polish) stays a question of its own; an item's decision may offer one choice or none."""
    it = _scoped(db, "A build")
    area = rules.new_area(db, "claude", it, "The build")
    from app.fft.models import FftArea

    standing = rules.new_item(db, "claude", "Fixes", standing=True)
    db.flush()
    batch = FftArea(item_id=standing.id, title="A batch", key="batch")
    db.add(batch)
    db.flush()
    q1 = rules.ask(db, "claude", about="area", about_id=area.id, text="Which way?", choices=[{"label": "A"}, {"label": "B"}])
    q2 = rules.ask(db, "claude", about="area", about_id=batch.id, text="Which way?", choices=[{"label": "A"}, {"label": "B"}])
    q3 = rules.ask(db, "claude", about="item", about_id=it.id, text="Name it?", choices=[{"label": "Yes"}], mine=0)
    assert (q1.item_id, q2.item_id, q3.item_id) == (it.id, None, it.id)
    with pytest.raises(rules.RuleError):
        rules.ask(db, "claude", about="area", about_id=batch.id, text="One?", choices=[{"label": "Only"}])  # (two to four, off an item)

def test_a_comment_held_from_before_goes_out_with_the_next_one(db, admin):
    """The review of #589: comments held under the old rule (until Scope looks right or Needs changes…) go to Claude with
    his next comment, so none waits on a press he doesn't know to make; and Needs changes… takes his comments as saying
    what, without more words."""
    it = _scoped(db)
    old = FftAddition(item_id=it.id, words="From before.", where="askdnd", on_line="", on_version=1, held=True)
    db.add(old)
    db.flush()
    assert rules.commented_on(db, it, rules.latest_scope(db, it))  # (the held one counts: it's his comment)
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "words": "Something new."})
    assert not old.held
    page = admin.get(f"/manage/roadmap/{it.id}").text
    box = page[page.index('name="words" rows="3"'):][:120]
    assert "required" not in box  # (Needs changes… may go with his comments alone)


def test_needs_changes_says_what_and_a_sent_comment_stays(db, admin):
    it = _scoped(db)
    db.flush()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "changes", "seen": 1})  # (nothing said: refused)
    assert rules.latest_scope(db, it).changes_at is None
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "what", "words": "Too broad."})
    a = db.scalar(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.on_line == "what"))
    assert a is not None and not a.held  # (sent at once: nothing to take back)
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "drop", "addition": a.id})
    assert db.get(FftAddition, a.id) is not None
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:9", "words": "No such line."})
    assert not db.scalar(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.on_line == "in:9"))
    rules.write_scope(db, "claude", it, what="v2", inside=["One"])
    db.flush()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "agree", "seen": 1})  # (read v1 while v2 came: refused, R14)
    assert rules.latest_scope(db, it).agreed_at is None


def test_discuss_with_claude_opens_a_new_session_about_the_item(db, admin, api, monkeypatch):
    """Issue 54 (Brett's pick 4): a new Claude Code session with a message about the item filled in, on this Mac
    (claude://code/new, in the project's folder) or on claude.ai/code with its repo; it writes back as a discussion."""
    from urllib.parse import parse_qs, urlparse

    monkeypatch.setattr(config, "DISCUSS_FOLDER", "/Users/someone/Code/project")
    it = _scoped(db)
    db.flush()
    assert 'data-do="discuss"' in admin.get(f"/manage/roadmap/{it.id}").text
    win = admin.get(f"/manage/roadmap/{it.id}/discuss").text
    import html
    mac = html.unescape(win.split('data-open="mac"')[0].rsplit('href="', 1)[1].split('"')[0])
    web = html.unescape(win.split('data-open="web"')[0].rsplit('href="', 1)[1].split('"')[0])
    q = parse_qs(urlparse(mac).query)
    assert mac.startswith("claude://code/new?") and q["folder"] == ["/Users/someone/Code/project"] and f"roadmap {it.id}" in q["q"][0]
    assert "--where discussion" in q["q"][0] and "Never say the scope looks right" in q["q"][0]
    w = parse_qs(urlparse(web).query)
    assert web.startswith("https://claude.ai/code/new?") and w["repo"] == [config.DISCUSS_REPO] and w["q"] == q["q"]
    api.post(f"/api/fft/roadmap/{it.id}", headers=H, json={"do": "add", "words": "Sections, not a list.", "where": "discussion"})
    assert db.scalar(select(FftAddition.where).where(FftAddition.item_id == it.id).order_by(FftAddition.id.desc())) == "discussion"


def test_a_roadmap_row_in_for_you_says_why_it_is_yours_and_opens_the_item(db, admin):
    """Brett, Nov 20: "I don't understand why roadmap items that have confirmed scope remain in For You table and what the
    actual next steps are. The navigation is also circular and you never actually get to the roadmap item." Its window
    says where it stands and why the step is his, and its links go to the item on the Roadmap, never back to For you."""
    it = _scoped(db)
    rules.agree_scope(db, "user:1", it)
    rules.add_step(db, "claude", it, "Audit the roll card", whose="brett")
    db.flush()
    win = admin.get(f"/manage/item/r{it.id}?from=foryou").text
    assert 'data-stage-word="agreed"' in win and 'data-sec="steps"' in win and 'data-do="open-page"' in win
    assert f'href="/manage/roadmap/{it.id}"' in win and "/manage/for-you?open=" not in win


def test_scope_it_puts_an_unscoped_item_first_in_claudes_queue_until_its_scope_is_written(db, admin, api):
    """Scope it (issue 60, Brett's pick Nov 21): an item with no scope offers it; one press puts the item first in Claude's
    queue and in Claude's hands, Not now takes it back, and its first version ends it."""
    from app.fft import views

    it = rules.new_idea(db, "claude", "Homebrew items", "Easier builder.", where="chat")
    db.flush()
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert 'data-scope-none' in page and 'data-do="scope-it"' in page and 'data-stage-word="idea"' in page
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "scope_it"})
    db.refresh(it)
    assert it.scope_asked_at is not None
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert 'data-scope-asked' in page and 'data-stage-word="asked"' in page and 'data-do="not-now"' in page
    assert rules.pick_next(db).item.id == it.id
    assert any(g["kind"] == "scope_asked" and g["id"] == it.id for g in views.gaps(db))
    assert api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["scope_asked"] is True
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "not_now"})
    db.refresh(it)
    assert it.scope_asked_at is None and not any(g["kind"] == "scope_asked" for g in views.gaps(db))
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "scope_it"})
    rules.write_scope(db, "claude", it, what="An easier builder.", inside=["Start from a weapon"])
    db.flush()
    assert not any(g["kind"] == "scope_asked" for g in views.gaps(db))
    assert rules.pick_next(db).item is None or rules.pick_next(db).item.id != it.id
    r = admin.post(f"/manage/roadmap/{it.id}", data={"do": "scope_it"}, follow_redirects=False)  # (it has one: refused)
    assert r.status_code == 303 and 'data-do="scope-it"' not in admin.get(f"/manage/roadmap/{it.id}").text


def test_an_items_why_is_a_line_then_points_with_the_decisions_behind_it(db, admin, api):
    """The why (Brett's pick Nov 21): its first line the headline, each line after it a point, the decisions behind it in
    a quiet line; the facts a labelled strip that says Next once."""
    it = rules.new_idea(db, "claude", "Homebrew items", where="chat")
    db.flush()
    api.post(f"/api/fft/roadmap/{it.id}", json={"do": "set", "why": "Make homebrew items easy.\n- Start from a weapon\n- Give one to a character",
                                                "why_from": "From your picks on Item Builder.", "size": "M"}, headers=H)
    page = admin.get(f"/manage/roadmap/{it.id}").text
    why = page[page.index("data-why>"):page.index("</section>", page.index("data-why>"))]
    assert why.count("<li>") == 2 and "homebrew items easy" in why.split("<li>")[0] and "data-why-from" in why
    facts = page[page.index("data-facts"):page.index("</p>", page.index("data-facts"))]  # (one quiet line of facts: issue 306)
    assert 'data-section="' in facts and "<dt>Size</dt><dd>M</dd>" in facts and "data-stage-word" in facts
    assert 'role="tablist"' in page and all(f'id="t-{t}"' in page for t in ("scope", "mockups", "evidence", "build", "activity"))
    assert page.index('data-tab="t-scope"') < page.index('data-tab="t-activity"') and 'id="t-why"' not in page  # (five tabs, Why under the title and on Activity: Brett, Dec 1)
    assert admin.get(f"/manage/roadmap/{it.id}?tab=why").text.count('aria-selected="true" data-tab="t-activity"') == 1  # (an old Why link opens Activity)
    assert admin.get(f"/manage/roadmap/{it.id}?tab=steps").text.count('aria-selected="true" data-tab="t-build"') == 1  # (an old tab's link opens its new one)


def test_an_items_pages_open_in_askdnd_from_its_window_and_page(db, admin):
    """Issue 105 (Brett's note, Nov 23: "This scope does not allow me to open the mockup where I need to ask questions in
    order for you to set the scope"): the pages an item points to, by a claude.ai link or a docs/ path in its scope or
    steps, open inside askdnd from its window in For you and from its page; a link Documents doesn't list is left out."""
    from app import documents

    entry = next(e for e in documents.library() if e.get("link"))
    other = next(e for e in documents.library() if e["id"] != entry["id"])
    it = _scoped(db)
    rules.write_scope(db, "claude", it, what="One page for you to read.", inside=[f"The page: {entry['link']}", f"Built from {other['source']}",
                                                                            "And https://claude.ai/artifact/NotInTheLibrary"])
    db.flush()
    want = [f'href="/manage/documents/{entry["id"]}"', f'href="/manage/documents/{other["id"]}"']
    window = admin.get(f"/manage/item/r{it.id}").text
    assert all(w in window for w in want) and 'data-sec="pages"' in window and "NotInTheLibrary" not in window.split('data-sec="pages"')[1].split("</section>")[0]
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert all(w in page for w in want) and "data-page=" in page
    stepped = _scoped(db, "A step names it")  # (item 38's page was named only in Brett's step)
    rules.add_step(db, "claude", stepped, f"Read the comparison: {entry['link']}", whose="brett")
    db.flush()
    assert want[0] in admin.get(f"/manage/item/r{stepped.id}").text
    added = _scoped(db, "An addition names it")  # (a page Brett pastes into an addition; the review of #475)
    rules.add_to_item(db, "user:1", added, f"Also read {other['source']}", user_id=None)
    db.flush()
    assert want[1] in admin.get(f"/manage/item/r{added.id}").text
    bare = _scoped(db, "No pages")
    assert 'data-sec="pages"' not in admin.get(f"/manage/item/r{bare.id}").text and "data-page=" not in admin.get(f"/manage/roadmap/{bare.id}").text


def test_an_item_ships_only_once_every_step_is_ticked_or_removed(db):
    """Brett, Nov 24: R42 sat in History at 5 of 7, its next step Claude's. A step left open is ticked or removed before
    the item ships; Not doing still closes an item whatever its steps."""
    it = rules.new_idea(db, "claude", "A small build", section="now")
    db.flush()
    done, later = rules.add_step(db, "claude", it, "Build it"), rules.add_step(db, "claude", it, "Look again next month")
    rules.tick_step(db, "claude", done)
    with pytest.raises(rules.RuleError, match="1 step still open"):
        rules.ship_item(db, "claude", it, result="Built")
    assert it.section == "now"
    rules.remove_step(db, "claude", later)
    rules.ship_item(db, "claude", it, result="Built")
    assert it.section == "shipped"
    other = rules.new_idea(db, "claude", "Not now")
    db.flush()
    rules.add_step(db, "claude", other, "Something")
    rules.ship_item(db, "claude", other, not_doing=True, result="Not needed")
    assert other.section == "not_doing"


def test_an_ideas_sender_hears_when_it_joins_the_roadmap_and_when_it_ships(db, admin):
    """R10's slice 5 (Brett's OK on its scope, Nov 27): a note taken up as an idea says so on Notes you sent when it
    joins a Roadmap item (a word of its own, so its marker changes and the note shows as new) and when that item ships
    (or isn't done after all), in words written for its sender (R2: never the item's own words)."""
    from app.fft import views

    note = rules.send_note(db, user_id=None, first_name="Trah", role="player", kind="idea", text="Could the dice make a sound?")
    db.flush()
    before = views.marker(db, note, None)
    admin.post(f"/manage/feedback/notes/{note.id}", data={"do": "idea"})
    db.refresh(note)
    joined = views.sender_says(db, note, None)
    assert joined["word"] == "On the Roadmap" and views.marker(db, note, None) != before
    it = db.get(FftItem, db.get(FftIdea, note.idea_id).item_id)
    rules.ship_item(db, "claude", it, result="Dice make a sound\\nOne setting turns it off")
    db.flush()
    built = views.sender_says(db, note, None)
    assert built["word"] == "Built" and "Dice make a sound" not in built["sentence"]
    other = rules.send_note(db, user_id=None, first_name="Cole", role="player", kind="idea", text="A tray for the dice?")
    db.flush()
    admin.post(f"/manage/feedback/notes/{other.id}", data={"do": "idea"})
    db.refresh(other)
    rules.ship_item(db, "claude", db.get(FftItem, db.get(FftIdea, other.idea_id).item_id), not_doing=True, result="Not now")
    db.flush()
    assert "won't be built" in views.sender_says(db, other, None)["sentence"]
    rules.move_item(db, "user:1", it, "now")  # (Reopen: its ideas come back onto the Roadmap with it; the review of #553)
    db.flush()
    assert views.sender_says(db, note, None)["word"] == "On the Roadmap"


def test_an_issue_says_where_it_came_from(db, admin, api):
    """R10's slice 5 (Brett's OK on its scope, Nov 27): each issue names its source, kept when it's made (a note, a
    check, Sentry, the speed numbers, a review, the nightly tests…) and worked out for issues made before it; its window
    says so and Feedback's Who found it filters by it."""
    from app.fft.models import FftIssue

    made = api.post("/api/fft/issues", headers=H, json={"title": "A review found the menu wraps", "source": "review"}).json()
    review = db.get(FftIssue, made["id"])
    plain = rules.new_issue(db, "claude", "Claude noticed the sort is off")
    before = rules.new_issue(db, "askdnd", "Slow: GET /party", feature="speed")
    before.source = ""  # (made before sources were kept)
    db.flush()
    assert (review.source, plain.source, rules.source_of(before)) == ("review", "claude", "speed")
    assert api.post("/api/fft/issues", headers=H, json={"title": "Nowhere", "source": "gossip"}).status_code == 400
    page = admin.get("/manage/feedback?tab=open&chip=review").text  # (filtered in place: each row says where it came from)
    assert menu.forced(page) == {"found": ["review"]}
    assert menu.row_filters(page, f"i{review.id}")["found"] == ["review"] and menu.row_filters(page, f"i{plain.id}")["found"] == ["claude"]
    assert "from a review" in admin.get(f"/manage/item/i{review.id}").text


def test_an_item_moves_between_sections_from_the_list_and_shows_its_number(db, admin):
    """Issue 201 (Brett: moving between Now, Next and Later took four steps and a reload; his pick A on Order and
    Sections): a row's section menu moves it and comes back to the list; a drag into another section moves it and saves
    the order in one go. Issue 202: an item's page says its number."""
    a = rules.new_idea(db, "claude", "Found, Fixed, Tried", section="now")
    b = rules.new_idea(db, "claude", "The component library", section="next")
    db.flush()
    page = admin.get("/manage/roadmap").text
    assert 'data-move-to="later"' in page and 'data-sort-group="roadmap"' in page
    row = page[page.index(f'data-item="{a.id}"'):]
    assert 'data-move-to="now"' not in row[:row.index("</tr>")]  # (not the section it's in)
    r = admin.post(f"/manage/roadmap/{b.id}", data={"do": "move", "section": "later", "back": "/manage/roadmap"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/manage/roadmap" and b.section == "later"
    r = admin.post(f"/manage/roadmap/{b.id}", data={"do": "move", "section": "now"}, follow_redirects=False)
    assert r.headers["location"] == f"/manage/roadmap/{b.id}"  # (from its own page: back there, as before)
    r = admin.post("/manage/testing/order", data={"column": "items", "section": "next", "moved": str(a.id), "keys": [str(a.id)]})
    assert r.status_code == 200 and a.section == "next"  # (dropped into Next)
    assert admin.post("/manage/testing/order", data={"column": "items", "section": "nowhere", "moved": str(a.id), "keys": [str(a.id)]}).status_code == 400
    assert a.section == "next"
    shipped = rules.new_idea(db, "claude", "The menu bar")
    rules.ship_item(db, "claude", shipped)
    db.flush()
    assert admin.post("/manage/testing/order", data={"column": "items", "section": "now", "moved": str(shipped.id), "keys": [str(shipped.id)]}).status_code == 404
    assert shipped.section == "shipped"  # (a finished item reopens only by Reopen)
    assert 'data-item-mark' in admin.get(f"/manage/roadmap/{a.id}").text and f"R{a.id}" in admin.get(f"/manage/roadmap/{a.id}").text


def test_decisions_close_when_the_item_moves_on_and_a_superseded_answer_comes_back_to_the_item(db, admin, api):
    """The review of #612: a decision answered after a new scope superseded it comes back to the item with a warning, not
    an error page; Scope looks right closes the scope's open ones (as an unanswered open question lapsed before), and
    shipping closes the rest; Claude's API reads each decision and Brett's answer."""
    it = rules.new_idea(db, "claude", "Usage limits", section="now")
    rules.write_scope(db, "claude", it, what="Stop before a limit.", inside=["A setting"], questions=["Which limit?"], suggested=["80%"])
    db.flush()
    old = rules.decisions(db, it)[0]
    rules.write_scope(db, "claude", it, what="Stop before a limit.", inside=["A setting"], questions=["Which limit now?"])
    db.commit()
    r = admin.post(f"/manage/testing/questions/{old.id}", data={"text": "90%", "back": f"/manage/roadmap/{it.id}"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/manage/roadmap/{it.id}"
    api.post(f"/api/fft/roadmap/{it.id}", headers=H, json={"do": "scope", "what": "Stop.", "inside": ["A setting"], "questions": ["Warn?"]})
    asked = rules.decisions(db, it)
    q2 = rules.ask(db, "claude", about="item", about_id=it.id, text="Name it?", choices=[{"label": "Yes"}], mine=0)
    db.commit()
    got = api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["decisions"]
    assert [(d["text"], d["withdrawn"]) for d in got][-2:] == [("Warn?", False), ("Name it?", False)]
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "agree", "seen": 3})
    db.expire_all()
    assert [d.id for d in rules.decisions(db, it)] == [q2.id] and asked[0].id not in [d.id for d in rules.decisions(db, it)]
    rules.ship_item(db, "claude", it, not_doing=True)
    db.flush()
    assert rules.decisions(db, it) == []


def test_a_review_keeps_comments_and_answers_as_drafts_until_its_send(db, admin, api):
    """Roadmap item 55, piece 2 (Brett's picks 1A and 2A on docs/mockups/roadmap-item-page-2/, GitHub's way): while a scope
    waits on him, Start a review keeps a comment or a decision's answer as a draft only he sees: nothing reaches Claude, a
    draft is edited or deleted, the page shows each on its line and the review's bar, the Roadmap and For you say how many
    wait unsent, Send now still sends one at once, and the bar's Send sends them all."""
    from app.fft.models import FftQuestion

    it = _scoped(db)
    rules.write_scope(db, "claude", it, what="Roadmap items inside askdnd.", inside=["Items by section", "Steps"], questions=["Sections?"], suggested=["Four"])
    db.commit()
    d = rules.decisions(db, it)[0]
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert 'data-do="start-review"' in page and 'data-do="send-now"' in page and "data-review-bar" not in page
    assert "data-dec-pick" in page  # (a choice picked first, then sent: his pick 2A)
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "One long list?", "mode": "review"})
    admin.post(f"/manage/testing/questions/{d.id}", data={"choice": "0", "back": f"/manage/roadmap/{it.id}"})  # (a review open: a draft)
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "words": "Keep it small."})  # (Add to review, the default once one is open)
    db.expire_all()
    seen = api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()
    assert not any(a["on"] == "in:0" or a["words"]["quoted"] == "Keep it small." for a in seen["additions"])  # (nothing reaches Claude yet)
    assert db.get(FftQuestion, d.id).answered_at is None and db.get(FftQuestion, d.id).draft_choice == 0
    page = admin.get(f"/manage/roadmap/{it.id}").text
    assert "data-review-bar" in page and 'data-drafts="3"' in page and 'data-do="add-to-review"' in page and "data-draft-answer" in page
    assert "Looks right, with my comments" in page  # (named for what it does: Brett's pick on Q68)
    line = page[page.index('data-line="in:0"'):page.index('data-line="in:1"')]
    assert "data-draft=" in line and "One long list?" in line
    assert 'data-answer-in-review' in page and 'data-answer-scope' not in page  # (the verdicts move to the bar)
    assert any(r["unsent"] == 3 for r in roadmap_page.items(db))
    rows = [r for g in testing_page.for_you(db, "laptop") for r in g["rows"] if r["key"] == f"r{it.id}"]
    assert rows and rows[0]["unsent"] == 3
    try:  # (his unsent words are never lost by shipping it)
        rules.ship_item(db, "claude", it, not_doing=True)
        raise AssertionError("shipped with a review unsent")
    except rules.RuleError:
        pass
    assert it.section != "not_doing"
    draft = db.scalar(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.on_line == "in:0"))
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "draft_edit", "addition": draft.id, "words": "Sections, please."})
    whole = db.scalar(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.words == "Keep it small."))
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "drop", "addition": whole.id})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:1", "words": "Steps are fine.", "mode": "now"})  # (Send now: at once, alone)
    db.expire_all()
    assert draft.words == "Sections, please." and draft.held and db.get(FftAddition, whole.id) is None
    sent = {a["words"]["quoted"] for a in api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["additions"]}
    assert "Steps are fine." in sent and "Sections, please." not in sent
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_send", "verdict": "", "words": "And one for the whole."})  # (the panel's comment goes in it)
    db.expire_all()
    assert "And one for the whole." in {a["words"]["quoted"] for a in api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["additions"]}
    assert not draft.held and db.get(FftQuestion, d.id).answered_at is not None and it.review_at is None
    assert db.scalar(select(FftEvent).where(FftEvent.kind == "item_review", FftEvent.thing_id == it.id)) is not None
    assert "data-review-bar" not in admin.get(f"/manage/roadmap/{it.id}").text
    assert rules.latest_scope(db, it).agreed_at is None  # (Send sends; it says nothing of the scope)


def test_a_reviews_verdict_sends_its_drafts_with_it_and_discard_sends_nothing(db, admin, api):
    """Piece 2: Scope looks right and Needs changes… on the review's bar send every draft first, then the verdict, in one
    go; Discard drops the drafts unsent; a draft answer to a decision a newer scope replaced is never sent."""
    from app.fft.models import FftQuestion

    it = _scoped(db)
    rules.write_scope(db, "claude", it, what="Roadmap items.", inside=["Items"], questions=["Sections?"])
    db.commit()
    d = rules.decisions(db, it)[0]
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Fine.", "mode": "review"})
    admin.post(f"/manage/testing/questions/{d.id}", data={"text": "Four", "back": f"/manage/roadmap/{it.id}"})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_discard"})
    db.expire_all()
    assert it.review_at is None and rules.unsent(db, it) == 0 and db.get(FftQuestion, d.id).draft_at is None
    assert not db.scalar(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.words == "Fine."))
    assert db.get(FftQuestion, d.id).answered_at is None
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Too big.", "mode": "review"})
    admin.post(f"/manage/testing/questions/{d.id}", data={"text": "Two", "back": f"/manage/roadmap/{it.id}", "mode": "review"})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "undraft", "question": d.id})  # (a draft answer taken back out)
    db.expire_all()
    assert db.get(FftQuestion, d.id).draft_at is None and rules.unsent(db, it) == 1
    admin.post(f"/manage/testing/questions/{d.id}", data={"text": "Two", "back": f"/manage/roadmap/{it.id}"})
    sc = rules.latest_scope(db, it)
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_send", "verdict": "changes", "seen": sc.version, "words": "Smaller."})
    db.expire_all()
    assert sc.changes_at is not None and it.review_at is None and db.get(FftQuestion, d.id).answer_text == "Two"
    sent = {a["words"]["quoted"] for a in api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["additions"]}
    assert {"Too big.", "Smaller."} <= sent
    rules.write_scope(db, "claude", it, what="Smaller.", inside=["Items"], questions=["Names?"])
    db.commit()
    stale = rules.decisions(db, it)[0]
    admin.post(f"/manage/testing/questions/{stale.id}", data={"choice": "", "text": "Short", "back": f"/manage/roadmap/{it.id}", "mode": "review"})
    rules.write_scope(db, "claude", it, what="Smaller.", inside=["Items"], questions=["Names now?"])  # (supersedes the drafted one)
    db.commit()
    sc = rules.latest_scope(db, it)
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_send", "verdict": "agree", "seen": sc.version})
    db.expire_all()
    assert sc.agreed_at is not None and it.review_at is None
    assert (db.get(FftQuestion, stale.id).answer_text or "").startswith("Withdrawn:")  # (superseded, never sent as his answer)


def test_a_standing_rule_a_review_is_brett_s_alone(db, dm, player):
    """A standing rule (the Roadmap is admins' only, Nov 20): a review's presses refuse anyone else, and nothing changes."""
    it = _scoped(db)
    db.commit()
    before = len(list(db.scalars(select(FftAddition).where(FftAddition.item_id == it.id))))
    for who in (dm, player):
        for data in ({"do": "comment", "words": "x", "mode": "review"}, {"do": "review_send"}, {"do": "review_discard"}):
            who.post(f"/manage/roadmap/{it.id}", data=data)
    db.expire_all()
    assert it.review_at is None and len(list(db.scalars(select(FftAddition).where(FftAddition.item_id == it.id)))) == before


def test_picks_on_a_decisions_mockup_wait_in_an_open_review(db, admin):
    """Piece 2 (scope v3: "comments, answers and picks wait as drafts"): with a review open on its item, Save my picks on a
    decision's mockup keeps them as its draft answer (shown again when the mockup opens), its pinned comments still his;
    the review's Send answers with the picks and takes the comments with them."""
    from app.fft.models import FftDocComment, FftQuestion

    doc = "docs/mockups/roadmap-item-page-2/index.html"
    it = _scoped(db)
    d = rules.ask(db, "claude", about="item", about_id=it.id, text="Which layout?", doc_path=doc)
    db.add(FftDocComment(doc=doc, n=1, x=0.1, y=10, words="Tighter here.", user_id=None, origin="claude.ai"))
    db.commit()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Fine.", "mode": "review"})
    r = admin.post("/manage/testing/picks", json={"doc": doc, "picks": [{"name": "layout", "value": "a", "label": "1 A"}], "notes": "Mostly."})
    assert r.status_code == 200 and r.json()["draft"]
    db.expire_all()
    q = db.get(FftQuestion, d.id)
    assert q.answered_at is None and q.draft_picks[0]["value"] == "a" and rules.unsent(db, it) == 2
    assert admin.get(f"/manage/testing/picks?doc={doc}").json()["picks"][0]["value"] == "a"
    assert db.scalar(select(FftDocComment).where(FftDocComment.doc == doc)).sent_at is None
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_send"})
    db.expire_all()
    q = db.get(FftQuestion, d.id)
    assert q.answered_at is not None and q.picks[0]["value"] == "a" and "Mostly." in q.answer_text and "Tighter here." in q.answer_text
    assert db.scalar(select(FftDocComment).where(FftDocComment.doc == doc)).question_id == d.id


def test_picks_notes_and_the_foots_words_are_drafted_apart(db, admin):
    """The review of #613: the picks' notes on a decision's mockup and the decision foot's Something else… words shared one
    field, so saving the picks again with no notes kept the old ones, answering at the foot overwrote them, and the foot
    showed the notes as a picked Something else…. Each is what its own channel last sent; both go with the review."""
    from app.fft.models import FftQuestion

    doc = "docs/mockups/roadmap-item-page-2/index.html"
    it = _scoped(db)
    d = rules.ask(db, "claude", about="item", about_id=it.id, text="Which layout?", doc_path=doc, choices=[{"label": "A"}, {"label": "B"}])
    db.commit()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Fine.", "mode": "review"})
    picks = [{"name": "layout", "value": "a", "label": "1 A"}]
    assert admin.post("/manage/testing/picks", json={"doc": doc, "picks": picks, "notes": "Mostly."}).json()["draft"]
    foot = admin.get(f"/manage/roadmap/{it.id}").text.split(f'data-decision-form="{d.id}"', 1)[1].split("</form>", 1)[0]
    assert "data-drafted" in foot and "Mostly." not in foot  # (a picks draft, its notes not the foot's words)
    assert 'data-in-words' in foot and not re.search(r'value="words"[^>]*checked', foot)  # (nor a picked Something else…)
    admin.post("/manage/testing/picks", json={"doc": doc, "picks": picks, "notes": ""})
    assert admin.get(f"/manage/testing/picks?doc={doc}").json()["notes"] == ""  # (cleared: what was just sent)
    admin.post("/manage/testing/picks", json={"doc": doc, "picks": picks, "notes": "Mostly, again."})
    admin.post(f"/manage/testing/questions/{d.id}", data={"choice": "words", "text": "Or both.", "mode": "review", "back": f"/manage/roadmap/{it.id}"})
    db.expire_all()
    q = db.get(FftQuestion, d.id)
    assert q.draft_notes == "Mostly, again." and q.draft_text == "Or both."  # (the foot's answer kept the picks' notes)
    assert admin.get(f"/manage/testing/picks?doc={doc}").json()["notes"] == "Mostly, again."
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_send"})
    db.expire_all()
    q = db.get(FftQuestion, d.id)
    assert "Mostly, again." in q.answer_text and "Or both." in q.answer_text and q.picks[0]["value"] == "a"


def test_a_reply_on_an_older_versions_thread_isnt_a_comment_on_the_newest(db):
    """The review of #613: a reply took its line from its thread's first comment but its version from the latest scope, so
    replying on a v1 thread counted as commenting on v2, and Needs changes stopped asking for words."""
    it = _scoped(db)
    first = rules.comment_on_scope(db, "user:1", it, "One list, please.", on_line="in:0", draft=False)
    rules.write_scope(db, "claude", it, what="Roadmap items inside askdnd, v2.", inside=["Items", "Steps"])
    db.flush()
    r = rules.reply(db, "user:1", it, first, "And keep it short.", draft=False)
    assert r.on_version == first.on_version == 1 and r.on_line == "in:0"
    assert not rules.commented_on(db, it, rules.latest_scope(db, it))


def test_a_draft_answer_already_sent_isnt_deleted(db, admin):
    """The review of #613: Delete draft pressed on a page left open after the answer was sent is refused."""
    from app.fft.models import FftQuestion

    it = _scoped(db)
    d = rules.ask(db, "claude", about="item", about_id=it.id, text="Which way?", choices=[{"label": "A"}, {"label": "B"}])
    db.commit()
    admin.post(f"/manage/testing/questions/{d.id}", data={"choice": "0", "mode": "review", "back": f"/manage/roadmap/{it.id}"})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_send"})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "undraft", "question": d.id})
    db.expire_all()
    q = db.get(FftQuestion, d.id)
    assert q.answered_at is not None and q.answer_choice == 0
    with pytest.raises(rules.RuleError):
        rules.clear_draft_answer(db, q)


def test_a_review_from_a_page_left_open_sends_at_once_once_nothing_waits(db, admin, api):
    """Piece 2 (the review of #613): Start a review pressed on a page from before Brett said Scope looks right elsewhere
    opens no review: with nothing waiting on him, it reaches Claude at once, and the sent review says so in History."""
    it = _scoped(db)
    db.commit()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "One list.", "mode": "review"})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "review_send", "verdict": "agree", "seen": 1})
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:1", "words": "Steps later.", "mode": "review"})
    db.expire_all()
    assert it.review_at is None and not db.scalar(select(FftAddition).where(FftAddition.item_id == it.id, FftAddition.held.is_(True)))
    assert "Steps later." in {a["words"]["quoted"] for a in api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["additions"]}
    from app.fft import views
    ev = db.scalar(select(FftEvent).where(FftEvent.kind == "item_review", FftEvent.thing_id == it.id))
    assert "Brett sent his review (1 draft): scope looks right" in views.event_words(ev)  # (the timeline folds it with its minute's other events)


def test_comments_are_threads_open_until_every_message_is_answered(db, admin, api):
    """Roadmap item 55, piece 3 ("The conversation as threads, Open or Resolved"): a reply joins its comment's thread on
    the same line and reaches Claude; a thread resolves once Claude has answered every message in or later, and hides
    until Show resolved; a reply waits in an open review like any comment."""
    it = _scoped(db)
    db.commit()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Sections?", "mode": "now"})
    root = db.scalar(select(FftAddition).where(FftAddition.words == "Sections?"))
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "reply", "addition": root.id, "words": "Or one list?", "mode": "now"})
    db.expire_all()
    reply = db.scalar(select(FftAddition).where(FftAddition.words == "Or one list?"))
    assert reply.reply_to == root.id and reply.on_line == "in:0" and not reply.held
    got = {a["words"]["quoted"]: a for a in api.get(f"/api/fft/roadmap/{it.id}", headers=H).json()["additions"]}
    assert got["Or one list?"]["reply_to"] == root.id  # (Claude reads it in its thread)
    page = admin.get(f"/manage/roadmap/{it.id}?tab=scope").text
    line = page[page.index('data-line="in:0"'):page.index('data-line="in:1"')]
    assert f'data-thread="{root.id}"' in line and "Or one list?" in line and "data-resolved" not in line and "data-show-finished" not in page.split('data-list="rm-threads-', 1)[1].split("data-scope", 1)[0]
    rules.answer_addition(db, "claude", root, "in", "Sections, in v2.", scope_version=2)
    db.commit()
    assert f'data-thread="{root.id}" data-resolved' not in admin.get(f"/manage/roadmap/{it.id}?tab=scope").text  # (its reply still waits)
    rules.answer_addition(db, "claude", reply, "later", "One list later.", scope_version=2)
    db.commit()
    page = admin.get(f"/manage/roadmap/{it.id}?tab=scope").text
    assert f'data-thread="{root.id}" data-resolved data-ls-row data-ls-finished hidden' in page and "data-show-finished" in page.split('data-list="rm-threads-', 1)[1].split("data-scope", 1)[0]  # (Show resolved: the one Show finished)
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "reply", "addition": reply.id, "words": "Fine.", "mode": "review"})  # (a reply to a reply joins the same thread)
    db.expire_all()
    fine = db.scalar(select(FftAddition).where(FftAddition.words == "Fine."))
    assert fine.held and fine.reply_to == root.id and rules.unsent(db, it) == 1


def test_a_scope_marks_what_changed_since_brett_last_reviewed_it(db, admin):
    """Piece 3 ("A scope marks what changed since you last reviewed it"): the lines not in the version he last agreed or
    asked changes on are marked new; the first version, or one he never answered before, marks nothing."""
    it = _scoped(db)  # (v1: Items by section, Steps)
    db.commit()
    assert "data-new" not in admin.get(f"/manage/roadmap/{it.id}?tab=scope").text
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "changes", "seen": 1, "words": "Add plans."})
    rules.write_scope(db, "claude", it, what="Roadmap items inside askdnd.", inside=["Items by section", "Plans"], not_now=["Players"])
    db.commit()
    page = admin.get(f"/manage/roadmap/{it.id}?tab=scope").text
    assert page.count("data-new>") == 1 and "new in v2" in page  # (said in words, no colour to learn: Brett, Dec 1)
    line = page[page.index('data-line="in:1"'):]
    assert line.index("data-new") < line.index("Plans")


def test_for_you_is_one_row_per_item_and_the_roadmap_says_whose_turn_and_the_tables_use(db, admin, api):
    """Piece 3: For you shows a Roadmap item once, saying everything it owes (its decisions, the scope's OK, unsent
    drafts), and its decisions leave Decide; the Roadmap list says whose turn, how many and since when, filters to
    Waiting on me, and counts the table's use of the item's Product Areas in 4 weeks, as Evidence does."""
    from app.fft import taxonomy
    from app.fft.models import FftArea, FftIssue
    from app.models import UsageEvent

    it = rules.new_idea(db, "claude", "Usage limits", section="now")
    rules.write_scope(db, "claude", it, what="Stop before a limit.", inside=["A setting"], questions=["Which limit?", "Pause?"])
    area = FftArea(item_id=it.id, title="Limits build", place=1)
    db.add(area)
    db.flush()
    hp = next(f for a in taxonomy.areas() for f in a.features if f.key == "hp")
    db.add(FftIssue(area_id=area.id, title="Damage rounds wrong", state="to_fix", feature="hp"))
    db.add(UsageEvent(user_id=None, campaign_id=None, feature=hp.use[0], page="battle", at=rules.now()))
    db.commit()
    rows = [r for g in testing_page.for_you(db, "laptop") for r in g["rows"]]
    mine = [r for r in rows if r["key"] == f"r{it.id}"]
    assert len(mine) == 1 and mine[0]["decisions"] == 2 and not any(r["key"].startswith("q") for r in rows)
    page = admin.get("/manage/roadmap").text
    assert "data-waiting-on-me" in page
    row = page[page.index(f'data-item="{it.id}"'):]
    row = row[:row.index("</tr>")]
    assert 'data-whose="brett"' in row and "You · 3" in row and '"whose": "Yours"' in row.replace("&#34;", '"')
    assert "data-use" not in row  # (use left the list for Evidence: Brett, Dec 1)
    ev = admin.get(f"/manage/roadmap/{it.id}?tab=evidence").text
    assert "data-table-use" in ev and "Hit points 1" in ev


def test_your_roadmap_step_is_marked_done_in_for_you_not_on_build(db, admin):
    """Brett, Dec 1 (The Roadmap Module): one place to act. Build shows his step as his, to mark done in For you; For
    you's row for the item has its Done, which ticks the step and comes back to For you."""
    from app.fft.models import FftStep

    it = _scoped(db)
    rules.agree_scope(db, "user:1", it)
    st = rules.add_step(db, "claude", it, "Buy the domain", whose="brett")
    db.commit()
    build = admin.get(f"/manage/roadmap/{it.id}?tab=build").text
    assert 'data-done-in="for-you"' in build and 'data-do="tick"' not in build
    page = admin.get("/manage/for-you").text
    assert f'data-row="r{it.id}"' in page and 'data-do="step-done"' in page
    r = admin.post(f"/manage/roadmap/{it.id}", data={"do": "tick", "step": st.id, "back": "/manage/for-you"}, follow_redirects=False)
    assert r.headers["location"] == "/manage/for-you"
    db.expire_all()
    assert db.get(FftStep, st.id).done_at is not None


def test_a_draft_is_reworded_never_replied_to(db, admin):
    """A draft in his review has no Reply (the review of #613): deleting the draft would take a reply sent with it."""
    it = _scoped(db)
    db.commit()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Sections?", "mode": "review"})
    draft = db.scalar(select(FftAddition).where(FftAddition.words == "Sections?"))
    assert draft.held
    page = admin.get(f"/manage/roadmap/{it.id}?tab=scope").text
    assert f'data-show="rm-r-{draft.id}"' not in page
    with pytest.raises(rules.RuleError):
        rules.reply(db, "user:1", it, draft, "And this?", draft=False)


def test_build_lists_every_plan_and_a_step_done_by_mistake_comes_back(db, admin):
    """The Build tab (the review of #613): every plan shows, not only the one on Claude's next step, and a step in Done
    has Not done; with no steps and no history the Activity timeline still draws."""
    it = _scoped(db)
    rules.agree_scope(db, "claude", it, None, None)
    one, two = rules.new_area(db, "claude", it, "The build"), rules.new_area(db, "claude", it, "The polish")
    mine = rules.add_step(db, "claude", it, "Try it on the laptop", whose="brett")
    db.commit()
    page = admin.get(f"/manage/roadmap/{it.id}?tab=build").text
    assert f'data-plan="{one.id}"' in page and f'data-plan="{two.id}"' in page  # (his step is first: neither is on a Claude step)
    rules.tick_step(db, "user:1", mine)
    db.commit()
    assert 'data-do="step-undo"' in admin.get(f"/manage/roadmap/{it.id}?tab=build").text
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "untick", "step": mine.id})
    db.expire_all()
    assert mine.done_at is None


def test_the_one_timeline_draws_with_nothing_in_it():
    """The one timeline with no rows says so, from any page that imports it (the review of #613: it needed the caller's
    empty_state)."""
    from app.templating import templates

    html = templates.env.from_string('{% from "_fft_bits.html" import timeline %}{{ timeline([], key="t") }}').render()
    assert "data-timeline" in html and "data-empty" in html and "otl-ev" not in html


def test_a_timeline_line_opens_to_what_it_is_about(db, admin):
    """Brett, Dec 1: "I thought I would be able to drill down to the details in the timeline": a line about something said
    quotes it and opens to all of it; a scope version's line opens that version."""
    it = _scoped(db)
    db.commit()
    admin.post(f"/manage/roadmap/{it.id}", data={"do": "comment", "on": "in:0", "words": "Group them by section, please.", "mode": "now"})
    page = admin.get(f"/manage/roadmap/{it.id}?tab=activity").text
    tl = page[page.index("data-timeline"):]
    assert re.search(r'class="otl-said">([^<]*)</p>', tl).group(1) == "Group them by section, please."  # (the words are the point here)
    assert f'href="/manage/roadmap/{it.id}?tab=scope&amp;ver=1"' in tl


def test_a_timeline_answer_quotes_the_answer_and_an_addition_is_its_writers(db, admin):
    """The local look of Dec 1: "Claude answered an addition" quoted the comment, not the answer, and a comment Claude
    filed from chat carried Claude's mark. An answer's line quotes the answer; an addition's line is its writer's."""
    it = _scoped(db)
    a = rules.add_to_item(db, "claude", it, "Group them by section.", user_id=None)
    rules.answer_addition(db, "claude", a, "in", "Sections, in v2.", scope_version=2)
    db.commit()
    tl = admin.get(f"/manage/roadmap/{it.id}?tab=activity").text
    tl = tl[tl.index("data-timeline"):]
    answered = tl[tl.index('data-event="item_answered"'):]
    assert re.search(r'class="otl-said">([^<]*)', answered).group(1).startswith("Sections, in v2.")
    added = tl[tl.index('data-event="item_addition"'):]
    assert 'otl-mark you' in added[:400]


def test_a_pages_own_name_is_left_out_of_its_timeline_never_cut_from_words(db):
    """The review of #613 (CLAUDE.md, nothing decides by display text): an issue's, a plan's and a Roadmap item's timeline
    left out their own name by cutting "Issue 275:" off the words; event_words is told whose page it is instead."""
    from datetime import UTC, datetime

    from app.fft import views
    from app.fft.models import FftEvent

    at = datetime(2026, 12, 1, 12, tzinfo=UTC)
    moved = FftEvent(actor="claude", kind="issue_state", thing="issue", thing_id=275, data={"from": "new", "to": "closed"}, at=at)
    item = FftEvent(actor="claude", kind="item_new", thing="item", thing_id=9, data={}, at=at.replace(hour=13))
    assert views.event_words(moved).startswith("Issue 275: ")
    assert not views.event_words(moved, ("issue", 275)).startswith("Issue") and "→" in views.event_words(moved, ("issue", 275))
    assert views.event_words(moved, ("issue", 276)).startswith("Issue 275: ")  # (another issue's line keeps its name)
    assert views.event_words(item, ("item", 9)) == "Added to the Roadmap" and views.event_words(item).startswith("Roadmap item 9: ")
    rows = views.timeline(db, [moved, item], own=("issue", 275))
    assert {r["words"].split(" ")[0] for r in rows} >= {"Roadmap"} and not any(r["words"].startswith("Issue") for r in rows)
