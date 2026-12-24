"""Backstage › Sync follows the work as it moves (issue 195, Brett: "The states do not update dynamically and wait
until the page is refreshed"): a change for D&D Beyond that goes live while the page is open shows Done without a
reload, while the search box still has focus: its words and focus stay, so typing goes on (the review of #586)."""

import json

from playwright.sync_api import expect
from sqlalchemy import create_engine, text

SERVER_ENV = {"DDB_BRIDGE": "1"}  # (as askdnd.ai runs: its page and health are only there with the bridge)


def test_the_sync_page_shows_a_change_moving_on_without_a_reload(people, server, browser_db):
    engine = create_engine(browser_db[0])
    with engine.begin() as conn:
        ch = conn.execute(text("SELECT character_id FROM campaign_characters WHERE campaign_id = :c ORDER BY character_id LIMIT 1"), {"c": server["campaign"]}).scalar()
        change = conn.execute(text("INSERT INTO bridge_intents (character_id, kind, label, state, data) VALUES (:ch, 'hp', 'Drank a Potion of Healing', "
                                   "'waiting', '{}') RETURNING id"), {"ch": ch}).scalar()
    admin = people("admin")
    page = admin.open("/manage/sync")
    row = f'tr[data-modal-url="/manage/sync/c{change}"]'
    page.locator(row).wait_for()
    page.locator("[data-ls-search]").first.fill("potion")
    page.evaluate("document.activeElement.setSelectionRange(3, 3)")  # (typing mid-word: issue 209)
    page.evaluate("window.__same = document.body")  # (the same page throughout: never a reload)
    page.wait_for_function("window.askdndLive && window.askdndLive.up")  # (its live connection open, to hear the change)
    with engine.begin() as conn:
        conn.execute(text("UPDATE bridge_intents SET state = 'live', updated_at = now() WHERE id = :id"), {"id": change})
        conn.execute(text("SELECT pg_notify('askdnd_table', :p)"), {"p": json.dumps({"c": -1, "m": json.dumps({"type": "sync"})})})  # (to admins' pages: issue 261)
    engine.dispose()
    page.wait_for_function(f"""() => {{ const r = document.querySelector('{row}'); return r && r.querySelector('[data-state="done"]'); }}""")
    assert page.evaluate("window.__same === document.body"), "the page reloaded"
    assert page.locator("[data-ls-search]").first.input_value() == "potion"
    assert page.evaluate("document.activeElement.matches('[data-ls-search]')"), "the search box lost its focus"  # (typing goes on)
    page.wait_for_function("document.activeElement.selectionStart === 3")  # (and the caret stays where it was)
    page.keyboard.type("x")
    assert page.locator("[data-ls-search]").first.input_value() == "potxion"
    assert not admin.errors, admin.errors


def test_the_bridge_pages_health_line_follows_the_servers_word_and_tone(people):
    """Issue 341: the line's word and tone come with /bridge/health (app/states.py), not from a list of app.js's own."""
    admin = people("admin")
    page = admin.open("/manage/bridge")
    answer = {**page.evaluate("fetch('/bridge/health').then(r => r.json())"), "state": "off", "word": "Zed", "tone": "zed"}
    page.route("**/bridge/health", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(answer)))
    page.reload()
    word = page.locator('.needs-line[data-state="bridge:off"][data-tone="zed"] .needs-word')
    expect(word).to_have_text(answer["word"])  # (made up here: the word the server sent, whatever it is)
