"""The real extension in a real browser (Brett, 2026-10-30: "could you or another tool simulate these tests?"): askdnd as
it runs on beta, extension/askdnd-bridge as Chrome loads it, and a stand-in page at D&D Beyond's own address, so nothing
ever reaches D&D Beyond. What D&D Beyond itself does isn't covered: its saves, its game log and its VTT stay for the real
accounts in docs/testing-setup.md."""

import json
import os
import re
import shutil

import pytest
from playwright.sync_api import expect
from sqlalchemy import create_engine, text

from tests.browser.pages import search, tone, wait_tone

ITEMS = os.path.join(os.path.dirname(__file__), "..", "fixtures", "ddb", "items.json")
SERVER_ENV = {"DDB_BRIDGE": "1", "DDB_ITEMS_URL": "file://" + os.path.abspath(ITEMS)}  # (the item browser's list: made up)
SHEET = "https://www.dndbeyond.com/characters/75423618"
SOURCE = os.path.join(os.path.dirname(__file__), "..", "..", "extension", "askdnd-bridge")
PILL = "#live-pill .live-ago"


def extension_for(base: str, folder) -> str:
    """The extension, allowed to talk to this test's askdnd (it only knows askdnd's own addresses)."""
    out = str(folder / "extension")
    shutil.copytree(SOURCE, out)
    path = os.path.join(out, "manifest.json")
    manifest = json.load(open(path))
    manifest["host_permissions"].append(base + "/*")
    for script in manifest["content_scripts"]:
        if any("localhost" in m for m in script["matches"]):
            script["matches"].append(base + "/*")
    json.dump(manifest, open(path, "w"))
    path = os.path.join(out, "background.js")
    code = open(path).read()
    assert "'http://localhost:8000'" in code
    open(path, "w").write(code.replace("'http://localhost:8000'", f"'http://localhost:8000', '{base}'"))
    return out


@pytest.fixture(autouse=True)
def bridge_on(server, browser_db):
    engine = create_engine(browser_db[0])
    with engine.connect() as conn:
        conn.execute(text("""UPDATE campaigns SET vtt_pieces = '["sync"]' WHERE id = :c"""), {"c": server["campaign"]})
        conn.commit()
        # Nothing left from the test before (issue 441): the stand-in D&D Beyond never saves, so a test's changes stay
        # queued and fail after three tries; on a slow machine that came during the next test, whose Live pill then said
        # "6 didn't go through" instead of Connected. (The characters first, as the bridge locks them, app/ddb_bridge.py
        # `_lock`: a call from the test before may still be under way, and in the other order the two deadlocked; issue 446)
        conn.execute(text("UPDATE characters SET sheet_heard_at = NULL, sheet_seen_at = NULL"))
        conn.execute(text("DELETE FROM bridge_batches"))
        conn.execute(text("DELETE FROM bridge_intents"))
        conn.commit()
    engine.dispose()


def with_extension(chromium_type, server, tmp_path, who):
    """A browser with the extension in it, signed in as `who`, and D&D Beyond's address answered here."""
    from tests.browser.conftest import PEOPLE

    folder = extension_for(server["base"], tmp_path)
    context = chromium_type.launch_persistent_context(str(tmp_path / "profile"), channel="chromium", headless=True,
                                                      args=[f"--disable-extensions-except={folder}", f"--load-extension={folder}"])
    context.route(re.compile(r"https://www\.dndbeyond\.com/.*"), lambda r: r.fulfill(status=200, content_type="text/html", body="<!doctype html><title>Sheet</title><main>Stand-in sheet</main>"))
    # D&D Beyond's own servers are never reached: a test that needs them stands in for them (its route wins)
    context.route(re.compile(r"https://(auth-service|character-service)\.dndbeyond\.com/.*"), lambda r: r.fulfill(status=503, body=""))
    page = context.pages[0] if context.pages else context.new_page()
    page.goto(f"{server['base']}/dev/login?as={PEOPLE[who]}")
    return context


@pytest.fixture
def chrome(playwright, server, tmp_path):
    """Cole's player's browser, with the extension."""
    context = with_extension(playwright.chromium, server, tmp_path, "player")
    yield context
    context.close()


def test_opening_and_closing_a_sheet_shows_on_askdnds_open_pages(chrome, server):
    """Brett, 2026-10-30: he closed the sheet and askdnd kept saying Connected."""
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    page.wait_for_function("!document.body.classList.contains('no-bridge')")
    assert tone(page) == "none"  # (grey: no one at the table is connected yet)
    # which extension this browser has (0.9.9 on), for feedback and support
    assert page.evaluate("document.body.dataset.bridgeVersion") == json.load(open(os.path.join(SOURCE, "manifest.json")))["version"]

    sheet = chrome.new_page()
    sheet.goto(SHEET)
    wait_tone(page, "step", timeout=45000)

    sheet.close()
    wait_tone(page, "bad", "none", timeout=8000)
    # The connection band (Brett chose B, Nov 13, docs/mockups/connection-drops/): it got worse tonight, so it says so
    band = page.locator("#conn-band")
    expect(band).to_be_visible()
    expect(band).to_contain_text("Cole isn't connected to D&D Beyond")
    expect(band.locator("a.cb-go")).to_have_attribute("href", "https://www.dndbeyond.com/characters/75423618")
    band.locator("[data-band-later]").click()  # Not now: hidden on this computer, a page later too
    expect(band).to_be_hidden()
    page.reload()
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    expect(page.locator("#conn-band")).to_be_hidden()
    page.click('[data-roll=save][data-label="Dex save"]:visible >> nth=0')
    assert page.locator(".roll-win").count() == 1
    page.keyboard.press("Escape")
    sheet = chrome.new_page()
    sheet.goto(SHEET)  # back: the band leaves by itself
    wait_tone(page, "step", timeout=45000)
    expect(page.locator("#conn-band")).to_have_attribute("hidden", "")


