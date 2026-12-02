import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import admin_sessions, auth, config
from app.config import parse_allowlist
from app.db import get_db
from app.extraction import Source, build_messages, store_result
from app.importer import import_bundle
from app.main import app
from app.models import Campaign, Correction, Entity, EventKind, ExtractionRun, GameSession, GlossaryTerm, Proposal, Recap, StoryEvent

RESULT = {
    "title": "Devils",
    "recap": "The party fought devils.",
    "events": [{"kind": "event", "text": "Big fight.", "entities": []}],
    "entities": [
        {"name": "Horn Devil", "kind": "creature", "summary": "Stunned.", "aliases": ["horned devil"], "quest_status": "not_a_quest"},
        {"name": "Lillippi Lemon", "kind": "npc", "summary": "Bard who fought devils.", "aliases": ["Lollipy"], "quest_status": "not_a_quest"},
    ],
    "glossary": [{"term": "Hellhound", "description": "Fiery dog", "misheard_as": ["hell hound"]}],
    "to_check": ["Check the imp count.", "Was the potion identified?"],
}
HX = {"HX-Request": "true"}


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("admin@example.com"))
    monkeypatch.setattr(config, "ADMIN_EMAILS", parse_allowlist("admin@example.com"))
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)

    async def token(request):
        return {"userinfo": {"email": "admin@example.com", "email_verified": True}}

    monkeypatch.setattr(auth.oauth.google, "authorize_access_token", token)
    c.get("/auth/callback", follow_redirects=False)
    yield c
    app.dependency_overrides.clear()


def drafted_session(db):
    import_bundle(db, {
        "campaign": {"slug": "main", "name": "Main"},
        "entities": [{"kind": "npc", "name": "Lillippi Lemon", "summary": "Tiefling bard."}],
        "sessions": [{"number": 29}],
    })
    s = db.scalar(select(GameSession))
    run = ExtractionRun(session_id=s.id, source="notes", status="done")
    db.add(run)
    db.flush()
    store_result(db, s, run, RESULT)
    db.flush()
    db.expire_all()
    return db.scalar(select(GameSession))


def proposal(db, name):
    return next(p for p in db.scalars(select(Proposal).order_by(Proposal.id)) if p.payload.get("name") == name or p.payload.get("term") == name)


def test_review_list_and_draft_button(client, db, monkeypatch):
    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"}, "sessions": [{"number": 29}]})
    page = client.get("/c/main/manage/sessions").text
    assert "Session 29" in page and "Not drafted" in page
    started = []
    monkeypatch.setattr(admin_sessions, "_draft_in_background", lambda ids: started.append(ids) or True)
    sid = db.scalar(select(GameSession)).id
    r = client.post("/manage/sessions/draft", data={"session_ids": [sid]}, follow_redirects=False)
    assert started == [[sid]] and r.headers["location"] == f"/c/main/manage/sessions/{sid}"


def test_a_standing_rule_drafting_only_takes_this_campaigns_sessions(client, db, monkeypatch):
    """A standing rule (who sees what, CLAUDE.md › Privacy; issue 150): /manage/sessions/draft drafted whatever session
    ids it was sent, so a reviewer of one campaign could have Claude draft another's. Only this campaign's are taken,
    in the order sent."""
    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"}, "sessions": [{"number": 1}, {"number": 2}]})
    import_bundle(db, {"campaign": {"slug": "other", "name": "Other"}, "sessions": [{"number": 7}]})
    main = db.scalar(select(Campaign).where(Campaign.slug == "main"))
    ours = [g.id for g in db.scalars(select(GameSession).where(GameSession.campaign_id == main.id).order_by(GameSession.number.desc()))]
    theirs = db.scalar(select(GameSession).where(GameSession.campaign_id != main.id)).id
    started = []
    monkeypatch.setattr(admin_sessions, "_draft_in_background", lambda ids: started.append(ids) or True)
    client.post("/c/main/manage/sessions/draft", data={"session_ids": [ours[0], theirs, ours[1]]}, follow_redirects=False)
    assert started == [[ours[0], ours[1]]]  # (theirs dropped, the order kept)
    r = client.post("/c/main/manage/sessions/draft", data={"session_ids": [theirs]}, follow_redirects=False)
    assert started == [[ours[0], ours[1]]] and r.headers["location"] == "/c/main/manage/sessions"  # (nothing of theirs started)


def test_review_page_shows_draft(client, db):
    s = drafted_session(db)
    page = client.get(f"/c/main/manage/sessions/{s.id}").text
    assert "The party fought devils." in page
    assert "Check the imp count." in page and "2 to answer" in page
    assert "Horn Devil" in page and "Hellhound" in page
    assert "Publish to the table" in page


