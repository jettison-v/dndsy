"""A creature's −/+ on Battle when its master's D&D Beyond sheet can't be reached (issue 192): its note floats under the
Hit points tile like the Damage and Heal box, stays on the screen at a phone's width, and closes on a click elsewhere
or Escape, as every floating pop-up does (app.js `floatingOpen`)."""

import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.table_setup import char

SERVER_ENV = {"DDB_BRIDGE": "1"}  # (as askdnd.ai runs: −/+ goes through the bridge, so its sheet can be out of reach)
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "ddb"


def creature_out_of_reach(browser_db, monkeypatch) -> str:
    """Cole as an artificer with a made-up Homunculus (askdnd sets its maximum, so −/+ shows), Creatures on, and his sheet
    not heard from: returns his creature's Battle."""
    from app import characters, config
    from app.models import Campaign
    from tests.test_creatures import ZAP, made_up

    data = json.loads((FIXTURES / "cole.json").read_text())["data"]
    data = {**data, "creatures": [*data.get("creatures", []), made_up()]}
    data["classes"][0]["definition"]["name"] = "Artificer"
    monkeypatch.setattr(config, "DDB_BRIDGE", True)  # (here too, as on the server: the read puts askdnd's maximum on its way)
    engine = create_engine(browser_db[0])
    with Session(engine) as db:
        cole = char(db, "Cole")
        db.get(Campaign, cole.campaign_id).vtt_pieces = ["sync", "ddb_bridge", "labs", "creatures"]  # (before the read: it asks)
        db.flush()
        characters.refresh(db, cole, lambda _id: data)
        cole.sheet_heard_at = None
        cid = cole.id
        db.commit()
    engine.dispose()
    return f"/characters/{cid}/battle?creature={ZAP}"


def test_the_note_stays_on_a_phone_and_closes_on_a_click_elsewhere_or_escape(people, server, browser_db, monkeypatch):
    path = creature_out_of_reach(browser_db, monkeypatch)
    player = people("player")
    page = player.page
    for width in (375, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        player.open(path)
        pop = page.locator("details.cr-hp-pop")
        pop.locator("summary").click()
        note = pop.locator(".unreached")
        note.wait_for()
        box = note.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, f"the note runs off a {width}px screen: {box}"
        assert page.evaluate("document.scrollingElement.scrollWidth") <= width  # (nothing scrolls sideways)
        page.locator("main h1, main h2").first.click()  # (a click elsewhere)
        page.wait_for_function("!document.querySelector('details.cr-hp-pop').open")
        pop.locator("summary").click()
        note.wait_for()
        page.keyboard.press("Escape")
        page.wait_for_function("!document.querySelector('details.cr-hp-pop').open")
    assert player.errors == []
