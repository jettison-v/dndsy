"""Version history (app/history.py): changes are recorded with who and how, can be
restored, a whole import can be undone, and players' notes stay private."""

import pytest
from sqlalchemy import select

from app import characters, history
from app.importer import import_bundle
from app.models import Entity, PlayerNote, Revision
from tests.table_setup import BUNDLE, char, owned_by

pytestmark = pytest.mark.usefixtures("no_network")  # D&D Beyond is never called (tests/conftest.py)

STORY = {"campaign": {"slug": "main", "name": "Main"},
         "entities": [{"kind": "place", "name": "Star Mounts", "summary": "Peaks in the High Forest."},
                      {"kind": "quest", "name": "Find Terra", "quest_open": True}]}


def entity(db, name) -> Entity:
    return db.scalar(select(Entity).where(Entity.name == name))


def test_edits_are_recorded_and_can_be_restored(db):
    import_bundle(db, STORY)
    mounts = entity(db, "Star Mounts")
    history.set_actor("dm@example.com")
    mounts.summary = "Cole's home region."
    db.flush()
    rev = db.scalar(select(Revision).where(Revision.field == "summary", Revision.source == "edit"))
    assert (rev.old, rev.new, rev.actor, rev.label) == ("Peaks in the High Forest.", "Cole's home region.", "dm@example.com", "Star Mounts (place)")
    history.restore(db, rev)
    assert mounts.summary == "Peaks in the High Forest."
    assert db.scalar(select(Revision).where(Revision.source == "restore")).new == "Peaks in the High Forest."


def test_a_whole_import_can_be_undone_except_what_changed_since(db):
    import_bundle(db, STORY)
    mounts, terra = entity(db, "Star Mounts"), entity(db, "Find Terra")
    mounts.summary, terra.quest_open = "Edited on beta.", False
    db.flush()
    batch = history.new_batch()
    import_bundle(db, STORY, batch=batch)  # the old file again: reverts both
    assert mounts.summary == "Peaks in the High Forest." and terra.quest_open is True
    terra.quest_open = None  # changed again after the import
    db.flush()
    done, skipped = history.undo_import(db, batch)
    assert (done, skipped) == (1, 1) and mounts.summary == "Edited on beta." and terra.quest_open is None


@pytest.fixture
def cole(db, player):
    import_bundle(db, BUNDLE)
    c = char(db, "Cole")
    characters.refresh(db, c)
    owned_by(db, c, "player@example.com")
    owned_by(db, char(db, "Trah"), "dm@example.com", is_dm=True)
    return c


def test_deleted_player_notes_come_back_and_stay_hidden_from_the_dm(db, cole, player, dm, admin):
    """A standing rule (CLAUDE.md › Privacy): character notes are visible to players but never the DM. Restoring one
    from Manage › History keeps it that way."""
    url = f"/characters/{cole.id}"
    player.post(f"{url}/notes", data={"kind": "general", "title": "Secret plan", "body": "Steal the egg."})
    note = db.scalar(select(PlayerNote))
    player.post(f"{url}/notes/{note.id}/delete")
    assert db.scalar(select(PlayerNote)) is None
    rev = db.scalar(select(Revision).where(Revision.field == "deleted"))
    assert rev.old["data"] == {"body": "Steal the egg."} and rev.character_id == cole.id
    assert "Secret plan" not in dm.get("/c/main/manage/history").text  # the DM never sees players' notes, even in history
    assert "Secret plan" in admin.get("/c/main/manage/history?show=notes").text
    assert player.get("/c/main/manage/history").status_code == 403  # players don't open Manage
    admin.post(f"/manage/history/{rev.id}/restore")
    assert db.scalar(select(PlayerNote)).data == {"body": "Steal the egg."}


def test_history_filters_and_restore_point_at_history(db, cole, admin):
    """Brett, 2026-10-23: the filter buttons were broken (the page's "here" was the campaign, from every page's context)."""
    import re

    for url in ("/manage/history", "/c/main/manage/history"):
        page = admin.get(url, follow_redirects=True).text
        hrefs = re.findall(r'<a [^>]*href="([^"]+)"[^>]*data-filter=', page)  # (each filter by its marker, whatever its look)
        assert hrefs and all(h.startswith(("/manage/history", "/c/main/manage/history")) for h in hrefs), hrefs
    page = admin.get("/c/main/manage/history").text  # (Restore is in a line's details: Brett's pick 14A, Dec 1)
    forms = re.findall(r'<form method="post" action="([^"]+)"[^>]*data-confirm', page)
    assert all(re.fullmatch(r"/c/main/manage/history/\d+/restore", f) for f in forms), forms


def test_import_page_lists_imports_with_undo(db, admin):
    batch = history.new_batch()
    import_bundle(db, STORY)
    entity(db, "Star Mounts").summary = "Changed."
    db.flush()
    import_bundle(db, STORY, batch=batch)
    page = admin.get("/manage/backups").text
    assert "Recent imports" in page and f'value="{batch}"' in page
    admin.post("/manage/history/undo-import", data={"batch": batch})
    assert entity(db, "Star Mounts").summary == "Changed."