def test_a_sheet_closed_right_after_it_saved_stays_closed(chrome, server):
    """A real fight on the Mac Mini, 2026-10-30: the extension's read a moment after a save came after the tab had closed,
    told askdnd the sheet was open, and the pill and the roll window said Connected to a closed sheet."""
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    sheet = chrome.new_page()
    sheet.goto(SHEET)
    wait_tone(page, "step", timeout=45000)
    sheet.evaluate("window.postMessage({ askdndBridge: 'from-page', type: 'saved', characterId: '75423618', path: '/x' }, location.origin)")
    sheet.wait_for_timeout(300)
    sheet.close()
    wait_tone(page, "bad", "none", timeout=8000)
    page.wait_for_timeout(8000)  # (past the two reads after a save)
    assert tone(page) in ("bad", "none")  # (not connected: red once it was tonight)


def test_cast_spends_through_the_window_and_undo_takes_it_back(chrome, server):
    """Live state (app/casting.py): the real extension, the window, the corner card."""
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    sheet = chrome.new_page()
    sheet.goto(SHEET)
    wait_tone(page, "step", timeout=45000)
    page.click('.res-row .res-go >> nth=0')
    page.locator(".roll-win [data-use-go]").first.click(timeout=5000)
    card = page.locator("#cards > .card:has(.card-act)").first  # (the cast's card: it has Undo)
    card.wait_for(timeout=5000)
    card.evaluate("el => { window.__castCard = el; }")
    card.locator(".card-act").click()
    # Undo's own card: any card but the one closed. (Not the second card on screen: a closed card leaves 250 ms later,
    # and on a slow machine Undo answers after that, so there was only ever one; GitHub, Nov 15.)
    page.wait_for_function("[...document.querySelectorAll('#cards > .card:not(.out)')].some(c => c !== window.__castCard)", timeout=10000)


def test_minus_on_hit_points_is_click_type_enter(chrome, server):
    """Brett, 2026-11-01 (docs/mockups/hp-flow/ Option B): − opens the window ready to type in, and Enter takes it."""
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    sheet = chrome.new_page()
    sheet.goto(SHEET)
    wait_tone(page, "step", timeout=45000)
    page.bring_to_front()
    page.click(".hp-btn[aria-label=Damage]")
    field = page.locator(".roll-win input[name=amount]")
    field.wait_for(timeout=5000)
    assert page.evaluate("document.activeElement.name") == "amount"  # ready to type
    page.keyboard.type("5")
    page.locator(".roll-win .hp-go button[type=submit]:not([disabled])").wait_for(timeout=5000)
    held, sent = [], []  # the outside review's W1: a second Enter while the first is on its way mustn't take the damage twice
    page.on("request", lambda r: sent.append(r) if r.url.endswith("/hp/apply") else None)
    page.route("**/hp/apply", lambda route: held.append(route))
    with page.expect_request("**/hp/apply"):
        page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    page.evaluate("1")
    held[0].continue_()
    page.unroute("**/hp/apply")
    page.locator("#cards > .card", has_text="took 5").wait_for(timeout=5000)  # the corner card: the window's close mustn't lose it
    page.wait_for_function("!document.querySelector('.roll-win input[name=amount]')", timeout=5000)
    page.wait_for_timeout(500)  # (HTMX would have sent a queued second press the moment the first answered)
    assert len(sent) == 1


def test_inspiration_asks_first_and_undo_takes_it_back(chrome, server):
    """Brett, 2026-11-01: the star opens a question, and nothing changes until it's answered."""
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    sheet = chrome.new_page()
    sheet.goto(SHEET)
    wait_tone(page, "step", timeout=45000)
    page.bring_to_front()
    page.click(".res-row .res-insp")
    page.locator(".roll-win [data-use-close]").click(timeout=5000)
    assert page.locator("#cards > .card", has_text="Heroic Inspiration").count() == 0
    page.click(".res-row .res-insp")
    page.locator(".roll-win [data-use-go]").click(timeout=5000)
    card = page.locator("#cards > .card", has_text="Heroic Inspiration")
    card.wait_for(timeout=5000)
    card.locator(".card-act").click()
    # Undo's own words, not "a second card": the first card can follow its change in place or leave on its own before
    # Undo's arrives on a slow machine (Nov 7: this flaked twice on GitHub)
    page.locator("#cards > .card", has_text="Heroic Inspiration given").wait_for(timeout=8000)


