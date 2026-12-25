"""Characters from D&D Beyond: the last good copy, refreshing and linking (who may), the party's sync.
D&D Beyond is never called: refreshes use a fake fetch built from fixtures (tests/table_setup.py)."""

import json
import re

import pytest
from sqlalchemy import select

from app import characters, ddb
from app.importer import import_bundle
from app.models import CharacterSnapshot
from tests.table_setup import BUNDLE, card_on, char, down, fake_fetch, run_reads

pytestmark = pytest.mark.usefixtures("no_network")  # D&D Beyond is never called (tests/conftest.py)


def test_refresh_stores_a_sanitized_copy_and_summary(db):
    """A standing rule (CLAUDE.md › Privacy): a refresh stores D&D Beyond's copy without the private parts of the Notes
    tab."""
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    snap = characters.refresh(db, cole)
    assert snap.status == "ok" and snap.error == "" and snap.fetched_at is not None
    assert snap.raw["notes"] == {"backstory": "Raised by wolves near Womford."} and "PRIVATE ALLY NOTE" not in json.dumps(snap.raw)
    summary = characters.character_summary(cole)
    assert summary["name"] == "Cole Lockhard" and summary["armor_class"] == 16
    story = summary["story"]
    assert story["backstory"] == "Raised by wolves near Womford." and story["background"] == "Wayfarer"
    assert story["traits"] == [("Personality traits", "Slow to trust."), ("Ideals", "Charity."), ("Flaws", "Greed.")]
    assert ("Alignment", "Chaotic Good") in story["characteristics"] and ("Size", "Medium") in story["characteristics"]


