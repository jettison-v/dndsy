"""Weapon masteries changed from askdnd (app/masteries.py; Roadmap item 19, step 101; Brett's pick 2 on
docs/mockups/choices-in-askdnd/): the count the classes give, one changed at a time through the bridge as the Weapon
Mastery feat's choice, Undo putting the weapon back; Sheet › Actions and the Long Rest window open it."""

import copy
import json

from sqlalchemy import select, text

from app import characters, ddb_bridge, ddb_fields
from app import masteries as mastery_rules
from app.models import BridgeIntent
from tests.table_setup import char

SAP, SLOW, CLEAVE = 4496701, 4496707, 4496688  # (D&D Beyond's options: Longsword (Sap), Javelin (Slow), Greataxe (Cleave))


def masteries(db, sheet, second=SLOW):
    """Cole's sheet given two masteries, as Big C's are kept on D&D Beyond (Nov 30): the first set once (its key grew a
    part), the second as given (None: never chosen)."""
    sheet.setdefault("choices", {})
    sheet["choices"]["feat"] = (sheet["choices"].get("feat") or []) + [
        {"id": "3-261841-40554345", "type": 3, "componentId": 1789212, "componentTypeId": 1088085227, "optionValue": SAP},
        {"id": "3-261842", "type": 3, "componentId": 1789212, "componentTypeId": 1088085227, "optionValue": second}]
    sheet["choices"]["choiceDefinitions"] = (sheet["choices"].get("choiceDefinitions") or []) + [{"id": "1088085227-3", "options": [
        {"id": SAP, "label": "Longsword (Sap)"}, {"id": SLOW, "label": "Javelin (Slow)"}, {"id": CLEAVE, "label": "Greataxe (Cleave)"}]}]
    # (and the actions D&D Beyond lists for them, which Sheet reads from the summary)
    act = next(a for group in sheet["actions"].values() for a in group or [])
    sheet["actions"]["feat"] = (sheet["actions"].get("feat") or []) + [
        {**copy.deepcopy(act), "id": f"m{i}", "name": n, "limitedUse": None} for i, n in enumerate(("Sap (Longsword)", "Slow (Javelin)"))]
    characters.refresh(db, char(db, "Cole"))
    return char(db, "Cole")


def test_the_window_lists_each_mastery_and_the_weapons_to_take_its_place(player, db, sheet):
    cole = masteries(db, sheet)
    page = player.get(f"/characters/{cole.id}/weapon-masteries").text
    assert "masteries for 2 kinds of weapon. Change one after a Long Rest." in page
    assert 'value="3-261841"' in page and 'value="3-261842"' in page  # (each by the key it starts with)
    weapons = page.split("data-mastery-weapon")[1].split("</select>")[0]
    assert "Greataxe · Cleave" in weapons and "Longsword" not in weapons and "Javelin" not in weapons  # (only ones not had)


def test_a_mastery_changed_goes_as_the_feats_choice_and_undo_puts_it_back(player, db, sheet):
    cole = masteries(db, sheet)
    r = player.post(f"/characters/{cole.id}/weapon-masteries", data={"slot": "3-261841", "weapon": str(CLEAVE)})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["text"] == "Cole: Longsword (Sap) → Greataxe (Cleave), on its way to D&D Beyond"
    it = db.scalar(select(BridgeIntent))
    assert (it.kind, it.data) == ("set", {"field": "mastery:3-261841", "value": CLEAVE})
    op = ddb_bridge.outbox(db, cole)["ops"][0]
    assert op["path"].endswith("/feat/choice") and op["body"]["choiceKey"] == "3-261841-40554345" and op["body"]["choiceValue"] == CLEAVE
    u = player.post(j["undoUrl"], data=j["undo"])
    assert u.status_code == 200, u.text
    assert u.json()["text"].startswith("Cole: Greataxe (Cleave) → Longsword (Sap)")
    assert db.scalars(select(BridgeIntent).order_by(BridgeIntent.id)).all()[-1].data == {"field": "mastery:3-261841", "value": SAP}
    forged = dict(j["undo"], back=str(CLEAVE))
    assert player.post(j["undoUrl"], data=forged).status_code == 409
    gone = dict(j["undo"], slot="3-9")  # (a mastery no longer there: refused even with a good seal's other fields)
    assert player.post(j["undoUrl"], data=gone).status_code == 409


