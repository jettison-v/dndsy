"""Backstage on a phone (Roadmap item 49, Brett's picks on docs/mockups/workshop-phone/, scope v1, Nov 27): an admin's
Backstage pages on a phone have their own bottom bar in place of the table's (since Dec 4 one Workshop Vibes link, where
askdnd knows its address, and More), and no Table rolls or Live pill; a laptop and the table's own pages are as they
were."""

import pytest

SHOWN = "el => !!el && el.checkVisibility()"


def _shown(page, selector: str) -> bool:
    return page.evaluate(f"(s) => {{ const el = document.querySelector(s); return ({SHOWN})(el); }}", selector)


def test_an_admins_backstage_on_a_phone_has_workshops_bar_and_no_table_rolls(people, server):
    admin = people("admin")
    admin.page.set_viewport_size({"width": 375, "height": 800})
    page = admin.open("/manage/accounts")
    assert _shown(page, ".backstage-nav") and not _shown(page, ".bottom-nav:not(.backstage-nav)")
    items = page.evaluate("[...document.querySelectorAll('.backstage-nav [data-item]')].map(a => a.dataset.item)")
    assert items == ["more"]  # (More: Help, Sign out, the way back to play; the Workshop Vibes link only where askdnd knows its address: tests/test_manage.py)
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


@pytest.mark.parametrize("width", [744, 768])
def test_a_backstage_table_fits_an_ipad_held_upright(people, server, width):
    """The weekly phone sweep, Dec 28: every Backstage table asked for 760px in a frame of 710 to 734, so its last column
    (a cost, a row's buttons) was cut at the edge. The layout check can't say: a table that scrolls in its frame is fine
    to it. The Roadmap's kind (many fixed columns, 1000px) still scrolls."""
    admin = people("admin")
    admin.page.set_viewport_size({"width": width, "height": 1000})
    seen = 0
    for path in ("/manage/campaigns", "/manage/accounts", "/manage/documents", "/manage/backups", "/manage/features", "/c/main/manage/house-rules"):
        page = admin.open(path)
        frames = page.evaluate("""() => [...document.querySelectorAll('.table-scroll')].filter(e => e.checkVisibility() && !e.querySelector('.dt-wide'))
            .map(e => [e.closest('[data-table]')?.dataset.table, e.scrollWidth, e.clientWidth])""")
        seen += len(frames)
        assert not [f for f in frames if f[1] > f[2] + 1], (path, frames)
    assert seen >= 3, "the pages still have tables"
    assert not admin.errors, admin.errors


@pytest.mark.parametrize("width", [375, 768, 1280])
def test_a_small_window_is_the_screens_width_until_a_laptop(people, server, width):
    """The weekly phone sweep, Dec 28: a short form's window kept its laptop width on a phone and a tablet, against the
    left edge with a strip of the page beside it. A sheet fills the width up to 900px; a laptop's is 560px as before."""
    admin = people("admin")
    admin.page.set_viewport_size({"width": width, "height": 812})
    page = admin.open("/manage/campaigns")
    page.locator('main [data-modal-url="/manage/campaigns/new"]').click()
    page.wait_for_selector('.peek.open [data-window-size="small"]')
    window, room = page.evaluate("[document.querySelector('.peek.open').offsetWidth, document.querySelector('.peek-backdrop').offsetWidth]")
    assert window == (560 if width > 900 else room)  # (as wide as the dimmed page behind it: less than the screen where the browser keeps a scrollbar's room, Linux)
    assert not admin.errors, admin.errors
