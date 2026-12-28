"""The action widgets (roadmap 8, docs/plans/2026-11-05-action-widgets.md): what an action costs, spent where it's
used, with Undo. First, a row's own cost spent as its roll is made (Brett, Nov 13: Flurry of Blows showed its Focus
Point and didn't spend it)."""

import json
import os

from sqlalchemy import create_engine, text

from tests.browser.pages import search
from tests.browser.test_roll_card import _pieces
from tests.browser.test_table import battle

SERVER_ENV = {"DDB_BRIDGE": "1"}  # (askdnd spends on D&D Beyond only where the bridge may run: on askdnd.ai, not by default)



def test_a_rows_own_cost_is_spent_as_it_is_rolled_with_undo(people, server, browser_db):
    """The action widgets (roadmap 8; Brett, Nov 13: Flurry of Blows showed its Focus Point and didn't spend it): the
    card says what the roll spends, a pill on while there's enough left; once the roll is made it goes to D&D Beyond as
    Use one does (app/resources.py), and the corner card's Undo gives it back. Unpressed, nothing is spent."""
    was = _pieces(browser_db, server, ["sync"])
    engine = create_engine(browser_db[0])

    def heard():  # (Cole's own sheet open in Chrome: askdnd can reach it)
        with engine.begin() as conn:
            conn.execute(text("UPDATE characters SET sheet_heard_at = now(), sheet_seen_at = now() WHERE id = :c"), {"c": server["cole"]})

    def spent() -> list:
        with engine.begin() as conn:
            return [r[0] for r in conn.execute(text("SELECT data FROM bridge_intents WHERE character_id = :c AND kind = 'use' ORDER BY id"), {"c": server["cole"]})]

    def flurry(page):
        search(page, "flurry of blows")  # (the first match, Flurry of Blows' own roll)
        card = page.locator(".roll-card")
        card.locator("[data-pays]").first.wait_for()
        return card

    def states():
        with engine.connect() as conn:
            return [r[0] for r in conn.execute(text("SELECT state FROM bridge_intents WHERE character_id = :c ORDER BY id"), {"c": server["cole"]})]

    def to_hit(card):  # (Damage first where the card asks which Unarmed Strike)
        card.locator('[data-choice="damage"], [data-roll-hit]').first.wait_for()
        if card.locator('[data-choice="damage"]').count():
            card.locator('[data-choice="damage"]').click()
        card.locator("[data-roll-hit]").click()

    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM bridge_intents WHERE character_id = :c"), {"c": server["cole"]})
        player = people("player")
        for _ in range(20):  # (the server keeps a campaign's switches for a few seconds)
            heard()
            page = battle(player, server)
            if page.locator("main[data-spends='play']").count():
                break
            page.wait_for_timeout(500)
        card = flurry(page)
        pay = card.locator("[data-pay]").first
        assert pay.get_attribute("aria-pressed") == "true"
        to_hit(card)
        undo = page.locator("#cards > .card .card-act").first  # (the spend's corner card: its Undo)
        undo.wait_for()
        focus = [d for d in spent() if d.get("delta") == 1]
        assert len(focus) == 1 and focus[0]["field"].startswith("uses:")
        undo.click()
        for _ in range(20):  # (not sent yet: dropped, with nothing to give back, issue 486)
            if states() == ["dismissed"]:
                break
            page.wait_for_timeout(250)
        assert states() == ["dismissed"] and [d["delta"] for d in spent()] == [1]
        if card.count():  # (pressing Undo, outside the card, may have closed it)
            card.locator("[data-done], [data-missed]").first.click()

        heard()  # (unpressed: the roll is made and nothing is spent)
        n = len(spent())
        card = flurry(page)
        card.locator("[data-pay]").first.click()
        assert card.locator("[data-pay]").first.get_attribute("aria-pressed") == "false"
        to_hit(card)
        card.locator("[data-roll-dmg], [data-missed]").first.wait_for()
        page.wait_for_timeout(500)
        assert len(spent()) == n and player.errors == []
    finally:
        _pieces(browser_db, server, was)
        engine.dispose()


def test_the_use_window_spends_a_cost_with_no_roll(people, server, browser_db):
    """Brett chose A on the Use Window mockup (Nov 13): Patient Defense has no roll, so its row (and Search) has Use;
    its window says the cost and what's left as a pill (unpressed: the point is a choice), and Use with the pill pressed
    spends the Focus Point with Undo on the corner card."""
    was = _pieces(browser_db, server, ["sync"])
    engine = create_engine(browser_db[0])
    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM bridge_intents WHERE character_id = :c"), {"c": server["cole"]})
        player = people("player")
        for _ in range(20):  # (the server keeps a campaign's switches for a few seconds)
            with engine.begin() as conn:
                conn.execute(text("UPDATE characters SET sheet_heard_at = now(), sheet_seen_at = now() WHERE id = :c"), {"c": server["cole"]})
            page = battle(player, server)
            if page.locator("main[data-spends='play']").count():
                break
            page.wait_for_timeout(500)
        search(page, "patient defense")
        go = page.locator(".roll-win [data-use-go]")
        go.wait_for()
        if os.environ.get("SHOT_OUT"):  # (a picture for a look by eye, never in git)
            page.locator(".roll-win").screenshot(path=os.environ["SHOT_OUT"])
        page.locator(".roll-win [data-pay-pill]").click()  # (Patient Defense's point is a choice: pressed to spend it)
        go.click()
        page.locator("#cards > .card .card-act").first.wait_for()
        with engine.begin() as conn:
            sent = [r[0] for r in conn.execute(text("SELECT data FROM bridge_intents WHERE character_id = :c AND kind = 'use' ORDER BY id"), {"c": server["cole"]})]
        assert [d["delta"] for d in sent] == [1] and player.errors == []
    finally:
        _pieces(browser_db, server, was)
        engine.dispose()


