"""Pictures of every main page, for a before-and-after (foundation F7, docs/plans/2026-11-13-engineering-practices.md).

Not part of the suite: it runs only when scripts/visual_compare.py sets VISUAL_OUT (tests/browser/conftest.py leaves it
out otherwise), once on main and once on the branch, with the same seeded data, widths and clock; the script compares
the two. The pictures show the party's saved sheets, so they stay on this computer (private/visual/), never on GitHub.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import TABLE_TIME
from tests.browser.test_creature_hp_pop import FIXTURES
from tests.browser.test_layout import PAGES
from tests.browser.test_roll_card import _pieces

SERVER_ENV = {"DDB_BRIDGE": "1"}  # (as askdnd.ai runs: the bridge's parts of each page drawn too)

OUT = Path(os.environ.get("VISUAL_OUT", "private/visual/out"))
WIDTHS = {"laptop": 1280, "phone": 375}  # (designed for a laptop first; a phone must hold together too)
# Whatever differs between two runs by itself: times and "ago", the live pill, Table rolls' newest moments
MASK = "time, .live-ago, .sb-time, .cond-time, .readied-when, .rider-when, [data-at], [data-clock]"  # (Table rolls' list itself is compared)
# (a mask hides the words but keeps their width, which moves with the time: each gets the same words first)
SAME = f"document.querySelectorAll('{MASK}').forEach(e => {{ e.textContent = '00:00'; }})"
STILL = "*, *::before, *::after { animation: none !important; transition: none !important; caret-color: transparent !important; }"


def name(who: str, path: str, width: str) -> str:
    return f"{who}--{re.sub(r'[^a-z0-9]+', '-', path.lower()).strip('-') or 'home'}--{width}.png"


@pytest.mark.parametrize("who", list(PAGES))
def test_pictures_of_every_main_page(people, server, browser_db, who, monkeypatch):
    OUT.mkdir(parents=True, exist_ok=True)
    person = people(who)
    person.allow("/map?v=")  # (no map picture in the test data)
    person.allow("404 /")  # (a page the branch adds isn't on the base yet: no picture of it there, the report says "new page")
    page = person.page
    page.clock.set_fixed_time(datetime(2026, 11, 13, 19, 30, tzinfo=TABLE_TIME))  # (one moment for both runs: the server's own times are masked)
    for path in PAGES[who]:
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            answer = page.goto(server["base"] + path.format(**server))
            if answer is not None and answer.status == 404:
                break  # (not on this side: a new page)
            page.wait_for_load_state("networkidle")
            page.add_style_tag(content=STILL)
            page.evaluate(SAME)
            page.evaluate("document.fonts.ready")
            page.screenshot(path=str(OUT / name(who, path, width_name)), full_page=True,
                            mask=[page.locator(MASK)], mask_color="#888")
    if who == "player":
        band(person, server, browser_db)
        creature_note(person, server, browser_db, monkeypatch)
    if who == "admin":
        corrections_waiting(person, server, browser_db)
        book_panel(person, server)
        check_card(person, server, browser_db)
        email_window(people("dm"))  # (as the DM: their own row, their campaign's switch)
        lane_windows(person, browser_db)
        workshop_forms(person, browser_db)
        workshop_threads(person, browser_db, server)


def band(person, server, browser_db):
    """A state a page only shows sometimes, drawn on purpose (Nov 13: the connection band and Table rolls broke each
    other, and no picture had the band): Cole's sheet heard tonight, then closed, with Sync on, as the band shows it."""
    page = person.page
    engine = create_engine(browser_db[0])
    with engine.connect() as conn:
        ddb = conn.execute(text("SELECT ddb_id FROM characters WHERE id = :c"), {"c": server["cole"]}).scalar()
    engine.dispose()
    was = _pieces(browser_db, server, ["sync"])
    try:
        for step in ("heard", "closed"):  # (refused, the picture would quietly lose the band: say so instead)
            answer = page.request.post(f"{server['base']}/bridge/{step}/{ddb}")
            assert answer.ok, f"/bridge/{step}: {answer.status}"
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            person.open(f"/characters/{server['cole']}/battle")
            page.wait_for_load_state("networkidle")
            page.add_style_tag(content=STILL)
            page.evaluate(SAME)
            page.screenshot(path=str(OUT / name("player", "battle-with-the-connection-band", width_name)),
                            mask=[page.locator(MASK)], mask_color="#888")
    finally:
        _pieces(browser_db, server, was)


