"""Pop-ups on Battle in real pages (app.js busyHere; a side chat's fixes, Brett, 2026-10-30): a change landing doesn't
close + Condition or a condition's pill while you're in it, and shows once you've closed it; Prone's icon lies down."""

from tests.browser.test_table import battle

ADD = "details.cond-add"
PRONE = 'details.cond-pill[data-cond="prone"]'


def change(person, name, how=""):
    """Start or end a condition as another screen would, without the page's own swaps in the way."""
    r = person.context.request.post(f"{person.server['base']}/characters/{person.server['cole']}/conditions{how}", form={"name": name})
    assert r.ok, r.status


def test_a_change_landing_leaves_an_open_pop_up_alone_and_shows_when_its_closed(people, server):
    mine, other = people("player", "player")
    page = battle(mine, server)
    try:
        page.locator(f"{ADD} > summary").click()
        change(other, "Prone")  # the change landing, from another screen
        page.wait_for_timeout(3000)  # (past the live message and a retry of the update it holds back)
        assert page.locator(f"{ADD}[open]").count() == 1 and page.locator(PRONE).count() == 0

        page.locator("h1").first.click()  # closed: the update it held back comes in
        page.locator(PRONE).wait_for(timeout=6000)
        assert page.locator(f"{ADD}[open]").count() == 0

        page.locator(f"{PRONE} > summary").click()  # the same for a condition's own pill
        change(other, "Poisoned")
        page.wait_for_timeout(3000)
        assert page.locator(f"{PRONE}[open]").count() == 1 and page.locator('details.cond-pill[data-cond="poisoned"]').count() == 0
        page.locator("h1").first.click()
        page.locator('details.cond-pill[data-cond="poisoned"]').wait_for(timeout=6000)
        assert mine.errors == [] and other.errors == []
    finally:
        change(other, "Prone", "/end")
        change(other, "Poisoned", "/end")


def test_an_open_pill_stays_open_when_the_page_shows_its_new_copy_at_once(people, server):
    """Nov 9 (the live test's Exhaustion step): your own change landing makes the page show its new copy at once, past
    the check for an open pop-up; the pill you had just opened stays open in it."""
    player = people("player")
    change(player, "Prone")
    page = battle(player, server)
    try:
        page.locator(f"{PRONE} > summary").click()
        swapped = page.evaluate("""s => new Promise(done => {
            document.querySelector(s).dataset.old = '1';
            document.addEventListener('askdnd:swapped', () => done(true), { once: true });
            document.body.dispatchEvent(new CustomEvent('characterChanged', { detail: {} }));
            setTimeout(() => done(false), 8000);
        })""", PRONE)
        assert swapped
        assert page.locator(f"{PRONE}:not([data-old])[open]").count() == 1  # (a new copy, open)
        assert player.errors == []
    finally:
        change(player, "Prone", "/end")


def test_prones_icon_lies_down_on_its_pill_and_badge_and_nothing_else_does(people, server):
    player = people("player")
    change(player, "Prone")
    change(player, "Poisoned")
    page = battle(player, server)

    def shows(where, transform):  # (the page may swap in its new copy meanwhile: asked until it settles)
        page.wait_for_function("([s, t]) => { const e = document.querySelector(s); return e && getComputedStyle(e).transform === t; }",
                               arg=[where, transform], timeout=5000)

    thirty = "matrix(0.866025, -0.5, 0.5, 0.866025, 0, 0)"  # -30 degrees
    shows(f"{PRONE} .cond-icon", thirty)
    shows('.cond-badge[data-cond="prone"] .cond-icon', thirty)
    shows('details.cond-pill[data-cond="poisoned"] .cond-icon', "none")
    shows('.cond-badge[data-cond="poisoned"] .cond-icon', "none")
    change(player, "Prone", "/end")
    change(player, "Poisoned", "/end")
    assert player.errors == []


def test_a_long_button_stays_inside_its_window(people, server):
    """Brett, 2026-10-30: a button with a long label ran out of the roll window; fixed for every window at once."""
    player = people("player")
    page = battle(player, server)
    page.click('[data-roll=save][data-label="Dex save"]:visible >> nth=0', modifiers=["Shift"])
    page.locator(".roll-win").wait_for()
    label = "Roll damage (1d8 force + 4 spellcasting ability modifier + 2d6 radiant from an extra long feature name)"
    spilled = page.evaluate("""label => ['.roll-win', '#cards'].map(where => {
        const box = document.querySelector(where), b = document.createElement('button');
        if (where === '#cards') { box.innerHTML = '<div class="card"></div>'; }
        const host = where === '#cards' ? box.firstChild : box;
        b.className = 'btn primary'; b.textContent = label; host.append(b);
        const out = b.getBoundingClientRect().right - host.getBoundingClientRect().right;
        b.remove();
        return out;
    })""", label)
    assert all(x <= 0 for x in spilled), spilled
    page.keyboard.press("Escape")
    page.locator('[data-tour="battle"] .head-add').first.click()  # the side panel
    page.locator(".peek.open .peek-body").wait_for()
    out = page.evaluate("""label => {
        const box = document.querySelector('.peek.open .peek-body'), b = document.createElement('button');
        b.className = 'btn primary'; b.textContent = label; box.append(b);
        return b.getBoundingClientRect().right - box.getBoundingClientRect().right;
    }""", label)
    assert out <= 0, out