def test_failed_refresh_keeps_the_last_good_copy(db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    good = characters.refresh(db, cole)
    fetched_at, raw = good.fetched_at, dict(good.raw)
    bad = characters.refresh(db, cole, fetch=down)
    assert bad.id == good.id and bad.status == "error" and "Couldn't reach" in bad.error
    assert bad.fetched_at == fetched_at and bad.raw == raw and characters.character_summary(cole)["name"] == "Cole Lockhard"
    # a format change (unparseable data) also keeps the old copy
    characters.refresh(db, cole, fetch=lambda _id: {"name": "Cole", "inventory": [None]})
    assert cole.snapshot.status == "error" and "format" in cole.snapshot.error and cole.snapshot.raw == raw
    assert characters.refresh(db, cole).status == "ok"  # and it recovers
    assert db.scalar(select(CharacterSnapshot).where(CharacterSnapshot.character_id == cole.id)).error == ""


def test_never_fetched_or_unlinked(db):
    import_bundle(db, BUNDLE)
    trah = characters.refresh(db, char(db, "Trah"))
    assert trah.status == "error" and "private" in trah.error and trah.raw is None
    assert characters.character_summary(char(db, "Trah")) is None
    assert "No D&D Beyond link" in characters.refresh(db, char(db, "Big C")).error


def test_old_parser_summaries_are_reparsed(db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    cole.snapshot.summary = {"parser_version": 0, "name": "stale"}
    assert characters.character_summary(cole)["name"] == "Cole Lockhard"


def test_a_new_parser_is_stored_once_and_an_unreadable_copy_keeps_its_summary(db):
    """Review, 2026-10-29: a page shouldn't parse a whole sheet on every load until the next refresh."""
    import_bundle(db, BUNDLE)
    cole, trah = char(db, "Cole"), char(db, "Trah")
    characters.refresh(db, cole)
    characters.refresh(db, trah)
    cole.snapshot.summary = {"parser_version": 0, "name": "stale"}
    trah.snapshot.summary, trah.snapshot.raw = {"parser_version": 0, "name": "kept"}, {"not": "a sheet"}
    db.commit()
    characters.reparse_old(db)
    db.expire_all()
    assert cole.snapshot.summary["parser_version"] == ddb.PARSER_VERSION and cole.snapshot.summary["name"] == "Cole Lockhard"
    assert trah.snapshot.summary["name"] == "kept"


def test_set_link_accepts_urls_and_clears_old_copy(db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    characters.set_ddb_link(db, cole, "https://www.dndbeyond.com/characters/75423618")
    assert cole.snapshot is not None  # same character: keep it
    characters.set_ddb_link(db, cole, "https://www.dndbeyond.com/characters/999")
    assert cole.ddb_id == "999" and cole.snapshot is None
    with pytest.raises(ddb.DdbError):
        characters.set_ddb_link(db, cole, "not a link")


def test_sheet_shows_quiet_note_when_latest_refresh_failed(player, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    characters.refresh(db, cole, fetch=down)
    page = player.get(f"/characters/{cole.id}").text
    assert "Heat Metal" in page and "last good copy" in page
    assert "showing the copy from" in player.get(f"/characters/{cole.id}/battle").text


def test_the_sync_reads_the_character_on_screen_first_and_is_throttled(player, db, monkeypatch):
    """A page's tick asks for the party's sheets on the jobs queue and waits for none of them (each new copy reaches
    the pages through the live connection); the character on screen goes first, and a second viewer moments later
    asks for nothing."""
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    calls = []

    def counting(ddb_id):
        calls.append(ddb_id)
        return fake_fetch(ddb_id)

    monkeypatch.setattr(characters, "FETCH", counting)
    pill = player.post(f"/live/sync?c={cole.id}").text
    assert 'id="live-pill"' in pill and "<html" not in pill and calls == []  # (asked, not read: the page doesn't wait)
    run_reads(db)
    assert calls == [cole.ddb_id, "135831636"]  # then the party (Trah)
    player.post(f"/live/sync?c={cole.id}")
    run_reads(db)
    assert len(calls) == 2  # a second viewer moments later doesn't fetch again
    from datetime import timedelta

    db.refresh(cole.snapshot)
    cole.snapshot.attempted_at -= timedelta(minutes=3)
    db.flush()
    player.post(f"/live/sync?c={cole.id}")
    run_reads(db)
    assert calls.count(cole.ddb_id) == 2


def test_the_pill_alone_reads_nothing_from_dnd_beyond(player, db, monkeypatch):
    """Sentry ASKDND-V2-7 (Nov 6): a page that hears another character changed asks for its pill only. Asking
    /live/sync there re-read the party on every change at the table, and beta ran out of database connections."""
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    calls = []
    monkeypatch.setattr(characters, "FETCH", lambda ddb_id: calls.append(ddb_id) or fake_fetch(ddb_id))
    pill = player.get(f"/live/pill?c={cole.id}")
    assert pill.status_code == 200 and 'id="live-pill"' in pill.text and "<html" not in pill.text and calls == []
    player.cookies.clear()
    assert player.get("/live/pill").status_code == 401


def test_only_reviewers_can_refresh_or_link(player, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    assert player.post(f"/characters/{cole.id}/refresh", follow_redirects=False).status_code == 403
    assert player.post("/characters/refresh", follow_redirects=False).status_code == 403
    assert player.post(f"/characters/{cole.id}/link", data={"ddb_link": "1"}, follow_redirects=False).status_code == 403
    assert cole.snapshot is None


def test_dm_refreshes_one_and_all(dm, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    r = dm.post(f"/characters/{cole.id}/refresh", follow_redirects=False)
    assert r.status_code == 303 and cole.snapshot.status == "ok"
    page = dm.get(f"/characters/{cole.id}").text
    assert card_on(page) == "Updated from D&D Beyond" and "Refresh from D&amp;D Beyond" not in page  # refresh from Live
    page = dm.post("/characters/refresh").text  # follows the redirect back to /party
    assert char(db, "Trah").snapshot.status == "error"
    assert card_on(page) == {"text": "Updated 1 from D&D Beyond; couldn't update Trah", "kind": "warn"}


def test_admin_links_a_character(admin, db):
    import_bundle(db, BUNDLE)
    big_c = char(db, "Big C")
    admin.post(f"/characters/{big_c.id}/link", data={"ddb_link": "https://www.dndbeyond.com/characters/75423618"})
    assert big_c.ddb_id == "75423618" and big_c.snapshot.status == "ok"
    page = admin.post(f"/characters/{big_c.id}/link", data={"ddb_link": "nope"}).text  # back on Manage › Characters
    assert "Paste the character" in page and big_c.ddb_id == "75423618"


def test_refresh_buttons_show_that_they_are_working(dm, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    panel = dm.get("/live", params={"c": cole.id}).text
    refresh = re.findall(r'hx-post="/live/refresh[^"]*"[^>]*>', panel)
    assert len(refresh) == 2 and all('hx-disabled-elt="this"' in b for b in refresh)  # Refresh Cole, Refresh everyone: disabled while working


def test_a_public_read_never_takes_the_place_of_a_fresher_read_from_the_sheet(db):
    """D&D Beyond's public copy can trail a save on the sheet by minutes (Nov 8: the unwatched reader's public reads put
    spent uses back in askdnd's copy, so the live test's Give back found nothing to give back). For PUBLIC_TRAILS after
    a read from the sheet itself, a public read is counted as asked but keeps the sheet's copy; after it, it's kept."""
    from datetime import timedelta

    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    sheet = characters.read(cole.ddb_id, fake_fetch)
    sheet.sheet = True
    snap = characters.store(db, cole, sheet)
    assert snap.sheet_at == sheet.at and characters.trails(snap)
    public = characters.read(cole.ddb_id, lambda i: {**fake_fetch(i), "_public": 1})
    characters.store(db, cole, public)
    assert "_public" not in snap.raw and snap.fetched_at == sheet.at and snap.attempted_at == public.at
    snap.sheet_at -= characters.PUBLIC_TRAILS + timedelta(seconds=1)  # (the sheet was last read long enough ago)
    later = characters.read(cole.ddb_id, lambda i: {**fake_fetch(i), "_public": 1})
    characters.store(db, cole, later)
    assert snap.raw["_public"] == 1 and snap.fetched_at == later.at and not characters.trails(snap)


def test_a_read_from_the_sheet_beats_a_public_one_made_a_moment_after_it(db):
    """Issue 417: a save's read from the sheet, dated when it was taken, lost to a public re-read askdnd began since, which
    can trail the sheet by minutes. It still loses to a newer read from the sheet, and to a write askdnd confirmed since."""
    from datetime import UTC, datetime, timedelta

    from app.models import BridgeBatch

    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")

    now = datetime.now(UTC)  # (one moment for every read: counted from when each ran, a slow machine changed their order)

    def read(mark, seconds, sheet=False):
        got = characters.read(cole.ddb_id, lambda i: {**fake_fetch(i), "_mark": mark})
        got.at, got.sheet = now + timedelta(seconds=seconds), sheet
        return got

    snap = characters.store(db, cole, read("public", 0), over_sheet=True)
    characters.store(db, cole, read("sheet", -3, sheet=True))
    assert snap.raw["_mark"] == "sheet"
    characters.store(db, cole, read("older sheet", -5, sheet=True))
    assert snap.raw["_mark"] == "sheet"
    characters.store(db, cole, read("public again", 0), over_sheet=True)
    characters.store(db, cole, read("much older sheet", -20, sheet=True))
    assert snap.raw["_mark"] == "public again"  # (what was changed since, on D&D Beyond's phone app, may be in it)
    characters.store(db, cole, read("read-back", 0), over_sheet=True)
    for state in ("done", "stopped"):  # (stopped: part of it landed)
        batch = BridgeBatch(character_id=cole.id, state=state, intents=[], ops=[], before={}, target={}, names={})
        db.add(batch)
        db.commit()
        characters.store(db, cole, read("before the write", -1, sheet=True))
        assert snap.raw["_mark"] == "read-back"
        db.delete(batch)
        db.commit()