def creature_note(person, server, browser_db, monkeypatch):
    """A creature's −/+ open while its master's sheet can't be reached (issue 192): the note floating under the Hit points
    tile. Cole's sheet and pieces are put back after."""
    from tests.browser.test_creature_hp_pop import creature_out_of_reach

    page = person.page
    was = _pieces(browser_db, server, [])
    try:
        path = creature_out_of_reach(browser_db, monkeypatch)
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            person.open(path)
            page.locator("details.cr-hp-pop > summary").click()
            page.locator("details.cr-hp-pop .unreached").wait_for()
            page.add_style_tag(content=STILL)
            page.evaluate(SAME)
            page.screenshot(path=str(OUT / name("player", "creature-hp-out-of-reach", width_name)),
                            mask=[page.locator(MASK)], mask_color="#888")
    finally:
        _pieces(browser_db, server, was)
        engine = create_engine(browser_db[0])
        with Session(engine) as db:
            from app import characters
            from tests.table_setup import char

            characters.refresh(db, char(db, "Cole"), lambda _id: json.loads((FIXTURES / "cole.json").read_text())["data"])
            db.commit()
        engine.dispose()


def check_card(person, server, browser_db):
    """A check being tried (▶ Try it): the round's card, one step at a time on a phone (Roadmap item 49), every step on a
    laptop. The check and its round go after."""
    from tests.browser.test_fft_round import _checks

    page = person.page
    cid, = _checks(browser_db[0], "/help")
    try:
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            person.open(f"/manage/for-you?open=c{cid}")
            page.locator(f'#peek [data-item-panel="c{cid}"]').wait_for()
            page.locator('#peek [data-do="try-it"]').click()
            page.locator(f'[data-check-card="{cid}"]').wait_for()
            page.wait_for_load_state("networkidle")
            page.add_style_tag(content=STILL)
            page.evaluate(SAME)
            page.screenshot(path=str(OUT / name("admin", "a-check-being-tried", width_name)), mask=[page.locator(MASK)], mask_color="#888")
            page.locator('[data-do="end-round"]').click()
            page.wait_for_load_state("networkidle")
    finally:
        engine = create_engine(browser_db[0])
        with engine.begin() as conn:
            conn.execute(text("UPDATE fft_rounds SET ended_at = now() WHERE ended_at IS NULL"))
            conn.execute(text("DELETE FROM fft_checks WHERE id = :c"), {"c": cid})
        engine.dispose()


def email_window(person):
    """Your picture › Email, as the DM (issue 194): each campaign's daily Inbox email switch and what it is. A window
    only a press shows."""
    page = person.page
    for width_name, width in WIDTHS.items():
        page.set_viewport_size({"width": width, "height": 800})
        person.open("/c/main/campaign")
        page.evaluate("""() => { const b = document.createElement('button'); b.type = 'button'; b.dataset.modalUrl = '/email';
          document.querySelector('main').append(b); b.click(); }""")
        page.locator(".email-settings").wait_for()
        page.wait_for_load_state("networkidle")
        page.add_style_tag(content=STILL)
        page.evaluate(SAME)
        page.screenshot(path=str(OUT / name("dm", "email-window", width_name)), mask=[page.locator(MASK)], mask_color="#888")


def lane_windows(person, browser_db):
    """A lane rule's window on How we work, and moving a plan down a lane (issue 199): two windows only a press shows."""
    page = person.page
    engine = create_engine(browser_db[0])
    with engine.begin() as conn:
        item = conn.execute(text("INSERT INTO fft_items (title, place, section, standing, next_whose, next_step, workspace_id) VALUES ('A build', 90, 'now', false, '', '', 1) RETURNING id")).scalar()
        area = conn.execute(text("INSERT INTO fft_areas (item_id, key, title, place, lane, lane_why, workspace_id) VALUES (:i, '', 'The table', 1, 'careful', 'The bridge and the extension: app/ddb_bridge.py', 1) RETURNING id"), {"i": item}).scalar()
    engine.dispose()
    try:
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            for path, url, mark, shot in (("/manage/work?tab=how", "/manage/work/lane-rules/bridge", "[data-lane-rule]", "lane-rule-window"),
                                          ("/manage/work?tab=queue", f"/manage/work/{area}/lane-down?to=look", "[data-lane-down]", "lane-down-window")):
                person.open(path)
                page.evaluate("""url => { const b = document.createElement('button'); b.type = 'button'; b.dataset.modalUrl = url;
                  document.querySelector('main').append(b); b.click(); }""", url)
                page.locator(mark).wait_for()
                page.wait_for_load_state("networkidle")
                page.add_style_tag(content=STILL)
                page.evaluate(SAME)
                page.screenshot(path=str(OUT / name("admin", shot, width_name)), mask=[page.locator(MASK)], mask_color="#888")
    finally:
        engine = create_engine(browser_db[0])
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM fft_areas WHERE id = :a"), {"a": area})
            conn.execute(text("DELETE FROM fft_items WHERE id = :i"), {"i": item})
        engine.dispose()