def test_key_moments_names_and_relationships_are_kept_when_deleted(db):
    from app import relations, review
    from app.models import EntityAlias, EntityRelation, EventKind, GameSession, StoryEvent

    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"},
                       "entities": [{"kind": "npc", "name": "Myna", "aliases": ["Mina"]}, {"kind": "pc", "name": "Trah"}],
                       "sessions": [{"number": 19, "title": "Journey"}]})
    myna, trah = entity(db, "Myna"), entity(db, "Trah")
    gs = db.scalar(select(GameSession))
    ev = StoryEvent(session_id=gs.id, position=1, kind=EventKind("reveal") if "reveal" in EventKind._value2member_map_ else next(iter(EventKind)),
                    text="Trah's holy water frees Myna.")
    ev.entities = [myna, trah]
    db.add(ev)
    relations.add(db, trah, "allied_with" if "allied_with" in relations.TYPES else next(iter(relations.TYPES)), myna, "")
    db.flush()

    ev.text = "Trah's holy water frees Myna from the cult."
    db.flush()
    assert db.scalar(select(Revision).where(Revision.table == "story_events", Revision.field == "text")).old == "Trah's holy water frees Myna."
    review.delete_event(db, gs, ev.id)
    db.delete(db.scalar(select(EntityAlias)))
    db.delete(db.scalar(select(EntityRelation)))
    db.flush()
    gone = {r.table: r for r in db.scalars(select(Revision).where(Revision.field == "deleted"))}
    assert {"story_events", "entity_aliases", "relationships"} <= set(gone)
    assert gone["story_events"].label == "Key moment, Session 19" and gone["entity_aliases"].label == "Other name of Myna"
    for table in ("story_events", "entity_aliases", "relationships"):
        assert history.can_restore(db, gone[table])
        history.restore(db, gone[table])
    back = db.scalar(select(StoryEvent))
    assert back.text == "Trah's holy water frees Myna from the cult." and {e.name for e in back.entities} == {"Myna", "Trah"}
    assert db.scalar(select(EntityAlias)).alias == "Mina" and db.scalar(select(EntityRelation)) is not None


def test_history_groups_runs_and_batches_and_opens_each_line(db, admin, player):
    """Brett's picks HI1, HI2 and AH1 on docs/mockups/backstage-round-3/ (Nov 25): the same field of one thing changed
    again and again is one row (changed N times, now …); the same change to many things together is one row with its
    count; a line opens (14A, Dec 1: the one timeline) to its before and after, with Restore; a player never sees it."""
    from datetime import UTC, datetime, timedelta

    from app.history_pages import group_changes

    now = datetime.now(UTC)

    def item(i, table="entities", row=1, field="status", new="published", actor="a@example.com", batch=None, ago=0):
        r = Revision(id=i, table=table, row_id=row, label="X", field=field, old="draft", new=new, actor=actor, batch=batch,
                     created_at=now - timedelta(seconds=ago))
        return {"r": r, "field": history.FIELD_LABELS.get(field, field), "source": "", "subject": f"Thing {row}", "short": f"Thing {row}", "who": "A",
                "old": "draft", "new": new}

    runs = group_changes([item(5, row=1, ago=0), item(4, row=1, ago=60), item(3, row=1, ago=120)])
    assert len(runs) == 1 and runs[0]["kind"] == "run" and runs[0]["run"]["n"] == 3 and runs[0]["ids"] == [5, 4, 3]
    alike = group_changes([item(i, table="story_events", row=i, ago=i) for i in range(10, 0, -1)])
    assert len(alike) == 1 and alike[0]["kind"] == "alike" and alike[0]["title"].startswith("10 key moments")
    apart = group_changes([item(2, row=1), item(1, row=2, ago=600)])  # (ten minutes apart: two rows)
    assert [e["kind"] for e in apart] == ["one", "one"]
    imp = group_changes([item(2, row=1, batch="b1"), item(1, row=2, field="name", batch="b1")])
    assert len(imp) == 1 and imp[0]["kind"] == "batch"

    import_bundle(db, BUNDLE)
    e = entity(db, "Star Mounts") if db.scalar(select(Entity).where(Entity.name == "Star Mounts")) else db.scalar(select(Entity))
    e.summary = "Changed once."
    db.flush()
    rev = db.scalar(select(Revision).where(Revision.table == "entities").order_by(Revision.id.desc()))
    page = admin.get("/c/main/manage/history").text
    line = page.split(f'data-rev="{rev.id}"', 1)[1].split("</section>", 1)[0]
    assert "Before" in line and "After" in line and "Changed once." in line and f'action="/c/main/manage/history/{rev.id}/restore"' in line
    assert player.get("/c/main/manage/history", follow_redirects=False).status_code in (303, 403)
    assert "Changed once." not in admin.get("/manage/history").text  # (askdnd's History: no campaign's changes)


