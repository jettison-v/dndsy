"""The table without modes in real pages (Brett, 2026-10-30, docs/mockups/table-without-modes.html): a roll goes to the
table with nothing to turn on, Only me is remembered, a fight opens Table rolls once, and the roll window says whether a
roll reaches D&D Beyond's Game Log."""

import json
import re
import time

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import expect
from sqlalchemy import create_engine, text

from tests.browser.test_table import LOG, battle, newest, save

WINDOW = ".roll-card"
ONLY_ME = f'{WINDOW} [data-to="self"]'
SEES = f"{WINDOW} .rcard-vis"


def to(page, who: str):
    """Who sees the roll: the card's one line, Change, then the choice (it closes again)."""
    page.locator(f"{WINDOW} [data-vis-open]").click()
    page.locator(f'{WINDOW} [data-to="{who}"]').click()


def fight_starts(browser_db, server, fid):
    engine = create_engine(browser_db[0])
    order = [{"key": "t-e1", "name": "Enemy 1", "kind": "monster", "initiative": 15, "active": True, "hidden": False}]
    with engine.connect() as conn:
        conn.execute(text("UPDATE campaigns SET fight = CAST(:f AS JSONB), fight_at = now() WHERE id = :c"),
                     {"f": json.dumps({"id": fid, "round": 1, "turn": 1, "order": order}), "c": server["campaign"]})
        conn.execute(text("SELECT pg_notify('askdnd_table', :p)"), {"p": json.dumps({"c": server["campaign"], "m": json.dumps({"type": "game"})})})
        conn.commit()
    engine.dispose()


def fight_ends(browser_db, server):
    engine = create_engine(browser_db[0])
    with engine.connect() as conn:
        conn.execute(text("UPDATE campaigns SET fight = NULL, fight_at = NULL WHERE id = :c"), {"c": server["campaign"]})
        conn.commit()
    engine.dispose()


def test_a_roll_goes_to_the_table_with_nothing_to_turn_on(people, server):
    player, dm = people("player", "dm")
    dm.open("/c/main/")
    dm.live()
    dm.page.wait_for_selector(LOG, state="attached")
    page = battle(player, server)
    page.click(save("Dex"))
    expect(page.locator(SEES)).to_contain_text("The table sees this")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('#roll-log > li')?.textContent.includes('Dex save')")
    dm.page.wait_for_function("document.querySelector('#roll-log > li')?.textContent.includes('Dex save')", timeout=12000)
    assert "Dex save" in newest(page)
    assert player.errors == [] and dm.errors == []


def test_only_me_is_your_choice_and_stays_until_you_change_it(people, server):
    player = people("player")
    page = battle(player, server)
    page.click(save("Dex"))
    to(page, "self")
    expect(page.locator(SEES)).to_contain_text("Only you see this")
    page.keyboard.press("Escape")
    page = battle(player, server)  # another page, later
    page.click(save("Dex"))
    expect(page.locator(SEES)).to_contain_text("Only you see this")
    to(page, "table")
    page.keyboard.press("Escape")
    assert player.errors == []


def test_the_window_says_whether_a_roll_reaches_the_game_log(people, server):
    player = people("player")
    page = battle(player, server)
    player.live()
    # (the bridge answers the page's ping, as the extension does: unanswered, the page decides after 1.5 s that it isn't
    # in this browser and says so, which on a slow machine landed mid-test; issue 176)
    page.evaluate("window.postMessage({ askdndBridge: 'hello', version: 'test' }, location.origin)")
    page.wait_for_function("document.body.dataset.bridgeVersion === 'test'")
    note = page.locator(f"{WINDOW} [data-log-note]")

    def roll_with(**log):
        """What the bridge would have said on the Live pill, just before the roll window opens (set each time: the page
        may draw the pill afresh meanwhile, and a busy machine makes that likelier)."""
        page.keyboard.press("Escape")
        page.locator(WINDOW).wait_for(state="detached")
        page.evaluate("log => { const d = document.getElementById('live-pill').dataset; delete d.log; delete d.logUntil; Object.assign(d, log); }", log)
        page.click(save("Dex"))
        page.locator(WINDOW).wait_for()

    roll_with()
    expect(note).to_be_hidden()  # the Live pill has said nothing about the Game Log yet: nothing to say
    roll_with(log="sheet", sheet="https://www.dndbeyond.com/characters/75423618")
    expect(note).to_contain_text("your sheet isn't open")
    expect(note).to_have_class(re.compile("rw-log-warn"))  # said loudly, with the way to fix it (connection-drops, Nov 13)
    expect(note.locator("a")).to_have_attribute("href", "https://www.dndbeyond.com/characters/75423618")
    # The sheet connects while the card is open: its line follows at once (Brett, Nov 13), the card stays where it is
    # (where it is beside its button: a card follows its button when the page moves under it, by design; on GitHub's
    # machines the page shifted a few pixels as the connection changed, Nov 13, and the card rightly went with it)
    beside = lambda: page.locator(WINDOW).bounding_box()["y"] - page.locator(save("Dex")).bounding_box()["y"]
    where = f"""() => ({{ card: document.querySelector('{WINDOW}').getBoundingClientRect().top,
      cardH: document.querySelector('{WINDOW}').offsetHeight, scroll: scrollY,
      bar: document.querySelector('.topbar').offsetHeight, band: document.querySelector('.conn-band')?.offsetHeight,
      button: [...document.querySelectorAll('[data-roll=save][data-label="Dex save"]')].find(b => b.checkVisibility())?.getBoundingClientRect().top }})"""
    # (once it has settled: the card slides up 8px as it opens, roll-pop; measured mid-slide on GitHub's slower machines,
    # it seemed to move 3.75px when it only finished arriving, Nov 13)
    page.wait_for_function(f"document.querySelector('{WINDOW}').getAnimations().every(a => a.playState !== 'running')")
    before = page.evaluate(where)
    was = beside()
    page.evaluate("until => { Object.assign(document.getElementById('live-pill').dataset, { log: 'on', logUntil: until }); document.dispatchEvent(new Event('askdnd:pill')); }", str(time.time() + 60))
    expect(note).to_contain_text("Also goes to D&D Beyond's Game Log")
    expect(note).not_to_have_class(re.compile("rw-log-warn"))
    assert abs(beside() - was) < 2, f"before {before}, after {page.evaluate(where)}"  # (less than a pixel or two of rounding)
    to(page, "self")
    expect(note).to_be_hidden()  # it isn't going anywhere
    to(page, "table")
    roll_with(log="on", logUntil=str(time.time() + 60))
    expect(note).to_contain_text("Also goes to D&D Beyond's Game Log")
    roll_with(log="on", logUntil=str(time.time() - 1))  # not heard for a while
    expect(note).to_contain_text("your sheet isn't open")
    page.keyboard.press("Escape")
    assert player.errors == []


