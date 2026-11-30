"""Backstage on a phone (Roadmap item 49, Brett's picks on docs/mockups/workshop-phone/, scope v1, Nov 27): an admin's
Backstage pages on a phone have Workshop's own bottom bar (For you, Development, the Roadmap, Feedback) in place of the
table's, and no Table rolls or Live pill; a laptop and the table's own pages are as they were."""

SERVER_ENV = {"VAPID_PUBLIC_KEY": "BPub" + "x" * 83, "VAPID_PRIVATE_KEY": "priv" + "y" * 39}  # (pushes on: step 6's box shows)
SHOWN = "el => !!el && el.checkVisibility()"


def _shown(page, selector: str) -> bool:
    return page.evaluate(f"(s) => {{ const el = document.querySelector(s); return ({SHOWN})(el); }}", selector)


def test_an_admins_backstage_on_a_phone_has_workshops_bar_and_no_table_rolls(people, server):
    admin = people("admin")
    admin.page.set_viewport_size({"width": 375, "height": 800})
    page = admin.open("/manage/for-you")
    assert _shown(page, ".backstage-nav") and not _shown(page, ".bottom-nav:not(.backstage-nav)")
    items = page.evaluate("[...document.querySelectorAll('.backstage-nav [data-item]')].map(a => a.dataset.item)")
    assert items == ["for-you", "work", "roadmap", "feedback", "more"]  # (More: Help, Sign out, the way back to play)
    assert page.evaluate("document.querySelector('.backstage-nav [data-item=\"for-you\"]').classList.contains('active')")
    assert not _shown(page, "#table-rolls") and not _shown(page, ".bar-end > .live")
    assert page.evaluate("parseFloat(getComputedStyle(document.body).paddingBottom) < 100")  # (no room kept for Table rolls)
    page.locator('.backstage-nav [data-item="more"]').click()
    assert _shown(page, "#more-menu")
    page.keyboard.press("Escape")
    page.locator('.backstage-nav [data-item="work"]').click()
    page.wait_for_url("**/manage/work**")
    assert _shown(page, ".backstage-nav")
    # The table's own pages keep the table's bar and Table rolls
    page = admin.open(f"/characters/{server['cole']}/battle")
    assert not _shown(page, ".backstage-nav") and _shown(page, ".bottom-nav") and _shown(page, "#table-rolls")
    # A laptop is as it was
    admin.page.set_viewport_size({"width": 1280, "height": 800})
    page = admin.open("/manage/for-you")
    assert not _shown(page, ".backstage-nav")
    assert not admin.errors, admin.errors


def test_the_dms_backstage_on_a_phone_drops_table_rolls_and_keeps_the_tables_bar(people, server):
    """Workshop is the admins'; the DM's Backstage keeps the table's bar (to get back to play), without Table rolls."""
    dm = people("dm")
    dm.page.set_viewport_size({"width": 375, "height": 800})
    page = dm.open("/c/main/manage/table")
    assert not _shown(page, ".backstage-nav") and _shown(page, ".bottom-nav") and not _shown(page, "#table-rolls")
    assert not dm.errors, dm.errors


def test_a_backstage_table_is_a_card_per_row_on_a_phone(people, server):
    """Step 2 (tables as cards, from the one table piece): on a phone each row is a card, its title the first line and
    each other cell named by its column; nothing scrolls sideways. On a laptop it's a table as before."""
    admin = people("admin")
    admin.page.set_viewport_size({"width": 375, "height": 800})
    page = admin.open("/manage/work?tab=scheduled")
    row = page.locator('.tbx .dtable tbody tr:not(.dt-group):not(.ls-grouphead)').first
    row.wait_for()
    assert row.evaluate("tr => getComputedStyle(tr).display") == "flex"
    labels = row.evaluate("tr => [...tr.querySelectorAll('td[data-label]:not(.dt-title)')].map(td => td.dataset.label)")
    assert labels, "a card's cells say their column"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    admin.page.set_viewport_size({"width": 1280, "height": 800})
    page = admin.open("/manage/work?tab=scheduled")
    assert page.locator('.tbx .dtable tbody tr').first.evaluate("tr => getComputedStyle(tr).display") == "table-row"
    assert not admin.errors, admin.errors