def test_an_evening_change_is_under_the_tables_day(db, cole, admin):
    """The end-of-day review (Nov 25): History's days were UTC's, so a change on game night (after about 4 pm at the
    table) was filed under the next day."""
    from datetime import UTC, datetime

    from app.models import Revision

    db.add(Revision(table="characters", row_id=cole.id, label=cole.name, field="name", old="A", new="B", actor="",
                    created_at=datetime(2026, 3, 11, 3, 30, tzinfo=UTC)))  # (Mar 10, 7:30 pm at the table)
    db.commit()
    from app import web

    page = admin.get("/c/main/manage/history?older=1").text  # (a day long past: today's own changes never share it, Nov 25)
    day = lambda d: web.timeline_day(datetime(2026, 3, d, 18, tzinfo=UTC))  # (the timeline's day words: Mar 10, with its year once it's past)
    assert f'data-group-label="{day(10)}"' in page and f'data-group-label="{day(11)}"' not in page


def test_history_chips_turn_on_and_off_several_at_once(db, cole, admin):
    """Brett's pick AU4 (docs/mockups/end-of-day-audit/, Nov 25): History's filters are the design system's chips: several
    on at once, a press turns one over, none on is everything (no Everything chip)."""
    import re

    page = admin.get("/c/main/manage/history?show=entries,sessions").text
    chips = dict(re.findall(r'href="([^"]*)" aria-pressed="(true|false)" data-filter="(?:entries|sessions)"', page))
    pressed = re.findall(r'aria-pressed="true" data-filter="([a-z]+)"', page)
    assert sorted(pressed) == ["entries", "sessions"] and 'data-filter="all"' not in page
    assert 'href="/c/main/manage/history?show=sessions" aria-pressed="true" data-filter="entries"' in page, chips


def test_a_key_moments_line_opens_to_its_whole_words_and_keeps_them_short(db, admin):
    """Issue 177 (Brett, Nov 27, check 110: "I cannot see the full text so it is difficult to make a decision"): what
    you'd restore has to be read whole where it opens (a line's details since 14A, Dec 1); History's line keeps a
    moment's words short."""
    from app.models import EventKind, GameSession, Status, StoryEvent

    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"}, "sessions": [{"number": 12, "title": "Bells"}]})
    gs = db.scalar(select(GameSession))
    long = "The bell rang twice over the harbour, and every lantern on the quay went dark at once while the tide turned back"
    ev = StoryEvent(session_id=gs.id, position=1, kind=next(iter(EventKind)), text=long)
    db.add(ev)
    db.flush()
    ev.status = Status.PUBLISHED
    db.flush()
    rev = db.scalar(select(Revision).where(Revision.table == "story_events", Revision.field == "status"))
    db.commit()
    page = admin.get("/c/main/manage/history").text
    line = page.split(f'data-revs="{rev.id}"', 1)[1]
    summary, opened = line.split("</summary>", 1)
    assert long[:40] in summary and long not in summary  # (the line: short)
    opened = opened.split("</section>", 1)[0]
    assert long in opened and "Session 12" in opened  # (opened: whole)


def test_a_standing_rule_history_of_a_hidden_entry_deleted_since_stays_private(db, admin):
    """A standing rule (CLAUDE.md › Hidden is as if it didn't exist; issue 323): History's lines about a hidden entry are
    drawn data-private, so a note sent from History never carries them, even after the entry is deleted (or merged
    away): its own changes go by the content its deletion kept, and a fact on it by the entry that fact named. A
    published entry's lines stay."""
    from app.fft.sending import safe_html
    from app.models import Fact, Status

    import_bundle(db, {**STORY, "entities": STORY["entities"] + [{"kind": "npc", "name": "Gonemark Shade", "summary": "Lurks."}]})
    shade, mounts = entity(db, "Gonemark Shade"), entity(db, "Star Mounts")
    shade.status = Status.DRAFT
    db.flush()
    fact = Fact(entity_id=shade.id, text="Factmark: it fears bells.", author_email="dm@example.com")
    db.add(fact)
    db.flush()
    shade.summary, fact.text, mounts.summary = "Lurks below.", "Factmark: it fears bells and salt.", "Shownmark peaks."
    db.flush()
    db.delete(fact)
    db.delete(shade)
    db.flush()
    gone = admin.get("/manage/history").text  # (a deleted entry's changes: askdnd's own, its campaign gone with it)
    page = admin.get("/c/main/manage/history").text
    assert "Gonemark Shade" in gone and "Factmark" in gone and "Shownmark" in page  # (the pages draw them)
    for kept in (safe_html(gone), safe_html(page)):
        assert "Gonemark" not in kept and "Lurks below" not in kept and "Factmark" not in kept
    assert "Shownmark peaks." in safe_html(page)  # (a published entry's line stays)