def test_an_older_undo_never_overwrites_a_later_change(player, db, sheet):
    """Issue 278: Sap to Cleave, then to Sap again by hand; the first card's Undo has nothing left to undo."""
    cole = masteries(db, sheet)
    url = f"/characters/{cole.id}/weapon-masteries"
    first = player.post(url, data={"slot": "3-261841", "weapon": str(CLEAVE)}).json()
    second = player.post(url, data={"slot": "3-261841", "weapon": str(SAP)}).json()
    r = player.post(first["undoUrl"], data=first["undo"])
    assert r.status_code == 409 and "changed again" in r.json()["detail"]
    assert player.post(second["undoUrl"], data=second["undo"]).status_code == 200  # (the newest one's works)
    assert player.post(first["undoUrl"], data=first["undo"]).status_code == 200  # (and then the first one's again)


def test_a_mastery_never_chosen_can_be_chosen_and_none_is_had_twice(player, db, sheet):
    cole = masteries(db, sheet, second=None)
    assert "Not chosen yet" in player.get(f"/characters/{cole.id}/weapon-masteries").text
    r = player.post(f"/characters/{cole.id}/weapon-masteries", data={"slot": "3-261842", "weapon": str(CLEAVE)})
    assert r.status_code == 200, r.text
    assert "undo" not in r.json()  # (D&D Beyond can't empty a mastery again)
    r = player.post(f"/characters/{cole.id}/weapon-masteries", data={"slot": "3-261842", "weapon": str(SAP)})
    assert r.status_code == 409 and "already has Longsword's mastery" in r.json()["detail"]
    assert player.post(f"/characters/{cole.id}/weapon-masteries", data={"slot": "3-9", "weapon": str(CLEAVE)}).status_code == 409


def test_a_change_on_its_way_counts_so_no_weapon_is_had_twice(player, db, sheet):
    """Review of PR 603: while Sap's slot is on its way to Greataxe, the window shows Greataxe and won't give it to the
    other slot too."""
    cole = masteries(db, sheet)
    assert player.post(f"/characters/{cole.id}/weapon-masteries", data={"slot": "3-261841", "weapon": str(CLEAVE)}).status_code == 200
    page = player.get(f"/characters/{cole.id}/weapon-masteries").text
    assert "Greataxe" in page.split("data-mastery-slots")[1].split("</fieldset>")[0]
    assert "Greataxe · Cleave" not in page.split("data-mastery-weapon")[1]
    r = player.post(f"/characters/{cole.id}/weapon-masteries", data={"slot": "3-261842", "weapon": str(CLEAVE)})
    assert r.status_code == 409 and "already has Greataxe's mastery" in r.json()["detail"]


def test_a_mastery_that_lands_as_the_window_opens_is_shown_with_its_sheet(player, db, sheet):
    """Dec 24: the sheet read before a change's read-back and the changes after it showed the mastery it had before."""
    cole = masteries(db, sheet)
    assert player.post(f"/characters/{cole.id}/weapon-masteries", data={"slot": "3-261841", "weapon": str(CLEAVE)}).status_code == 200
    db.expire_all()
    assert ddb_fields.value(cole.snapshot.raw, "mastery:3-261841") == SAP  # (read by this request before the read-back's saved)
    after = copy.deepcopy(cole.snapshot.raw)
    ddb_fields.put(after, "mastery:3-261841", CLEAVE)
    db.execute(text("UPDATE character_snapshots SET raw = CAST(:raw AS jsonb), fetched_at = fetched_at + interval '1 second' WHERE character_id = :c"),
               {"raw": json.dumps(after), "c": cole.id})
    db.execute(text("UPDATE bridge_intents SET state = 'live' WHERE character_id = :c"), {"c": cole.id})
    assert ddb_fields.value(mastery_rules._now(db, cole), "mastery:3-261841") == CLEAVE


def test_sheet_and_the_long_rest_window_open_it(player, db, sheet):
    cole = masteries(db, sheet)
    page = player.get(f"/characters/{cole.id}").text
    row = page.split("data-masteries")[1].split("</div>")[0]
    assert "Longsword · Sap" in row and "Javelin · Slow" in row and f'data-use-url="/characters/{cole.id}/weapon-masteries"' in row
    rest = player.get(f"/characters/{cole.id}/rest?kind=long").text
    assert "data-change-mastery" in rest and "a weapon mastery" in rest
    assert "data-change-mastery" not in player.get(f"/characters/{cole.id}/rest?kind=short").text


def test_a_character_without_masteries_has_none_of_it(player, db, sheet):
    cole = char(db, "Cole")
    w = player.get(f"/characters/{cole.id}/weapon-masteries")  # (a page's old button: words, never a blank window)
    assert w.status_code == 200 and "kept another way on D&amp;D Beyond" in w.text and "data-use-go" not in w.text
    assert "data-masteries" not in player.get(f"/characters/{cole.id}").text