def test_a_question_is_answered_in_its_card_on_a_phone(people, server, browser_db):
    """Step 3 (For you as cards, Brett's pick N2): on a phone a question's choices are buttons in its card, Claude's pick
    marked; one press answers it. On a laptop the card is as before and opens the question's window."""
    import json

    from sqlalchemy import create_engine, text

    engine = create_engine(browser_db[0])
    with engine.begin() as conn:
        qid = conn.execute(text("INSERT INTO fft_questions (about, about_id, text, choices, mine, workspace_id) VALUES "
                                "('area', NULL, 'Which lane for the menus?', CAST(:c AS jsonb), 0, 1) RETURNING id"),
                           {"c": json.dumps([{"label": "Look", "detail": "Merges when green"}, {"label": "Careful", "detail": "Waits for your try"}])}).scalar()
    try:
        admin = people("admin")
        admin.page.set_viewport_size({"width": 1280, "height": 800})
        page = admin.open("/manage/for-you")
        assert not page.locator(f'tr[data-row="q{qid}"] [data-answer-in-place]').is_visible()
        admin.page.set_viewport_size({"width": 375, "height": 800})
        page = admin.open("/manage/for-you")
        card = page.locator(f'tr[data-row="q{qid}"]')
        assert card.locator('[data-choice="0"]').is_visible() and card.locator('[data-choice="0"] .note').count() == 1  # (Claude's pick, as the item window says it: issue 251)
        card.locator('[data-choice="1"]').click()
        page.wait_for_function(f"!document.querySelector('tr[data-row=\"q{qid}\"]')")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT answer_choice FROM fft_questions WHERE id = :q"), {"q": qid}).scalar() == 1
        assert not admin.errors, admin.errors
    finally:
        engine.dispose()


def test_a_check_on_a_phone_walks_one_step_at_a_time(people, server, browser_db):
    """Step 4 (Brett's pick on docs/mockups/workshop-phone/): on a phone the round's card spans the screen and shows the
    step you're on (the first not ticked), Step N of M, Next step and Back, a big ✓ Passed across it and Something's
    wrong… and Can't try… side by side; See the page folds it. The last step stays on show (Next stops there), and Back
    goes to the step before the one you're on whatever was ticked elsewhere (the review of #575). On a laptop the card
    lists every step, as before."""
    from sqlalchemy import create_engine, text

    from tests.browser.test_fft_round import _checks

    cid, = _checks(browser_db[0], "/help")
    try:
        _walk_one_step_at_a_time(people, cid)
    finally:  # (no check or round left for the next test)
        engine = create_engine(browser_db[0])
        with engine.begin() as conn:
            conn.execute(text("UPDATE fft_rounds SET ended_at = now() WHERE ended_at IS NULL"))
            conn.execute(text("DELETE FROM fft_checks WHERE id = :c"), {"c": cid})
        engine.dispose()


def _walk_one_step_at_a_time(people, cid):
    admin = people("admin")
    admin.page.set_viewport_size({"width": 375, "height": 800})
    page = admin.open(f"/manage/for-you?open=c{cid}")
    page.locator(f'#peek [data-item-panel="c{cid}"]').wait_for()
    page.locator('#peek [data-do="try-it"]').click()
    page.wait_for_url("**/help**")
    card = page.locator(f'[data-check-card="{cid}"]')
    card.wait_for()
    steps, at = card.locator(".walk > li"), lambda: card.get_attribute("data-step")
    assert steps.nth(0).is_visible() and not steps.nth(1).is_visible() and at() == "1"
    box = card.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 375  # (it spans the screen, inside it)
    card.locator("[data-cc-next]").click()
    assert not steps.nth(0).is_visible() and steps.nth(1).is_visible() and at() == "2"
    assert card.locator("[data-cc-next]").is_disabled()  # (the last: Next stops there, the step stays on show)
    card.locator("[data-cc-back]").click()
    assert steps.nth(0).is_visible() and at() == "1" and card.locator("[data-cc-back]").is_disabled()
    card.locator('.walk [data-tick="1"]').evaluate("t => { t.checked = true; t.dispatchEvent(new Event('change', {bubbles: true})); }")
    assert steps.nth(0).is_visible() and at() == "1"  # (a later step ticked elsewhere: still on the first not ticked)
    passed, wrong, cant = (card.locator(f'[data-do="{k}"]').bounding_box() for k in ("passed", "wrong", "cant"))
    assert passed["width"] > wrong["width"] * 1.8 and abs(wrong["y"] - cant["y"]) < 2  # (big Passed; the other two side by side)
    assert card.locator('[data-do="cant"]').evaluate("b => getComputedStyle(b).borderTopStyle") == "solid"
    assert not card.locator(".fft-keys").is_visible()  # (no keyboard on a phone)
    card.locator(".cc-see").click()
    assert card.locator(".cc-pill").is_visible() and not card.locator(".cc-body").is_visible()  # (folded: the page in view)
    card.locator(".cc-pill").click()
    admin.page.set_viewport_size({"width": 1280, "height": 800})
    assert steps.nth(0).is_visible() and steps.nth(1).is_visible() and not card.locator("[data-cc-stepper]").is_visible()