def test_cast_and_roll_is_one_step_and_the_roll_stays_the_players(chrome, server):
    """Brett, 2026-10-31 (docs/mockups/usability/): the slot is spent and the roll opens, at the table by default; and
    Nov 10 ("Cast and roll" didn't roll): healing rolls at once at the level cast, with no second Cast at."""
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    sheet = chrome.new_page()
    sheet.goto(SHEET)
    wait_tone(page, "step", timeout=45000)
    page.click(".spellbook-btn")
    page.wait_for_selector(".sb-actions .item-go")
    page.evaluate("""() => [...document.querySelectorAll('.sb-actions .item-go')]
        .find(b => /Healing Word/.test((b.closest('li, tr, .sb-row, [data-name]') || b).textContent)).click()""")
    page.locator(".roll-win [data-then-roll]").click()
    page.locator(".roll-card .rcard-heal").wait_for(timeout=15000)  # (rolled at once: its healing)
    assert page.locator(".roll-card [data-card-slot]").count() == 0  # (cast: its level is fixed, nothing to choose)
    page.locator("#cards > .card", has_text="Cast").wait_for(timeout=5000)
    rolls = page.evaluate("fetch('/rolls?since=-1').then(r => r.text())")
    assert "Healing Word" in rolls and "level 1" in rolls  # (at the table, at the level cast)
    # (Brett's Roll Audit comment, Nov 10: one way to cast without a slot, No slot in Cast at; no second link)
    page.keyboard.press("Escape")
    page.evaluate("""() => [...document.querySelectorAll('.sb-actions .item-go')]
        .find(b => /Healing Word/.test((b.closest('li, tr, .sb-row, [data-name]') || b).textContent)).click()""")
    page.locator(".roll-win [data-then-roll]").wait_for()
    assert not page.locator(".roll-win").get_by_text("Roll without spending a slot").count()
    page.locator(".roll-win select[name=way]").select_option(label="No slot")
    page.locator(".roll-win [data-then-roll]").click()
    page.locator(".roll-card .rcard-heal").wait_for(timeout=15000)  # (cast without a slot, rolled at once)


def test_use_and_roll_spends_the_item_and_rolls_its_plan_at_once(chrome, server):
    """Brett, Nov 10 (a Roll engine): an item whose plan rolls (a Soul Coin) has Use and roll, like Cast and roll: the
    coin is spent and the card rolls the plan its button carries at once; a potion's Drink rolls its plan's healing."""
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.evaluate("try { localStorage.setItem('askdnd.rollsAnim', 'off') } catch (e) {}")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    sheet = chrome.new_page()
    sheet.goto(SHEET)
    wait_tone(page, "step", timeout=45000)
    page.bring_to_front()
    search(page, "soul coin")
    page.locator(".roll-win [data-then-roll]").click()
    page.locator(".roll-card [data-done]").wait_for(timeout=15000)  # (rolled at once)
    page.locator("#cards > .card", has_text="Used Soul Coin").wait_for(timeout=5000)
    rolls = page.evaluate("fetch('/rolls?since=-1').then(r => r.text())")
    assert "Soul Coin" in rolls and "1d10" in rolls  # (its plan's dice, in Table rolls)
    page.keyboard.press("Escape")
    sheet.close()


def test_a_prayer_bead_casts_its_spell_at_the_beads_level(chrome, server, browser_db):
    """A Necklace of Prayer Beads (Nov 10): Which bead; the Bead of Curing's Use and roll rolls Cure Wounds at level 2
    (4d8 + the spellcasting modifier) at once; a bead whose spell rolls nothing says just Use."""
    from tests.browser.test_every_roll import _as

    _as(browser_db, server, "big_c")
    try:
        page = chrome.pages[0]
        page.goto(f"{server['base']}/characters/{server['cole']}/battle")
        page.evaluate("try { localStorage.setItem('askdnd.rollsAnim', 'off') } catch (e) {}")
        page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
        sheet = chrome.new_page()
        sheet.goto(SHEET)
        wait_tone(page, "step", timeout=45000)
        page.bring_to_front()
        search(page, "necklace of prayer")
        go = page.locator(".roll-win [data-use-go]")
        go.first.wait_for()
        assert go.first.inner_text().strip() == "Use"  # (Bead of Blessing: Bless rolls nothing)
        page.locator(".roll-win [data-use-bead]").select_option("1")  # (Bead of Curing)
        assert go.first.inner_text().strip() == "Use and roll"
        go.first.click()
        page.locator(".roll-card .rcard-heal").wait_for(timeout=15000)  # (rolled at once)
        rolls = page.evaluate("fetch('/rolls?since=-1').then(r => r.text())")
        assert "Cure Wounds" in rolls and "4d8" in rolls and "level 2" in rolls
        page.keyboard.press("Escape")
        sheet.close()
    finally:  # (Cole's own sheet back for the tests after this one, even when it fails)
        _as(browser_db, server, "cole")


def test_without_the_extension_the_pill_says_to_add_it_and_the_window_has_the_link(people, server):
    """Brett, 2026-10-30: the DM didn't have it by accident, and nothing said so."""
    dm = people("dm")
    page = dm.open("/c/main/")
    page.locator("#live-pill .live-noext").wait_for(timeout=4000)
    assert page.locator("#live-pill .live-ago").is_hidden()
    page.click("#live-pill")
    link = page.locator(".live-noext-box a.primary")
    link.wait_for()
    assert "chromewebstore.google.com" in link.get_attribute("href")
    assert page.locator(".bridge-steps li").count() >= 2 and page.locator(".bridge-other").is_hidden()
    assert link.evaluate("a => getComputedStyle(a).alignItems") == "center"  # (a link in a menu stays a button: Brett, 2026-10-30)