def test_a_fight_opens_table_rolls_once_and_then_it_stays_as_you_leave_it(people, server, browser_db):
    player = people("player")
    page = battle(player, server)
    player.live()
    is_open = "document.body.classList.contains('rolls-open')"
    page.evaluate("document.querySelector('.rs-toggle').click()")
    page.wait_for_function(f"!({is_open})")
    try:
        fight_starts(browser_db, server, "one")
        page.wait_for_function(is_open, timeout=6000)
        page.evaluate("document.querySelector('.rs-toggle').click()")
        page.wait_for_function(f"!({is_open})")
        fight_starts(browser_db, server, "one")  # the next turn of the same fight
        page.wait_for_timeout(2500)
        assert not page.evaluate(is_open)
        fight_starts(browser_db, server, "two")  # another fight
        page.wait_for_function(is_open, timeout=6000)
    finally:
        fight_ends(browser_db, server)
    assert player.errors == []


def test_rolls_made_while_you_were_away_dont_replay_when_you_come_back(people, server):
    """Brett, 2026-10-30: back from the VTT to askdnd, five or six rolls played in a row."""
    player, dm = people("player", "dm")
    watching = dm.open("/c/main/party")
    dm.live()
    watching.wait_for_selector(LOG, state="attached")
    watching.evaluate("document.querySelector('.rs-toggle').click()")  # Table rolls closed
    watching.wait_for_function("document.body.classList.contains('rolls-closed')")
    cards = watching.locator("#cards > .card")
    watching.evaluate("""() => {
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => window.__seen });
        window.__seen = 'hidden';
        document.dispatchEvent(new Event('visibilitychange'));
    }""")  # the DM goes to the VTT
    page = battle(player, server)
    for ability in ("Dex", "Con", "Wis"):
        page.click(save(ability), modifiers=["Shift"])
        page.wait_for_function(f"document.querySelector('#roll-log > li')?.textContent.includes('{ability} save')")
        page.keyboard.press("Escape")
    watching.wait_for_timeout(1000)
    assert cards.count() == 0
    watching.evaluate("window.__seen = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")  # back
    card = watching.locator("#cards > .card", has_text="while you were away")
    card.wait_for(timeout=5000)
    assert "3 rolls" in card.inner_text() and cards.count() == 1
    card.locator(".card-act").click()
    watching.wait_for_function("document.body.classList.contains('rolls-open')")
    assert "Wis save" in newest(watching)