def corrections_waiting(person, server, browser_db):
    """Tool corrections with one askdnd still gets wrong (Brett's picks TC1 and TC2, Nov 25): the row in plain words,
    its Why, and Send these to Claude, a state the seeded data never shows."""
    page = person.page
    engine = create_engine(browser_db[0])
    put = text("INSERT INTO tool_corrections (ref, field, value, reason, set_by) VALUES "
               "('spell:Healing Word', 'cost', 'Action', 'A bonus action on the sheet', '') RETURNING id")
    with engine.begin() as conn:
        made = conn.execute(put).scalar()
    try:
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            person.open("/manage/tool-corrections")
            page.wait_for_load_state("networkidle")
            page.add_style_tag(content=STILL)
            page.evaluate(SAME)
            page.screenshot(path=str(OUT / name("admin", "tool-corrections-one-waiting", width_name)),
                            mask=[page.locator(MASK)], mask_color="#888")
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM tool_corrections WHERE id = :i"), {"i": made})
        engine.dispose()


def book_panel(person, server):
    """A rule book's side panel open (issue 117, Brett's picks on docs/mockups/rule-books/): the drawn cover, what askdnd
    takes from it, where you meet it, its campaigns. A state only a press shows."""
    page = person.page
    for width_name, width in WIDTHS.items():
        page.set_viewport_size({"width": width, "height": 800})
        answer = page.goto(server["base"] + "/manage/books/mm-2024")
        if answer is not None and answer.status == 404:
            return  # (not on this side: the panel is new)
        person.open("/manage/books")
        page.locator('tr[data-book-key="mm-2024"]').click()
        page.locator("[data-book-panel]").wait_for()
        page.wait_for_load_state("networkidle")
        page.add_style_tag(content=STILL)
        page.evaluate(SAME)
        page.screenshot(path=str(OUT / name("admin", "rule-books-with-a-book-open", width_name)), mask=[page.locator(MASK)], mask_color="#888")


def _shot(page, who, shot, width_name):
    page.wait_for_load_state("networkidle")
    page.add_style_tag(content=STILL)
    page.evaluate(SAME)
    page.screenshot(path=str(OUT / name(who, shot, width_name)), mask=[page.locator(MASK)], mask_color="#888")