def test_answer_skip_reopen_and_redraft_prompt(client, db, monkeypatch):
    s = drafted_session(db)
    r = client.post(f"/manage/sessions/{s.id}/questions/answer", data={"q": "Check the imp count.", "answer": "Two imps.", "remember": "1"}, headers=HX)
    assert '"toast": "Answer saved"' in r.headers["HX-Trigger"]
    assert 'id="review"' in r.text and "1 to answer" in r.text and f'data-list="review-done-q-{s.id}"' in r.text and r.text.split(f'data-list="review-done-q-{s.id}"', 1)[1].count("data-ls-finished hidden") == 1  # (Done: behind Show finished, Workshop's design system)
    assert "1 new answer" in r.text  # redraft prompt
    r = client.post(f"/manage/sessions/{s.id}/questions/skip", data={"q": "Was the potion identified?"}, headers=HX)
    assert "All questions handled" in r.text and "Skipped" in r.text

    text = " ".join(b.get("text", "") for b in build_messages(db, s, Source("notes", "x"))[0]["content"])
    assert "Two imps." in text  # answer reaches Claude
    assert "Was the potion identified?" not in text  # skips don't

    client.post(f"/manage/sessions/{s.id}/questions/reopen", data={"q": "Check the imp count."}, headers=HX)
    assert db.scalar(select(Correction).where(Correction.kind == "answer")) is None

    started = []
    monkeypatch.setattr(admin_sessions, "_draft_in_background", lambda ids: started.append(ids) or True)
    client.post(f"/manage/sessions/{s.id}/redraft", headers=HX)
    assert started == [[s.id]]


def test_edit_recap_and_publish_records_correction(client, db):
    s = drafted_session(db)
    client.post(f"/manage/sessions/{s.id}/recap", data={"body": "The party fought three devils.", "note": "Count the devils", "standing": "1"}, headers=HX)
    r = client.post(f"/manage/sessions/{s.id}/publish", headers=HX)
    assert "Published ✓" in r.text
    db.expire_all()
    recaps = list(db.scalars(select(Recap).order_by(Recap.version)))
    assert [(x.author, x.status.value) for x in recaps] == [("ai", "draft"), ("brett", "published")]
    c = db.scalar(select(Correction).where(Correction.kind == "edit"))
    assert (c.after, c.note, c.standing_instruction) == ("The party fought three devils.", "Count the devils", True)
    r = client.post(f"/manage/sessions/{s.id}/recap", data={"body": "Changed again."}, headers=HX)
    assert 'data-state="edited"' in r.text and "Publish changes" in r.text


def test_key_moments_edit_add_delete(client, db):
    s = drafted_session(db)
    ev = db.scalar(select(StoryEvent))
    client.post(f"/manage/sessions/{s.id}/events", data={"event_id": ev.id, "kind": "reveal", "text": "A huge fight."}, headers=HX)
    client.post(f"/manage/sessions/{s.id}/events", data={"kind": "decision", "text": "They rested."}, headers=HX)
    db.expire_all()
    events = list(db.scalars(select(StoryEvent).order_by(StoryEvent.position)))
    assert [(e.kind.value, e.text) for e in events] == [("reveal", "A huge fight."), ("decision", "They rested.")]
    client.post(f"/manage/sessions/{s.id}/events/{events[0].id}/delete", headers=HX)
    db.expire_all()
    assert [e.text for e in db.scalars(select(StoryEvent))] == ["They rested."]
    # ★ marks one major (Story shows those first; feedback 40), and again takes it off
    ev = db.scalar(select(StoryEvent))
    assert client.post(f"/manage/sessions/{s.id}/events/{ev.id}/major", headers=HX).status_code in (200, 204)
    db.expire_all()
    assert db.get(StoryEvent, ev.id).major is True
    client.post(f"/manage/sessions/{s.id}/events/{ev.id}/major", headers=HX)
    db.expire_all()
    assert db.get(StoryEvent, ev.id).major is False


def test_accept_edit_and_undo_existing_entity(client, db):
    drafted_session(db)
    p = proposal(db, "Lillippi Lemon")
    r = client.post(f"/manage/proposals/{p.id}/accept", headers=HX)
    assert "Now in askdnd" in r.text
    lil = db.scalar(select(Entity).where(Entity.name == "Lillippi Lemon"))
    assert lil.summary == "Bard who fought devils." and [a.alias for a in lil.aliases] == ["Lollipy"]

    client.post(f"/manage/proposals/{p.id}/edit", data={"summary": "Bard; fought devils in the cave."}, headers=HX)
    db.expire_all()
    assert db.get(Entity, lil.id).summary == "Bard; fought devils in the cave."

    client.post(f"/manage/proposals/{p.id}/undo", headers=HX)
    db.expire_all()
    lil = db.get(Entity, lil.id)
    assert lil.summary == "Tiefling bard." and lil.aliases == []  # back to before
    assert db.get(Proposal, p.id).status == "pending"