def test_a_picture_opens_large_and_a_tap_closes_it(people, server):
    """Feedback 44 (Mark, Nov 7): tapping a picture shows it large over the page; a picture that is a button keeps
    opening what it opens."""
    player = people("player")
    page = battle(player, server)
    dot = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    page.evaluate("""src => {
      const a = document.createElement('img'); a.className = 'ws-pic'; a.id = 'pic-plain'; a.src = src; a.width = 40; a.height = 40;
      const b = document.createElement('button'); b.type = 'button'; b.id = 'pic-button';
      const c = document.createElement('img'); c.className = 'ws-pic'; c.src = src; c.width = 40; c.height = 40; b.append(c);
      document.querySelector('h1').after(a, b);
    }""", dot)
    page.click("#pic-plain")
    assert page.locator("dialog.pic-big[open] img").is_visible()
    page.mouse.click(5, 5)
    page.wait_for_function("!document.querySelector('dialog.pic-big')")
    page.click("#pic-button img")
    assert page.locator("dialog.pic-big").count() == 0
    assert player.errors == []


def test_on_a_phone_wild_shape_folds_to_a_line_that_opens_and_stays_open(people, server):
    """Feedback 29 (Brett, Nov 7): on a phone Wild Shape's forms (and the spell bar's pinned spells, and Resources) fold to
    one line that opens; the choice holds on that device."""
    player = people("player")
    player.page.set_viewport_size({"width": 390, "height": 844})
    page = battle(player, server)
    chip = page.locator(".ws-row > .ws-chip").first
    assert page.locator('[data-fold="ws"]').is_visible() and not chip.is_visible()
    page.click('[data-fold="ws"]')
    assert chip.is_visible() and page.get_attribute('[data-fold="ws"]', "aria-expanded") == "true"
    page.reload()
    assert page.locator(".ws-row > .ws-chip").first.is_visible()
    page.set_viewport_size({"width": 1280, "height": 900})
    assert not page.locator('[data-fold="ws"]').is_visible() and page.locator(".ws-row > .ws-chip").first.is_visible()
    assert player.errors == []


def test_a_copy_of_the_page_from_before_your_press_never_draws_over_it(people, server):
    """Issue 366 (Dec 17, the Mac Mini: Battle showed an ended condition again for two seconds, and once lost a new one):
    a change from elsewhere starts a fresh copy of the page; you press End before it lands; the copy, from before your
    End, mustn't put the pill back. It's asked for again: the badge after the name (outside Battle's body, which End's
    own answer redraws) goes only with that new copy."""
    mine, other = people("player", "player")
    page = battle(mine, server)
    poisoned, battle_url = 'details.cond-pill[data-cond="poisoned"]', f"**/characters/{server['cole']}/battle*"
    badge = '.char-name .cond-badge[data-cond="poisoned"]'
    held = []

    def hold(route):  # (the copy as the server draws it now, given to the page only later)
        if route.request.method == "GET" and route.request.headers.get("hx-request") and not held:
            held.append((route, route.fetch()))
        else:
            route.continue_()
    try:
        change(other, "Poisoned")
        page.locator(poisoned).wait_for(timeout=6000)
        page.locator(badge).wait_for(timeout=6000)
        page.route(battle_url, hold)
        with page.expect_request(lambda r: r.method == "GET" and "/battle" in r.url and r.headers.get("hx-request")):
            change(other, "Prone")  # (from elsewhere: the page asks for a fresh copy, held)
        page.locator(f"{poisoned} > summary").click()
        page.locator(f'{poisoned} button[hx-post$="/conditions/end"]').click()
        page.locator(poisoned).wait_for(state="detached", timeout=6000)
        page.evaluate("""s => { window.__back = false; new MutationObserver(() => { if (document.querySelector(s)) window.__back = true; })
            .observe(document.body, { childList: true, subtree: true }); }""", poisoned)  # (back for a moment is the miss)
        assert held and page.locator(badge).count() == 1  # (End's answer redrew Battle's body only)
        route, copy = held[0]
        route.fulfill(response=copy)  # (the copy from before End lands now)
        page.unroute(battle_url)
        page.locator(badge).wait_for(state="detached", timeout=6000)  # (asked for again: the new copy has it ended)
        assert not page.evaluate("window.__back") and page.locator(poisoned).count() == 0 and mine.errors == []
    finally:
        change(other, "Prone", "/end")
        change(other, "Poisoned", "/end")


def test_a_pop_up_and_a_menu_fit_a_phones_screen(people, server):
    """Brett's note (issue 313): + Condition ran past the edge of the phone. It opens as a sheet above the bottom bar, as
    Concentration's does; and a long menu from the menu bar ends above that bar too (issue 279)."""
    player = people("player")
    player.page.set_viewport_size({"width": 390, "height": 664})
    page = battle(player, server)
    page.locator(f"{ADD} > summary").click()
    box = page.locator(f"{ADD} > .cond-box").bounding_box()
    bar = page.locator(".bottom-nav").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] >= 0 and box["y"] + box["height"] <= bar["y"]
    page.locator(f"{ADD} .cond-box [type=submit]").last.scroll_into_view_if_needed()  # (the last effect reached by scrolling it)
    assert page.locator(f"{ADD} .cond-box [type=submit]").last.bounding_box()["y"] < bar["y"]
    page.keyboard.press("Escape")
    most = page.evaluate("() => [...document.querySelectorAll('.topbar .menu')].map(m => parseFloat(getComputedStyle(m).maxHeight))")
    top = page.locator(".topbar").bounding_box()
    assert most and all(top["y"] + top["height"] + m <= bar["y"] for m in most), (most, top, bar)
    assert player.errors == []