def test_back_at_askdnd_the_newest_roll_you_missed_is_thrown_once(people, server):
    """Mark's note, Brett's yes Dec 23 (issue 424): of the rolls made while you were in another tab, or another window,
    only the newest is thrown when you come back; with nothing missed, nothing is."""
    player, dm = people("player", "dm")
    dm.context.add_init_script("""localStorage.setItem('askdnd.rollsAnim', 'on');
        window.__throws = [];
        new MutationObserver(() => { const w = document.querySelector('.dice-throw.on.others'), t = w ? w.dataset.of : '';
            if (t !== window.__throws.at(-1)) window.__throws.push(t); })
          .observe(document, { subtree: true, childList: true, attributes: true, characterData: true });""")
    watching = dm.open("/c/main/party")
    dm.live()
    watching.wait_for_selector(LOG, state="attached")
    watching.evaluate("""() => { window.__seen = 'visible';
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => window.__seen }); }""")
    page = battle(player, server)

    def roll(ability):
        """A save rolled by the player: its id."""
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/rolls")) as sent:
            page.click(save(ability), modifiers=["Shift"])
        rolled = str(sent.value.json()["roll"]["id"])
        page.wait_for_selector(f'#roll-log > li[data-id="{rolled}"]', state="attached")
        page.keyboard.press("Escape")
        return rolled

    def thrown():
        return [t for t in watching.evaluate("window.__throws") if t]

    def comes(rolled):
        watching.wait_for_function("id => window.__throws.includes(id)", arg=rolled, timeout=15000)
        watching.wait_for_selector(".dice-throw.on", state="hidden", timeout=15000)

    watching.evaluate("window.__seen = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))")
    missed = [roll(ability) for ability in ("Dex", "Con", "Wis")]
    assert thrown() == []
    watching.evaluate("window.__seen = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
    comes(missed[-1])
    assert thrown() == missed[-1:]

    watching.evaluate("window.dispatchEvent(new Event('blur'))")  # another window in front: still thrown as it's made
    behind = roll("Dex")
    comes(behind)
    watching.evaluate("window.__throws = []; window.dispatchEvent(new Event('focus'))")
    comes(behind)
    watching.evaluate("window.__throws = []; window.dispatchEvent(new Event('blur')); window.dispatchEvent(new Event('focus'))")
    watching.wait_for_timeout(1500)
    assert thrown() == []

    watching.evaluate("window.dispatchEvent(new Event('blur'))")  # back while its dice are in the air: never a second time
    flying = roll("Con")
    comes(flying)
    watching.evaluate("id => { window.__throws = []; window.askdndThrowing.throwing(id); window.dispatchEvent(new Event('focus')); }", flying)
    watching.wait_for_timeout(1500)
    assert thrown() == []


def test_back_at_askdnd_the_replay_skips_a_dm_only_roll_and_never_delays_your_own(people, server):
    """The review of issue 424: with a DM-only roll the newest, nothing was thrown; and a player clicking back in from Zoom
    on a roll button waited for the other's dice before their own."""
    player, other = people("player", "other")
    player.context.add_init_script("localStorage.setItem('askdnd.rollsAnim', 'on');")
    page = battle(player, server)
    page.evaluate("""() => { window.__seen = 'visible'; window.__throws = [];
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => window.__seen });
        new MutationObserver(() => { const w = document.querySelector('.dice-throw.on.others'), t = w ? w.dataset.of : '';
            if (t && t !== window.__throws.at(-1)) window.__throws.push(t); })
          .observe(document, { subtree: true, childList: true, attributes: true }); }""")

    def roll(who_sees="table"):
        """The other player rolls a d20 of their own: its id, once it's in this page's Table rolls."""
        r = other.context.request.post(f"{server['base']}/rolls", form={"kind": "dice", "dmg": "1d20", "to": who_sees})
        rolled = str(r.json()["roll"]["id"])
        page.wait_for_selector(f'#roll-log > li[data-id="{rolled}"]', state="attached")
        return rolled

    def comes(rolled):
        """Its dice are thrown, and gone again. (The dice play in real time and end once they lie still, which a busy
        machine draws slowly: how long isn't what's tested.)"""
        page.wait_for_function("id => window.__throws.includes(id)", arg=rolled, timeout=15000)
        try:
            page.wait_for_selector(".dice-throw.on", state="hidden", timeout=60000)
        except PlaywrightTimeout as e:
            raise PlaywrightTimeout("the dice never left: " + page.evaluate("""() => JSON.stringify([...(window.askdndDice || new Map()).values()]
                .map(b => ({ state: b.animstate, frames: b.iteration, steps: b.steps, dice: b.diceList.map(d => d.body.sleepState) })))""")) from e

    # (Table rolls loaded first: a roll already in its first load happened before you were here, so it's never replayed)
    page.wait_for_function("!window.askdndRolls.wanted()", timeout=10000)
    page.evaluate("window.__seen = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))")
    seen, unseen = roll(), roll("dm")
    assert page.locator(f'#roll-log > li.hidden-roll[data-id="{unseen}"]').count() == 1
    page.evaluate("window.__seen = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
    comes(seen)
    assert page.evaluate("window.__throws") == [seen]

    page.evaluate("window.dispatchEvent(new Event('blur'))")
    behind = roll()
    comes(behind)
    page.locator(save("Dex")).evaluate("b => { window.__throws = []; window.dispatchEvent(new Event('focus')); b.click(); }")
    page.locator(WINDOW).wait_for()
    page.keyboard.press("Escape")  # (even with the card closed again, the press dropped the replay)
    page.wait_for_timeout(1500)
    assert page.evaluate("window.__throws") == []


def test_a_rolls_number_waits_for_its_own_throw(people):
    """Behind other people's rolls, or thrown a second time, a roll's number showed before its dice landed: its 9
    seconds ran from the roll, not from its throw (issue 465)."""
    page = people("player").open("/c/main/party")
    page.clock.install()

    def clock(did, wait):
        page.evaluate("did => window.askdndThrowing[did]('7')", did)
        page.clock.run_for(wait)

    waits = lambda: page.evaluate("window.askdndLanding.has('7')")
    clock("throwing", 10000)  # (waiting its turn)
    assert waits()
    clock("started", 8000)
    assert waits()
    clock("landed", 0)
    assert not waits()
    clock("throwing", 0)  # (thrown again: the first throw's clock has nothing to do with it)
    clock("started", 8000)
    assert waits()
    page.clock.run_for(2000)  # (and it always shows in the end)
    assert not waits()
    clock("throwing", 15000)
    assert not waits()


@pytest.mark.parametrize("tray", [False, True], ids=["full-screen", "tray"])
def test_a_newest_roll_whose_turn_came_too_late_is_thrown_when_youre_back(people, server, tray):
    """Back in askdnd while the newest roll still waited behind another's dice, it was skipped as in the air; its turn
    then came too late, so it was never thrown (issue 465)."""
    player, other = people("player", "other")
    player.context.add_init_script("localStorage.setItem('askdnd.rollsAnim', 'on');"
                                   f"document.addEventListener('DOMContentLoaded', () => {{ const d = JSON.parse(document.body.dataset.dice || '{{}}'); d.tray = {str(tray).lower()}; document.body.dataset.dice = JSON.stringify(d); }});")
    page = battle(player, server)
    page.wait_for_function("!window.askdndRolls.wanted()", timeout=10000)

    def roll():
        rolled = str(other.context.request.post(f"{server['base']}/rolls", form={"kind": "dice", "dmg": "1d20", "to": "table"}).json()["roll"]["id"])
        page.wait_for_selector(f'#roll-log > li[data-id="{rolled}"]', state="attached")
        return rolled

    page.evaluate("""() => { window.__started = []; const real = window.askdndThrowing.started;
        window.askdndThrowing.started = id => { window.__started.push(String(id)); real(id); }; }""")
    first = roll()
    page.wait_for_function("id => window.__started.includes(id)", arg=first, timeout=15000)
    page.evaluate("""() => { const real = Date.now; let late = 0; Date.now = () => real() + late; window.__late = () => { late = 60000; };
        window.dispatchEvent(new Event('blur')); }""")
    waiting = roll()
    assert page.evaluate("id => window.askdndThrowing.waits(id)", waiting)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(900)  # (the replay's own moment: it finds the roll still waiting)
    assert waiting not in page.evaluate("window.__started")
    page.evaluate("id => { window.askdndThrowing.landed(id); window.__late(); }", waiting)  # (its number showed meanwhile, as after 14 seconds)
    page.wait_for_function("id => window.__started.includes(id)", arg=waiting, timeout=60000)
    page.wait_for_function("id => !window.askdndLanding.has(id)", arg=waiting, timeout=60000)
    assert page.evaluate("window.__started").count(waiting) == 1


def test_an_attacks_landing_says_nothing_of_its_damage_still_to_come(people):
    """An attack and its damage are one roll: the attack landing showed the damage before its dice were thrown (issue 497)."""
    page = people("player").open("/c/main/party")
    did = lambda what, nth: page.evaluate("([did, nth]) => window.askdndThrowing[did]('7', nth)", [what, nth])
    waits = lambda: page.evaluate("[window.askdndLanding.has('7'), window.askdndThrowing.waits('7'), window.askdndThrowing.flew('7')]")
    attack = page.evaluate("window.askdndThrowing.throwing('7')")
    did("started", attack)
    assert waits() == [True, False, True]
    damage = page.evaluate("window.askdndThrowing.throwing('7')")
    did("landed", attack)
    assert waits() == [True, True, False]  # (still to be thrown: coming back mustn't throw it as well)
    did("started", damage)
    did("landed", damage)
    assert waits() == [False, False, True]


@pytest.mark.parametrize("late", [False, True], ids=["in time", "the damage too late"])
def test_back_at_askdnd_an_attack_and_its_damage_are_each_thrown_once(people, server, late):
    """Coming back while an attack was in the air with its damage waiting threw the damage twice; and coming back while
    both waited behind another roll, with the damage's own turn too late, never threw it (issue 497)."""
    player, other = people("player", "other")
    player.context.add_init_script("localStorage.setItem('askdnd.rollsAnim', 'on');")
    page = battle(player, server)
    page.wait_for_function("!window.askdndRolls.wanted()", timeout=10000)
    page.evaluate("""() => { window.__started = []; const real = window.askdndThrowing.started;
        window.askdndThrowing.started = (id, nth) => { window.__started.push(String(id)); real(id, nth); };
        const now = Date.now; let on = 0; Date.now = () => now() + on; window.__late = () => { on = 60000; }; }""")

    def roll(**form):
        got = other.context.request.post(f"{server['base']}/rolls", form={"to": "table", **form}).json()
        assert "roll" in got, got
        return str(got["roll"]["id"]), got["roll"]

    def started(rolled, times=1):
        page.wait_for_function("([id, n]) => window.__started.filter(x => x === id).length >= n", arg=[rolled, times], timeout=60000)

    def back():
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.wait_for_timeout(900)  # (the replay's own moment)

    if late:
        started(roll(kind="dice", dmg="1d20")[0])
    for _ in range(9):
        attack, got = roll(kind="attack", character=server["trah"], label="Club", mod="+30", dmg="1d8+3")
        if got["nat"] != 1:  # (a natural 1 has no damage)
            break
    if not late:
        started(attack)
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    roll(parent=attack, action="damage")
    page.wait_for_selector(f'#roll-log > li[data-id="{attack}"] .roll-dmg-line', state="attached")
    page.wait_for_function("id => window.askdndThrowing.waits(id)", arg=attack)
    back()
    if late:
        started(attack)
        page.evaluate("window.__late()")
    started(attack, 2)
    page.wait_for_function("id => !window.askdndLanding.has(id) && !document.querySelector('.dice-throw.on')", arg=attack, timeout=60000)
    page.wait_for_timeout(1500)
    page.wait_for_function("!document.querySelector('.dice-throw.on')", timeout=60000)
    assert page.evaluate("window.__started").count(attack) == 2, page.evaluate("window.__started")


def test_a_roll_whose_row_comes_with_something_added_since_is_thrown_once(people, server):
    """On a slow connection the row for a roll came once a save had been added: newer than the dice already thrown, it
    was thrown again (the independent review of #685)."""
    player, other = people("player", "other")
    player.context.add_init_script("localStorage.setItem('askdnd.rollsAnim', 'on');")
    page = battle(player, server)
    page.wait_for_function("!window.askdndRolls.wanted()", timeout=10000)
    page.evaluate("""() => { window.__started = []; const real = window.askdndThrowing.started;
        window.askdndThrowing.started = (id, nth) => { window.__started.push(String(id)); real(id, nth); }; }""")

    def newer(route):
        got = route.fetch()
        route.fulfill(response=got, body=re.sub(r'data-seq="(\d+)"', lambda m: f'data-seq="{int(m[1]) + 1}"', got.text()))
    page.route("**/rolls?since=*", newer)
    rolled = str(other.context.request.post(f"{server['base']}/rolls", form={"kind": "dice", "dmg": "1d20", "to": "table"}).json()["roll"]["id"])
    page.wait_for_selector(f'#roll-log > li[data-id="{rolled}"]', state="attached")
    page.wait_for_function("id => window.__started.includes(id) && !window.askdndLanding.has(id)", arg=rolled, timeout=60000)
    page.wait_for_timeout(1500)
    page.wait_for_function("!document.querySelector('.dice-throw.on')", timeout=60000)
    assert page.evaluate("window.__started").count(rolled) == 1


def test_a_save_added_to_a_hit_leaves_the_numbers_shown(people, server):
    """Stunning Strike's save has no dice: after the damage landed, the roller's own numbers hid again until the clock ran
    out, 14 seconds (issue 496)."""
    player = people("player")
    player.context.add_init_script("localStorage.setItem('askdnd.rollsAnim', 'on');")
    page = battle(player, server)
    unarmed, card = '[data-plan][data-label="Unarmed Strike"]:visible >> nth=0', page.locator(WINDOW)
    saves = []

    def save_kept(route):
        """The server's answer for a save, which only a character with such a feature gets (tests/test_table_rolls.py)."""
        if 'name="action"\r\n\r\nsave' not in (route.request.post_data or "") and "action=save" not in (route.request.post_data or ""):
            return route.continue_()
        saves.append(1)
        return route.fulfill(json=last[0])
    last = [None]
    page.on("response", lambda r: last.__setitem__(0, r.json()) if r.url.endswith("/rolls") and r.request.method == "POST" and not saves else None)
    page.route("**/rolls", save_kept)
    page.locator(unarmed).evaluate("""b => { const p = JSON.parse(b.dataset.plan);
        p.riders = [{name: 'Stunning Strike', when: 'hit', says: 'Con save', on: 'feature', act: {kind: 'save', save: 'Con', dc: 14}}]; b.dataset.plan = JSON.stringify(p); }""")
    for _ in range(6):  # (a natural 1 has no damage: roll again)
        page.locator(unarmed).click()
        if card.locator('[data-choice="damage"]').count():
            card.locator('[data-choice="damage"]').click()
        card.locator("[data-roll-hit]").click()
        card.locator("[data-roll-dmg], [data-missed], [data-done]").first.wait_for(timeout=15000)
        if card.locator("[data-ride]").count():
            break
        page.keyboard.press("Escape")
    card.locator("[data-ride]").first.click()
    card.locator("[data-roll-dmg]").click()
    for _ in range(100):
        if saves:
            break
        page.wait_for_timeout(200)
    page.wait_for_timeout(500)
    assert saves and page.evaluate("[...window.askdndLanding]") == []


@pytest.mark.parametrize("tray", [False, True], ids=["full-screen", "tray"])
def test_dice_that_took_long_to_land_still_leave_the_screen(people, server, tray):
    """GitHub, Dec 27: someone else's dice that lay still later than 6 seconds after they were asked for (a slow computer)
    never left the screen. Those 6 seconds are for a throw still waiting for its turn, never for one in the air."""
    player, other = people("player", "other")
    player.context.add_init_script("localStorage.setItem('askdnd.rollsAnim', 'on');")
    page = battle(player, server)
    player.live()
    page.wait_for_function("!window.askdndRolls.wanted()", timeout=10000)
    if tray:
        page.evaluate("""() => document.body.dispatchEvent(new CustomEvent('diceChanged',
            { detail: { set: 'white', material: 'glass', by_type: true, tray: true } }))""")
    up = ".dice-tray.up" if tray else ".dice-throw.on.others"
    page.evaluate("""up => { const real = Date.now; let ahead = 0; Date.now = () => real.call(Date) + ahead;
        new MutationObserver(() => { if (document.querySelector(up)) ahead = 60000; })
          .observe(document, { subtree: true, childList: true, attributes: true }); }""", up)
    other.context.request.post(f"{server['base']}/rolls", form={"kind": "dice", "dmg": "1d20", "to": "table"})
    page.wait_for_selector(up, timeout=15000)
    page.wait_for_selector(up, state="hidden" if not tray else "detached", timeout=45000)


def _throws_ready(people, server, dice="on"):
    """A player's Battle with dice on, Table rolls loaded, and a way for another player to roll a d20 to the table (its id),
    or anything else (the whole roll)."""
    player, other = people("player", "other")
    player.context.add_init_script(f"localStorage.setItem('askdnd.rollsAnim', '{dice}');")
    page = battle(player, server)
    player.live()
    page.wait_for_function("!window.askdndRolls.wanted()", timeout=10000)

    def roll(**more):
        whole = "kind" in more or "parent" in more
        form = {"to": "table", **({"character": str(server["trah"])} if whole else {"kind": "dice", "dmg": "1d20"}), **more}
        made = other.context.request.post(f"{server['base']}/rolls", form=form).json()["roll"]
        return made if whole else str(made["id"])
    return player, page, roll


# (a key pressed in the same moment the dice are seen in the air: on a slow machine they could land in between)
ESC_IN_THE_AIR = """() => { const flying = [...(window.askdndDice || new Map()).values()].some(b => b.animstate === 'throw' && b.running && b.iteration);
    if (flying) document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); return flying; }"""


# (the dice stay in the air until the test lets them land, so nothing depends on how fast the machine is)
HOLD_IN_THE_AIR = """() => { window.__held = true; window.__inAir = false;
    const box = Object.getPrototypeOf([...window.askdndDice.values()][0]), real = box.throwFinished;  // (every box: a dramatic roll builds its own)
    box.throwFinished = function (...a) { if (this.animstate !== 'throw' || !window.__held) return real.apply(this, a);
            if (this.iteration > 5) window.__inAir = true; return false; }; }"""  # (never in its "simulate" pass: that loops until finished)


def _plain_throw(page, roll):
    """An ordinary roll of theirs is thrown, and gone again."""
    rolled = roll()
    page.wait_for_selector(f'.dice-throw.on.others[data-of="{rolled}"]:not(.drama)', timeout=15000)
    page.wait_for_selector(".dice-throw.on", state="hidden", timeout=60000)


def test_dice_still_fly_after_a_dramatic_roll_was_skipped_in_the_air(people, server):
    """The review of issue 468 (issue 469): Esc on a dramatic roll in the air left every later throw waiting until a reload."""
    _, page, roll = _throws_ready(people, server)
    roll(dramatic="1")
    page.wait_for_selector(".dice-throw.on.drama", timeout=15000)
    page.wait_for_function(ESC_IN_THE_AIR, timeout=15000)
    page.wait_for_selector(".dice-throw.landed", timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_selector(".dice-throw.on", state="hidden", timeout=5000)
    _plain_throw(page, roll)


def test_a_key_while_a_dramatic_roll_waits_leaves_the_dice_in_the_air_alone(people, server):
    """The review of issue 469: a dramatic roll waiting behind someone's dice could be skipped already, which cut theirs short."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)  # (the library is loaded)
    page.evaluate(HOLD_IN_THE_AIR)
    first = roll()
    page.wait_for_selector(f'.dice-throw.on.others[data-of="{first}"]', timeout=15000)
    page.wait_for_function("window.__inAir", timeout=15000)
    page.evaluate("""() => { window.__cards = []; new MutationObserver(() => { const w = document.querySelector('.dice-throw.on.landed');
        const c = w && (w.classList.contains('drama') ? 'drama' : 'plain'); if (c && c !== window.__cards.at(-1)) window.__cards.push(c); })
        .observe(document.querySelector('.dice-throw'), { attributes: true }); }""")
    drama = roll(dramatic="1")
    page.wait_for_selector(f'#roll-log > li[data-id="{drama}"]', state="attached")
    page.wait_for_timeout(100)  # (its throw is in the queue)
    page.keyboard.press("Escape")
    page.evaluate("() => { window.__held = false; }")
    page.wait_for_function("window.__cards.includes('drama')", timeout=60000)
    assert page.evaluate("window.__cards") == ["plain", "drama"]


def test_a_result_is_seen_before_the_next_throw_and_typing_never_skips_a_dramatic_roll(people, server):
    """The nightly review (issues 474 and 476): with another roll waiting, a result was gone the instant it landed; and a
    letter typed as a dramatic roll started skipped it."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)
    page.evaluate(HOLD_IN_THE_AIR)
    first = roll(dramatic="1")
    page.wait_for_function("window.__inAir", timeout=15000)
    page.evaluate("""() => { window.__up = 0; const w = document.querySelector('.dice-throw'); let since = 0;
        new MutationObserver(() => { const on = w.matches('.on.landed.drama'); if (on && !since) since = performance.now();
            if (!on && since && !window.__up) window.__up = performance.now() - since; }).observe(w, { attributes: true }); }""")
    page.keyboard.press("a")
    assert page.locator(".dice-throw.on.drama:not(.landed)").count() == 1, "typing skipped it"
    page.evaluate("() => { const at = Date.now(); Date.now = () => at; }")  # (how long the first takes to land never drops the second)
    second = roll()
    for sent in (first, second):
        page.wait_for_selector(f'#roll-log > li[data-id="{sent}"]', state="attached")
    page.evaluate("() => { window.__held = false; }")
    page.wait_for_function("window.__up", timeout=60000)
    assert page.evaluate("window.__up") > 1000
    page.wait_for_selector(f'.dice-throw.on.others[data-of="{second}"]:not(.drama)', timeout=15000)


def test_dice_stuck_in_the_air_show_their_result_and_the_next_still_fly(people, server):
    """The review of issue 469: an error inside the library's own animation says nothing to the page; after 30 seconds
    (here 5) the throw ends without it."""
    player, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)
    player.allow("planned")
    page.evaluate("""() => { const later = window.__later = window.setTimeout; window.setTimeout = (f, ms, ...a) => later(f, ms === 30000 ? 5000 : ms, ...a);
        const b = [...window.askdndDice.values()][0], real = b.throwFinished; window.__failed = 0;
        b.throwFinished = function (...a) { if (this.animstate !== 'throw' || this.iteration < 5) return real.apply(this, a); b.throwFinished = real; window.__failed++; throw new Error('planned'); }; }""")
    roll()
    page.wait_for_function("window.__failed === 1", timeout=15000)
    page.wait_for_selector(".dice-throw.on.landed", timeout=15000)
    page.wait_for_selector(".dice-throw.on", state="hidden", timeout=15000)
    page.evaluate("() => { window.setTimeout = window.__later; }")
    _plain_throw(page, roll)


def test_dice_that_fail_to_start_leave_the_screen_and_the_next_still_fly(people, server):
    """Issue 469: an error in the dice library as it throws left the layer up, with nothing to press to clear it."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)  # (the library is loaded)
    page.evaluate("""() => { const b = [...window.askdndDice.values()][0], real = b.roll; window.__failed = 0;
        b.roll = function () { b.roll = real; window.__failed++; return Promise.reject(new Error('planned')); }; }""")
    roll()
    page.wait_for_function("window.__failed === 1", timeout=15000)
    page.wait_for_selector(".dice-throw.on", state="hidden", timeout=5000)
    _plain_throw(page, roll)


def test_a_roll_made_while_table_rolls_first_loads_is_there_once_it_has(people, server):
    """GitHub, Dec 24: news of a roll was dropped while the first load was on its way, so its row came with the page's
    next look, up to 30 seconds later while the live connection is up."""
    player, other = people("player", "other")
    held = []
    player.context.route("**/rolls?since=-1*", lambda r: held.append((r, r.fetch())))  # (answered as it was then, but not yet)
    page = battle(player, server)
    player.live()
    until = time.time() + 10
    while not held and time.time() < until:
        page.wait_for_timeout(50)
    made = other.context.request.post(f"{server['base']}/rolls", form={"kind": "dice", "dmg": "1d20", "to": "table"}).json()["roll"]["id"]
    page.wait_for_timeout(1000)  # (its news has come)
    player.context.unroute("**/rolls?since=-1*")
    for route, answer in held:
        route.fulfill(response=answer)
    page.wait_for_selector(f'#roll-log > li[data-id="{made}"]', state="attached", timeout=4000)


def test_others_rolls_are_full_screen_unless_you_chose_the_dice_tray(people, server):
    """Brett, 2026-11-03: someone else's roll is thrown across the whole screen with who rolled; the dice tray (Labs,
    each person's own in Your dice) puts it in the bottom-left corner instead."""
    player, dm = people("player", "dm")
    dm.context.add_init_script("localStorage.setItem('askdnd.rollsAnim', 'on')")  # (after Person's own, which turns dice off)
    watching = dm.open("/c/main/party")
    dm.live()
    page = player.open(f"/characters/{server['cole']}/battle")
    dex = '[data-roll=save][data-label="Dex save"]:visible >> nth=0'
    page.wait_for_selector(dex)
    page.click(dex, modifiers=["Shift"])
    watching.wait_for_selector(".dice-throw.others", timeout=15000)
    assert "Dex save" in watching.locator(".dice-throw .dt-who").inner_text()
    assert watching.locator(".dice-tray.up").count() == 0
    watching.evaluate("""async () => {
        const f = new FormData(); f.append('set', 'bronze'); f.append('material', 'glass'); f.append('tray', '1');
        await fetch('/dice', {method: 'POST', body: f});
    }""")  # Your dice › Dice tray
    watching.reload()
    dm.live()
    watching.wait_for_function("JSON.parse(document.body.dataset.dice).tray === true")
    page.keyboard.press("Escape")
    page.click(dex, modifiers=["Shift"])
    watching.wait_for_selector(".dice-tray.up", timeout=15000)
    assert "Dex save" in watching.locator(".dice-tray").inner_text()
    box = watching.locator(".dice-tray").bounding_box()  # grows with the window, twice as wide as tall (feedback 7)
    assert box["width"] >= 300 and abs(box["height"] - box["width"] / 2) < 2
    assert player.errors == [] and dm.errors == []


def test_others_see_only_whats_new_of_a_roll_thrown(people, server):
    """The nightly review of Dec 30: an attack with flat damage threw nothing on anyone else's page (issue 506), and a die
    added to a roll threw the whole roll again (issue 507). A flat number added has no dice: a card says the new total."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)  # (the library is loaded)
    _dice_thrown(page)

    def thrown(n):
        page.wait_for_function("n => window.__dice.length >= n", arg=n, timeout=15000)
        page.wait_for_selector(".dice-throw.on.landed", timeout=60000)
        said = page.eval_on_selector(".dice-throw .dt-card .ds-total", "b => +b.textContent")  # (a number, not words)
        page.wait_for_selector(".dice-throw.on", state="hidden", timeout=60000)
        assert page.evaluate("window.__dice.length") == n
        return page.evaluate("window.__dice.at(-1)"), said

    def as_thrown(sides, made):  # (a critical hit's damage is two dice)
        return f"{len(made['dice'])}d{sides}@{','.join(map(str, made['dice']))}"

    for n in range(1, 21):
        flat = roll(kind="attack", label="Unarmed Strike", mod="5", dmg="4")
        assert thrown(n) == (as_thrown(20, flat["main"]), flat["total"])
        if flat["nat"] != 1:  # (a natural 1 has no damage: roll again)
            break
    assert flat["damage"]["total"] == 4 and flat["damage"]["dice"] == []
    blessed = roll(parent=str(flat["id"]), action="bonus", die="4", label="Bless")
    assert thrown(n + 1) == (as_thrown(4, blessed["bonus"]), blessed["total"])
    dagger = roll(kind="attack", label="Dagger", mod="5", dmg="1d4+3")
    assert thrown(n + 2) == (as_thrown(20, dagger["main"]), dagger["total"])
    added = roll(parent=str(dagger["id"]), action="bonus", extra="Other:+2", label="Other")
    page.wait_for_function("n => [...document.querySelectorAll('#cards > .card.k-roll .card-tx b')].some(b => b.textContent === n)", arg=str(added["total"]))
    if dagger["nat"] == 1:
        return  # (a natural 1 has no damage to roll)
    hit = roll(parent=str(dagger["id"]), action="damage")
    assert thrown(n + 3) == (as_thrown(4, hit["damage"]), hit["damage"]["total"])


def test_an_attack_with_flat_damage_says_its_roll_with_the_dice_off(people, server):
    """Its card said the 4 damage on everyone else's page, not what was rolled to hit (issue 506)."""
    _, page, roll = _throws_ready(people, server, dice="off")
    flat = roll(kind="attack", label="Unarmed Strike", mod="15", dmg="4")
    total = page.locator("#cards > .card.k-roll .card-tx b").nth(1)  # (after who rolled)
    total.wait_for()
    assert total.evaluate("b => +b.textContent") == flat["total"]


def test_a_flat_number_added_waits_for_the_dice(people, server):
    """Added while the d20 still waited its turn, a +2 showed the total before the dice landed (the reviews of #687)."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)  # (the library is loaded)
    cards = "n => [...document.querySelectorAll('#cards > .card.k-roll .card-tx b')].some(b => b.textContent === n)"
    dagger = roll(kind="attack", label="Dagger", mod="5", dmg="1d4+3")
    page.evaluate("id => window.askdndThrowing.throwing(id)", str(dagger["id"]))  # (still to be thrown again: its turn is to come)
    added = roll(parent=str(dagger["id"]), action="bonus", extra="Other:+2", label="Other")
    row = f'#roll-log > li[data-id="{dagger["id"]}"][data-seq="{added["seq"]}"]'
    page.wait_for_selector(row, state="attached")
    assert page.evaluate("sel => document.querySelector(sel).classList.contains('landing')", row)
    assert not page.evaluate(cards, str(added["total"]))
    page.evaluate("id => window.askdndThrowing.landed(id)", str(dagger["id"]))
    page.wait_for_function(cards, arg=str(added["total"]))


def _dice_thrown(page):
    """Keeps what each throw's dice were, "1d20@7", in window.__dice."""
    page.evaluate("""() => { window.__dice = []; const box = Object.getPrototypeOf([...window.askdndDice.values()][0]), real = box.roll;
        box.roll = function (n) { window.__dice.push(n); return real.call(this, n); }; }""")


@pytest.mark.parametrize("added", [{"extra": "Other:+2"}, {"die": "4"}], ids=["a flat number", "a die"])
def test_a_roll_you_missed_is_thrown_whole_though_something_was_added(people, server, added):
    """Back at askdnd, a missed d20 with +2 added threw nothing, and with Bless only the d4 (the reviews of #687)."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)  # (the library is loaded)
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    missed = roll(kind="attack", label="Dagger", mod="5", dmg="1d4+3")
    page.wait_for_selector(f'.dice-throw.on.landed[data-of="{missed["id"]}"]', timeout=60000)
    more = roll(parent=str(missed["id"]), action="bonus", label="Other", **added)
    page.wait_for_selector(f'#roll-log > li[data-id="{missed["id"]}"][data-seq="{more["seq"]}"]', state="attached")
    page.wait_for_function("id => !window.askdndLanding.has(id) && !document.querySelector('.dice-throw.on')", arg=str(missed["id"]), timeout=60000)
    _dice_thrown(page)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_selector(f'.dice-throw.on.landed[data-of="{missed["id"]}"]', timeout=60000)
    assert page.evaluate("window.__dice") == [f"1d20@{missed['main']['dice'][0]}"]
    assert page.eval_on_selector(".dice-throw .dt-card .ds-total", "b => +b.textContent") == more["total"]


def test_a_roll_first_seen_with_a_die_added_is_thrown_whole(people, server):
    """Its row came late, the die added already, and its dice hadn't started from the live message (no live connection): only
    the d4 was thrown (the independent review of #687)."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)  # (the library is loaded)
    _dice_thrown(page)
    held, holding = [], [True]
    page.route("**/rolls?since=*", lambda route: held.append(route) if holding[0] else route.continue_())
    page.evaluate("localStorage.setItem('askdnd.rollsAnim', 'off')")  # (so nothing starts from the live message)
    attack = roll(kind="attack", label="Dagger", mod="5", dmg="1d4+3")
    blessed = roll(parent=str(attack["id"]), action="bonus", die="4", label="Bless")
    page.wait_for_timeout(1500)
    page.evaluate("localStorage.setItem('askdnd.rollsAnim', 'on')")
    holding[0] = False
    assert held
    for route in held:
        route.continue_()
    page.wait_for_selector(f'.dice-throw.on.landed[data-of="{attack["id"]}"]', timeout=60000)
    assert page.evaluate("window.__dice") == [f"1d20@{attack['main']['dice'][0]}"]
    assert page.eval_on_selector(".dice-throw .dt-card .ds-total", "b => +b.textContent") == blessed["total"]


def test_flat_damage_rolled_while_the_d20_is_in_the_air_is_said_as_damage_though_you_came_back(people, server):
    """Its card waits for the d20; coming back to askdnd meanwhile made it say the roll to hit (the recheck of #687)."""
    _, page, roll = _throws_ready(people, server)
    _plain_throw(page, roll)  # (the library is loaded)
    page.evaluate(HOLD_IN_THE_AIR)
    for _ in range(9):
        bite = roll(kind="attack", label="Bite", mod="30", dmg_part="1 piercing")
        if bite["nat"] != 1:  # (a natural 1 has no damage)
            break
    page.wait_for_function("window.__inAir", timeout=15000)
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    hit = roll(parent=str(bite["id"]), action="damage")
    page.wait_for_selector(f'#roll-log > li[data-seq="{hit["seq"]}"]', state="attached")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(1000)  # (the replay's own moment)
    page.evaluate("window.__held = false")
    said = page.locator("#cards > .card.k-roll .card-tx b").nth(1)  # (after who rolled)
    said.wait_for(timeout=30000)
    assert said.evaluate("b => +b.textContent") == hit["damage"]["total"] == 1
