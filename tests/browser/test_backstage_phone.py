"""Backstage on a phone (Roadmap item 49, Brett's picks on docs/mockups/workshop-phone/, scope v1, Nov 27): an admin's
Backstage pages on a phone have Workshop's own bottom bar (For you, Development, the Roadmap, Feedback: each the same page
in Workshop Vibes since Dec 3) in place of the table's, and no Table rolls or Live pill; a laptop and the table's own
pages are as they were."""

SHOWN = "el => !!el && el.checkVisibility()"


def _shown(page, selector: str) -> bool:
    return page.evaluate(f"(s) => {{ const el = document.querySelector(s); return ({SHOWN})(el); }}", selector)


def test_an_admins_backstage_on_a_phone_has_workshops_bar_and_no_table_rolls(people, server):
    admin = people("admin")
    admin.page.set_viewport_size({"width": 375, "height": 800})
    page = admin.open("/manage/accounts")
    assert _shown(page, ".backstage-nav") and not _shown(page, ".bottom-nav:not(.backstage-nav)")
    items = page.evaluate("[...document.querySelectorAll('.backstage-nav [data-item]')].map(a => a.dataset.item)")
    assert items == ["for-you", "work", "roadmap", "feedback", "more"]  # (More: Help, Sign out, the way back to play)
    assert page.evaluate("document.querySelector('.backstage-nav [data-item=\"work\"]').getAttribute('href')") == "/manage/work"  # (it forwards)
    assert not _shown(page, "#table-rolls") and not _shown(page, ".bar-end > .live")
    assert page.evaluate("parseFloat(getComputedStyle(document.body).paddingBottom) < 100")  # (no room kept for Table rolls)
    page.locator('.backstage-nav [data-item="more"]').click()
    assert _shown(page, "#more-menu")
    page.keyboard.press("Escape")
    # The table's own pages keep the table's bar and Table rolls
    page = admin.open(f"/characters/{server['cole']}/battle")
    assert not _shown(page, ".backstage-nav") and _shown(page, ".bottom-nav") and _shown(page, "#table-rolls")
    # A laptop is as it was
    admin.page.set_viewport_size({"width": 1280, "height": 800})
    page = admin.open("/manage/accounts")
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
    page = admin.open("/manage/documents")
    row = page.locator('.tbx .dtable tbody tr:not(.dt-group):not(.ls-grouphead):not([hidden])').first
    row.wait_for()
    assert row.evaluate("tr => getComputedStyle(tr).display") == "flex"
    labels = row.evaluate("tr => [...tr.querySelectorAll('td[data-label]:not(.dt-title)')].map(td => td.dataset.label)")
    assert labels, "a card's cells say their column"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    admin.page.set_viewport_size({"width": 1280, "height": 800})
    page = admin.open("/manage/documents")
    assert page.locator('.tbx .dtable tbody tr:not([hidden])').first.evaluate("tr => getComputedStyle(tr).display") == "table-row"
    assert not admin.errors, admin.errors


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
        widths = page.evaluate("[...document.querySelectorAll('.tbx-head .ls-search')].filter(e => e.checkVisibility())"
                               ".map(e => e.getBoundingClientRect().width)")
        assert widths and all(w > 375 * 0.8 for w in widths), (path, widths)  # (each its row, not 13rem)
    assert not dm.errors and not admin.errors, (dm.errors, admin.errors)
