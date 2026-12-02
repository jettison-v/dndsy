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


def _back_at_table(url, cole):
    """Puts the character back at the table, so each test starts from the same seat whatever ran before it."""
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE campaign_characters SET left_on = NULL WHERE character_id = :c"), {"c": cole})
    engine.dispose()


def test_remove_asks_in_the_confirm_window_first(people, server, browser_db):
    _back_at_table(browser_db[0], server["cole"])
    dm = people("dm")
    page = dm.open("/c/main/manage/table")
    seat = page.locator("details.seat").filter(has=page.locator(f'form[action$="/characters/{server["cole"]}/remove"]'))
    seat.locator("summary").first.click()
    remove = page.locator(f'form[action$="/characters/{server["cole"]}/remove"] button')
    remove.click()
    win = page.locator("#confirm-win[open]")
    win.wait_for()
    assert win.locator("[data-confirm-words]").is_visible()  # (what will happen, under its question)
    # (each from its own marker, nothing cut out of words; Go ahead named for the button pressed)
    assert page.evaluate("""cole => { const f = document.querySelector(`form[action$="/characters/${cole}/remove"]`),
      w = document.getElementById('confirm-win'), t = s => w.querySelector(s).textContent.trim();
      return t('[data-confirm-title]') === f.dataset.confirm && t('[data-confirm-words]') === f.dataset.confirmWords
        && t('[data-confirm-yes]') === f.querySelector('button').textContent.trim(); }""", server["cole"])
    win.locator("[data-confirm-no]").click()
    page.locator("#confirm-win").wait_for(state="hidden")
    assert _at_table(browser_db[0], server["cole"]) == 1  # (Cancel: nothing happened)
    remove.click()
    win.wait_for()
    press(win.locator("[data-confirm-yes]"))
    assert _at_table(browser_db[0], server["cole"]) == 0  # (Go ahead: the same press, sent)
    assert not dm.errors, dm.errors


def test_with_no_confirm_window_nothing_is_sent_and_a_corner_card_says_so(people, server, browser_db):
    """The review of #613: a page without the confirm window sent nothing and said nothing; now a corner card says it
    couldn't ask first, and still nothing is sent."""
    _back_at_table(browser_db[0], server["cole"])  # (the test before may have removed the seat)
    dm = people("dm")
    page = dm.open("/c/main/manage/table")
    page.evaluate("document.getElementById('confirm-win').remove()")
    seat = page.locator("details.seat").filter(has=page.locator(f'form[action$="/characters/{server["cole"]}/remove"]'))
    seat.locator("summary").first.click()
    page.locator(f'form[action$="/characters/{server["cole"]}/remove"] button').click()
    page.locator('#cards > .card[role="alert"]').wait_for()
    assert _at_table(browser_db[0], server["cole"]) == 1  # (not sent)
    assert not dm.errors, dm.errors