def test_change_spells_and_forms_hold_together_at_every_width(people, server):
    """Change spells and Change forms (app/choosing.py; Brett, Nov 16: the wide window) are live-state modals, so they're
    checked here, where the bridge is on (and the campaign is a test one), with the same check as every main page
    (tests/browser/test_layout.py). A cantrip let go after a Long Rest is allowed and warned about (Druids swap them on
    a level); a full count holds every Learn until one is let go, as D&D Beyond does."""
    from tests.browser.test_layout import WIDTHS, problems

    player = people("player")
    page, found = player.page, []
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900 if width > 640 else 812})
        player.open(f"/characters/{server['cole']}")
        page.click("[data-tab=t-forms]")
        page.click("button[data-change-forms]")
        page.locator('.peek.open [data-chg-ask] [data-chg-occ="rest"]').wait_for()  # (from Sheet: why you're changing, first)
        found += problems(page, f"change forms, asking why, at {width}px")
        page.locator('.peek.open [data-chg-ask] [data-chg-occ="rest"]').click()
        page.locator(".peek.open [data-change] [data-pick-row]").first.wait_for()
        found += problems(page, f"change forms at {width}px")
        player.open(f"/characters/{server['cole']}")
        page.click("[data-tab=t-spells]")
        page.click("button[data-change-spells]")
        page.locator('.peek.open [data-chg-ask] [data-chg-occ="look"]').click()
        page.locator(".peek.open [data-change] [data-pick-row]").first.wait_for()
        found += problems(page, f"change spells at {width}px")
    root = page.locator(".peek.open [data-change]")
    # The reason chosen is a chip by the title (Brett chose B, Nov 16): it opens the reasons again
    page.locator(".peek.open [data-chg-reason]").click()
    page.locator('.peek.open [data-chg-reasons] [data-chg-occ="rest"]').click()
    assert page.locator('.peek.open [data-chg-reasons] [data-chg-occ="rest"]').get_attribute("aria-pressed") == "true"
    assert page.locator(".peek.open [data-chg-reasons]").is_hidden() and page.locator(".peek.open [data-chg-reason]").is_visible()
    root.locator('[data-pick-list$=":cantrips"][data-base="1"] [data-pick-act]').first.click()  # (let one go)
    assert root.locator(".chg-warn").count() == 1  # (a Druid's cantrips change on a level: said, never blocked)
    warn = page.locator(".peek.open .chg-tray .chg-warn")  # (in the footer bar, on screen without scrolling: Brett, Nov 16)
    assert warn.count() == 1 and warn.evaluate("w => { const r = w.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }")
    assert page.locator(".peek.open [data-chg-list] .chg-chip").count() == 1
    # (in the window: the menu bar's Live pill can be mid-change after the page opened, on GitHub's slower machines)
    in_window = lambda where: [p for p in problems(page, where) if "#live-pill" not in p]
    found += in_window("change spells, a cantrip let go")
    # Six forms of six: every Learn held until one is let go, then held again once one is learned
    player.open(f"/characters/{server['cole']}")
    page.click("[data-tab=t-forms]")
    page.click("button[data-change-forms]")
    page.locator('.peek.open [data-chg-ask] [data-chg-occ="look"]').click()
    root = page.locator(".peek.open [data-change]")
    learn = root.locator('[data-pick-row]:not([data-base="1"]) [data-pick-act]')
    learn.first.wait_for()
    assert learn.count() > 1 and all(b.is_disabled() for b in learn.all())
    known = root.locator('[data-pick-row][data-base="1"] [data-pick-act]')
    known.first.click()
    assert not learn.first.is_disabled()
    learn.first.click()
    assert all(b.is_disabled() for b in learn.all()[1:])
    known.nth(1).click()
    learn.nth(1).click()
    page.locator(".peek.open [data-chg-reason]").click()
    page.locator('.peek.open [data-chg-reasons] [data-chg-occ="rest"]').click()
    assert "this swaps 2" in root.locator(".chg-warn").inner_text()  # (one form a Long Rest)
    found += in_window("change forms, two swapped")
    assert not found, "\n".join(found)


def test_the_item_browser_shows_an_item_and_fills_in_what_you_pay(people, server):
    """The item browser (app/item_browser.py): a name shows what the item is (in place of the list on a phone), + puts
    it in Adding, and what's paid starts at the book's price until the player types their own. Held together at every
    width, as every main page (tests/browser/test_layout.py)."""
    from tests.browser.test_layout import WIDTHS, problems

    player = people("player")
    page, found = player.page, []
    for width in reversed(WIDTHS):  # (ending on a phone)
        page.set_viewport_size({"width": width, "height": 900 if width > 640 else 812})
        player.open(f"/characters/{server['cole']}")
        page.click("[data-tab=t-items]")
        page.click("button[data-modal-url*='/items/browse']")
        page.locator(".peek.open [data-ib] [data-ls-row]").first.wait_for()
        found += problems(page, f"item browser at {width}px")
    page.fill("[data-ib] [data-ls-search]", "rope")
    rope = page.locator("[data-ib] [data-ls-row]:visible")
    assert rope.count() == 1  # (D&D Beyond's 2014 Rope isn't listed)
    rope.locator("[data-ib-add]").click()
    rope.locator("[data-ib-add]").click()
    assert page.locator("[data-ib-pay]").input_value() == "2 gp" and "Rope" in page.locator("[data-ib-basket]").inner_text()
    rope.locator("[data-ib-show]").click()
    page.locator("[data-ib-card] h3", has_text="Rope").wait_for()
    assert page.locator(".ib-main").is_hidden()  # (a phone: the item in place of the list)
    found += problems(page, "item browser, an item shown")
    page.click("[data-ib-hide]")
    page.fill("[data-ib] [data-ls-search]", "healing")
    page.locator("[data-ib] [data-ls-row]:visible [data-ib-add]").click()
    assert page.locator("[data-ib-pay]").input_value() == "2 gp"  # (a magic item has no price)
    assert "the DM's to say" in page.locator("[data-ib-price-note]").inner_text()
    page.fill("[data-ib-pay]", "45 gp")
    page.locator("[data-ib-basket] [aria-label='One more Rope']").click()
    assert page.locator("[data-ib-pay]").input_value() == "45 gp"  # (once typed, it's the player's)
    assert not found, "\n".join(found)


