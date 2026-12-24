"""One Character page with Play / Sheet / Plan modes, the menu bar's characters (your character, Party ▾), and
the Live control (each sheet and refreshing). D&D Beyond is never called (fake fetch)."""

import contextlib
import json
import re

import pytest
from sqlalchemy import text

from app import characters, live
from app.importer import import_bundle
from tests.menu import door, items
from tests.roles import set_role
from tests.table_setup import BUNDLE, char, down, owned_by, run_reads

pytestmark = pytest.mark.usefixtures("no_network")  # D&D Beyond is never called (tests/conftest.py)


def modes_nav(page: str) -> str:
    return re.sub(r' aria-current="page"', "", page.split('<nav class="modes"')[1].split("</nav>")[0])


def test_three_modes_share_one_header(player, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    url = f"/characters/{cole.id}"
    play, sheet, plan = (player.get(url + m).text for m in ("/battle", "", "/plan"))
    assert 'id="battle-body"' in play and 'class="econ-tabs"' in play and 'role="tablist"' in play  # phones: tabs
    assert 'data-tab="t-spells"' in sheet and 'id="battle-body"' not in sheet
    assert '<table class="party">' not in play and "Full party" not in play  # the party is on Party, not Play
    plan_tabs = re.findall(r'data-tab="t-[a-z-]+"[^>]*>([^<]+)', plan)
    assert [t.strip() for t in plan_tabs] == ["Combos", "Leveling", "Quests", "Notes", "Reminders", "Spells", "Wild Shapes"]
    for page, mode in ((play, "Battle"), (sheet, "Sheet"), (plan, "Plan")):
        assert f"Cole · {mode} · askdnd" in page and re.search(rf'aria-current="page">{mode}</a>', page)
    assert modes_nav(play) == modes_nav(sheet) == modes_nav(plan)  # the same switch in every mode
    tabs = re.findall(r'data-tab="t-[a-z]+">([^<]+)', sheet)
    assert tabs == ["Actions", "Spells", "Wild Shape", "Inventory", "Features", "Skills &amp; situational", "Background"]


def test_plan_is_never_shown_to_the_dm(dm, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    owned_by(db, char(db, "Trah"), "dm@example.com", is_dm=True)
    r = dm.get(f"/characters/{cole.id}/plan", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/characters/{cole.id}"
    assert f"/characters/{cole.id}/plan" not in dm.get(f"/characters/{cole.id}/battle").text  # no Plan in the switch


def party_menu(page: str, id: str = "party-menu") -> str:
    return page.split(f'id="{id}"')[1].split("\n</div>")[0]  # the whole menu (Everyone at a glance, then each character)


def topbar(page: str) -> str:
    return page.split('class="topbar"')[1].split("</header>")[0]


def test_party_menu_keeps_the_mode(player, db):
    import_bundle(db, BUNDLE)
    cole, trah = char(db, "Cole"), char(db, "Trah")
    characters.refresh(db, cole)
    owned_by(db, cole, "player@example.com")
    menu = lambda path: party_menu(player.get(path).text)
    assert f'href="/characters/{trah.id}/plan"' in menu(f"/characters/{cole.id}/plan")
    assert f'href="/characters/{trah.id}"' in menu(f"/characters/{cole.id}")
    # Each character with class and level, and HP when known; "You" on your own
    hp = cole.snapshot.summary["hit_points"]
    assert f"You · {cole.snapshot.summary['classes'][0]['name']}" in menu("/party")
    assert f"{hp['current']}/{hp['max']} HP" in menu("/party")
    bar = topbar(player.get("/party").text)
    assert ">Everyone at a glance<small>" in bar and 'href="/party"' in bar
    assert bar.index("Everyone at a glance") < bar.index('class="party-row')  # first, above the characters (Brett, 2026-10-26)
    assert ">Campaign</a>" in bar  # (Story joined Campaign, Nov 13: Campaign opens on Previously on…)
    for gone in ("Story", "Recap", "Sessions", "Map", "Previously on…", "Battle"):
        assert f">{gone}</a>" not in bar
    assert 'aria-label="Switch character"' not in bar and 'id="char-menu"' not in bar


def test_your_character_opens_in_the_mode_you_used_last(player, db):
    import_bundle(db, BUNDLE)
    cole, trah = char(db, "Cole"), char(db, "Trah")
    owned_by(db, cole, "player@example.com")
    mine = lambda path: topbar(player.get(path).text).split('class="char-btn')[0].rsplit("<a ", 1)[1]
    assert f'href="/characters/{cole.id}/battle"' in mine("/party")  # Battle until you've used another mode
    player.get(f"/characters/{trah.id}/plan")
    assert f'href="/characters/{cole.id}/plan"' in mine("/party")  # the mode you used last, on any character
    assert f'href="/characters/{trah.id}/plan"' in party_menu(player.get("/c/main/").text)
    player.get(f"/characters/{cole.id}")
    assert f'href="/characters/{cole.id}"' in mine("/c/main/campaign")
    assert ">Cole</span><span class=\"cond-dots\"" in topbar(player.get("/party").text)


def test_the_dm_has_no_character_button(dm, db):
    import_bundle(db, BUNDLE)
    owned_by(db, char(db, "Trah"), "dm@example.com", is_dm=True)
    char(db, "Trah").owner_id = None
    db.flush()
    page = dm.get("/party").text
    assert 'title="Your character' not in topbar(page) and 'class="bn-char' not in page
    assert 'data-menu="party-menu"' in topbar(page) and ">Cole<" in party_menu(page)
    bottom = page.split('class="bottom-nav"')[1].split("</nav>")[0]
    assert re.findall(r">(Story|Campaign|Party|More)<", bottom) == ["Campaign", "Party", "More"]


def test_bottom_bar_on_phones(player, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    owned_by(db, cole, "player@example.com")
    page = player.get("/party").text
    bottom = page.split('class="bottom-nav"')[1].split("</nav>")[0]
    assert re.findall(r">(Story|Campaign|Cole|Party|More)<", bottom) == ["Campaign", "Cole", "Party", "More"]
    assert f'href="/characters/{cole.id}/battle"' in bottom and 'data-menu="party-menu-m"' in bottom
    assert ">Everyone at a glance<small>" in page.split('id="party-menu-m"')[1]
    assert "signout" in items(page, "more") and "/sessions" not in door(page, "more") and "/map" not in door(page, "more")


def test_live_pill_replaces_the_refresh_buttons(player, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    for path in ("/party", f"/characters/{cole.id}", f"/characters/{cole.id}/battle"):
        page = player.get(path).text
        assert 'id="live-pill"' in page
        assert "Refresh all from" not in page and "Refresh from D&amp;D Beyond" not in page and "gm-now" not in page
    characters.refresh(db, cole, fetch=down)
    pill = player.get(f"/characters/{cole.id}").text.split('id="live-pill"')[1].split("</button>")[0]
    assert 'live-pill warn' in player.get(f"/characters/{cole.id}").text and "Couldn't refresh Cole" in pill


def test_live_popover_lists_each_copy_and_who_can_refresh(player, dm, db):
    import_bundle(db, BUNDLE)
    cole, trah = char(db, "Cole"), char(db, "Trah")
    characters.refresh(db, cole)
    characters.refresh(db, trah)  # private on D&D Beyond: fails
    panel = player.get("/live", params={"c": cole.id}).text
    assert "Refresh Cole<" in panel and "Refresh everyone" not in panel and "Game Mode" not in panel
    assert "Couldn&#39;t refresh" in panel and "Not linked" in panel  # Trah failed; Big C has no link
    assert 'hx-swap-oob="true"' in panel  # opening it updates the pill too
    assert "Refresh everyone" in dm.get("/live", params={"c": cole.id}).text


def test_refresh_now_is_for_anyone_and_throttled(player, db, monkeypatch):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    calls = []
    real = characters.read_released  # (every read from D&D Beyond for a page, with the database let go)

    def counting(db_, ch, *a, **kw):
        calls.append(ch.id)
        return real(db_, ch, *a, **kw)

    monkeypatch.setattr(live.chars, "read_released", counting)
    r = player.post(f"/live/refresh/{cole.id}")
    assert r.status_code == 200 and cole.snapshot.status == "ok" and calls == [cole.id]
    trigger = json.loads(r.headers["HX-Trigger"])
    assert trigger["toast"] == "Updated Cole from D&D Beyond" and trigger["liveRefreshed"] == {"ids": [cole.id]}
    r = player.post(f"/live/refresh/{cole.id}")  # again within 20 seconds: no second fetch
    assert len(calls) == 1 and "a moment ago" in json.loads(r.headers["HX-Trigger"])["toast"]
    assert player.post(f"/live/refresh/{char(db, 'Big C').id}").status_code == 404  # not linked


def test_refresh_everyone_is_for_reviewers_only(player, dm, db):
    import_bundle(db, BUNDLE)
    assert player.post("/live/refresh-all").status_code == 403
    assert char(db, "Cole").snapshot is None
    r = dm.post("/live/refresh-all")
    assert r.status_code == 200 and char(db, "Cole").snapshot.status == "ok" and char(db, "Trah").snapshot.status == "error"
    assert json.loads(r.headers["HX-Trigger"])["toast"] == "Updated 1 from D&D Beyond; couldn't update Trah"
    assert dm.get("/live").status_code == 200


def test_live_needs_sign_in(db):
    from fastapi.testclient import TestClient

    from app.main import app

    anon = TestClient(app)
    assert anon.get("/live").status_code == 401 and anon.post("/live/sync").status_code == 401
    assert anon.post("/live/refresh/1").status_code == 401


def test_an_open_page_keeps_the_party_fresh(player, dm, db, monkeypatch):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    owned_by(db, cole, "player@example.com")
    calls = []
    real = characters.read_released

    def counting(db_, ch, *a, **kw):
        calls.append(ch.entity.name)
        return real(db_, ch, *a, **kw)

    monkeypatch.setattr(live.chars, "read_released", counting)
    pill = player.post("/live/sync").text  # no character on screen: your own first, then the rest of the party
    assert 'id="live-pill"' in pill and "<html" not in pill
    run_reads(db)  # (the jobs queue reads them: app/sheet_reads.py)
    assert calls == ["Cole", "Trah"] and "just now" in player.get("/live/pill").text
    player.post("/live/sync")
    dm.post("/live/sync")
    run_reads(db)
    assert calls == ["Cole", "Trah"]  # throttled, whoever asks


def test_every_page_asks_for_the_partys_sheets_in_one_order(player, dm, db, monkeypatch):
    """Issue 374 (a deadlock on /live/sync): each page asks for the party's sheets in order of id, whichever is on its
    screen, so two pages never lock the same jobs in opposite orders; the one on screen still goes first, by priority."""
    from app import sheet_reads

    import_bundle(db, BUNDLE)
    owned_by(db, char(db, "Cole"), "player@example.com")
    asked = []
    real = sheet_reads.request_read

    def noting(db_, ch, **kw):
        asked.append((ch.id, kw["priority"]))
        return real(db_, ch, **kw)

    monkeypatch.setattr(sheet_reads, "request_read", noting)
    ids = sorted(c.id for c in (char(db, "Cole"), char(db, "Trah")))
    for focus in (ids[-1], ids[0]):
        asked.clear()
        dm.post(f"/live/sync?c={focus}")
        assert [i for i, _ in asked] == ids
        assert dict(asked)[focus] == sheet_reads.PAGE + 1 and all(p == sheet_reads.PAGE for i, p in asked if i != focus)
        db.execute(text("DELETE FROM jobs"))
        db.commit()


def test_plan_shortlists_filter_like_sheet(player, db):
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    owned_by(db, cole, "player@example.com")
    url = f"/characters/{cole.id}"
    for ref in ("spell:Barkskin", "form:Polar Bear"):
        player.post(f"{url}/pick", data={"kind": "fav", "ref": ref})
    sheet, plan = player.get(url).text, player.get(f"{url}/plan").text
    part = lambda page, start, end: page.split(f'id="{start}"')[1].split(f'id="{end}"')[0] if end else page.split(f'id="{start}"')[1]
    spells = part(plan, "t-spell-list", "t-form-list")
    assert 'data-list="plan-spells"' in spells and 'data-ls-group="prep"' in spells and "Barkskin" in spells  # the shared list
    assert 'data-list="sheet-spells"' in part(sheet, "t-spells", "t-forms")  # the same rows and filters as Sheet
    assert re.findall(r'data-ls-view="(\w+)"', spells) == ["all", "fav"]  # All first, as every list (Brett, Nov 16), then the Shortlist
    forms = part(plan, "t-form-list", None)
    assert 'data-list="plan-forms"' in forms and "Polar Bear" in forms and 'class="fm-pic"' in forms  # rows with pictures
    assert re.findall(r'data-ls-view="(\w+)"', forms) == ["all", "fav"]  # All first, then the Shortlist
    assert 'data-ls-group="cr" data-ls-value="2"' in forms and 'data-ls-group="move" data-ls-value="Swim"' in forms


def test_someone_with_two_characters_rolls_to_the_table_on_either(player, db):
    """Seen 2026-10-30: only the first of your characters counted as yours, so the second's rolls stayed private."""
    import_bundle(db, BUNDLE)
    cole, trah = char(db, "Cole"), char(db, "Trah")
    owned_by(db, cole, "player@example.com")
    owned_by(db, trah, "player@example.com")
    side = player.get(f"/characters/{trah.id}/battle").text.split('id="table-rolls"')[1].split(">")[0]
    assert 'data-yours="' in side and {str(cole.id), str(trah.id)} == set(side.split('data-yours="')[1].split('"')[0].split(","))



def test_the_pill_speaks_for_your_own_sheet_on_anyones_page(player, db):
    """Brett, Nov 3: on Roscoe's page the pill said "Roscoe Norell: through the DM", read as his own connecting through
    Roscoe. A player's pill answers for their own character wherever they are; the page's only when they have none."""
    import_bundle(db, BUNDLE)
    cole, trah = char(db, "Cole"), char(db, "Trah")
    owned_by(db, cole, "player@example.com")
    characters.refresh(db, cole)
    characters.refresh(db, trah, fetch=down)  # (Trah's copy failed: his pill would say so)
    pill = player.get(f"/characters/{trah.id}").text.split('id="live-pill"')[1].split("</button>")[0]
    assert "Trah" not in pill and f'data-focus="{cole.id}"' in pill


def test_a_test_account_playing_several_opens_its_first_and_each_pill_is_its_own(player, db):
    """Nov 5: in a test campaign a seat plays its own character and the twins on its account. Its menu bar opens its
    first (by id: the seat's own, which the live test expects), not the first by name, and on another of its own
    characters' pages the pill answers for that character's sheet."""
    from app import live
    from app.models import Campaign

    import_bundle(db, BUNDLE)
    trah, cole = char(db, "Trah"), char(db, "Cole")  # (Cole sorts first by name; the first by id is the seat's own)
    first, second = sorted((cole, trah), key=lambda c: c.id)
    second.name = "Aaron (twin)"  # (so the first by name is the other one)
    db.get(Campaign, cole.campaign_id).is_test = True
    owned_by(db, cole, "player@example.com")
    owned_by(db, trah, "player@example.com")
    db.flush()
    t = live.table({"email": "player@example.com"})
    assert t["mine"]["id"] == first.id
    pill = player.get(f"/characters/{second.id}").text.split('id="live-pill"')[1].split("</button>")[0]
    assert f'data-focus="{second.id}"' in pill


def test_every_view_switch_starts_with_all(player, db):
    """Brett, Nov 16 (feedback 69): All comes first in every list's view switch, then what's yours, then the Shortlist;
    the label is just All (feedback 70)."""
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    owned_by(db, cole, "player@example.com")
    url = f"/characters/{cole.id}"
    pages = {"sheet": player.get(url).text, "plan": player.get(f"{url}/plan").text}
    switches = [(name, re.findall(r'data-ls-view="(\w+)"', sw)) for name, page in pages.items()
                for sw in re.findall(r'<div class="seg ls-views".*?</div>', page, re.S)]
    assert len(switches) >= 5, switches  # Sheet: Spells, Wild Shape, Inventory, Features; Plan: Spells, Wild Shapes
    assert all(views[0] == "all" for _, views in switches), switches
    assert "All you can learn" not in pages["sheet"] + pages["plan"]



def test_the_menu_bar_reads_a_stored_sheet_once_until_it_changes(player, db):
    """Every page, pill and refresh asks for the menu bar's characters, and each piece read out of a stored sheet has
    Postgres unpack the whole of it (Dec 24: 20 ms of every page at a 14-character table)."""
    from sqlalchemy import event

    from app.models import CharacterSnapshot

    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    snap = characters.refresh(db, cole)
    db.flush()
    seen = []
    engine = db.get_bind().engine
    keep = lambda conn, cursor, statement, *_: seen.append(statement)
    event.listen(engine, "before_cursor_execute", keep)

    def row():
        seen.clear()
        return next(r for r in live.rows_from(db) if r["id"] == cole.id), sum("character_snapshots.summary" in s or "character_snapshots.raw" in s for s in seen)

    try:
        first, reads = row()
        assert first["hp"] == f"{snap.summary['hit_points']['current']}/{snap.summary['hit_points']['max']} HP" and first["classes"] and reads == 1
        assert row() == (first, 0)
        for now in (7, 0):  # (twice in one transaction: each write is a new version)
            db.execute(text("UPDATE character_snapshots SET summary = jsonb_set(summary, '{hit_points,current}', to_jsonb(CAST(:n AS int))) WHERE id = :i"),
                       {"n": now, "i": snap.id})
            changed, reads = row()
            assert changed["hp"].startswith(f"{now}/") and reads == 1
        db.execute(text("UPDATE character_snapshots SET summary = summary - 'conditions' WHERE id = :i"), {"i": snap.id})
        cole.conditions = [{"name": "Poisoned"}]
        db.flush()
        assert row()[0]["conditions"] == ["Poisoned"]  # (a copy from before askdnd kept D&D Beyond's: its own show)
        before = row()[0]
        with contextlib.suppress(ZeroDivisionError), db.begin_nested():  # (a write that never lands leaves nothing behind)
            db.execute(text("UPDATE character_snapshots SET summary = jsonb_set(summary, '{hit_points,current}', '1') WHERE id = :i"), {"i": snap.id})
            assert row()[0]["hp"].startswith("1/")
            raise ZeroDivisionError
        assert row()[0] == before
        db.delete(db.get(CharacterSnapshot, snap.id))
        db.flush()
        assert row()[0]["hp"] == ""
    finally:
        event.remove(engine, "before_cursor_execute", keep)


def test_a_character_linked_to_another_sheet_leaves_the_old_sheets_game(player, db, monkeypatch):
    """In a D&D Beyond game (its rolls go to the Game Log) by the sheet it's linked to now, also before that one's first
    good read (the independent review of the menu bar's reading, Dec 24)."""
    import_bundle(db, BUNDLE)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    cole.ddb_campaign_id = "4242"
    db.flush()
    in_game = lambda: next(r for r in live.rows_from(db) if r["id"] == cole.id)["in_game"]
    monkeypatch.setattr(live.config, "DDB_BRIDGE", True)
    monkeypatch.setattr(live.vtt, "on", lambda *a: True)
    assert in_game()
    characters.set_ddb_link(db, cole, "999999")
    assert not in_game()
    characters.store(db, cole, characters.Read(live.datetime.now(live.UTC), error="Private."))
    db.flush()
    assert not in_game()