def test_healing_for_you_is_a_card_that_stays_until_you_apply_it(people, server, browser_db):
    """Brett's pick A on Healing and Costs (Nov 14): healing another character gave Cole waits on Cole's player's pages
    as a green corner card that doesn't fade (other cards don't push it out), and Apply heals Cole on D&D Beyond
    through the hit points window's own route; then it's gone."""
    was = _pieces(browser_db, server, ["sync"])
    engine = create_engine(browser_db[0])
    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM bridge_intents WHERE character_id = :c"), {"c": server["cole"]})
            healer = conn.execute(text("SELECT id FROM characters WHERE id <> :c ORDER BY id LIMIT 1"), {"c": server["cole"]}).scalar()
            conn.execute(text("""INSERT INTO table_rolls (campaign_id, character_id, label, kind, mode, visibility, damage, spec, extras, who,
                                 dice, kept, modifier, total, formula, parts)
                                 VALUES (:camp, :healer, 'Lay On Hands for Cole', 'heal', 'normal', 'table', '', CAST(:spec AS jsonb),
                                 '[]', '', '[]', NULL, 0, 6, '6', '[]')"""),
                         {"camp": server["campaign"], "healer": healer, "spec": json.dumps({"for": server["cole"]})})
        player = people("player")
        for _ in range(20):  # (the server keeps a campaign's switches for a few seconds)
            with engine.begin() as conn:
                conn.execute(text("UPDATE characters SET sheet_heard_at = now(), sheet_seen_at = now() WHERE id = :c"), {"c": server["cole"]})
            page = battle(player, server)
            if page.locator("main[data-spends='play']").count():
                break
            page.wait_for_timeout(500)
        heal = page.locator("#cards > .card.k-heal")
        heal.wait_for()
        for i in range(4):  # (more cards than the corner holds: the healing card stays)
            page.evaluate("n => window.askdndToast('Card ' + n)", i)
        page.wait_for_timeout(300)
        assert heal.count() == 1
        heal.locator(".card-act").first.click()  # (Apply 6)
        for _ in range(20):
            with engine.begin() as conn:
                hp = [r[0] for r in conn.execute(text("SELECT data FROM bridge_intents WHERE character_id = :c AND kind = 'hp' ORDER BY id"), {"c": server["cole"]})]
            if hp:
                break
            page.wait_for_timeout(250)
        assert [d["amount"] for d in hp] == [6]
        page.wait_for_timeout(500)
        assert page.locator("#cards > .card.k-heal").count() == 0 and player.errors == []
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM table_rolls WHERE kind IN ('heal', 'applied') AND campaign_id = :camp"), {"camp": server["campaign"]})
        _pieces(browser_db, server, was)
        engine.dispose()


def test_the_card_goes_when_the_dm_applies_it(people, server, browser_db):
    """Brett, Nov 14: if the DM applies the healing for them, the player's card goes away (the same Apply route marks
    the roll applied, and the live connection tells every page)."""
    was = _pieces(browser_db, server, ["sync"])
    engine = create_engine(browser_db[0])
    try:
        with engine.begin() as conn:
            healer = conn.execute(text("SELECT id FROM characters WHERE id <> :c ORDER BY id LIMIT 1"), {"c": server["cole"]}).scalar()
            rid = conn.execute(text("""INSERT INTO table_rolls (campaign_id, character_id, label, kind, mode, visibility, damage, spec, extras, who,
                                       dice, kept, modifier, total, formula, parts)
                                       VALUES (:camp, :healer, 'Lay On Hands for Cole', 'heal', 'normal', 'table', '', CAST(:spec AS jsonb),
                                       '[]', '', '[]', NULL, 0, 5, '5', '[]') RETURNING id"""),
                               {"camp": server["campaign"], "healer": healer, "spec": json.dumps({"for": server["cole"]})}).scalar()
        player, dm = people("player", "dm")
        for _ in range(20):  # (the server keeps a campaign's switches for a few seconds)
            with engine.begin() as conn:
                conn.execute(text("UPDATE characters SET sheet_heard_at = now(), sheet_seen_at = now() WHERE id = :c"), {"c": server["cole"]})
            page = battle(player, server)
            if page.locator("main[data-spends='play']").count():
                break
            page.wait_for_timeout(500)
        page.locator("#cards > .card.k-heal").wait_for()
        dm_page = dm.open("/party")
        answer = dm_page.evaluate("""([cid, rid]) => fetch('/characters/' + cid + '/hp/apply', { method: 'POST', headers: { 'X-Requested-With': 'fetch' },
                                       body: new URLSearchParams({ mode: 'heal', amount: '5', type: '', roll: String(rid) }) }).then(r => r.status)""",
                                     [server["cole"], rid])
        assert answer == 200  # (the DM's Apply to, as Table rolls' window sends it)
        page.locator("#cards > .card.k-heal").wait_for(state="detached")
        assert player.errors == [] and dm.errors == []
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM table_rolls WHERE kind IN ('heal', 'applied') AND campaign_id = :camp"), {"camp": server["campaign"]})
        _pieces(browser_db, server, was)
        engine.dispose()