@pytest.mark.parametrize("where", ["https://www.dndbeyond.com/games/1", SHEET], ids=["vtt", "dms-copy-of-the-sheet"])
def test_the_dms_browser_makes_a_closed_sheets_change_from_any_dnd_beyond_page(where, people, chromium, server, tmp_path, browser_db):
    """DM Backup Option A (Brett, 2026-11-02): Cole's sheet is closed and the DM's browser has D&D Beyond's VTT open (a
    stand-in), so Cole's player's pill turns yellow, and the change they make is made by the DM's browser, for Cole.
    The same with the DM's own copy of Cole's sheet open: it isn't his player's sheet, so it never turns his pill green
    and the DM's browser makes the change there (review, 2026-11-02)."""
    from tests.table_setup import COLE

    engine = create_engine(browser_db[0])
    with engine.connect() as conn:
        conn.execute(text("UPDATE characters SET ddb_campaign_id = '1', sheet_heard_at = NULL WHERE id = :c"), {"c": server["cole"]})
        conn.execute(text("UPDATE campaigns SET ddb_campaign_id = '1' WHERE id IN (SELECT campaign_id FROM campaign_characters WHERE character_id = :c)"), {"c": server["cole"]})
        # (what the tests before left waiting: nothing reaches a stand-in D&D Beyond, so it stays to make by hand)
        conn.execute(text("UPDATE bridge_intents SET state = 'live' WHERE character_id = :c"), {"c": server["cole"]})
        conn.execute(text("UPDATE bridge_batches SET state = 'done' WHERE character_id = :c"), {"c": server["cole"]})
        conn.commit()
    engine.dispose()
    writes = []

    def character_service(route):
        if route.request.method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"data": {**COLE, "campaign": {**(COLE.get("campaign") or {}), "id": 1}}}))
        writes.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(status=200, content_type="application/json", body="{}")

    player = people("player")  # Cole's player, on a computer without the extension
    page = player.open(f"/characters/{server['cole']}/battle")
    player.live()
    dm = with_extension(chromium.browser_type, server, tmp_path, "dm")
    try:
        dm.route(re.compile(r"https://auth-service\.dndbeyond\.com/.*"), lambda r: r.fulfill(status=200, content_type="application/json", body='{"token": "t", "ttl": 300}'))
        dm.route(re.compile(r"https://character-service\.dndbeyond\.com/.*"), character_service)
        dm.pages[0].wait_for_timeout(1500)  # (the DM's askdnd page hands the extension its key)
        vtt = dm.new_page()
        vtt.goto(where)
        page.wait_for_function("document.getElementById('live-pill').classList.contains('via')", timeout=20000)
        page.click(".hp-btn[aria-label=Damage]")
        page.locator(".roll-win input[name=amount]").wait_for(timeout=5000)
        page.keyboard.type("3")
        page.locator(".roll-win .hp-go button[type=submit]:not([disabled])").wait_for(timeout=5000)
        page.keyboard.press("Enter")
        for _ in range(40):  # the DM's browser asks every few seconds
            if writes:
                break
            vtt.wait_for_timeout(500)
    finally:
        dm.close()
    assert writes and writes[0]["characterId"] == 75423618 and writes[0]["removedHitPoints"] == COLE["removedHitPoints"] + 3


def test_a_save_on_the_sheet_reaches_askdnd_from_the_sheets_own_read(chrome, server, browser_db):
    """Brett, Nov 3: a Soul Coin's use given back on D&D Beyond stayed spent in askdnd, as D&D Beyond's public copy
    trailed the save. The sheet now reads itself, signed in, once its saves stop, and askdnd keeps that read (here the
    public copy can't be reached at all, so only that read can tell askdnd)."""
    page, sheet, held, _ = cole_at_the_table(chrome, server, browser_db)
    panel = f"async () => (await (await fetch('/characters/{server['cole']}/detail?ref=item:992695540')).text()).replace(/\\s+/g, ' ')"
    used = 1 if "2 of 3" not in page.evaluate(panel) else 2  # (a number askdnd doesn't show yet)
    # the sheet's own save, as D&D Beyond's page sends it: a use of the Soul Coin
    sheet.evaluate("""u => fetch('https://character-service.dndbeyond.com/character/v5/inventory/item/charge',
        {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({characterId: 75423618, id: 992695540, uses: u, charges: u})})""", used)
    want = f"{3 - used} of 3"
    for _ in range(40):  # (askdnd reads it once the sheet's saves stop, a second and a half)
        if want in page.evaluate(panel):
            break
        page.wait_for_timeout(500)
    got = page.evaluate(panel)
    assert want in got, got[got.find("Charges") - 20:got.find("Charges") + 160]