def workshop_forms(person, browser_db):
    """Workshop's design system, phase 4 (Brett's picks, Dec 1): a Roadmap item's decisions as the one row list (7A), a
    short form in the one window (8A: Needs changes…) and the confirm window (10A): states only a decision or a press
    shows. The item goes after."""
    from app.fft import rules

    page = person.page
    engine = create_engine(browser_db[0])
    with Session(engine) as db:
        it = rules.new_idea(db, "claude", "Usage limits", "Stop before a limit runs out.", section="now", where="chat")
        rules.write_scope(db, "claude", it, what="Claude stops before a usage limit runs out.", inside=["A limit Brett sets", "A push when it stops"],
                          questions=["Which limit counts?"], suggested=["85% of the week"])
        asked = "At the limit, pause or stop?"
        rules.ask(db, "claude", about="item", about_id=it.id, text=asked,
                  choices=[{"label": "Pause", "detail": "New work waits for the 5-hour window to reset."},
                           {"label": "Stop", "detail": "Nothing new starts until you raise the limit."}], mine=0)
        item = it.id
        db.commit()
    engine.dispose()
    try:
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            person.open(f"/manage/roadmap/{item}")
            page.locator("[data-needs] [data-decision-form]").first.wait_for()
            _shot(page, "admin", "roadmap-decision-rows", width_name)
            page.locator('[data-do="changes"]').first.click()
            page.locator(f"#rm-changes-{item}").wait_for()
            _shot(page, "admin", "a-short-form-window", width_name)
            page.keyboard.press("Escape")
            page.locator(f"#rm-changes-{item}").wait_for(state="hidden")
            if not page.locator("#confirm-win").count():
                continue  # (the base side, before the confirm window: no picture of it there, the report says "new")
            page.evaluate("""() => { const f = document.createElement('form'); f.method = 'post'; f.action = '/nowhere';
              f.dataset.confirm = 'Remove Cole from The Main Campaign? It leaves the table and the fight. Its story, rolls and notes stay.';
              f.innerHTML = '<button type="submit" class="btn link danger small">Remove Cole</button>'; document.querySelector('main').append(f); f.querySelector('button').click(); }""")
            page.locator("#confirm-win[open]").wait_for()
            _shot(page, "admin", "the-confirm-window", width_name)
            page.locator("#confirm-win [data-confirm-no]").click()
    finally:
        engine = create_engine(browser_db[0])
        with engine.begin() as conn:
            qs = [r[0] for r in conn.execute(text("SELECT id FROM fft_questions WHERE item_id = :i"), {"i": item})]
            conn.execute(text("DELETE FROM fft_events WHERE (thing = 'item' AND thing_id = :i) OR (thing = 'question' AND thing_id = ANY(:q))"), {"i": item, "q": qs})
            conn.execute(text("DELETE FROM fft_questions WHERE item_id = :i"), {"i": item})
            conn.execute(text("DELETE FROM fft_items WHERE id = :i"), {"i": item})  # (its scopes and additions go with it)
        engine.dispose()


def workshop_threads(person, browser_db, server):
    """Workshop's design system, phase 5 (Brett's picks, Dec 1): askdnd's History as the one timeline with a line open to
    its before and after and Restore (14A), and For you's question answered with decision_form (16A), on a laptop its
    window and on a phone its row: states only a change, a press or a question shows. Both go after."""
    from app.fft import rules

    page = person.page
    engine = create_engine(browser_db[0])
    with engine.begin() as conn:
        who = conn.execute(text("SELECT id FROM users ORDER BY id LIMIT 1")).scalar()  # (an account: askdnd's own History, no campaign's)
        rev = conn.execute(text("INSERT INTO revisions (\"table\", row_id, label, field, old, new, actor, source) VALUES "
                                "('users', :u, 'An account', 'name', CAST('\"Sam\"' AS jsonb), CAST('\"Sam the DM\"' AS jsonb), 'admin@example.com', 'edit') RETURNING id"),
                           {"u": who}).scalar()
    with Session(engine) as db:
        asked = "Which lane for the menus?"
        q = rules.ask(db, "claude", about="area", about_id=None, text=asked,
                      choices=[{"label": "Look", "detail": "Merges when green; you try the batch after."},
                               {"label": "Careful", "detail": "Waits for your try on your Mac."}], mine=0)
        qid = q.id
        db.commit()
    try:
        for width_name, width in WIDTHS.items():
            page.set_viewport_size({"width": width, "height": 800})
            answer = page.goto(server["base"] + "/manage/history")
            if page.locator(f'[data-revs="{rev}"]').count():  # (the base side drew a table: its rows open a window)
                page.locator(f'[data-revs="{rev}"] summary').first.click()
                page.locator(f'[data-rev="{rev}"]').wait_for()
                _shot(page, "admin", "askdnd-history-a-line-open", width_name)
            assert answer is not None and answer.ok
            if width == WIDTHS["laptop"]:  # (a laptop answers in its window, a phone in its row)
                person.open(f"/manage/for-you?open=q{qid}")
                page.locator(f'#peek [data-item-panel="q{qid}"]').wait_for()
            else:
                person.open("/manage/for-you")
            _shot(page, "admin", "for-you-a-question", width_name)
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM revisions WHERE id = :r"), {"r": rev})
            conn.execute(text("DELETE FROM fft_events WHERE thing = 'question' AND thing_id = :q"), {"q": qid})
            conn.execute(text("DELETE FROM fft_questions WHERE id = :q"), {"q": qid})
        engine.dispose()