def test_development_on_a_phone_is_a_glance(people, server):
    """Step 5 (Brett's pick N4): on a phone Development's Board tab is a glance, Now, Waits on you and Live today, with no
    intro, tabs or Board; a laptop has its tabs and Board and no glance."""
    admin = people("admin")
    admin.page.set_viewport_size({"width": 375, "height": 800})
    page = admin.open("/manage/work")
    for group in ("now", "yours", "live"):
        assert _shown(page, f'[data-glance-group="{group}"]')
    assert not _shown(page, ".tabbar") and not _shown(page, "[data-board]") and not _shown(page, "main .subtitle")
    assert page.evaluate("document.scrollingElement.scrollWidth") <= 375
    admin.page.set_viewport_size({"width": 1280, "height": 800})
    page = admin.open("/manage/work")
    assert not _shown(page, "[data-glance]") and _shown(page, ".tabbar") and _shown(page, "[data-board]")
    assert not admin.errors, admin.errors


def test_for_you_on_a_phone_offers_pushes_once_askdnd_is_on_its_home_screen(people, server, monkeypatch):
    """Step 6 (Brett's pick N3): on a phone (a touch screen), For you's pushes box says to add askdnd to the Home Screen
    first, from a browser tab; a laptop has no box. (Turning pushes on needs the real iPhone: tests/test_fft_push.py
    covers askdnd's side, and the nightly iPhone check the phone's.)"""
    admin = people("admin")
    page = admin.page
    page = admin.open("/manage/for-you")
    assert page.locator("[data-push]").count() == 1  # (the keys set: SERVER_ENV)
    assert not _shown(page, "[data-push]")  # (a laptop: no box)
    page.set_viewport_size({"width": 375, "height": 800})
    cdp = page.context.new_cdp_session(page)
    cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
    page = admin.open("/manage/for-you")
    page.wait_for_function("document.querySelector('[data-push]').dataset.state === 'home'")
    assert _shown(page, '[data-push] [data-push-say="home"]') and not _shown(page, "[data-push-on]")
    assert not admin.errors, admin.errors


def test_dm_tools_is_backstage_on_a_phone_and_a_tables_search_fills_its_row(people, server):
    """Step 7: DM Tools (/dm, and its item builder) is a Backstage page though its address isn't /manage: on a phone no
    Table rolls cover it, the DM's More says where they are, an admin has Workshop's bar; and every table's search fills
    its row on a phone, its own or one passed in (the review of #580)."""
    dm = people("dm")
    dm.page.set_viewport_size({"width": 375, "height": 800})
    for path in ("/c/main/dm", "/c/main/dm/items/new"):
        page = dm.open(path)
        assert page.evaluate("document.body.hasAttribute('data-backstage')") and not _shown(page, "#table-rolls"), path
        assert page.evaluate("document.querySelector('.bottom-nav [data-menu=\"more-menu\"]').classList.contains('active')"), path
    admin = people("admin")
    admin.page.set_viewport_size({"width": 375, "height": 800})
    page = admin.open("/c/main/dm")
    assert _shown(page, ".backstage-nav")
    for path in ("/c/main/dm", "/manage/accounts"):
        page = admin.open(path)
        widths = page.evaluate("[...document.querySelectorAll('.tbx-head .ls-search, .tbx-head .tbx-search')].filter(e => e.checkVisibility())"
                               ".map(e => e.getBoundingClientRect().width)")
        assert widths and all(w > 375 * 0.8 for w in widths), (path, widths)  # (each its row, not 13rem)
    assert not dm.errors and not admin.errors, (dm.errors, admin.errors)