def test_the_sheet_asking_for_d_and_d_beyonds_features_isnt_heard_as_a_save(chrome, server, browser_db):
    """Issue 366, Dec 17 (the Mac Mini, with a recorder on the sheet page): the sheet POSTs to ask which of D&D Beyond's
    features are on as it opens, and the extension took each for a save; the read it made for askdnd 1.5 s later began
    as askdnd's own write did, and replaced the write's read-back. That request changes nothing on the character: it
    isn't a save. A real save still is, and the read that follows says when it was made (0.15.1)."""
    _page, sheet, _held, _ = cole_at_the_table(chrome, server, browser_db)
    sheet.evaluate("""() => { window.__said = []; window.addEventListener('message', e => {
        if (e.source === window && e.data && e.data.askdndBridge === 'from-page' && ['saved', 'fresh'].includes(e.data.type))
          window.__said.push({type: e.data.type, why: e.data.why || '', took: e.data.took || null}); }); }""")
    sheet.evaluate("""() => fetch('https://character-service.dndbeyond.com/character/v5/featureflag',
        {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({flags: ['a']})})""")
    sheet.wait_for_timeout(2500)  # (a save's read for askdnd comes 1.5 s after it)
    assert [x for x in sheet.evaluate("window.__said") if x["why"] != "pull"] == []
    sheet.evaluate("""() => fetch('https://character-service.dndbeyond.com/character/v5/inventory/item/charge',
        {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({characterId: 75423618, id: 992695540, uses: 1, charges: 1})})""")
    sheet.wait_for_function("window.__said.some(x => x.type === 'fresh' && x.why === 'saved')", timeout=8000)
    said = [x for x in sheet.evaluate("window.__said") if x["why"] != "pull"]
    assert said[0]["type"] == "saved" and said[-1]["type"] == "fresh" and isinstance(said[-1]["took"], int | float)


def stand_in_ddb(context, held, rules):
    """D&D Beyond's own servers, standing in: the sheet (`held`) as the signed-in read gets it, and the writes the bridge
    and the sheet send kept in it, stamped as D&D Beyond stamps a save (`rules["keeps"]` False drops each one while
    answering OK, as D&D Beyond sometimes does)."""
    from datetime import UTC, datetime

    def character_service(route):
        if route.request.method == "GET":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"data": held}))
        body, url = json.loads(route.request.post_data or "{}"), route.request.url
        if rules["keeps"]:
            if url.endswith("/life/hp/damage-taken"):
                held.update({k: body[k] for k in ("removedHitPoints", "temporaryHitPoints") if k in body})
            elif url.endswith("/inventory/item/charge"):
                next(i for i in held["inventory"] if i["id"] == body["id"])["limitedUse"]["numberUsed"] = body["uses"]
            held["dateModified"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        route.fulfill(status=200, content_type="application/json", body="{}")

    context.route(re.compile(r"https://auth-service\.dndbeyond\.com/.*"), lambda r: r.fulfill(status=200, content_type="application/json", body='{"token": "t", "ttl": 300}'))
    context.route(re.compile(r"https://character-service\.dndbeyond\.com/.*"), character_service)


def cole_at_the_table(chrome, server, browser_db):
    """Cole's Battle and his sheet open in the player's browser, with a stand-in D&D Beyond holding a copy of his sheet,
    and nothing left waiting from the tests before."""
    import copy
    from datetime import UTC, datetime

    from tests.table_setup import COLE

    engine = create_engine(browser_db[0])
    with engine.connect() as conn:
        conn.execute(text("UPDATE bridge_intents SET state = 'live' WHERE character_id = :c"), {"c": server["cole"]})
        conn.execute(text("UPDATE bridge_batches SET state = 'done' WHERE character_id = :c"), {"c": server["cole"]})
        conn.commit()
    engine.dispose()
    held, rules = copy.deepcopy(COLE), {"keeps": True}
    held["dateModified"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    stand_in_ddb(chrome, held, rules)
    page = chrome.pages[0]
    page.goto(f"{server['base']}/characters/{server['cole']}/battle")
    page.wait_for_function("window.askdndLive && window.askdndLive.up", timeout=8000)
    sheet = chrome.new_page()
    sheet.goto(SHEET)
    page.bring_to_front()
    wait_tone(page, "step", timeout=45000)
    return page, sheet, held, rules


def take_damage(page, n):
    page.click(".hp-btn[aria-label=Damage]")
    page.locator(".roll-win input[name=amount]").wait_for(timeout=5000)
    page.keyboard.type(str(n))
    page.locator(".roll-win .hp-go button[type=submit]:not([disabled])").wait_for(timeout=5000)
    page.keyboard.press("Enter")


def test_the_corner_card_follows_its_change_to_d_and_d_beyond(chrome, server, browser_db):
    """Bridge Review, Nov 3: "✓ Cole took 3" came the moment Enter was pressed, before D&D Beyond had it. The card now
    says it's on its way, and ✓ On D&D Beyond once askdnd has read it there."""
    page, sheet, held, _ = cole_at_the_table(chrome, server, browser_db)
    before = held["removedHitPoints"]
    take_damage(page, 3)
    card = page.locator("#cards > .card", has_text="took 3")
    card.wait_for(timeout=5000)
    card.locator(".card-sub", has_text="On D&D Beyond").wait_for(timeout=20000)
    assert held["removedHitPoints"] == before + 3


def test_the_mark_clears_when_d_and_d_beyond_answers_before_the_read_back(chrome, server, browser_db):
    """Roadmap item 19, step 105 (Brett, Nov 25, kept Dec 8; extension 0.15.0): the ↻ on a changed number goes as soon as
    D&D Beyond answers the write as saved, about a second, not once the sheet's read-back is done (3 to 10). Here
    D&D Beyond's reads after the write are held, so the read-back can't finish, and the mark still clears."""
    from app import ddb

    page, sheet, held, _ = cole_at_the_table(chrome, server, browser_db)
    before = held["removedHitPoints"]
    reads, wrote = [], []
    answer = lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"data": held}))

    def slow_reads(route):  # (the stand-in's writes as before; every read after the first write waits)
        if route.request.method != "GET":
            wrote.append(route.request.url)
            return route.fallback()
        if wrote:
            return reads.append(route)
        answer(route)

    chrome.route(re.compile(r"https://character-service\.dndbeyond\.com/.*"), slow_reads)
    tile = page.locator(f".nt[data-mark='{server['cole']}:hp']:visible").first
    take_damage(page, 3)
    for _ in range(60):  # the extension writes, then reads back (held)
        if reads:
            break
        page.wait_for_timeout(250)
    assert held["removedHitPoints"] == before + 3 and reads, "the write reached the stand-in, its read-back is held"
    hp = str(ddb.parse_character(held)["hit_points"]["current"])  # (what D&D Beyond holds now: the number shown, kept)
    expect(tile.locator(".nt-val b")).to_have_text(hp)  # (the change drawn first: before that there's no mark to clear)
    expect(tile).not_to_have_attribute("data-sync", re.compile(".*"), timeout=10000)
    engine = create_engine(browser_db[0])
    newest = "SELECT state, written_at FROM bridge_batches WHERE character_id = :c ORDER BY id DESC LIMIT 1"
    with engine.connect() as conn:
        state, at = conn.execute(text(newest), {"c": server["cole"]}).one()
    assert state == "sending" and at, "the read-back hasn't settled it yet: the mark cleared on D&D Beyond's answer"
    chrome.unroute(re.compile(r"https://character-service\.dndbeyond\.com/.*"), slow_reads)
    for r in reads:
        answer(r)
    for _ in range(40):  # the read-back settles it, and the mark stays off
        with engine.connect() as conn:
            state = conn.execute(text(newest), {"c": server["cole"]}).one()[0]
        if state == "done":
            break
        page.wait_for_timeout(500)
    engine.dispose()
    assert state == "done" and tile.get_attribute("data-sync") is None
    expect(tile.locator(".nt-val b")).to_have_text(hp)


