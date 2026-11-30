"""The Live pill and window on a phone (issue 8, Brett: "The widget on mobile should let the player know that the sheet
needs to be opened on desktop or somewhere that can run the chrome extension"): below 900px the window says where your
sheet connects instead of asking a phone to open it."""

import json

from sqlalchemy import create_engine, text

SERVER_ENV = {"DDB_BRIDGE": "1"}  # (as askdnd.ai runs: a sheet connects only where the bridge may run)


def test_on_a_phone_the_live_window_says_where_your_sheet_connects(people, server, browser_db):
    """Issue 8: below 900px the Live window opens with where your sheet connects (Chrome on a computer, with the
    bridge) instead of asking a phone to open it; on a laptop that line stays hidden."""
    engine = create_engine(browser_db[0])
    with engine.begin() as conn:  # (the campaign syncs with D&D Beyond: your sheet has something to connect)
        conn.execute(text("UPDATE campaigns SET vtt_pieces = CAST(:p AS json)"), {"p": json.dumps(["sync"])})
    engine.dispose()
    player = people("player")
    for width, shown in ((375, True), (1280, False)):
        player.page.set_viewport_size({"width": width, "height": 812})
        page = player.open("/c/main/party")
        page.locator("#live-pill").click()
        line = page.locator('#live-menu [data-live-say="phone"]')
        line.wait_for(state="attached")
        assert line.evaluate("el => el.checkVisibility()") is shown, f"the phone's line at {width}px"
    assert not player.errors, player.errors


def test_a_long_list_of_sheets_scrolls_inside_the_live_window(people, server, browser_db):
    """Issue 264 (Brett: "The dropdown extends past the bottom of the screen."): with more sheets than fit, the Live
    window stops at the window's bottom and its list scrolls inside it."""
    engine = create_engine(browser_db[0])
    with engine.begin() as conn:
        conn.execute(text("UPDATE campaigns SET vtt_pieces = CAST(:p AS json)"), {"p": json.dumps(["sync"])})
    engine.dispose()
    dm = people("dm")
    dm.page.set_viewport_size({"width": 1280, "height": 360})  # (a short window: the list can't fit)
    page = dm.open("/c/main/party")
    page.locator("#live-pill").click()
    menu = page.locator("#live-menu")
    page.locator("#live-menu .live-list").wait_for()
    got = menu.evaluate("m => { const r = m.getBoundingClientRect(); return {bottom: r.bottom, h: innerHeight, scrolls: m.scrollHeight > m.clientHeight, y: getComputedStyle(m).overflowY}; }")
    assert got["bottom"] <= got["h"] and got["y"] == "auto", got  # (never past the window's bottom)
    assert not dm.errors, dm.errors


def test_every_menu_bar_door_stops_at_the_windows_bottom_and_scrolls(people, server, browser_db):
    """Issue 272 (Brett: "There is still no scroll bar and scrolling the page does not work either", on Party's menu
    after issue 264 fixed only the Live window): in a short window every door's menu ends above the window's bottom,
    and one longer than that scrolls inside itself."""
    from tests.browser.pages import open_door

    admin = people("admin")
    admin.page.set_viewport_size({"width": 1280, "height": 360})  # (a short window: the longer menus can't fit)
    page = admin.open("/c/main/party")
    tall = []
    doors = [d for d in ("campaign", "party", "manage", "account") if page.locator(f'[data-door="{d}"]').count()]
    assert {"party", "manage", "account"} <= set(doors), doors
    for door in doors:
        menu = open_door(page, door)
        got = menu.evaluate("m => { const r = m.getBoundingClientRect(); return {bottom: r.bottom, h: innerHeight, more: m.scrollHeight > m.clientHeight, y: getComputedStyle(m).overflowY}; }")
        assert got["bottom"] <= got["h"] and got["y"] == "auto", (door, got)
        tall += [door] if got["more"] else []
        page.keyboard.press("Escape")
    assert tall, "no door's menu was longer than the short window: the test no longer tries a scroll"
    assert not admin.errors, admin.errors