def test_aid_takes_up_to_3_and_still_casts_with_none_ticked(people, server):
    """Aid's For in the Cast window (app/gifts.py): askdnd's picks as the window opens, a fourth can't be ticked while 3
    are, and unticking every one leaves Cast pressable (the slot spent for someone askdnd doesn't list)."""
    player = people("player")
    page = battle(player, server)
    page.evaluate("""() => { const w = document.createElement('div'); w.className = 'roll-win'; w.id = 'aid-test';
        w.innerHTML = '<fieldset data-aid data-most="3">' +
          [1, 2, 3, 4].map(i => `<input type="checkbox" name="aid" value="${i}"${i < 4 ? ' checked' : ''}>`).join('') +
          '</fieldset><button type="button" data-use-go>Cast</button>';
        document.body.append(w); w.querySelector('input').dispatchEvent(new Event('change', { bubbles: true })); }""")
    ticks = "() => [...document.querySelectorAll('#aid-test input')].map(i => (i.checked ? 'x' : '-') + (i.disabled ? 'd' : ''))"
    assert page.evaluate(ticks) == ["x", "x", "x", "-d"]
    page.evaluate("() => [1, 2, 3].forEach(i => document.querySelector(`#aid-test input[value='${i}']`).click())")  # (a press each: change bubbles)
    assert page.evaluate(ticks) == ["-", "-", "-", "-"]
    assert page.evaluate("() => document.querySelector('#aid-test [data-use-go]').disabled") is False
    assert player.errors == []


def test_a_used_up_item_is_removed_from_its_panel(people, server, browser_db):
    """Issue 440 (Mark's idea, Brett's yes, Dec 23): a used-up item's side panel has Remove, which asks first in its own
    window, then takes it off the D&D Beyond sheet; its panel then no longer offers it."""
    was = _pieces(browser_db, server, ["sync"])
    engine, item = create_engine(browser_db[0]), 758022089  # (Cole's Potions of Healing)
    removed = lambda: [r[0] for r in conn_all(engine, "SELECT data FROM bridge_intents WHERE character_id = :c AND kind = 'remove_item'", server)]
    try:
        player = people("player")
        for _ in range(20):  # (the server keeps a campaign's switches for a few seconds)
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM bridge_intents WHERE character_id = :c"), {"c": server["cole"]})
                conn.execute(text("INSERT INTO bridge_intents (character_id, kind, data, label, state, error) VALUES (:c, 'item', :d, 'Cole: both drunk', 'waiting', '')"),
                             {"c": server["cole"], "d": json.dumps({"item": item, "delta": -2, "name": "Potion of Healing"})})
                conn.execute(text("UPDATE characters SET sheet_heard_at = now(), sheet_seen_at = now() WHERE id = :c"), {"c": server["cole"]})
            page = battle(player, server)
            if page.locator("main[data-spends='play']").count():
                break
            page.wait_for_timeout(500)
        page.goto(f"{server['base']}/characters/{server['cole']}")
        page.evaluate("ref => document.querySelector(`[data-panel-url$='${ref}']`).click()", f"detail?ref=item%3A{item}")
        go = page.locator("[data-item-remove]")
        go.wait_for()
        if os.environ.get("SHOT_OUT"):  # (a picture for a look by eye, never in git)
            page.screenshot(path=os.environ["SHOT_OUT"] + "-panel.png")
        go.click()
        page.locator(".roll-win [data-use-close]").click()  # (Cancel: nothing changes)
        assert removed() == []
        go.click()
        page.locator(".roll-win [data-use-go]").wait_for()
        if os.environ.get("SHOT_OUT"):
            page.screenshot(path=os.environ["SHOT_OUT"] + "-window.png")
        page.locator(".roll-win [data-use-go]").click()
        go.wait_for(state="detached")
        if os.environ.get("SHOT_OUT"):
            page.wait_for_timeout(600)
            page.screenshot(path=os.environ["SHOT_OUT"] + "-after.png")
        [d] = removed()
        assert d["item"] == item and player.errors == []
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM bridge_intents WHERE character_id = :c"), {"c": server["cole"]})
        _pieces(browser_db, server, was)
        engine.dispose()


def conn_all(engine, sql, server):
    with engine.begin() as conn:
        return list(conn.execute(text(sql), {"c": server["cole"]}))