DDB_SERVICE = re.compile(r"https://character-service\.dndbeyond\.com/.*")


def ddb_answer(route, data):
    route.fulfill(status=200, content_type="application/json", body=json.dumps({"data": data}))


def test_the_corner_card_says_saved_and_still_follows_until_the_read_back_decides(chrome, server, browser_db):
    """The review of #643, finding 2: once D&D Beyond answers that it saved the change the card shows ✓, but keeps
    following it, so a read-back that then finds it missing still turns it amber, with Try again and Undo."""
    page, sheet, held, _ = cole_at_the_table(chrome, server, browser_db)
    reads, wrote = [], []

    def slow_reads(route):  # (every read after the write waits, so the read-back can't decide it yet)
        if route.request.method != "GET":
            wrote.append(route.request.url)
            return route.fallback()
        if wrote:
            return reads.append(route)
        ddb_answer(route, held)

    chrome.route(DDB_SERVICE, slow_reads)
    take_damage(page, 3)
    card = page.locator("#cards > .card[data-follow]").first
    expect(card).to_have_attribute("data-follow", "written", timeout=15000)
    expect(card).not_to_have_class(re.compile(r"\bfollowing\b"))  # (✓, not turning)
    engine = create_engine(browser_db[0])
    with engine.connect() as conn:  # the read-back finds it isn't there after all, and it gives up (at once, here)
        conn.execute(text("UPDATE bridge_intents SET state = 'not_yet', error = 'D&D Beyond didn''t keep it (3 tries).' WHERE character_id = :c AND state <> 'live'"), {"c": server["cole"]})
        conn.execute(text("UPDATE bridge_batches SET state = 'stopped' WHERE character_id = :c AND state IN ('sending', 'ready')"), {"c": server["cole"]})
        conn.commit()
    engine.dispose()
    expect(card).to_have_attribute("data-follow", "failed", timeout=10000)
    expect(card.locator(".card-follow-acts .card-act")).to_have_count(2)  # Try again and Undo
    chrome.unroute(DDB_SERVICE, slow_reads)
    for r in reads:
        ddb_answer(r, held)


def test_a_try_that_finds_d_and_d_beyond_has_it_already_clears_the_mark_too(chrome, server, browser_db):
    """The review of #643, finding 3: a second try that finds D&D Beyond has the change already (its first read-back
    was too early) writes nothing, and said nothing either, so the ↻ stayed through its whole read-back. It says so now:
    D&D Beyond has every total."""
    import copy

    page, sheet, held, _ = cole_at_the_table(chrome, server, browser_db)
    engine = create_engine(browser_db[0])
    newest = "SELECT attempts, state, written_at FROM bridge_batches WHERE character_id = :c ORDER BY id DESC LIMIT 1"
    old, checked, reads = {}, [], []

    def reads_late(route):
        if route.request.method != "GET":
            if not old:
                old.update(copy.deepcopy(held))  # (as it was before the write)
            return route.fallback()
        if not old:
            return ddb_answer(route, held)
        with engine.connect() as conn:
            tries = conn.execute(text(newest), {"c": server["cole"]}).one()[0]
        if tries < 2:  # the first try's read-back (and anything else meanwhile): D&D Beyond doesn't show it yet
            return ddb_answer(route, old)
        if not checked:  # the second try's check: it's there now, so nothing is written
            checked.append(1)
            return ddb_answer(route, held)
        reads.append(route)  # the second try's read-back: held

    chrome.route(DDB_SERVICE, reads_late)
    tile = page.locator(f".nt[data-mark='{server['cole']}:hp']:visible").first
    take_damage(page, 3)
    row = None
    for _ in range(60):  # the second try, written by its check
        with engine.connect() as conn:
            row = conn.execute(text(newest), {"c": server["cole"]}).first()  # (none until the change is planned)
        if row and row[0] == 2 and row[2]:
            break
        page.wait_for_timeout(250)
    engine.dispose()
    chrome.unroute(DDB_SERVICE, reads_late)
    for r in reads:
        ddb_answer(r, held)
    # The second try said written while it was on its way (askdnd takes it from no other try, and from none settled),
    # its read-back still held. (The sheet's own read reaching askdnd may settle it meanwhile: D&D Beyond has it.)
    assert row and row[0] == 2 and row[2], row
    expect(tile).not_to_have_attribute("data-sync", re.compile(".*"), timeout=10000)