def test_accept_with_edit_then_undo_new_entity_and_glossary(client, db):
    drafted_session(db)
    devil, hound = proposal(db, "Horn Devil"), proposal(db, "Hellhound")
    client.post(f"/manage/proposals/{devil.id}/accept", data={"summary": "Stunned by No Name."}, headers=HX)
    client.post(f"/manage/proposals/{hound.id}/accept", headers=HX)
    db.expire_all()
    assert db.scalar(select(Entity).where(Entity.name == "Horn Devil")).summary == "Stunned by No Name."
    assert db.scalar(select(GlossaryTerm)).term == "Hellhound"
    client.post(f"/manage/proposals/{devil.id}/undo", headers=HX)
    client.post(f"/manage/proposals/{hound.id}/undo", headers=HX)
    db.expire_all()
    assert db.scalar(select(Entity).where(Entity.name == "Horn Devil")) is None
    assert db.scalar(select(GlossaryTerm)) is None


def test_reject_and_undo(client, db):
    drafted_session(db)
    p = proposal(db, "Horn Devil")
    r = client.post(f"/manage/proposals/{p.id}/reject", headers=HX)
    done = r.text.split('data-list="review-done-p-', 1)[1]  # (Done: behind Show finished, Workshop's design system)
    assert "Rejected" in done and 'data-show-finished' in done and 'data-count="1"' in done and done.count("data-ls-finished hidden") == 1
    client.post(f"/manage/proposals/{p.id}/undo", headers=HX)
    db.expire_all()
    assert db.get(Proposal, p.id).status == "pending"


def test_double_accept_is_refused(client, db):
    drafted_session(db)
    p = proposal(db, "Horn Devil")
    client.post(f"/manage/proposals/{p.id}/accept", headers=HX)
    r = client.post(f"/manage/proposals/{p.id}/accept", headers=HX)
    assert "already decided" in r.headers["HX-Trigger"]


def test_public_pages_show_only_published(client, db):
    s = drafted_session(db)
    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"}, "entities": [{"kind": "quest", "name": "Reach the library", "quest_open": True}]})
    assert "No sessions published yet" in client.get("/").text  # (the empty state: the UI review)
    client.post(f"/manage/sessions/{s.id}/publish", headers=HX)
    home = client.get("/").text
    assert "The party fought devils." in home and "Big fight." in home and "Reach the library" in home
    assert "The party fought devils." in client.get("/c/main/?tab=sessions").text
    campaign = client.get("/c/main/campaign").text
    assert "Lillippi Lemon" in campaign and "Reach the library" in campaign
    assert 'Open <span class="ls-n">1</span>' in campaign and '<main class="page sheet wide campaign-page">' in campaign
    assert '<main class="page sheet wide campaign-page">' in home and '<div class="tale">' in home  # option A: one reading column (Nov 5), on Campaign since Nov 13
    assert client.get("/party").status_code == 200


def test_player_cannot_open_admin_review(monkeypatch, db):
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("player@example.com"))
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)

    async def token(request):
        return {"userinfo": {"email": "player@example.com", "email_verified": True}}

    monkeypatch.setattr(auth.oauth.google, "authorize_access_token", token)
    c.get("/auth/callback", follow_redirects=False)
    assert c.get("/c/main/manage/sessions").status_code in (403, 404)  # not theirs to review
    assert "Manage" not in c.get("/").text
    app.dependency_overrides.clear()


def test_next_session_button(client, db):
    s = drafted_session(db)
    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"}, "sessions": [{"number": 30}]})
    page = client.get(f"/c/main/manage/sessions/{s.id}").text
    assert "Next: Session 30" in page
    assert "Draft next session" not in page  # no synced notes for session 30 in this test


