"""The confirm window (Workshop's design system, phase 4, Brett's pick 10A on docs/mockups/workshop-inventory/, Dec 1):
something you can't take back asks first in a small window saying exactly what will happen, never the browser's own
box (app.js "confirm first", _confirm_window.html). Cancel leaves everything as it was; Go ahead sends the same press."""

from sqlalchemy import create_engine, text

from tests.browser.pages import press


def _at_table(url, cole):
    engine = create_engine(url)
    with engine.connect() as conn:
        n = conn.execute(text("SELECT count(*) FROM campaign_characters WHERE character_id = :c AND left_on IS NULL"), {"c": cole}).scalar()
    engine.dispose()
    return n


def test_remove_asks_in_the_confirm_window_first(people, server, browser_db):
    dm = people("dm")
    page = dm.open("/c/main/manage/table")
    seat = page.locator("details.seat").filter(has=page.locator(f'form[action$="/characters/{server["cole"]}/remove"]'))
    seat.locator("summary").first.click()
    remove = page.locator(f'form[action$="/characters/{server["cole"]}/remove"] button')
    remove.click()
    win = page.locator("#confirm-win[open]")
    win.wait_for()
    assert win.locator("[data-confirm-words]").is_visible()  # (what will happen, under its question)
    win.locator("[data-confirm-no]").click()
    page.locator("#confirm-win").wait_for(state="hidden")
    assert _at_table(browser_db[0], server["cole"]) == 1  # (Cancel: nothing happened)
    remove.click()
    win.wait_for()
    press(win.locator("[data-confirm-yes]"))
    assert _at_table(browser_db[0], server["cole"]) == 0  # (Go ahead: the same press, sent)
    assert not dm.errors, dm.errors