def test_try_again_in_the_panel_beside_the_sheet(chrome, server, browser_db):
    """Bridge Review, Nov 3 (Brett: should retries be part of the extension's window?): a change that didn't go through
    has Try again and Undo in the panel beside the sheet, not only in askdnd."""
    page, sheet, held, rules = cole_at_the_table(chrome, server, browser_db)
    before = held["removedHitPoints"]
    rules["keeps"] = False  # D&D Beyond drops it
    take_damage(page, 3)
    page.locator("#cards > .card", has_text="took 3").wait_for(timeout=5000)
    engine = create_engine(browser_db[0])
    with engine.connect() as conn:  # (it gives up after 3 tries, half a minute: given up here at once)
        page.wait_for_timeout(1500)
        conn.execute(text("UPDATE bridge_intents SET state = 'not_yet', error = 'D&D Beyond didn''t keep it (3 tries).' WHERE character_id = :c AND state <> 'live'"), {"c": server["cole"]})
        conn.execute(text("UPDATE bridge_batches SET state = 'stopped' WHERE character_id = :c AND state IN ('sending', 'ready')"), {"c": server["cole"]})
        conn.commit()
    engine.dispose()
    rules["keeps"] = True
    sheet.reload()  # (the panel is drawn again)
    sheet.wait_for_function("() => !!document.getElementById('askdnd-bridge')?.shadowRoot?.querySelector('[data-act=retry]')", timeout=15000)
    assert "didn't go through" in sheet.evaluate("() => document.getElementById('askdnd-bridge').shadowRoot.textContent")
    sheet.evaluate("() => document.getElementById('askdnd-bridge').shadowRoot.querySelector('[data-act=retry]').click()")
    for _ in range(40):
        if held["removedHitPoints"] == before + 3:
            break
        sheet.wait_for_timeout(500)
    assert held["removedHitPoints"] == before + 3


def test_a_vtt_opened_before_askdnd_is_heard_once_askdnd_connects(chromium, server, tmp_path, browser_db):
    """Extension 0.12.1 (found by the live test, Nov 4): after Chrome restarts, the extension can't reach askdnd until an
    askdnd page connects it. A VTT page opened first asked then whether askdnd follows its game, was told no, and its
    fight was never heard until the page was reloaded. It asks again when askdnd connects, and tells the fight it heard."""
    from tests.browser.test_vtt_listener import sync

    engine = create_engine(browser_db[0])
    with engine.connect() as conn:
        conn.execute(text("UPDATE campaigns SET ddb_campaign_id = '1', fight = NULL WHERE id = :c"), {"c": server["campaign"]})
        conn.commit()
    dm = with_extension(chromium.browser_type, server, tmp_path, "dm")
    try:
        askdnd = dm.pages[0]
        askdnd.wait_for_timeout(1500)
        worker = dm.service_workers[0] if dm.service_workers else dm.wait_for_event("serviceworker")
        askdnd.goto("about:blank")
        worker.evaluate("chrome.storage.session.clear()")  # (as after Chrome restarts: no askdnd connected yet)
        vtt = dm.new_page()
        vtt.goto("https://www.dndbeyond.com/games/1")
        vtt.evaluate("""m => {
            const ws = new WebSocket('wss://games.dndbeyond.com.invalid/test');
            ws.addEventListener('error', () => {});
            ws.dispatchEvent(new MessageEvent('message', {data: m}));
        }""", json.dumps(sync()))
        vtt.wait_for_timeout(1500)
        assert not vtt.evaluate("!!document.getElementById('askdnd-vtt')")  # (not followed: askdnd can't be reached)
        askdnd.goto(f"{server['base']}/characters/{server['cole']}/battle")  # (askdnd connects the extension)
        vtt.wait_for_function("!!document.getElementById('askdnd-vtt')", timeout=15000)
        fight = None
        for _ in range(30):
            with engine.connect() as conn:
                fight = conn.execute(text("SELECT fight FROM campaigns WHERE id = :c"), {"c": server["campaign"]}).scalar()
            if fight:
                break
            vtt.wait_for_timeout(500)
        assert fight and fight["round"] == 4 and [x["name"] for x in fight["order"]] == ["Vi", "Ogre"]
    finally:
        dm.close()
        with engine.connect() as conn:
            conn.execute(text("UPDATE campaigns SET ddb_campaign_id = NULL, fight = NULL WHERE id = :c"), {"c": server["campaign"]})
            conn.commit()
        engine.dispose()