def test_publishing_drafts_the_next_session_and_late_duplicates_join_the_entry(client, db, monkeypatch):
    """Brett, 2026-10-22: the notes backlog goes one at a time. Publishing starts the next draft; a "new" entry
    suggested again by a later draft adds to the entry made since, instead of a duplicate."""
    from app.models import Fact

    s29 = drafted_session(db)
    s30 = GameSession(campaign_id=s29.campaign_id, number=30, source="notes")
    db.add(s30)
    db.flush()
    started = []
    monkeypatch.setattr(admin_sessions, "_draft_in_background", lambda ids: started.append(ids) or True)
    r = client.post(f"/manage/sessions/{s29.id}/publish", headers=HX)  # locally, automatic drafting is off
    assert started == [] and "Automatic drafting is off here" in r.headers["HX-Trigger"]
    monkeypatch.setattr(config, "AUTO_DRAFT", True)  # as on beta
    r = client.post(f"/manage/sessions/{s29.id}/publish", headers=HX)
    assert started == [[s30.id]] and "drafting Session 30 next" in r.headers["HX-Trigger"]

    late = Proposal(session_id=s30.id, kind="entity", payload={"entity_id": None, "name": "Horn Devil", "kind": "creature",
                                                                "old_summary": "", "summary": "Fled to the sea cave.", "new_aliases": ["horny"]})
    db.add(late)
    db.flush()
    client.post(f"/manage/proposals/{proposal(db, 'Horn Devil').id}/accept", headers=HX)  # session 29's: creates it
    client.post(f"/manage/proposals/{late.id}/accept", headers=HX)  # session 30's: joins it
    db.expire_all()
    devils = list(db.scalars(select(Entity).where(Entity.name == "Horn Devil")))
    assert len(devils) == 1 and devils[0].summary == "Stunned."  # kept, not replaced
    assert "Fled to the sea cave." in [f.text for f in db.scalars(select(Fact).where(Fact.entity_id == devils[0].id))]
    assert "horny" in [a.alias for a in devils[0].aliases]
    client.post(f"/manage/proposals/{late.id}/undo", headers=HX)
    db.expire_all()
    assert db.scalar(select(Fact).where(Fact.text == "Fled to the sea cave.")) is None  # Undo takes the fact back


def test_the_dms_words_are_kept(client, db):
    """Content workflows step 3: who wrote each description and recap is recorded; Claude's updates to a person's
    words are asked to keep them and arrive as marked-up edits; a stale update can't overwrite a newer edit."""
    from app import entities
    from app.render import word_diff

    assert str(word_diff("She owes Cole.", "She owes Cole 10 gold.")) == "She owes Cole <ins>10 gold</ins>."

    s = drafted_session(db)
    lil = db.scalar(select(Entity).where(Entity.name == "Lillippi Lemon"))
    assert lil.written_by_person == ""  # imported
    accept = proposal(db, "Lillippi Lemon")
    client.post(f"/manage/proposals/{accept.id}/accept", headers=HX)
    db.expire_all()
    assert db.get(Entity, lil.id).summary_by == "claude"
    client.post(f"/manage/proposals/{accept.id}/undo", headers=HX)
    db.expire_all()
    assert db.get(Entity, lil.id).summary_by == ""

    # The DM writes the description: Claude is told to keep it, and the update shows as a marked-up edit
    client.post(f"/campaign/{lil.id}/description", data={"summary": "A tiefling bard with a silver lute."}, headers=HX)
    db.expire_all()
    lil = db.get(Entity, lil.id)
    assert lil.written_by_person
    world = build_messages(db, s, Source("notes", "x"))[0]["content"][0]["text"]
    assert "Lillippi Lemon [npc] (written by " in world and "keep their wording" in world
    run = ExtractionRun(session_id=s.id, source="notes", status="done")
    db.add(run)
    db.flush()
    store_result(db, s, run, {**RESULT, "entities": [{**RESULT["entities"][1], "summary": "A tiefling bard with a silver lute, who fought devils."}]})
    db.flush()
    p = proposal(db, "Lillippi Lemon")
    assert p.payload["written_by"] == lil.written_by_person and p.payload["old_summary"] == "A tiefling bard with a silver lute."
    page = client.get(f"/c/main/manage/sessions/{s.id}").text
    assert "Keeps " in page and "lute<ins>, who fought devils</ins>." in page

    # Edited since the draft: accepting is refused until combined by hand
    entities.set_description(lil, "A tiefling bard.", by="Dee")
    db.commit()  # the refused accept below rolls back whatever wasn't committed
    r = client.post(f"/manage/proposals/{p.id}/accept", headers=HX)
    assert "changed since this draft" in r.text
    client.post(f"/manage/proposals/{p.id}/accept", data={"summary": "A tiefling bard who fought devils."}, headers=HX)
    db.expire_all()
    assert (db.get(Entity, lil.id).summary, db.get(Proposal, p.id).status) == ("A tiefling bard who fought devils.", "accepted")
    assert db.get(Entity, lil.id).written_by_person  # the edit made it theirs

    # Recaps: the redraft is asked to keep the person's recap, shown marked up, and they can keep theirs
    client.post(f"/manage/sessions/{s.id}/recap", data={"body": "We fought **devils** at the gate."}, headers=HX)
    db.expire_all()
    s = db.get(GameSession, s.id)
    assert s.recaps[-1].author_name
    prompt = "".join(b["text"] for b in build_messages(db, s, Source("notes", "x"))[0]["content"] if b["type"] == "text")
    assert "<current_draft written_by=" in prompt and "We fought **devils** at the gate." in prompt
    run = ExtractionRun(session_id=s.id, source="notes", status="done")
    db.add(run)
    db.flush()
    store_result(db, s, run, {**RESULT, "recap": "We fought **devils** at the north gate."})
    db.commit()
    db.expire_all()
    page = client.get(f"/c/main/manage/sessions/{s.id}").text
    assert "Claude redrafted" in page and "<ins>north</ins>" in page and "/recap/keep-mine" in page
    client.post(f"/manage/sessions/{s.id}/recap/keep-mine", headers=HX)
    db.expire_all()
    s = db.get(GameSession, s.id)
    assert s.recaps[-1].body == "We fought **devils** at the gate." and s.recaps[-1].author == "brett"
    assert "Claude redrafted" not in client.get(f"/c/main/manage/sessions/{s.id}").text


def test_a_new_entry_accepted_from_a_draft_is_linked_to_the_moments_that_name_it(client, db):
    """Brett, Nov 6: Captain Barrel, new in a draft, got no dot from Last session (a draft links its key moments only to
    entries that already exist). Accepting it links the session's moments that name it; Undo takes them off again."""
    from app.models import EventEntity

    s = drafted_session(db)
    db.add(StoryEvent(session_id=s.id, position=2, kind=EventKind.EVENT, text="The Horn Devil fled from Lillippi Lemon."))
    db.flush()
    devil, lil = proposal(db, "Horn Devil"), proposal(db, "Lillippi Lemon")
    client.post(f"/manage/proposals/{devil.id}/accept", headers=HX)
    client.post(f"/manage/proposals/{lil.id}/accept", headers=HX)
    db.expire_all()
    fled = db.scalar(select(StoryEvent).where(StoryEvent.text.like("The Horn Devil%")))
    names = {e.name for e in fled.entities}
    assert names == {"Horn Devil", "Lillippi Lemon"}
    assert [e.name for e in db.scalar(select(StoryEvent).where(StoryEvent.text == "Big fight.")).entities] == []
    client.post(f"/manage/proposals/{lil.id}/undo", headers=HX)
    db.expire_all()
    assert {e.name for e in db.get(StoryEvent, fled.id).entities} == {"Horn Devil"}
    assert db.scalar(select(EventEntity).where(EventEntity.entity_id == db.scalar(select(Entity).where(Entity.name == "Lillippi Lemon")).id)) is None


def test_the_red_button_follows_the_state_and_draft_all_says_its_cost(client, db):
    """Brett's pick SS1 (docs/mockups/backstage-round-4/, Nov 25): with sessions not drafted yet, the red button drafts
    the next; Draft all sits in the ⋯ and asks first with its cost; the backlog is one row; once a draft waits, the red
    button reviews it."""
    from app.models import Campaign, NoteSnapshot, NoteSource

    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"}, "sessions": [{"number": n} for n in (1, 2, 3)]})
    src = NoteSource(campaign_id=db.scalar(select(Campaign)).id, google_doc_id="d" * 30, title="Campaign doc")
    src.snapshots.append(NoteSnapshot(content_hash="h", text="# Session 1\nA.\n# Session 2\nB.\n# Session 3\nC."))
    db.add(src)
    db.flush()
    page = client.get("/c/main/manage/sessions").text
    assert 'data-item="draft-next"' in page and 'data-item="review-next"' not in page
    assert 'data-item="draft-all"' in page and 'data-confirm="Draft all 3 now?" data-confirm-words="About $0.39 in all' in page  # (asked first, with its cost)
    assert page.count("data-backlog") == 1 and "3 not drafted yet" in page
    first = db.scalar(select(GameSession).where(GameSession.number == 1))
    run = ExtractionRun(session_id=first.id, source="notes", status="done", cost_usd=0.2)
    db.add(run)
    db.flush()
    store_result(db, first, run, RESULT)
    db.flush()
    db.expire_all()
    page = client.get("/c/main/manage/sessions").text
    assert f'href="/c/main/manage/sessions/{first.id}" data-item="review-next"' in page and 'data-item="draft-next"' not in page
    assert 'data-confirm="Draft all 2 now?" data-confirm-words="About $0.40 in all' in page  # (the cost as drafts have cost so far)
