"""The D&D Beyond bridge, a local proof (app/ddb_bridge.py): middleware that repairs itself. D&D Beyond is never called:
a fake sheet stands in, and each test changes it the way the extension, a player or a misbehaving D&D Beyond would."""

import copy
import json
import random
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import event, select, text, update

from app import characters, coins, config, ddb, ddb_bridge, ddb_fields, ddb_sheet, gifts, states
from app.importer import import_bundle
from app.models import BridgeBatch, BridgeIntent, Campaign, Character
from tests.menu import tone
from tests.roles import set_role
from tests.table_setup import BUNDLE, COLE, char, owned_by, plain_id
from tests.test_suggestions import HX

POTION = 758022089  # Cole's Potion of Healing (×2 in the fixture)


def make(data, batch):
    """What the extension's requests do to the sheet: each field ends at its new value."""
    for op in batch["ops"]:
        put(data, op["field"], op["to"])


def put(data, field, v):
    """A field set on the fake sheet, as D&D Beyond keeps it."""
    kind, _, arg = field.partition(":")
    row = next((i for i in data["inventory"] if str(i["id"]) == arg), None)
    if kind == "hp":
        data.update(v)
    elif kind == "death":
        data["deathSaves"].update(v)
    elif kind == "inspiration":
        data["inspiration"] = v
    elif kind in ("exhaustion", "condition"):
        cid = 4 if kind == "exhaustion" else int(arg)
        data["conditions"] = [c for c in data["conditions"] if c["id"] != cid] + ([{"id": cid, "level": v if kind == "exhaustion" else None}] if v else [])
    elif kind == "hitdice":
        next(c for c in data["classes"] if str(c["id"]) == arg)["hitDiceUsed"] = v
    elif kind in ("slot", "pact"):
        next(x for x in data["spellSlots" if kind == "slot" else "pactMagic"] if str(x["level"]) == arg)["used"] = v
    elif kind == "uses":
        next(a for group in data["actions"].values() for a in group or [] if str(a["id"]) == arg)["limitedUse"]["numberUsed"] = v
    elif kind == "item" and v is None:
        data["inventory"].remove(row)
    elif kind in ("item", "equipped", "attuned", "container"):
        row[{"item": "quantity", "attuned": "isAttuned", "container": "containerEntityId"}.get(kind, kind)] = v
    elif kind == "charges":
        row["limitedUse"]["numberUsed"] = v
    elif kind == "coin":
        data["currencies"][arg] = v
    elif kind in ("bagcoin", "hpbonus", "spelluse", "creature"):  # (a container's own coins, and the maximum's bonus, as D&D Beyond keeps them)
        ddb_fields.put(data, field, v)
    elif kind == "add":
        like = next(i for i in data["inventory"] if str(i["definition"]["id"]) == arg)
        have = sum(i["quantity"] for i in data["inventory"] if i["definition"] is like["definition"])
        data["inventory"].append({**copy.deepcopy(like), "id": 999000 + len(data["inventory"]), "quantity": v - have})


def potions(data):
    return next(i for i in data["inventory"] if i["id"] == POTION)["quantity"]


def drink(db, cole, heal=8):
    return ddb_bridge.add(db, cole, "drink", {"item": POTION, "name": "Potion of Healing", "heal": heal}, "Cole drank a Potion of Healing")


def test_a_change_counts_only_once_d_and_d_beyond_has_it(player, db, sheet):
    """A standing rule (Brett, 2026-10-27: no partial sync; correct in both places or the difference shown): askdnd
    shows a change as made only after reading it back from D&D Beyond."""
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    assert [op["body"] for op in batch["ops"]] == [{"characterId": 75423618, "removedHitPoints": 6, "temporaryHitPoints": 0},
                                                   {"characterId": 75423618, "id": POTION, "quantity": 1}]
    assert player.get(f"/bridge/state/{cole.id}").json()["hp"]["current"] == 37  # nothing changes in askdnd yet
    assert ddb_bridge.outbox(db, cole) is None  # one batch at a time

    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True)
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["hp"]["current"] == 45 and st["items"][0]["quantity"] == 1 and st["changes"] == []
    assert st["log"][0] == {**st["log"][0], "state": "live", "text": "Cole drank a Potion of Healing"}


def test_only_a_browser_the_change_went_to_settles_it(player, db, sheet, monkeypatch):
    """The outside review's C3 (Nov 10): another player at the table can't mark Cole's change made or failed; his own
    player can."""
    from tests.table_setup import sign_in

    cole = char(db, "Cole")
    owned_by(db, char(db, "Trah"), "other@example.com")
    set_role(db, "other@example.com", "player", campaign=db.get(Campaign, cole.campaign_id))
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    other = sign_in(monkeypatch, db, "other@example.com")
    assert other.post(f"/bridge/delivered/{batch['id']}", json={"ok": False, "error": "no"}).status_code == 404
    assert {i.state for i in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id))} == {"sending"}
    make(sheet, batch)
    assert player.post(f"/bridge/delivered/{batch['id']}", json={"ok": True}).status_code == 200


def test_a_change_is_built_on_what_d_and_d_beyond_has_when_it_goes(db, sheet, monkeypatch):
    """An intent, not a number: hit points changed on D&D Beyond after the drink was asked for are built on, not lost.
    askdnd's copy of the sheet is read again first when it's more than a minute old (ddb_bridge.COPY_SECONDS)."""
    cole = char(db, "Cole")
    drink(db, cole, heal=4)
    sheet["removedHitPoints"] = 20  # the player took 6 more on D&D Beyond meanwhile
    later = ddb_bridge.time.time() + ddb_bridge.COPY_SECONDS + 1
    monkeypatch.setattr(ddb_bridge.time, "time", lambda: later)
    batch = ddb_bridge.outbox(db, cole)
    assert batch["ops"][0]["body"]["removedHitPoints"] == 16 and batch["ops"][0]["from"]["removedHitPoints"] == 20


def test_a_recent_copy_of_the_sheet_is_built_on_without_reading_it_first(db, sheet, monkeypatch):
    """Brett, 2026-10-29 (a second faster): a batch builds on askdnd's copy when it's under a minute old; what the
    extension's check right before writing doesn't cover is read fresh first: a hit down to 0 (from maximum hit points)."""
    reads, read = [], characters.read_released
    monkeypatch.setattr(characters, "read_released", lambda db, ch, *a, **k: reads.append(ch.id) or read(db, ch, *a, **k))
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    batch = ddb_bridge.outbox(db, cole)
    assert reads == [] and batch["ops"][0]["body"]["removedHitPoints"] == 19  # 14 + 5, from the copy
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True)
    reads.clear()
    ddb_bridge.add(db, cole, "hp", {"amount": -80}, "Cole took 80")
    batch = ddb_bridge.outbox(db, cole)
    assert len(reads) == 1 and batch["ops"][0]["body"]["removedHitPoints"] == 51  # down to 0: read fresh first


def test_a_change_the_copy_says_is_made_already_is_read_fresh_first(db, sheet, monkeypatch):
    """The live test, Nov 2: healing from 0 clears the death save marks, but askdnd's copy (under a minute old) didn't
    have the mark D&D Beyond had just kept, so clearing looked made already, wasn't sent, and the extension's check
    (only what's written) couldn't notice. A field left out because the copy has it already is read fresh first."""
    reads, read = [], characters.read_released
    monkeypatch.setattr(characters, "read_released", lambda db, ch, *a, **k: reads.append(ch.id) or read(db, ch, *a, **k))
    cole = char(db, "Cole")
    sheet["deathSaves"].update(failCount=1)  # on D&D Beyond, not yet in askdnd's copy
    ddb_bridge.add(db, cole, "set", {"field": "death", "value": {"successCount": 0, "failCount": 0}}, "Cole: death saves cleared")
    batch = ddb_bridge.outbox(db, cole)
    assert reads == [cole.id] and [op["field"] for op in batch["ops"]] == ["death"]
    assert batch["ops"][0]["to"] == {"successCount": 0, "failCount": 0}


def test_several_changes_go_as_one_end_state(player, db, sheet):
    """Brett, 2026-10-27: not 12 → 10 → 15 → 45 → 34, just the end state."""
    cole = char(db, "Cole")
    for amount in (-2, 5, -10):
        ddb_bridge.add(db, cole, "hp", {"amount": amount}, f"Cole {amount}")
    batch = ddb_bridge.outbox(db, cole)
    assert len(batch["ops"]) == 1 and batch["ops"][0]["body"]["removedHitPoints"] == 21  # 14 + 2 - 5 + 10


def test_an_extension_too_old_for_a_change_says_so_at_once(player, db, sheet):
    """Nov 3 (Brett preparing a spell from a Chrome still on extension 0.9.5): an extension refuses a request it doesn't
    know. Trying again can't help, and it isn't one to make by hand: askdnd stops at once and says to update it."""
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -1}, "Cole took 1")
    batch = ddb_bridge.outbox(db, cole)
    ddb_bridge.delivered(db, batch["id"], ok=False, error="That isn't a change askdnd may make.")
    it = db.scalar(select(BridgeIntent))
    assert it.state == "not_yet" and "older than this change needs" in it.error and "Update it" in it.error
    assert ddb_bridge.outbox(db, cole) is None  # not sent again on its own


def test_a_dropped_write_is_sent_again_on_its_own(player, db, sheet, monkeypatch):
    """D&D Beyond can answer OK and not keep a write (DDB Importer's experience): askdnd notices on read-back and sends
    the batch again, and after MAX_ATTEMPTS it stops and lists the end state to make by hand."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    cole = char(db, "Cole")
    drink(db, cole)
    first = ddb_bridge.outbox(db, cole)
    ddb_bridge.delivered(db, first["id"], ok=True)  # D&D Beyond said OK but kept nothing
    again = ddb_bridge.outbox(db, cole)
    assert again["id"] == first["id"] and again["ops"] == first["ops"]  # the same totals, not a second drink
    make(sheet, again)
    ddb_bridge.delivered(db, again["id"], ok=True)
    assert player.get(f"/bridge/state/{cole.id}").json()["hp"]["current"] == 45

    ddb_bridge.add(db, cole, "hp", {"amount": -3}, "Cole took 3")
    batch = ddb_bridge.outbox(db, cole)
    for _ in range(ddb_bridge.MAX_ATTEMPTS):
        ddb_bridge.delivered(db, batch["id"], ok=True)  # dropped every time
        batch = ddb_bridge.outbox(db, cole) or batch
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "not_yet" and "(3 tries)" in st["changes"][0]["error"]
    assert st["to_make"] == ["Hit points 42 (D&D Beyond has 45)"]


def test_a_change_d_and_d_beyond_was_slow_to_show_is_offered_again_at_once(player, db, sheet):
    """Oct 30, the live test: D&D Beyond showed a Short Rest's Hit Point Die after the read-back gave up, and the batch
    waited 5 seconds and then the extension's next check, over 30 in all. The first retry is offered at once; the
    extension finds D&D Beyond has it now, writes nothing again, and the read-back settles it."""
    cole = char(db, "Cole")
    cls = sheet["classes"][0]["id"]
    ddb_bridge.add(db, cole, "short_rest", {"spend": {str(cls): 1}}, "Cole: Hit Point Dice spent")
    batch = ddb_bridge.outbox(db, cole)
    ddb_bridge.delivered(db, batch["id"], ok=True)  # written, but not shown yet
    again = ddb_bridge.outbox(db, cole)
    assert again and again["id"] == batch["id"]  # at once, not in 5 seconds
    make(sheet, again)  # (D&D Beyond shows it now: the extension's check finds it there)
    ddb_bridge.delivered(db, again["id"], ok=True)
    assert ddb_bridge.outbox(db, cole) is None
    assert player.get(f"/bridge/state/{cole.id}").json()["log"][0]["state"] == "live"


def test_a_value_askdnd_cant_explain_is_never_written_over(player, db, sheet):
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    sheet["removedHitPoints"] = 30  # someone else changed it right after askdnd wrote
    ddb_bridge.delivered(db, batch["id"], ok=True)
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "not_yet" and "isn't what askdnd wrote" in st["changes"][0]["error"]
    assert "Nothing on the sheet changed" not in st["changes"][0]["error"]  # (the potion's count did)
    assert ddb_bridge.outbox(db, cole) is None  # and nothing more is sent


def test_a_change_on_d_and_d_beyond_in_the_moment_before_writing_is_worked_out_again(db, sheet):
    """The extension checks each total against D&D Beyond just before writing; on a mismatch it writes nothing and
    askdnd builds the batch again from the new numbers."""
    cole = char(db, "Cole")
    drink(db, cole, heal=4)
    first = ddb_bridge.outbox(db, cole)
    sheet["removedHitPoints"] = 18
    ddb_bridge.delivered(db, first["id"], ok=False, conflicts=["hp"])
    second = ddb_bridge.outbox(db, cole)  # (askdnd read the sheet again on the mismatch: not built on the old copy)
    assert second["id"] != first["id"] and second["ops"][0]["body"]["removedHitPoints"] == 14  # 18 - 4


def test_a_sheet_that_cant_be_reached_is_tried_again_later(db, sheet, monkeypatch):
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 503.")
    assert ddb_bridge.outbox(db, cole) is None  # it waits a moment first
    later = ddb_bridge.time.time() + 60
    monkeypatch.setattr(ddb_bridge.time, "time", lambda: later)
    assert ddb_bridge.outbox(db, cole)["id"] == batch["id"]


def test_a_batch_the_extension_never_answered_for_is_offered_again(db, sheet, monkeypatch):
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    monkeypatch.setattr(ddb_bridge, "SENDING_SECONDS", -1)
    assert ddb_bridge.outbox(db, cole)["id"] == batch["id"]  # the extension skips a field already at its new value


def test_a_change_that_cant_happen_any_more_says_why(player, db, sheet):
    cole = char(db, "Cole")
    next(i for i in sheet["inventory"] if i["id"] == POTION)["quantity"] = 0  # drunk on D&D Beyond: askdnd's copy still has two
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)  # built on the copy; the extension finds D&D Beyond changed and writes nothing
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=[f"item:{POTION}"])
    assert ddb_bridge.outbox(db, cole) is None
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "not_yet" and "No Potion of Healing left" in st["changes"][0]["error"]


def test_changes_made_on_d_and_d_beyond_itself_are_logged(player, db, sheet):
    cole = char(db, "Cole")
    player.get(f"/bridge/state/{cole.id}")  # askdnd has seen 37 and two potions
    sheet["removedHitPoints"], sheet["temporaryHitPoints"] = 20, 0
    next(i for i in sheet["inventory"] if i["id"] == POTION)["quantity"] = 3
    st = player.post("/bridge/heard/75423618").json()
    assert st["hp"]["current"] == 31
    assert st["log"][0]["state"] == "seen" and st["log"][0]["text"] == "Cole (on D&D Beyond): hit points 37 → 31, Potion of Healing ×2 → ×3"


def test_a_save_the_bridge_hears_tells_the_pages_showing_that_character(player, db, sheet, monkeypatch):
    """Pages showing the character update themselves (app.js "live connection"); nothing is sent
    when the sheet saved without changing anything askdnd shows."""
    from app import realtime

    cole = char(db, "Cole")
    player.get(f"/bridge/state/{cole.id}")
    sent = []
    monkeypatch.setattr(realtime, "publish", lambda campaign_id, kind, **data: sent.append((campaign_id, kind, data)))
    player.post("/bridge/heard/75423618")
    assert sent == []
    sheet["removedHitPoints"] = 20
    player.post("/bridge/heard/75423618")
    assert sent == [(cole.campaign_id, "character", {"id": cole.id})]


def test_a_change_on_d_and_d_beyond_is_logged_whichever_read_sees_it_first(player, db, sheet):
    """The party's refresh (or a page opening) can read D&D Beyond before the bridge does: the change is still logged
    as made on D&D Beyond, once, and what askdnd is writing never is."""
    cole = char(db, "Cole")
    sheet["temporaryHitPoints"] = 5
    characters.refresh(db, cole)  # the party's refresh, not the bridge
    player.post("/bridge/heard/75423618")  # the bridge reads it again: nothing new
    log = player.get(f"/bridge/state/{cole.id}").json()["log"]
    assert [entry["text"] for entry in log if entry["state"] == "seen"] == ["Cole (on D&D Beyond): temporary hit points 0 → 5"]

    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    characters.refresh(db, cole)  # the party's refresh sees askdnd's own write first
    ddb_bridge.delivered(db, batch["id"], ok=True)
    log = player.get(f"/bridge/state/{cole.id}").json()["log"]
    assert [entry["state"] for entry in log] == ["live", "seen"]


def test_askdnd_and_the_extension_read_a_field_the_same_way():
    """The extension follows the same steps (ddb-page.js `pick`): a value D&D Beyond leaves out reads as its stand-in,
    a missing item as None."""
    data = {"removedHitPoints": 3, "inventory": [{"id": 7, "quantity": 2}]}
    assert ddb_fields.value(data, "hp") == {"removedHitPoints": 3, "temporaryHitPoints": 0}
    assert ddb_fields.value(data, "item:7") == 2 and ddb_fields.value(data, "item:8") is None


def test_the_round_trip_check_and_the_status(player, db, sheet, monkeypatch):
    """The pre-game check takes 1 hit point and one item out and puts them back, each confirmed by read-back."""
    monkeypatch.setattr(ddb_bridge, "TEST_DDB_ID", "75423618")  # Cole stands in for the test character
    monkeypatch.setattr(ddb_bridge, "TEST_ITEM", "Potion of Healing")
    monkeypatch.setattr(ddb, "fetch_character_json", lambda _id, timeout=None: copy.deepcopy(sheet))
    cole = char(db, "Cole")
    assert player.get("/bridge/health").json()["text"] == "D&D Beyond · extension not connected"
    player.post("/bridge/hello", json={"sheets": ["75423618"]})
    assert player.post("/bridge/check").json()["text"] == "D&D Beyond · checking…"
    out = ddb_bridge.outbox(db, cole)
    make(sheet, out)
    ddb_bridge.delivered(db, out["id"], ok=True)
    back = ddb_bridge.outbox(db, cole)
    assert {op["field"]: op["body"] for op in back["ops"]}["hp"]["removedHitPoints"] == 14
    make(sheet, back)
    ddb_bridge.delivered(db, back["id"], ok=True)
    assert sheet["removedHitPoints"] == 14 and potions(sheet) == 2  # as it was
    assert player.get("/bridge/health").json()["text"] == "D&D Beyond · working"


def test_a_failed_read_shows_as_a_problem(player, db, sheet, monkeypatch):
    def gone(_id, timeout=None):
        raise ddb.DdbError("D&D Beyond says this character is private.")
    monkeypatch.setattr(ddb, "fetch_character_json", gone)
    off = player.get("/bridge/health").json()
    assert (off["state"], off["word"], off["tone"]) == ("off", *states.said("bridge:off"))  # (the page's words, kept current by app.js: issue 341)


def test_the_extension_signs_in_with_its_own_key(player, db, sheet):
    """A browser that blocks third-party cookies sends the extension none, so it uses a key from a signed-in page."""
    from fastapi.testclient import TestClient

    from app.main import app

    key = player.post("/bridge/connect").json()["key"]
    assert player.post("/bridge/connect").json()["key"] != key  # a new one each time (only a hash is kept)
    stranger = TestClient(app)
    assert stranger.get("/bridge/by-ddb/75423618").status_code == 401
    got = stranger.get("/bridge/by-ddb/75423618", headers={"X-Askdnd-Bridge": key}).json()
    assert got["character"]["name"] == "Cole" and got["can_act"] is True


def test_only_the_player_changes_and_only_where_switched_on(player, dm, db, sheet, monkeypatch):
    cole = char(db, "Cole")
    assert dm.post("/bridge/outbox/75423618").json() == {"batch": None}  # only the player's own browser writes the sheet
    assert player.get(f"/characters/{cole.id}/bridge", follow_redirects=False).headers["location"] == f"/characters/{cole.id}/battle?live=1"
    db.get(Campaign, cole.campaign_id).vtt_pieces = []  # its campaign switched it off (Manage › Settings)
    db.flush()
    assert player.get(f"/bridge/state/{cole.id}").status_code == 404 and player.post("/bridge/heard/75423618").status_code == 404
    assert "data-bridge-health" not in player.get(f"/characters/{cole.id}").text  # no pill in that campaign
    db.get(Campaign, cole.campaign_id).vtt_pieces = ["ddb_bridge"]
    db.flush()
    monkeypatch.setattr(config, "DDB_BRIDGE", False)  # off unless DDB_BRIDGE=1 (app/config.py)
    assert player.get(f"/bridge/state/{cole.id}").status_code == 404
    assert player.get(f"/characters/{cole.id}/bridge").status_code == 404


def test_a_test_copy_never_reaches_d_and_d_beyond(admin, db, sheet):
    """A standing rule (Brett, 2026-10-27: test only on Vi, never a table character's real sheet): a test copy shares
    the real character's D&D Beyond sheet, so the bridge never works on one, even in a campaign with Sync on."""
    cole = char(db, "Cole")
    test = Campaign(slug="vtt-test", name="VTT test", is_test=True, vtt_pieces=["sync"])
    db.add(test)
    db.flush()
    copy_ = characters.test_copy(db, cole, test.id)
    db.flush()
    assert ddb_bridge.on_for(db, cole) and not ddb_bridge.on_for(db, copy_)
    assert admin.post(f"/bridge/hp/{copy_.id}", data={"amount": -1}).status_code == 404
    assert db.scalar(select(BridgeIntent.id)) is None


def test_a_pull_of_d_and_d_beyond_settles_a_change_even_if_the_extension_never_said_so(player, db, sheet):
    """Redundant: the extension's every-30-seconds pull confirms a change whose "done" never reached askdnd."""
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)  # made on D&D Beyond, but the answer was lost
    st = player.post("/bridge/heard/75423618?pull=1").json()
    assert st["changes"] == [] and st["log"][0]["state"] == "live" and st["hp"]["current"] == 45


def restart():
    """What a restart forgets: only the extension's heartbeat (everything else is in the database)."""
    ddb_bridge._health.update(extension_at=0.0, sheets=[], heard_at=0.0, read_check=None, round_trip=None)


def test_a_waiting_change_survives_a_restart(db, sheet):
    cole = char(db, "Cole")
    drink(db, cole)
    restart()
    assert ddb_bridge.outbox(db, cole)["ops"][1]["body"]["quantity"] == 1


def test_a_check_cut_short_by_a_restart_still_puts_everything_back(player, db, sheet, monkeypatch):
    monkeypatch.setattr(ddb_bridge, "TEST_DDB_ID", "75423618")
    monkeypatch.setattr(ddb_bridge, "TEST_ITEM", "Potion of Healing")
    cole = char(db, "Cole")
    ddb_bridge.round_trip(db, cole)
    out = ddb_bridge.outbox(db, cole)
    make(sheet, out)
    ddb_bridge.delivered(db, out["id"], ok=True)
    restart()
    back = ddb_bridge.outbox(db, cole)
    make(sheet, back)
    ddb_bridge.delivered(db, back["id"], ok=True)
    assert sheet["removedHitPoints"] == 14 and potions(sheet) == 2


def test_two_of_the_same_drink_are_two_drinks(db, sheet):
    cole = char(db, "Cole")
    drink(db, cole, heal=3)
    drink(db, cole, heal=3)
    ops = {op["field"]: op["body"] for op in ddb_bridge.outbox(db, cole)["ops"]}
    assert ops[f"item:{POTION}"]["quantity"] == 0 and ops["hp"]["removedHitPoints"] == 8


def test_a_sheet_that_keeps_changing_under_askdnd_stops_instead_of_looping(player, db, sheet):
    cole = char(db, "Cole")
    drink(db, cole)
    for _ in range(ddb_bridge.MAX_ATTEMPTS + 1):
        batch = ddb_bridge.outbox(db, cole)
        if not batch:
            break
        ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=["hp"])
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "not_yet" and st["to_make"]



def test_a_change_that_only_counts_with_the_others_isnt_marked_made_when_they_stop(player, db, sheet):
    """At full hit points a heal alone changes nothing, but after damage in the same batch it does: when D&D Beyond
    ends up with other hit points, the heal waits with the damage instead of counting as made."""
    sheet["removedHitPoints"] = 0
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    for ask in ({"amount": -10}, {"amount": 5}):
        player.post(f"/bridge/hp/{cole.id}", data=ask)
    player.post(f"/bridge/change/{cole.id}", json={"kind": "use", "field": "coin:gp", "delta": 1})
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    sheet["removedHitPoints"] = 7  # neither what askdnd wrote nor what it had
    ddb_bridge.delivered(db, batch["id"], ok=True)
    states = {c["label"]: c["state"] for c in player.get(f"/bridge/state/{cole.id}").json()["changes"]}
    assert [s for label, s in states.items() if "gold" not in label] == ["not_yet", "not_yet"], states

def asleep(db):
    """No one has used askdnd or a sheet for a long time."""
    row, _ = ddb_bridge._wake_row(db)
    row.value = '{"last": 0}'


def counting_reads(monkeypatch, sheet):
    reads = []
    monkeypatch.setattr(characters, "FETCH", lambda _id: reads.append(_id) or copy.deepcopy(sheet))
    monkeypatch.setattr(ddb, "fetch_character_json", lambda _id, timeout=None: reads.append(_id) or copy.deepcopy(sheet))
    return reads


def test_asleep_it_reads_nothing_in_the_background_but_a_save_is_always_recorded(player, db, sheet, monkeypatch):
    """Brett, 2026-10-27: no wasting D&D Beyond's resources when no one is playing, but always active when it needs to
    be. Asleep, the background pull and the hourly check read nothing; a player's save on D&D Beyond is still read,
    recorded, and wakes it."""
    reads = counting_reads(monkeypatch, sheet)
    cole = char(db, "Cole")
    asleep(db)
    player.post("/bridge/heard/75423618?pull=1")
    health = player.get("/bridge/health").json()
    assert reads == [] and health["state"] == "asleep" and health["text"] == "D&D Beyond bridge · asleep"
    assert ddb_bridge.outbox(db, cole) is None

    sheet["removedHitPoints"] = 20  # someone took 6 on D&D Beyond, with no askdnd page open
    player.post("/bridge/heard/75423618")
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert reads and st["hp"]["current"] == 31 and "hit points 37 → 31" in st["log"][0]["text"]
    assert ddb_bridge.awake(db)["awake"]


def test_opening_or_using_askdnd_or_a_sheet_keeps_it_awake_half_an_hour(player, db, sheet, monkeypatch):
    now = [ddb_bridge.time.time()]
    monkeypatch.setattr(ddb_bridge.time, "time", lambda: now[0])
    asleep(db)
    player.post("/bridge/active", json={})  # an askdnd page opened, or someone clicked on one
    assert ddb_bridge.awake(db)["awake"]
    now[0] += ddb_bridge.timers(db)["idle"] - 60
    player.post("/bridge/active", json={"sheet": "75423618"})  # a D&D Beyond sheet opened, or someone used it
    now[0] += ddb_bridge.timers(db)["idle"] - 60
    assert ddb_bridge.awake(db)["awake"]
    now[0] += 120
    assert not ddb_bridge.awake(db)["awake"] and "30 minutes" in ddb_bridge.awake(db)["why"]
    player.post("/bridge/heard/75423618?pull=1")  # (Cole's sheet is open: asleep, the pull reads nothing)
    assert not ddb_bridge.awake(db)["awake"]
    assert player.post(f"/bridge/hp/{char(db, 'Cole').id}", data={"amount": -1}).status_code == 200  # making a change wakes it too
    assert ddb_bridge.awake(db)["awake"]


def test_a_character_page_shows_what_d_and_d_beyond_has_now(player, db, sheet, monkeypatch):
    """Planning in askdnd never starts from an old number: opening a character's page (or their D&D Beyond sheet)
    reads D&D Beyond when askdnd's copy is older than the party's refresh, and not otherwise."""
    from datetime import UTC, datetime, timedelta
    reads = counting_reads(monkeypatch, sheet)
    cole = char(db, "Cole")
    player.get(f"/characters/{cole.id}")
    assert reads == []  # read a moment ago
    sheet["removedHitPoints"] = 20
    cole.snapshot.attempted_at -= timedelta(minutes=3)
    db.commit()
    player.get(f"/characters/{cole.id}")
    assert len(reads) == 1 and ddb_bridge.numbers(char(db, "Cole"))["removed"] == 20
    cole = char(db, "Cole")
    cole.snapshot.attempted_at -= timedelta(minutes=3)
    db.commit()
    player.post("/bridge/active", json={"sheet": "75423618"})
    assert reads.count("75423618") == 2  # (besides the hourly check of the test character)


def test_a_fight_keeps_it_awake_however_quiet_then_it_follows_what_people_do(player, db, sheet, monkeypatch):
    from app import fight
    from app.models import Campaign

    now = [ddb_bridge.time.time()]
    monkeypatch.setattr(ddb_bridge.time, "time", lambda: now[0])
    ddb_bridge.active(db)
    now[0] += 3600  # an hour with no one around
    assert not ddb_bridge.awake(db)["awake"]
    campaign = db.get(Campaign, char(db, "Cole").campaign_id)
    fight.heard(db, campaign, {"round": 1, "turn": 1, "order": [{"key": "t-e1", "name": "Enemy 1", "kind": "monster", "initiative": 15, "active": True}]})
    db.commit()
    assert ddb_bridge.awake(db)["awake"]
    fight.heard(db, campaign, None)
    db.commit()
    assert not ddb_bridge.awake(db)["awake"]


def test_a_change_still_waiting_gives_up_once_its_sheet_goes_quiet(player, db, sheet, monkeypatch):
    """Decided 2026-10-28: a waiting change gives up a few minutes after its sheet was last heard (not hours after
    anyone was around), and is listed to make by hand, so nothing waits all evening at a busy table."""
    now = [ddb_bridge.time.time()]
    monkeypatch.setattr(ddb_bridge.time, "time", lambda: now[0])
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -3}, "Cole took 3")  # then the sheet closed before it was made
    now[0] += 2 * 60
    assert ddb_bridge.awake(db)["awake"] and player.get(f"/bridge/state/{cole.id}").json()["changes"][0]["state"] == "waiting"
    now[0] += 2 * 60  # quiet for longer than the wait timer (3 minutes)
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "waiting" and "wasn't heard for 3 minutes" in st["changes"][0]["error"]  # (for its sheet)
    assert db.scalar(select(BridgeIntent)).state == "not_yet" and st["to_make"] == []


def test_a_change_needs_its_sheet_open_with_the_extension(player, db, sheet):
    """Decided 2026-10-28: askdnd takes a change for D&D Beyond only while that character's sheet can be reached; otherwise
    it says how, and nothing is queued."""
    cole = char(db, "Cole")
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(minutes=5)  # closed a while ago
    db.flush()
    r = player.post(f"/bridge/hp/{cole.id}", data={"amount": -1})
    assert r.status_code == 409 and "can't be reached" in r.json()["detail"] and "make the change on D&D Beyond" in r.json()["detail"]
    assert db.scalar(select(BridgeIntent)) is None  # nothing waits
    player.post("/bridge/heard/75423618?pull=1")  # the extension's pull: open again
    assert player.post(f"/bridge/hp/{cole.id}", data={"amount": -1}).status_code == 200


def test_admins_set_the_timers(admin, player, db, sheet):
    assert admin.get("/manage/bridge").status_code == 200
    admin.post("/manage/bridge", data={"idle": "45", "wait": "x"}, follow_redirects=False)
    assert ddb_bridge.timers(db) == {"idle": 45 * 60, "wait": 3 * 60}  # (kept in range)
    admin.post("/manage/bridge", data={"reset": "1"})
    assert ddb_bridge.timers(db)["idle"] == 30 * 60
    player.post("/manage/bridge", data={"idle": "5"})
    assert ddb_bridge.timers(db)["idle"] == 30 * 60  # only admins


def test_the_bridge_page_says_what_each_connection_can_change(admin, sheet, db):
    """Brett, 2026-11-04: Manage › askdnd › D&D Beyond bridge has a matrix of what the player's own sheet and the DM can
    each change, and how each comes about. Every kind of change the bridge makes (ddb_fields) is in one row, and every
    run it names is a live test run (each run again --via-dm every night)."""
    import os
    import re

    here = os.path.dirname(__file__)
    fields = open(os.path.join(here, "..", "app", "ddb_fields.py")).read()
    made = set(re.findall(r'kind == "(\w+)"', fields)) | {k for pair in re.findall(r'kind in \("(\w+)", "(\w+)"\)', fields) for k in pair}
    rows = [k for _, kinds, *_ in ddb_bridge.CONNECTIONS for k in kinds]
    assert sorted(rows) == sorted(set(rows)) and set(rows) == made
    runs = set(re.findall(r'"([a-z-]+)": [a-z_]+', open(os.path.join(here, "..", "scripts", "real_table.py")).read().split("RUNS = {")[1].split("}")[0]))
    assert {r for _, _, own, _ in ddb_bridge.CONNECTIONS for r in own} <= runs and "dm-backup" in runs
    page = admin.get("/manage/bridge").text
    assert "What each connection can change" in page and page.count('<tr><td class="dt-title">') >= len(ddb_bridge.CONNECTIONS)
    assert "Rolls into D&amp;D Beyond's Game Log" in page and "Through the DM" in page and "Neither" in page
    # Health is Right now's first row with what to do, and each check asks first (Brett's pick BR1, Nov 25)
    now = page.split("data-bridge-now")[1].split("</dl>")[0]
    assert "data-bridge-health" in now and "data-bridge-todo" in now and "data-br-check" in now and "title-action" not in page.split("data-bridge-now")[0].split('class="title-row"')[1]
    assert 'data-br-check-all data-confirm-go="Check everything" data-confirm="' in page and 'data-confirm="Put every timer back' in page
    assert "todo" in ddb_bridge.health(db)


def test_a_batch_no_sheet_ever_answers_for_stops_after_three_tries(player, db, sheet, monkeypatch):
    """A tab left from before the extension was reloaded takes nothing: the offer counts as a try, and after
    MAX_ATTEMPTS the change is listed to make by hand instead of being offered forever."""
    monkeypatch.setattr(ddb_bridge, "SENDING_SECONDS", -1)
    cole = char(db, "Cole")
    drink(db, cole)
    for _ in range(ddb_bridge.MAX_ATTEMPTS + 1):
        ddb_bridge.outbox(db, cole)  # offered, never answered
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "not_yet" and "The sheet didn't answer" in st["changes"][0]["error"]


# ------------------------------------------------------------------ everything a player changes in play


def cole_field(db, field):
    return ddb_fields.value(char(db, "Cole").snapshot.raw, field)


SOUL_COIN, BAG, QUIVER, LUCKSTONE, ROD = 992695540, 340867412, 358545286, 819724150, 758020411
CHANGES = [  # what a page asks for, the sheet's own request it becomes (seen on Vi's sheet, 2026-10-27), the field after
    ({"kind": "death", "fail": 1}, "PUT", "life/death-saves", {"failCount": 1, "successCount": 0}, "death", {"failCount": 1, "successCount": 0}),
    ({"kind": "set", "field": "inspiration", "value": False}, "PUT", "character/inspiration", {"inspiration": False}, "inspiration", False),
    ({"kind": "set", "field": "condition:1", "value": True}, "PUT", "condition", {"id": 1, "level": None, "totalHp": 51}, "condition:1", True),
    ({"kind": "set", "field": "exhaustion", "value": 2}, "PUT", "condition", {"id": 4, "level": 2, "totalHp": 51}, "exhaustion", 2),
    ({"kind": "short_rest", "spend": {"184968818": 2}}, "POST", "character/rest/short",
     {"classHitDiceUsed": {"184968818": 2}, "resetMaxHpModifier": False}, "hitdice:184968818", 2),
    ({"kind": "use", "field": "slot:2", "delta": 1}, "PUT", "spell/slots", {"level2": 1}, "slot:2", 1),
    ({"kind": "use", "field": "pact:1", "delta": 1}, "PUT", "spell/pact-magic", {"level1": 1}, "pact:1", 1),
    ({"kind": "use", "field": "uses:9414013", "delta": 1}, "PUT", "action/limited-use", {"id": "9414013", "uses": 1}, "uses:9414013", 1),
    ({"kind": "set", "field": f"equipped:{ROD}", "value": False}, "PUT", "inventory/item/equipped", {"id": ROD, "value": False}, f"equipped:{ROD}", False),
    ({"kind": "set", "field": f"attuned:{LUCKSTONE}", "value": False}, "PUT", "inventory/item/attuned", {"id": LUCKSTONE, "value": False}, f"attuned:{LUCKSTONE}", False),
    ({"kind": "use", "field": f"charges:{SOUL_COIN}", "delta": 2}, "PUT", "inventory/item/charge", {"id": SOUL_COIN, "uses": 2, "charges": 2}, f"charges:{SOUL_COIN}", 2),
    ({"kind": "use", "field": "coin:gp", "delta": -54}, "PUT", "inventory/currency/gold", {"amount": 600}, "coin:gp", 600),
    ({"kind": "set", "field": f"container:{ROD}", "value": BAG}, "PUT", "inventory/item/move",
     {"id": ROD, "containerEntityId": BAG, "containerEntityTypeId": 1439493548}, f"container:{ROD}", BAG),
    ({"kind": "remove_item", "item": QUIVER}, "DELETE", "inventory/item", {"id": QUIVER}, f"item:{QUIVER}", None),
    ({"kind": "add_item", "item": POTION, "quantity": 1}, "POST", "inventory/item", {}, "add:8960641", 3),
]


@pytest.mark.parametrize("ask,method,path,body,field,after", CHANGES, ids=[c[0]["kind"] + " " + c[4] for c in CHANGES])
def test_every_change_a_player_makes_goes_as_the_sheets_own_request(player, db, sheet, monkeypatch, ask, method, path, body, field, after):
    """Roadmap step 3 (Brett, 2026-10-27: everything a player changes in play, checked against DDB Importer's list):
    each change is the sheet's own request, read back from D&D Beyond before askdnd counts it."""
    sheet["pactMagic"] = [{"level": 1, "used": 0, "available": 1}]
    most = ddb_sheet.most  # (Cole isn't a Warlock: give him one Pact Magic slot)
    monkeypatch.setattr(ddb_sheet, "most", lambda data, kind, ref: 1 if kind == "pact" else most(data, kind, ref))
    sheet["classes"][0]["hitDiceUsed"] = 0
    characters.refresh(db, char(db, "Cole"))
    cole = char(db, "Cole")
    st = player.post(f"/bridge/change/{cole.id}", json=ask)
    assert st.status_code == 200, st.text
    assert st.json()["changes"][0]["state"] == "waiting" and st.json()["changes"][0]["label"].startswith("Cole: ")
    batch = ddb_bridge.outbox(db, cole)
    op = batch["ops"][0]
    assert (op["method"], op["path"]) == (method, f"/character/v5/{path}") and (method, op["path"]) in ddb_fields.WRITES
    assert op["body"]["characterId"] == 75423618 and body.items() <= op["body"].items()
    assert op["read"] == ddb_fields.steps(field) and op["to"] == after
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True)
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"] == [] and st["log"][0]["state"] == "live" and cole_field(db, field) == after


def test_an_added_item_is_d_and_d_beyonds_own(player, db, sheet):
    """Another of an item the character has: D&D Beyond's own definition, carried by the character."""
    cole = char(db, "Cole")
    player.post(f"/bridge/change/{cole.id}", json={"kind": "add_item", "item": POTION, "quantity": 2})
    op = ddb_bridge.outbox(db, cole)["ops"][0]
    assert op["body"]["equipment"] == [{"containerEntityId": 75423618, "containerEntityTypeId": 1581111423, "entityId": 8960641,
                                        "entityTypeId": 112130694, "quantity": 2}]
    assert (op["from"], op["to"]) == (2, 4)  # how many Potions of Healing in all: a repeat never adds twice


def test_hit_dice_are_spent_as_a_short_rest_that_goes_first(player, db, sheet):
    """D&D Beyond spends Hit Dice only in a Short Rest, which restores what a Short Rest restores: it's written first,
    so a use in the same batch lands after it, and what the rest restored isn't logged as D&D Beyond's own change."""
    cole = char(db, "Cole")
    next(a for a in sheet["actions"]["class"] if a["id"] == "9414030")["limitedUse"]["numberUsed"] = 2  # Focus Points spent
    characters.refresh(db, cole)
    player.post(f"/bridge/change/{cole.id}", json={"kind": "use", "field": "uses:9414013", "delta": 1})
    player.post(f"/bridge/change/{cole.id}", json={"kind": "short_rest", "spend": {"194083739": 1}})
    batch = ddb_bridge.outbox(db, cole)
    assert [op["field"] for op in batch["ops"]] == ["hitdice:194083739", "uses:9414013"]
    make(sheet, batch)
    next(a for a in sheet["actions"]["class"] if a["id"] == "9414030")["limitedUse"]["numberUsed"] = 0  # the rest restored them
    ddb_bridge.delivered(db, batch["id"], ok=True)
    log = player.get(f"/bridge/state/{cole.id}").json()["log"]
    assert [entry["state"] for entry in log] == ["live", "live", "seen"]  # (the seen one: the Focus Points spent above)
    assert "a Short Rest, spending 1 Hit Die" in log[0]["text"] + log[1]["text"] and "2 used → 0 used" not in log[2]["text"]


def test_a_change_with_no_room_left_says_why_and_lists_nothing_to_write(player, db, sheet):
    """How many a slot, a use or a charge can be is worked out from the sheet, never taken from the page."""
    cole = char(db, "Cole")
    player.post(f"/bridge/change/{cole.id}", json={"kind": "use", "field": "slot:1", "delta": 5, "max": 99})  # Cole has 4
    assert ddb_bridge.outbox(db, cole) is None
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "not_yet" and "no room" in st["changes"][0]["error"]
    player.post(f"/bridge/dismiss/{st['changes'][0]['id']}")
    player.post(f"/bridge/change/{cole.id}", json={"kind": "use", "field": "uses:9414015", "delta": 2})  # 1 use
    assert ddb_bridge.outbox(db, cole) is None
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "not_yet" and "no room" in st["changes"][0]["error"]
    player.post(f"/bridge/dismiss/{st['changes'][0]['id']}")
    # a change and its undo before D&D Beyond had it: nothing to write, done
    player.post(f"/bridge/change/{cole.id}", json={"kind": "use", "field": "coin:gp", "delta": 5})
    player.post(f"/bridge/change/{cole.id}", json={"kind": "set", "field": "inspiration", "value": False})
    player.post(f"/bridge/change/{cole.id}", json={"kind": "use", "field": "coin:gp", "delta": -5})
    player.post(f"/bridge/change/{cole.id}", json={"kind": "set", "field": "inspiration", "value": True})
    assert ddb_bridge.outbox(db, cole) is None
    assert player.get(f"/bridge/state/{cole.id}").json()["changes"] == []


@pytest.mark.parametrize("ask", [
    {"kind": "set", "field": "hp", "value": 3}, {"kind": "set", "field": "condition:99", "value": True},
    {"kind": "set", "field": "exhaustion", "value": 7}, {"kind": "set", "field": "inspiration", "value": "yes"},
    {"kind": "use", "field": "coin:gp", "delta": 1.5}, {"kind": "use", "field": "xp", "delta": 100},
    {"kind": "set", "field": f"container:{ROD}", "value": POTION}, {"kind": "remove_item", "item": 1},
    {"kind": "short_rest", "spend": {"1": 1}}, {"kind": "rename", "value": "Sarkas"},
    {"kind": "set", "field": "prepared:21171650", "value": False}, {"kind": "use", "field": "slot:4", "delta": 1}])
def test_only_changes_the_bridge_can_make_are_taken(player, db, sheet, ask):
    """Left out on purpose (Brett, 2026-10-27): experience points, custom names and custom items."""
    assert player.post(f"/bridge/change/{char(db, 'Cole').id}", json=ask).status_code == 400


def test_what_changed_on_d_and_d_beyond_is_said_in_words(player, db, sheet):
    sheet["deathSaves"]["failCount"] = 1
    sheet["conditions"] = [{"id": 12, "level": None}]
    sheet["currencies"]["gp"] = 650
    sheet["inventory"] = [i for i in sheet["inventory"] if i["id"] != QUIVER]
    sheet["inventory"].append({**copy.deepcopy(sheet["inventory"][5]), "id": 4242, "quantity": 1})
    st = player.post("/bridge/heard/75423618").json()
    text = st["log"][0]["text"]
    for said in ("Death Saving Throws 0 successes, 0 failures → 0 successes, 1 failures", "Prone off → on", "gold 654 → 650",
                 "Potion of Healing added (×1)", "Quiver removed"):
        assert said in text


def test_the_full_check_takes_one_of_each_out_and_puts_everything_back(admin, db, sheet, monkeypatch):
    """Manage › askdnd › D&D Beyond bridge › Check everything: every kind of change the test character can take, out
    and back, each confirmed by read-back; the test character ends as it began."""
    monkeypatch.setattr(ddb_bridge, "TEST_DDB_ID", "75423618")
    monkeypatch.setattr(ddb_bridge, "TEST_ITEM", "Potion of Healing")
    monkeypatch.setattr(ddb, "fetch_character_json", lambda _id, timeout=None: copy.deepcopy(sheet))
    cole = char(db, "Cole")
    owned_by(db, cole, "admin@example.com")
    before = ddb_fields.tracked(copy.deepcopy(sheet))
    admin.post("/bridge/hello", json={"sheets": ["75423618"]})
    assert admin.post("/bridge/check?full=1").json()["text"] == "D&D Beyond · checking…"
    out = ddb_bridge.outbox(db, cole)
    kinds = {op["field"].split(":")[0] for op in out["ops"]}
    assert {"hp", "item", "death", "inspiration", "condition", "exhaustion", "coin", "hitdice", "uses", "charges",
            "equipped", "attuned", "container", "bagcoin"} <= kinds
    make(sheet, out)
    ddb_bridge.delivered(db, out["id"], ok=True)
    back = ddb_bridge.outbox(db, cole)
    make(sheet, back)
    ddb_bridge.delivered(db, back["id"], ok=True)
    assert ddb_fields.tracked(sheet) == before
    assert admin.get("/bridge/health").json()["text"] == "D&D Beyond · working"


def test_a_check_stopped_part_way_settles_what_landed_and_puts_it_back(admin, db, sheet, monkeypatch):
    """Seen on Vi (2026-10-27): one field D&D Beyond held at a value askdnd couldn't explain stopped the whole batch, and
    the rest, which had landed, was listed to make again (a hit point taken twice). Now what landed is made, only the
    unexplained field is listed to make by hand, and the check puts back what it changed."""
    monkeypatch.setattr(ddb_bridge, "TEST_DDB_ID", "75423618")
    monkeypatch.setattr(ddb_bridge, "TEST_ITEM", "Potion of Healing")
    monkeypatch.setattr(ddb, "fetch_character_json", lambda _id, timeout=None: copy.deepcopy(sheet))
    cole = char(db, "Cole")
    owned_by(db, cole, "admin@example.com")
    before = ddb_fields.tracked(copy.deepcopy(sheet))
    admin.post("/bridge/hello", json={"sheets": ["75423618"]})
    admin.post("/bridge/check?full=1")
    out = ddb_bridge.outbox(db, cole)
    make(sheet, out)
    sheet["conditions"] = [c for c in sheet["conditions"] if c["id"] != ddb_fields.EXHAUSTION] + [{"id": ddb_fields.EXHAUSTION, "level": 3}]
    ddb_bridge.delivered(db, out["id"], ok=True)
    st = admin.get(f"/bridge/state/{cole.id}").json()
    assert [c["label"] for c in st["changes"] if c["state"] == "not_yet"] == ["Check: Exhaustion level 1"]
    assert st["to_make"] == ["Exhaustion level 1 (D&D Beyond has level 3)"]
    back = ddb_bridge.outbox(db, cole)
    assert {op["field"] for op in back["ops"]} >= {"hp", "death", "inspiration"} and "exhaustion" not in {op["field"] for op in back["ops"]}
    make(sheet, back)
    ddb_bridge.delivered(db, back["id"], ok=True)
    assert {f: v for f, v in ddb_fields.tracked(sheet).items() if f != "exhaustion"} == {f: v for f, v in before.items() if f != "exhaustion"}
    assert admin.get("/bridge/health").json()["text"] == "D&D Beyond · check failed"


def test_askdnd_and_the_extension_read_every_kind_of_field_the_same_way():
    """The steps ddb-page.js `pick` follows too: a list picked by id or level (as text), a dict's lists joined, a sum, presence."""
    data = {"actions": {"race": [], "class": [{"id": "9", "limitedUse": {"numberUsed": 2}}], "item": None},
            "conditions": [{"id": 12, "level": None}],
            "spellSlots": [{"level": 1, "used": 1}], "inventory": [{"id": 1, "quantity": 2, "definition": {"id": 7}},
                                                                    {"id": 2, "quantity": 3, "definition": {"id": 7}}]}
    assert [ddb_fields.value(data, f) for f in ("uses:9", "condition:12", "condition:1", "exhaustion", "slot:1", "add:7", "add:8")] \
        == [2, True, False, 0, 1, 5, 0]


def test_every_check_askdnd_sends_the_extension_is_one_it_can_read():
    """Nov 5 (feedback 17): the server's reader learned `count` for a new familiar form, the extension's never did, and
    every Find Familiar with a new form was refused as "changed". Every field's check is sent in steps the extension's
    `pick` follows (ddb_fields.wire), and the extension still follows each of those."""
    import os
    import re

    here = os.path.dirname(__file__)
    src = open(os.path.join(here, "..", "app", "ddb_fields.py")).read()
    kinds = set(re.findall(r'^        "(\w+)": \[', src.split("def steps")[1].split("}[kind]")[0], re.M))
    page = open(os.path.join(here, "..", "extension", "askdnd-bridge", "ddb-page.js")).read().split("function pick")[1].split("const same")[0]
    assert all(f"'{k}' in s" in page for k in ddb_fields.EXTENSION_READS)
    special = {"or", "present", "read", "sum", "count", "prefix"}  # (every step app/ddb_fields.py `pick` treats specially)

    def unread(st):
        for x in st:
            if isinstance(x, dict):
                if "read" in x:
                    yield from (y for v in x["read"].values() for y in unread(v))
                elif set(x) & special - set(ddb_fields.EXTENSION_READS):
                    yield x

    for k in sorted(kinds):
        field = k if k in ("hp", "death", "inspiration", "exhaustion") else f"{k}:1" if k != "prep" else "prep:1:2"
        read, _, _ = ddb_fields.wire(field, {}, 0, 1)
        assert not list(unread(read)), (k, read)


def test_a_new_familiar_form_is_checked_so_the_extension_can_tell():
    """Adding one to the Familiar group (2) adds 2 to the sum of that monster's group ids, whatever else of it is there
    (here: a Wild Shape form, group 13)."""
    before = {"creatures": [{"groupId": 13, "definition": {"id": 99}}, {"groupId": 2, "definition": {"id": 5}}]}
    after = {"creatures": before["creatures"] + [{"groupId": 2, "definition": {"id": 99}}]}
    read, frm, to = ddb_fields.wire("familiar_add:99", before, 0, 1)
    assert (frm, to) == (13, 15) and ddb_fields.pick(before, read) == frm and ddb_fields.pick(after, read) == to
    assert ddb_fields.value(after, "familiar_add:99") == 1  # (askdnd's own reading, as before)
    assert ddb_fields.name({}, "familiar_add:99") == "familiar forms on Extras"


MASTERY_SHEET = {  # (Big C (twin)'s Weapon Mastery feat as D&D Beyond holds it, Nov 30: a choice's key grows a part each time it's set)
    "id": 7, "bonusHitPoints": None, "customItems": [{"id": 37731374, "name": "Beasty Bone"}],
    "choices": {"feat": [{"id": "3-261841-128040534", "type": 3, "componentId": 1789212, "optionValue": 4496701},
                         {"id": "3-261842", "type": 3, "componentId": 1789212, "optionValue": None},
                         {"id": "3-9-1", "type": 3, "componentId": 555, "optionValue": 1}],
                "choiceDefinitions": [{"id": "1088085227-3", "options": [{"id": 4496701, "label": "Longsword (Sap)"},
                                                                         {"id": 4496688, "label": "Greataxe (Cleave)"}]}]}}


def test_a_weapon_mastery_is_the_weapon_mastery_feats_choice_under_its_key_as_it_is_now():
    """Roadmap item 19 (recorded Nov 30, docs/plans/2026-11-30-bridge-update-recorded.md): a mastery is one of the Weapon
    Mastery feat's choices; askdnd names it by the key it starts with, and sends the key D&D Beyond has now."""
    import copy
    assert ddb_fields.masteries(MASTERY_SHEET) == ["3-261841", "3-261842"]  # (another feat's choice isn't one)
    assert ddb_fields.value(MASTERY_SHEET, "mastery:3-261841") == 4496701
    op = ddb_fields.write(7, "mastery:3-261841", 4496688, MASTERY_SHEET)
    assert (op["method"], op["path"]) in ddb_fields.WRITES and op["path"].endswith("/feat/choice")
    assert op["body"] == {"characterId": 7, "id": 1789212, "type": 3, "choiceKey": "3-261841-128040534", "choiceValue": 4496688}
    unset = ddb_fields.write(7, "mastery:3-261842", 4496701, MASTERY_SHEET)
    assert unset["body"]["choiceKey"] == "3-261842"
    with pytest.raises(ValueError):  # (a mastery no longer on the sheet: never written by its short key)
        ddb_fields.write(7, "mastery:3-777", 4496701, MASTERY_SHEET)
    with pytest.raises(ValueError):  # (D&D Beyond doesn't clear one: a slot always holds a weapon once chosen)
        ddb_fields.write(7, "mastery:3-261841", None, MASTERY_SHEET)
    shown = copy.deepcopy(MASTERY_SHEET)
    ddb_fields.put(shown, "mastery:3-261841", 4496688)
    assert ddb_fields.value(shown, "mastery:3-261841") == 4496688
    assert ddb_fields.changed(MASTERY_SHEET, "mastery:3-261841", 4496701, 4496688) == "weapon mastery Longsword (Sap) → Greataxe (Cleave)"
    assert "mastery:3-261842" in ddb_fields.tracked(MASTERY_SHEET)


def test_the_hit_point_maximums_bonus_and_a_custom_item_are_the_sheets_own_requests():
    """Roadmap item 19: Aid's bonus is the sheet's Hit Point Max Modifier (none back to null), and a homebrew item given
    is a custom item, taken back by its id."""
    import copy
    assert ddb_fields.value(MASTERY_SHEET, "hpbonus") == 0
    op = ddb_fields.write(7, "hpbonus", 5, MASTERY_SHEET)
    assert op["path"].endswith("/life/hp/bonus") and op["body"] == {"characterId": 7, "bonusHitPoints": 5}
    none = ddb_fields.write(7, "hpbonus", 0, MASTERY_SHEET)
    assert none["body"]["bonusHitPoints"] is None
    assert ddb_fields.show(MASTERY_SHEET, "hpbonus", 5) == "Hit Point maximum bonus +5"
    give = ddb_fields.write(7, "customitem:Moonblade", 1, MASTERY_SHEET, {"description": "<p>Glows.</p>"})
    assert (give["method"], give["path"]) in ddb_fields.WRITES and give["method"] == "POST"
    assert give["body"] | {} == {"characterId": 7, "name": "Moonblade", "description": "<p>Glows.</p>", "quantity": 1, "cost": None, "weight": None, "notes": None}
    back = ddb_fields.write(7, "customitem:Beasty Bone", 0, MASTERY_SHEET)
    assert (back["method"], back["body"]) == ("DELETE", {"characterId": 7, "id": 37731374})
    assert ddb_fields.value(MASTERY_SHEET, "customitem:Beasty Bone") is True and ddb_fields.value(MASTERY_SHEET, "customitem:Moonblade") is False
    shown = copy.deepcopy(MASTERY_SHEET)
    ddb_fields.put(shown, "customitem:Moonblade", 1)
    ddb_fields.put(shown, "customitem:Beasty Bone", 0)
    assert [x["name"] for x in shown["customItems"]] == ["Moonblade"]
    with pytest.raises(ValueError):
        ddb_fields.write(7, "customitem:Moonblade", 0, MASTERY_SHEET)


def test_the_extension_sets_no_feat_choice_but_weapon_masterys():
    """A standing rule (the bridge only makes askdnd's own changes, foundations F2): the extension refuses a feat choice
    for any feat but Weapon Mastery, whatever the page asks."""
    from pathlib import Path
    js = (Path(__file__).parent.parent / "extension/askdnd-bridge/ddb-page.js").read_text()
    assert f"const WEAPON_MASTERY = {ddb_fields.WEAPON_MASTERY};" in js
    assert "op.path.endsWith('/feat/choice') && Number(op.body.id) !== WEAPON_MASTERY" in js
    # (and it sends the choice's key as its own fresh read has it: D&D Beyond renames it each time it's set, review of PR 603)
    assert "String(x.id).startsWith(key + '-')" in js.split("for (const op of todo)")[1].split("await call(")[0]


def ddb_roll(rid="r-1", scope="gameId", kind="check", how="", values=(14,), constant=5, total=19, action="Stealth", target=None):
    """A finished roll as the sheet sends it to D&D Beyond's game log (seen on Vi's sheet, 2026-10-27). D&D Beyond's
    user 101 is the roller; rolled to one person, `target` is who."""
    return {"id": rid, "action": action, "scope": scope, "user": 101, "target": target, "rolls": [{
        "diceNotation": {"constant": constant, "set": [{"count": len(values), "dieType": "d20", "operation": 0,
                                                        "dice": [{"dieType": "d20", "dieValue": v} for v in values]}]},
        "rollKind": how, "rollType": kind, "result": {"constant": constant, "text": "", "total": total, "values": list(values)}}]}


def test_a_roll_made_on_d_and_d_beyond_comes_into_table_rolls_once(player, dm, db, sheet):
    """Roadmap step 3e (Brett, 2026-10-27): a roll made on D&D Beyond by habit still reaches the table, marked "on
    D&D Beyond"; heard, and kept once (askdnd's own rolls go the other way, app/gamelog.py)."""
    from app.models import TableRoll
    player.post("/bridge/roll/75423618", json=ddb_roll(how="advantage", values=(4, 14)))
    player.post("/bridge/roll/75423618", json=ddb_roll(how="advantage", values=(4, 14)))  # heard twice, recorded once
    rows = db.scalars(select(TableRoll)).all()
    assert len(rows) == 1 and (rows[0].kind, rows[0].mode, rows[0].kept, rows[0].total, rows[0].formula) == ("check", "adv", 14, 19, "2d20+5")
    html = dm.get("/rolls").text
    assert "Stealth" in html and "on D&amp;D Beyond" in html
    assert "roll-follow" not in player.get("/rolls").text  # only shown: no reroll or added die on D&D Beyond's dice

    player.post("/bridge/roll/75423618", json=ddb_roll(rid="r-2", scope="userId", target=101, action="Perception"))  # to self
    assert "Perception" not in dm.get("/rolls").text
    player.post("/bridge/roll/75423618", json=ddb_roll(rid="r-4", scope="userId", target=202, action="Insight"))  # to the DM
    assert db.scalar(select(TableRoll.visibility).where(TableRoll.ddb_roll_id == "r-4")) == "dm"
    set_role(db, "dm@example.com")
    assert "Insight" in dm.get("/rolls").text
    assert dm.post("/bridge/roll/75423618", json=ddb_roll(rid="r-3")).json() == {"ok": False}  # only the player's own browser


def test_the_extension_makes_only_the_requests_askdnd_knows():
    """The extension's own list of requests (ddb-page.js WRITES) is askdnd's (ddb_fields.WRITES): a page can't ask it for
    anything else, and nothing askdnd writes is refused there."""
    import re
    from pathlib import Path
    js = (Path(__file__).parent.parent / "extension/askdnd-bridge/ddb-page.js").read_text()
    listed = js[js.index("const WRITES"):js.index("]);", js.index("const WRITES"))]
    assert {tuple(w.split(" ", 1)) for w in re.findall(r"'([A-Z]+ /[^']+)'", listed)} == ddb_fields.WRITES


def test_the_store_copy_of_the_extension_is_for_askdnds_own_sites(tmp_path, monkeypatch):
    """The Chrome Web Store's copy (scripts/build_extension.py) leaves out localhost, holds every file its manifest
    names, and the extension takes a key only from the askdnd sites its manifest lists."""
    import json
    import re
    import zipfile
    from pathlib import Path

    from scripts import build_extension

    monkeypatch.setattr(build_extension, "OUT", tmp_path)
    with zipfile.ZipFile(build_extension.build()) as z:
        store = json.loads(z.read("manifest.json"))
        names = set(z.namelist())
    assert "localhost" not in json.dumps(store) and "README.md" not in names
    assert len(store["description"]) <= 132  # the Chrome Web Store's limit (it refuses the upload)
    assert {"icons/icon-128.png", "background.js", "ddb.js", "ddb-page.js", "askdnd.js", "vtt.js", "vtt-page.js"} <= names
    src = Path(__file__).parent.parent / "extension/askdnd-bridge"
    manifest = json.loads((src / "manifest.json").read_text())
    sites = re.search(r"const SITES = \[([^\]]*)\]", (src / "background.js").read_text()).group(1)
    on_askdnd = next(c for c in manifest["content_scripts"] if c["js"] == ["askdnd.js"])
    assert {s.strip(" '") for s in sites.split(",")} == {p.removesuffix("/*") for p in on_askdnd["matches"]}


def test_the_pages_tick_draws_the_pill_while_your_sheet_isnt_connected(player, db, sheet):
    """The tick draws the pill with no page around it; beta's failed here for a player waiting to connect (ASKDND-V2-6)."""
    cole = char(db, "Cole")
    cole.sheet_heard_at = None
    db.flush()
    assert tone(player.post(f"/live/sync?c={cole.id}").text) == "bad"  # (the pill's own answer, from the page's tick)


def test_the_live_pill_says_whether_your_sheet_is_connected_or_has_something_to_make_by_hand(player, db, sheet):
    """The Live pill answers one question (docs/mockups/table-without-modes.html): connected while the bridge hears your
    sheet, something to make by hand when a change couldn't be made, else what to do to connect."""
    cole = char(db, "Cole")
    pill = lambda: player.get(f"/characters/{cole.id}").text.split('id="live-pill"')[1].split("</button>")[0]
    cole.sheet_heard_at = None  # no extension yet
    db.flush()
    assert tone(pill()) == "bad"
    player.post("/bridge/heard/75423618?pull=1")  # the extension's pull: the sheet can be reached
    assert tone(pill()) == "step" and " dot" in pill().split(">")[0]  # connected: the dot alone (Nov 13)
    drink(db, cole)
    db.scalar(select(BridgeIntent)).state = "not_yet"
    db.flush()
    assert "1 didn&#39;t go through" in pill()
    cole.sheet_heard_at -= timedelta(minutes=5)  # the sheet was closed a while ago
    db.scalar(select(BridgeIntent)).state = "dismissed"
    db.flush()
    assert "Connected to" not in pill()


def _gave_up(db, player, cole, monkeypatch, now):
    """Cole took 3 in askdnd, then his sheet closed before it was made: after the wait timer it's listed to make."""
    now[0] -= 4 * 60  # (it started then, so the reads made now come after)
    monkeypatch.setattr(ddb_bridge.time, "time", lambda: now[0])
    cole.sheet_heard_at = datetime.fromtimestamp(now[0], UTC)
    ddb_bridge.add(db, cole, "hp", {"amount": -3}, "Cole took 3")
    now[0] += 4 * 60
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert st["changes"][0]["state"] == "waiting" and "as soon as the sheet is open again" in st["changes"][0]["error"]
    assert st["to_make"] == []  # it waits for the sheet, not for a person (making it by hand too would make it twice)
    cole.sheet_heard_at = datetime.fromtimestamp(now[0], UTC)  # (the sheet is open again from here)
    db.flush()


def test_a_change_that_gave_up_is_made_by_itself_once_its_sheet_is_open_again(player, db, sheet, monkeypatch):
    """Decided 2026-10-28: no button and no making it by hand: the sheet's next read sends it."""
    cole, now = char(db, "Cole"), [ddb_bridge.time.time()]
    _gave_up(db, player, cole, monkeypatch, now)
    st = player.post("/bridge/heard/75423618?pull=1").json()  # the extension's pull, D&D Beyond still at 37
    assert st["changes"][0]["state"] == "waiting" and st["to_make"] == []
    batch = ddb_bridge.outbox(db, cole)
    assert [op["body"]["removedHitPoints"] for op in batch["ops"]] == [17]  # 37 → 34


def test_a_change_made_by_hand_on_d_and_d_beyond_is_ticked_off(player, db, sheet, monkeypatch):
    cole, now = char(db, "Cole"), [ddb_bridge.time.time()]
    _gave_up(db, player, cole, monkeypatch, now)
    sheet["removedHitPoints"] = 17  # the player made it on D&D Beyond: 34
    st = player.post("/bridge/heard/75423618").json()
    assert st["changes"] == [] and st["to_make"] == []  # never asked twice
    assert st["log"][0]["text"] == "Cole took 3 (made on D&D Beyond)"


def test_if_d_and_d_beyond_changed_meanwhile_askdnd_doesnt_guess_and_never_asks_twice(player, db, sheet, monkeypatch):
    cole, now = char(db, "Cole"), [ddb_bridge.time.time()]
    _gave_up(db, player, cole, monkeypatch, now)
    sheet["removedHitPoints"] = 21  # something else happened on D&D Beyond: 30
    st = player.post("/bridge/heard/75423618").json()
    assert st["changes"][0]["state"] == "not_yet" and "D&D Beyond changed since" in st["changes"][0]["error"]
    assert st["to_make"] == ["Hit points 34 (D&D Beyond has 30)"]  # now one for a person: the end result it wanted, not 3 more off


def test_marking_askdnd_awake_never_waits_for_another_request(db_engine):
    """Sentry ASKDND-V2-4 (2026-10-29): ending a condition and the extension's check-in deadlocked over the bridge's
    awake timer, each holding what the other wanted. A request that finds another one marking it right now skips it."""
    import time

    from sqlalchemy import delete, text
    from sqlalchemy.orm import Session

    from app.models import ToolSetting

    with Session(db_engine) as setup:
        setup.merge(ToolSetting(key=ddb_bridge.AWAKE_KEY, value='{"last": 0}'))
        setup.commit()
    try:
        with Session(db_engine) as holder, Session(db_engine) as other:
            holder.execute(select(ToolSetting).where(ToolSetting.key == ddb_bridge.AWAKE_KEY).with_for_update())  # marking it now
            other.execute(text("SET lock_timeout = '2s'"))  # (waiting would fail here instead of hanging)
            start = time.monotonic()
            ddb_bridge.active(other)
            other.commit()
            assert time.monotonic() - start < 1
            holder.rollback()
        with Session(db_engine) as s:  # nobody else marking it: it's marked
            ddb_bridge.active(s)
            s.commit()
            assert ddb_bridge._wake_row(s)[1]["last"] > time.time() - 5
            ddb_bridge.active(s)  # again at once: not written again (15 seconds)
            assert not s.dirty
    finally:
        with Session(db_engine) as s:
            s.execute(delete(ToolSetting).where(ToolSetting.key == ddb_bridge.AWAKE_KEY))
            s.commit()


def test_the_batch_lock_never_waits_on_a_new_changes_character_link():
    """Sentry ASKDND-V2-5 (2026-10-29): the batch lock is FOR NO KEY UPDATE. FOR UPDATE waited on the light hold a new
    bridge change takes on its character's row, while that request waited on the lock's own update, and they deadlocked."""
    from sqlalchemy.dialects import postgresql

    seen = []

    class Db:
        def execute(self, stmt):
            seen.append(str(stmt.compile(dialect=postgresql.dialect())))

    ddb_bridge._lock(Db(), 9)
    assert seen and seen[0].endswith("FOR NO KEY UPDATE")


def test_a_closed_sheet_tells_open_pages_at_once(player, db, sheet, monkeypatch):
    """Brett, 2026-10-30: the sheet closed and pages kept saying Connected: askdnd noted it and told nobody."""
    from app import realtime

    sent = []
    monkeypatch.setattr(realtime, "publish", lambda campaign_id, kind, **data: sent.append((kind, data)))
    cole = char(db, "Cole")
    player.post("/bridge/heard/75423618?pull=1")
    sent.clear()
    player.post("/bridge/closed/75423618")
    assert ("character", {"id": cole.id}) in sent and not ddb_bridge.reachable(cole)
    pill = player.get(f"/characters/{cole.id}").text.split('id="live-pill"')[1].split("</button>")[0]
    assert tone(pill) == "bad"
    sent.clear()
    player.post("/bridge/heard/75423618?pull=1")  # back: said once
    assert ("character", {"id": cole.id}) in sent
    sent.clear()
    player.post("/bridge/heard/75423618?pull=1")  # still there: not news
    assert ("character", {"id": cole.id}) not in sent


def test_someone_with_no_character_sees_how_many_sheets_are_connected(player, dm, db, sheet):
    """Brett, 2026-10-30: the DM's pill said Connected to D&D Beyond from someone else's sheet, with no extension."""
    from tests.roles import set_role

    set_role(db, "dm@example.com", "dm")
    player.post("/bridge/closed/75423618")
    pill = lambda: dm.get("/c/main/").text.split('id="live-pill"')[1].split("</button>")[0]
    assert "1 of 2 sheets" in pill() and 'live-ago sr">Connected<' not in pill() and " step" not in pill().split(">")[0]
    player.post("/bridge/heard/75423618?pull=1")
    assert 'live-ago sr">Connected<' in pill() and " step dot" in pill().split(">")[0]  # every sheet: the link alone
    assert 'data-link="whole"' in pill()  # (the chain link, whole: Brett chose it, Nov 16)


def test_the_pill_says_how_long_a_sheet_counts_as_open_and_the_window_links_the_extension(player, db, sheet):
    cole = char(db, "Cole")
    sheet["campaign"] = {"id": 8224496, "name": "VTT test"}
    characters.refresh(db, cole)
    player.post("/bridge/heard/75423618?pull=1")
    pill = player.get(f"/characters/{cole.id}").text.split('id="live-pill"')[1].split(">")[0]
    assert 'data-log="on"' in pill and 'data-log-until="0"' not in pill and "data-wants-bridge" in pill
    assert "chromewebstore.google.com" in player.get("/live", params={"c": cole.id}).text



def test_d_and_d_beyond_is_read_with_the_database_let_go(db, sheet, monkeypatch):
    """Architecture review, 2026-11-02: a request held its database connection and the character's lock while D&D Beyond
    took up to 15 seconds (Sentry ASKDND-V2-7 ran beta out of connections). The bridge's reads now happen with no
    transaction open, and the lock is taken again after."""
    cole = char(db, "Cole")
    open_while_reading = []

    def fetch(_id):
        open_while_reading.append(db.in_transaction())
        return copy.deepcopy(sheet)

    monkeypatch.setattr(characters, "FETCH", fetch)
    ddb_bridge.heard(db, cole)  # the extension heard the sheet save
    assert open_while_reading == [False] and ddb_bridge.numbers(cole)["max"] == 51


def test_an_older_read_never_replaces_a_newer_copy(db, sheet):
    """Two requests can read the same sheet at once now that neither holds the lock while D&D Beyond answers: whichever
    finishes last, the copy kept is the one read last."""
    cole = char(db, "Cole")
    older = characters.read(cole.ddb_id)
    sheet["removedHitPoints"] = 20
    characters.store(db, cole, characters.read(cole.ddb_id))  # a later read, kept first
    characters.store(db, cole, older)  # the earlier one arrives late
    assert characters.character_summary(cole)["hit_points"]["current"] == 31


def test_admins_read_the_log_further_back_with_its_batches(admin, player, db, sheet, monkeypatch):
    """Brett, 2026-11-02 (the live test's death save miss was past the 30 lines a page shows): Manage's log goes back
    further and says, per batch, how old askdnd's copy was when it was built (null: read fresh)."""
    cole = char(db, "Cole")
    for n in range(35):
        ddb_bridge._log(db, cole.id, f"line {n}", "seen")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    copy_built = ddb_bridge.outbox(db, cole)  # on askdnd's copy, read moments ago
    make(sheet, copy_built)
    ddb_bridge.delivered(db, copy_built["id"], ok=True)
    ddb_bridge.add(db, cole, "hp", {"amount": -80}, "Cole took 80")  # down to 0: read fresh first
    ddb_bridge.outbox(db, cole)
    db.flush()
    got = admin.get(f"/manage/bridge/log/{cole.id}?limit=50").json()
    assert len(got["log"]) > 30
    newest, older = got["batches"][0], got["batches"][1]
    assert newest["intents"] == ["Cole took 80"] and newest["copy_age"] is None and newest["state"] == "sending"
    assert older["intents"] == ["Cole took 5"] and older["copy_age"] is not None and older["state"] == "done"
    assert player.get(f"/manage/bridge/log/{cole.id}").status_code == 403  # admins only


def test_a_stopped_change_offers_try_again_and_undo_in_the_live_window(player, dm, db, sheet):
    """Nov 3 (Brett): the bridge's panel says "Try again or undo it in askdnd", but only a page nothing linked to had
    the buttons. The Live window lists each stopped change under its character, for its player and the DM; no one else
    may press them (they were open to anyone signed in)."""
    cole, trah = char(db, "Cole"), char(db, "Trah")
    set_role(db, "dm@example.com", "dm")
    ddb_bridge.add(db, cole, "hp", {"amount": -1}, "Cole took 1")
    batch = ddb_bridge.outbox(db, cole)
    ddb_bridge.delivered(db, batch["id"], ok=False, error="That isn't a change askdnd may make.")
    db.commit()
    it = db.scalar(select(BridgeIntent).where(BridgeIntent.character_id == cole.id))
    page = player.get("/live", params={"c": cole.id}).text
    assert "Cole took 1" in page and f'hx-post="/bridge/retry/{it.id}?live=1"' in page and f'hx-post="/bridge/dismiss/{it.id}?live=1"' in page
    assert f"/bridge/retry/{it.id}" in dm.get("/live", params={"c": cole.id}).text  # the DM too
    r = player.post(f"/bridge/retry/{it.id}?live=1")
    assert r.status_code == 200 and "How each sheet is connected" in r.text and json.loads(r.headers["HX-Trigger"])["characterChanged"]
    db.refresh(it)
    assert it.state == "waiting"
    ddb_bridge.add(db, trah, "hp", {"amount": -1}, "Trah took 1")
    db.commit()
    theirs = db.scalar(select(BridgeIntent).where(BridgeIntent.character_id == trah.id))
    assert player.post(f"/bridge/dismiss/{theirs.id}").status_code == 404  # not their character
    db.refresh(theirs)
    assert theirs.state == "waiting"


# ------------------------------------------------------------------ the sheet as it reads itself (extension 0.9.9)
SOUL_COIN = 992695540  # Cole's Soul Coin: 3 charges


def coin_left(cole) -> int:
    return next(i for i in characters.character_summary(cole)["inventory"] if i["key"] == f"item:{SOUL_COIN}")["charges"]["left"]


def as_read(sheet, used, at="2026-11-03T20:06:58.000Z"):
    """The sheet as the extension reads it, signed in: newer than D&D Beyond's public copy (the fake `sheet`)."""
    data = copy.deepcopy(sheet)
    data.pop("askdnd", None)  # (what askdnd adds to a public read: the sheet itself never has it)
    next(i for i in data["inventory"] if i["id"] == SOUL_COIN)["limitedUse"]["numberUsed"] = used
    data["dateModified"] = at
    return data


def test_a_fresh_read_keeps_the_class_spell_lists(player, db, sheet):
    """Live test, Nov 3: since 0.9.9 askdnd kept the sheet as the extension read it, which has no class spell lists, so
    Prepare spells (now Change spells) listed only the spells already prepared. A fresh read keeps the last read's lists; a new class level
    needs new lists, so that one is left to the public read."""
    cole = char(db, "Cole")
    aid = next(s for s in sheet["askdnd"]["availableSpells"]["2190878"] if s["definition"]["name"] == "Aid")
    aid.update(id=21170801, entityTypeId=435869154)  # (a spell from the class list, ready to prepare)
    characters.refresh(db, cole)
    assert 'data-label="Aid"' in player.get(f"/characters/{cole.id}/spells/prepare").text
    player.post("/bridge/heard/75423618", json={"data": as_read(sheet, 0)})
    db.refresh(cole.snapshot)
    assert cole.snapshot.raw["askdnd"]["availableSpells"] == sheet["askdnd"]["availableSpells"]
    assert 'data-label="Aid"' in player.get(f"/characters/{cole.id}/spells/prepare").text
    leveled = as_read(sheet, 0)
    leveled["classes"][0]["level"] += 1
    assert ddb_bridge.fresh_read(db, {"email": "player@example.com"}, cole, leveled) is None


def test_a_save_is_read_from_the_sheet_itself_not_the_public_copy(player, db, sheet):
    """Brett, Nov 3: a Soul Coin's use given back on D&D Beyond stayed spent in askdnd for minutes. D&D Beyond's public
    copy can trail a save; the extension's own signed-in read can't, so askdnd keeps that one, and logs the change."""
    cole = char(db, "Cole")
    player.post("/bridge/heard/75423618")
    next(i for i in sheet["inventory"] if i["id"] == SOUL_COIN)["limitedUse"]["numberUsed"] = 1  # the public copy, stale
    st = player.post("/bridge/heard/75423618", json={"data": as_read(sheet, 0)}).json()
    db.refresh(cole.snapshot)
    assert coin_left(cole) == 3
    assert not any("Soul Coin" in entry["text"] for entry in st["log"])  # (0 → 0 as askdnd last saw it: nothing to log)


def test_a_read_is_kept_whatever_d_and_d_beyonds_stamp_says(player, db, sheet):
    """The live runs, Nov 3: D&D Beyond's dateModified goes back and forth between reads seconds apart (its servers
    disagree for a moment), so a read with an earlier-looking stamp can hold the newer sheet. It's kept."""
    cole = char(db, "Cole")
    player.post("/bridge/heard/75423618", json={"data": as_read(sheet, 0, at="2026-11-03T22:55:11.616Z")})
    player.post("/bridge/heard/75423618", json={"data": as_read(sheet, 2, at="2026-11-03T22:54:40.000Z")})
    db.refresh(cole.snapshot)
    assert coin_left(cole) == 1


def test_a_read_back_that_lags_is_read_again_not_taken_as_lost(player, db, sheet):
    """The live runs, Nov 3: right after writing, the extension's own read can still show the old value for a few
    seconds. askdnd reads D&D Beyond again, as before 0.9.9, and confirms it, instead of retrying at once and giving up."""
    cole = char(db, "Cole")
    player.post("/bridge/heard/75423618")
    player.post(f"/characters/{cole.id}/count?field=charges:{SOUL_COIN}", data={"to": "use"})
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)  # D&D Beyond has it (what askdnd reads next)…
    lagging = as_read(sheet, 0)  # …but the extension's read just after writing doesn't show it yet
    player.post(f"/bridge/delivered/{batch['id']}", json={"ok": True, "wrote": True, "data": lagging})
    assert [i.state for i in db.scalars(select(BridgeIntent))] == ["live"]
    assert ddb_bridge.outbox(db, cole) is None


def test_a_use_given_back_right_after_askdnd_spent_it_is_the_players(player, db, sheet):
    """Brett, Nov 3: askdnd spent a Soul Coin's use, he un-clicked it on D&D Beyond seconds later, and askdnd took that
    for its own write lost: it kept 2/3, logged nothing and would have written the use back. Confirmed from the
    extension's read right after writing, askdnd's change settles; the un-click after it is logged as his and stays."""
    cole = char(db, "Cole")
    player.post("/bridge/heard/75423618")
    player.post(f"/characters/{cole.id}/count?field=charges:{SOUL_COIN}", data={"to": "use"})
    batch = ddb_bridge.outbox(db, cole)
    r = player.post(f"/bridge/delivered/{batch['id']}", json={"ok": True, "wrote": True, "data": as_read(sheet, 1, "2026-11-03T20:06:48.000Z")})
    assert r.status_code == 200  # (the public copy, `sheet`, still says 0 used: never read here)
    assert [i.state for i in db.scalars(select(BridgeIntent))] == ["live"]
    st = player.post("/bridge/heard/75423618", json={"data": as_read(sheet, 0)}).json()
    assert st["log"][0]["text"] == "Cole (on D&D Beyond): Soul Coin 1 used → 0 used"
    assert ddb_bridge.outbox(db, cole) is None
    db.refresh(cole.snapshot)
    assert coin_left(cole) == 3


def test_only_the_player_or_the_dm_sends_the_sheet(player, dm, db, sheet):
    """A read from anyone else at the table is ignored (askdnd reads the public copy): only the character's player's
    browser, or the DM's (which makes a closed sheet's changes), reads it signed in."""
    cole = char(db, "Cole")
    set_role(db, "dm@example.com", "dm")
    player.post("/bridge/heard/75423618")
    other = copy.deepcopy(as_read(sheet, 2))
    from app import picks

    user = {"email": "someone@example.com", "name": "Someone"}
    assert ddb_bridge.fresh_read(db, user, cole, other) is None
    assert ddb_bridge.fresh_read(db, {"email": "player@example.com"}, cole, {**other, "id": 1}) is None  # another character's
    assert picks.can_edit(db, {"email": "player@example.com"}, cole)
    assert ddb_bridge.fresh_read(db, {"email": "player@example.com"}, cole, other) is not None
    dm.post("/bridge/heard/75423618", json={"data": other})
    db.refresh(cole.snapshot)
    assert coin_left(cole) == 1


# ------------------------------------------------------------------ how a change stands, in one set of words (Bridge Review)


def test_a_change_says_how_it_stands_the_same_everywhere(player, db, sheet, monkeypatch):
    """Bridge Review, Nov 3: one set of words in every place: On its way, Trying again (2 of 3), Waits for the change
    before it, Didn't go through (with Try again and Undo), then On D&D Beyond. The corner card follows its change by
    web.deliver_now's `upto`."""
    from app import web

    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))  # (each try offered again at once)
    cole = char(db, "Cole")
    drink(db, cole)
    db.commit()
    upto = web.deliver_now(cole)["upto"]
    follow = lambda: player.get(f"/bridge/follow/{cole.id}?upto={upto}").json()
    assert follow()["says"] == "On its way"
    batch = ddb_bridge.outbox(db, cole)
    ddb_bridge.delivered(db, batch["id"], False, "D&D Beyond answered 500.")
    db.commit()
    assert follow()["says"] == "Trying again (2 of 3)"
    ddb_bridge.add(db, cole, "set", {"field": "inspiration", "value": True}, "Cole: Heroic Inspiration")
    db.commit()
    later = web.deliver_now(cole)["upto"]
    assert player.get(f"/bridge/follow/{cole.id}?upto={later}").json()["says"] == "Trying again (2 of 3)"  # (the furthest behind)
    st = player.get(f"/bridge/state/{cole.id}").json()
    assert [c["says"] for c in st["changes"]] == ["Waits for the change before it", "Trying again (2 of 3)"]
    for _ in range(2):
        b = ddb_bridge.outbox(db, cole)
        if b:
            ddb_bridge.delivered(db, b["id"], False, "D&D Beyond answered 500.")
    db.commit()
    f = follow()
    assert f["state"] == "failed" and f["says"] == "Didn't go through" and "(3 tries)" in f["error"]
    live_window = player.get(f"/live?c={cole.id}").text
    assert "Didn&#39;t go through" in live_window and f"/bridge/retry/{f['failed'][0]['id']}?live=1" in live_window
    assert "Cole: Heroic Inspiration" in live_window and "On its way" in live_window  # (the one after it, now on its way, without buttons)
    assert "1 didn&#39;t go through" in player.get(f"/characters/{cole.id}/battle").text  # the pill


def test_the_corner_card_follows_only_a_change_just_made(player, db, sheet):
    """A route that changes nothing on D&D Beyond (a sheet that can't be reached) still sends the extension its word, but
    names no change: there's nothing for its card to follow."""
    from datetime import UTC, datetime, timedelta

    from app import web

    cole = char(db, "Cole")
    drink(db, cole)
    db.commit()
    assert "upto" in web.deliver_now(cole)
    it = db.scalar(select(BridgeIntent))
    it.created_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    assert web.deliver_now(cole) == {"ddbId": "75423618"}


def test_the_bridges_icon_says_how_each_sheet_stands(player, db, sheet):
    """Bridge Review, Nov 3: the popup said Connected even with the sheet closed and a change stuck. It now says, per
    character, whether its sheet is open, what's on its way and what didn't go through, and the newest extension."""
    import json as js
    from pathlib import Path

    cole = char(db, "Cole")
    drink(db, cole)
    db.commit()
    j = player.get("/bridge/links").json()
    me = next(c for c in j["characters"] if c["name"] == "Cole")
    assert me["how"] == "sheet" and me["on_way"] == 1 and me["failed"] == 0
    assert j["version"] == js.loads((Path(__file__).parent.parent / "extension" / "askdnd-bridge" / "manifest.json").read_text())["version"]
    cole.sheet_heard_at = None
    db.commit()
    assert next(c for c in player.get("/bridge/links").json()["characters"] if c["name"] == "Cole")["how"] is None


def test_a_sheet_sent_gzipped_is_kept_as_one_sent_plain(player, db, sheet):
    """Nov 12: askdnd.ai crawled while the extension's half-megabyte sheets piled up on a slow upload. The extension
    (0.12.2) sends a sheet gzipped, about a seventh of its size; askdnd unpacks it as if it came plain. A body that isn't
    gzip, or would unpack past web.MAX_JSON_BYTES, is refused as no body at all (askdnd then reads the public copy)."""
    import gzip
    import json

    from app import web

    cole = char(db, "Cole")
    player.post("/bridge/heard/75423618")
    next(i for i in sheet["inventory"] if i["id"] == SOUL_COIN)["limitedUse"]["numberUsed"] = 2  # the public copy, stale
    body = gzip.compress(json.dumps({"data": as_read(sheet, 0)}).encode())
    r = player.post("/bridge/heard/75423618", content=body, headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
    assert r.status_code == 200
    db.refresh(cole.snapshot)
    assert coin_left(cole) == 3  # (the sheet's own read, unpacked: not the stale public copy's 1)
    with pytest.raises(ValueError):
        web.gunzip(b"not gzip at all")
    with pytest.raises(ValueError):
        web.gunzip(gzip.compress(b"x" * 1000), limit=100)  # (it would grow past the limit: refused, never unpacked whole)
    bad = player.post("/bridge/heard/75423618", content=b"not gzip", headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
    assert bad.status_code == 200
    db.refresh(cole.snapshot)
    assert coin_left(cole) == 3  # (no body it could read: a public read, which never replaces the sheet's own for a while)


def test_two_requests_on_a_fresh_database_both_mark_it_awake(db_engine):
    """Nov 13 (a 500 on /bridge/active in the browser tests): on a database without the awake row yet, two pages
    opening together each found it missing and both added it, and the second failed. Now one makes it, the other's
    does nothing, and neither fails."""
    import threading

    from sqlalchemy import delete
    from sqlalchemy.orm import Session as DbSession

    from app.models import ToolSetting

    def clear():
        with DbSession(db_engine) as s:
            s.execute(delete(ToolSetting).where(ToolSetting.key == ddb_bridge.AWAKE_KEY))
            s.commit()

    clear()
    together, failed = threading.Barrier(2), []

    def page_opens():
        with DbSession(db_engine) as s:
            try:
                together.wait()
                ddb_bridge.active(s)
                s.commit()
            except Exception as e:  # (what a request would answer with a 500)
                failed.append(repr(e))

    try:
        for _ in range(5):  # (a race: a few tries make it all but certain to meet)
            clear()
            runs = [threading.Thread(target=page_opens) for _ in range(2)]
            [t.start() for t in runs]
            [t.join(30) for t in runs]
        assert failed == []
        with DbSession(db_engine) as s:
            assert s.get(ToolSetting, ddb_bridge.AWAKE_KEY) is not None
    finally:
        clear()


def test_the_bridge_reads_the_test_character_on_the_test_tables_own_sheet():
    """Issue 127 (Nov 25): the health read used an old sheet id for the test character, so every read failed. Its id is
    the one docs/testing-setup.md gives for the test character's sheet, and a failed read names the sheet it tried."""
    import re
    from pathlib import Path

    from app import config

    setup = (Path(__file__).resolve().parent.parent / "docs" / "testing-setup.md").read_text()
    sheet = re.search(rf"{re.escape(config.BRIDGE_TEST_NAME)} \(\[sheet\]\(https://www\.dndbeyond\.com/characters/(\d+)\)\)", setup)
    assert sheet and sheet.group(1) == config.BRIDGE_TEST_DDB_ID == ddb_bridge.TEST_DDB_ID


def test_a_failed_read_says_which_sheet_and_what_to_do(monkeypatch):
    from app import ddb

    def gone(ddb_id):
        raise ddb.DdbError("D&D Beyond has no character with that id.")

    monkeypatch.setattr(ddb, "fetch_character_json", gone)
    rc = ddb_bridge.read_check()
    assert not rc["ok"] and rc["error"].startswith(f"Vi's sheet ({ddb_bridge.TEST_DDB_ID}) can't be read") and "problem" not in rc["error"]


# ------------------------------------------------------------------ D&D Beyond's answer clears the mark (extension 0.15.0)


def shown(db, cole):
    return ddb_bridge.as_shown(db, cole, characters.character_summary(cole))


def saved(client, batch, attempt=None):
    """The extension's word that D&D Beyond answered the batch's writes as saved, for the try it was handed."""
    return client.post(f"/bridge/written/{batch['id']}", json={"attempt": batch["attempt"] if attempt is None else attempt})


def test_d_and_d_beyonds_answer_that_it_saved_clears_the_mark_before_the_read_back(player, db, sheet):
    """Roadmap item 19, step 105 (Brett, Nov 25, kept Dec 8): a change's ↻ goes as soon as D&D Beyond answers its writes
    as saved (about a second), not once the read-back settles it (3 to 10). The number stays as askdnd shows it, and the
    corner card following it turns to On D&D Beyond."""
    from app import web

    cole = char(db, "Cole")
    drink(db, cole)
    db.commit()
    upto = web.deliver_now(cole)["upto"]
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    before = shown(db, cole)
    assert before["hit_points"]["current"] == 45 and before["sync"] == {"hp": "on", f"item:{POTION}": "on"}

    assert saved(player, batch).status_code == 200
    after = shown(db, cole)
    assert after["hit_points"]["current"] == 45 and after["sync"] == {}  # (made, unmarked)
    # (the card's ✓, still following: a read-back that misses it turns it back)
    assert player.get(f"/bridge/follow/{cole.id}?upto={upto}").json() == {"state": "written", "says": "On D&D Beyond"}
    assert {i.state for i in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id))} == {"sending"}

    make(sheet, batch)  # the read-back still decides it
    ddb_bridge.delivered(db, batch["id"], ok=True)
    assert shown(db, cole).get("sync") is None and shown(db, cole)["hit_points"]["current"] == 45


def test_a_change_d_and_d_beyond_said_it_saved_is_marked_again_when_the_read_back_misses_it(player, db, sheet, monkeypatch):
    """He accepted that a mark can rarely come back: a read-back that doesn't find the write sends it again, ↻ trying again
    (the next try isn't written until the extension says so again), and one that finds something else stops it, ! didn't
    go through."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    saved(player, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True)  # D&D Beyond said OK but kept nothing
    assert shown(db, cole)["sync"] == {"hp": "on", f"item:{POTION}": "on"}
    again = ddb_bridge.outbox(db, cole)
    assert again["id"] == batch["id"] and shown(db, cole)["sync"]["hp"] == "on"  # (this try isn't written yet)
    saved(player, again)
    assert shown(db, cole)["sync"] == {}

    sheet["removedHitPoints"] = 2  # someone else's change on D&D Beyond meanwhile
    ddb_bridge.delivered(db, batch["id"], ok=True)
    assert shown(db, cole)["sync"] == {"hp": "failed", f"item:{POTION}": "failed"}


def test_a_saved_change_leaves_the_mark_on_a_number_another_change_still_has_on_its_way(player, db, sheet):
    """Only what D&D Beyond said it saved loses its mark: a later change to the same number keeps it marked, and a
    condition taken off is gone at once instead of shown ending."""
    cole = char(db, "Cole")
    sheet["conditions"] = [{"id": 11, "level": None}]  # Poisoned
    characters.refresh(db, cole)
    drink(db, cole)
    ddb_bridge.add(db, cole, "set", {"field": "condition:11", "value": False}, "Cole: Poisoned ended")
    batch = ddb_bridge.outbox(db, cole)
    assert shown(db, cole)["ending"] == ["Poisoned"]
    ddb_bridge.add(db, cole, "hp", {"amount": -3}, "Cole took 3")  # (waits for the batch before it)
    saved(player, batch)
    after = shown(db, cole)
    assert after["sync"] == {"hp": "on"} and after["hit_points"]["current"] == 42
    assert after["ending"] == [] and "Poisoned" not in [c["name"] for c in after["conditions"]]


def test_only_a_browser_the_change_went_to_says_d_and_d_beyond_saved_it(player, db, sheet, monkeypatch):
    """As /bridge/delivered (the outside review's C3): another player can't clear Cole's mark; and a word for a batch
    that isn't on its way (settled, or never sent) changes nothing, however often it comes."""
    from tests.table_setup import sign_in

    cole = char(db, "Cole")
    owned_by(db, char(db, "Trah"), "other@example.com")
    set_role(db, "other@example.com", "player", campaign=db.get(Campaign, cole.campaign_id))
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    other = sign_in(monkeypatch, db, "other@example.com")
    assert saved(other, batch).status_code == 404
    assert saved(other, {"id": 999999, "attempt": 1}).status_code == 404
    assert shown(db, cole)["sync"]["hp"] == "on"

    assert saved(player, batch).status_code == 200
    first = db.get(BridgeBatch, batch["id"]).written_at
    assert first and saved(player, batch).status_code == 200
    db.expire_all()
    assert db.get(BridgeBatch, batch["id"]).written_at == first  # (once a try)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True)
    assert saved(player, batch).status_code == 200
    db.expire_all()
    assert db.get(BridgeBatch, batch["id"]).state == "done" and db.get(BridgeBatch, batch["id"]).written_at == first


def test_a_saved_change_nobody_read_back_shows_its_mark_again(player, db, sheet):
    """Issue 362: the tab closed after D&D Beyond answered saved and before the read-back, so it showed as made for good."""
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    assert saved(player, batch).status_code == 200
    assert shown(db, cole)["sync"] == {}
    db.expire_all()
    db.get(BridgeBatch, batch["id"]).sent_at -= ddb_bridge.SENDING_SECONDS + 1
    db.commit()
    assert shown(db, cole)["sync"]["hp"] == "on"


def test_the_mark_coming_back_tells_every_open_page(player, db, sheet, monkeypatch):
    """The review of #643, finding 1: a batch D&D Beyond had answered as saved going again changes nothing a page
    watches (its intents stay on their way), so the ↻ came back only on the next reload. `_again`, and `outbox` sending
    it again, tell the character's pages."""
    from app import realtime

    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    sent = []
    monkeypatch.setattr(realtime, "publish", lambda cid, kind, **d: sent.append((kind, d)))
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    saved(player, batch)
    sent.clear()
    ddb_bridge.delivered(db, batch["id"], ok=True)  # D&D Beyond kept nothing: sent again, its marks back
    db.commit()
    assert ("character", {"id": cole.id}) in sent and shown(db, cole)["sync"]["hp"] == "on"

    sent.clear()
    again = ddb_bridge.outbox(db, cole)
    saved(player, again)
    db.execute(update(BridgeBatch).where(BridgeBatch.id == batch["id"]).values(sent_at=0))  # (never answered for)
    db.expire_all()
    third = ddb_bridge.outbox(db, cole)  # offered again: this try isn't written
    db.commit()
    assert third["attempt"] == 3 and ("character", {"id": cole.id}) in sent and shown(db, cole)["sync"]["hp"] == "on"


def test_the_corner_card_follows_a_saved_change_until_the_read_back_decides_it(player, db, sheet, monkeypatch):
    """The review of #643, finding 2: the card said ✓ and stopped following, so a read-back that missed the change never
    turned it to Trying again or Didn't go through (with Try again and Undo). "written" isn't final."""
    from app import web

    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    cole = char(db, "Cole")
    drink(db, cole)
    db.commit()
    upto = web.deliver_now(cole)["upto"]
    follow = lambda: player.get(f"/bridge/follow/{cole.id}?upto={upto}").json()
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    saved(player, batch)
    assert follow()["state"] == "written"
    ddb_bridge.delivered(db, batch["id"], ok=True)  # D&D Beyond kept nothing
    db.commit()
    assert follow() == {"state": ddb_bridge.TRYING, "try": 2, "of": 3, "says": "Trying again (2 of 3)"}
    again = ddb_bridge.outbox(db, cole)
    saved(player, again)
    sheet["removedHitPoints"] = 2  # someone else's change: it stops
    ddb_bridge.delivered(db, batch["id"], ok=True)
    db.commit()
    assert follow()["state"] == "failed" and follow()["failed"]


def test_a_late_word_from_an_earlier_try_says_nothing_of_this_one(player, db, sheet, monkeypatch):
    """The review of #643, finding 4: the first try's word that D&D Beyond saved it, arriving after the batch was sent
    again, cleared the second try's marks. Each word names its try (`attempt`, as `outbox` handed it out); another
    try's, or none (only 0.15.0 sends it), is left alone."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    cole = char(db, "Cole")
    drink(db, cole)
    first = ddb_bridge.outbox(db, cole)
    assert first["attempt"] == 1
    ddb_bridge.delivered(db, first["id"], ok=True)  # D&D Beyond kept nothing: a second try
    second = ddb_bridge.outbox(db, cole)
    assert second["attempt"] == 2
    db.commit()
    assert saved(player, first).status_code == 200  # (late)
    assert player.post(f"/bridge/written/{first['id']}", json={}).status_code == 200  # (no try named)
    assert player.post(f"/bridge/written/{first['id']}", json={"attempt": "2"}).status_code == 200  # (not a number)
    db.expire_all()
    assert db.get(BridgeBatch, first["id"]).written_at is None and shown(db, cole)["sync"]["hp"] == "on"
    saved(player, second)
    assert shown(db, cole)["sync"] == {}


def test_a_saved_change_is_made_in_the_panel_beside_the_sheet_the_live_window_and_the_icons_card(player, db, sheet):
    """The review of #643, finding 5: the panel beside the sheet (/bridge/by-ddb), the Live window and the bridge
    icon's card (/bridge/links) still counted a change D&D Beyond had answered as saved as on its way. One rule
    (`_saved`): it's made there too."""
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    assert [c["progress"] for c in player.get(f"/bridge/state/{cole.id}").json()["changes"]] == ["on"]
    assert next(c for c in player.get("/bridge/links").json()["characters"] if c["name"] == "Cole")["on_way"] == 1
    assert "Cole drank a Potion of Healing" in player.get(f"/live?c={cole.id}").text
    saved(player, batch)
    assert player.get(f"/bridge/state/{cole.id}").json()["changes"] == []
    assert player.get(f"/bridge/by-ddb/{cole.ddb_id}").json()["changes"] == []
    assert next(c for c in player.get("/bridge/links").json()["characters"] if c["name"] == "Cole")["on_way"] == 0
    assert "Cole drank a Potion of Healing" not in player.get(f"/live?c={cole.id}").text


# ------------------------------------------------------------------ a read of the sheet from before askdnd's own write


def sheet_read(cole, data):
    """The extension's own read of the sheet (ddb_bridge.fresh_read), as it was when it read it."""
    got = characters.read(cole.ddb_id, fetch=lambda _id: copy.deepcopy(data))
    got.sheet = True
    return got


def poisoned_on(db, cole):
    return "Poisoned" in [c["name"] for c in (shown(db, cole) or {}).get("conditions") or []]


def test_ending_a_condition_just_confirmed_still_reaches_d_and_d_beyond(player, db, sheet):
    """Issue 366 (the live test, Dec 15): End came two seconds after D&D Beyond confirmed the condition, just after a
    read the extension made before the condition landed. askdnd kept that older read, so it thought the sheet didn't
    have it: End sent nothing, and the next read put it back on Battle. That read isn't kept now, and End goes out."""
    cole = char(db, "Cole")
    before = copy.deepcopy(sheet)
    assert player.post(f"/characters/{cole.id}/conditions", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    saved(player, batch)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, before))  # (the pull: read before the write, arriving after)
    db.commit()
    db.expire_all()
    assert poisoned_on(db, cole)
    assert player.post(f"/characters/{cole.id}/conditions/end", data={"name": "Poisoned"}, headers=HX).status_code == 200
    assert [i.label for i in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id, BridgeIntent.state == "waiting"))] == ["Cole: no longer Poisoned"]


def test_a_condition_just_ended_doesnt_come_back_from_an_older_read(player, db, sheet):
    """Issue 366's other half: a read made before the End landed doesn't show the condition again for a moment."""
    cole = char(db, "Cole")
    sheet["conditions"] = [{"id": 11, "level": None}]  # Poisoned
    characters.refresh(db, cole)
    before = copy.deepcopy(sheet)
    assert player.post(f"/characters/{cole.id}/conditions/end", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, before))
    db.commit()
    db.expire_all()
    assert not poisoned_on(db, cole)
    assert f'data-mark="{cole.id}:cond:Poisoned"' not in player.get(f"/characters/{cole.id}/battle").text


def test_an_end_planned_on_an_older_fresh_read_still_goes(player, db, sheet):
    """Issue 366, Dec 16 (the Mac Mini, 8:58 PM: "Poisoned" sent, no "no longer Poisoned" after it): the read askdnd makes
    to plan a change can be D&D Beyond's older copy, from before the write it just confirmed. Kept, it made the End look
    made already, and it was never sent. It isn't kept (as the regular pull isn't), and the End goes at once, planned on
    askdnd's copy (issue 407: it waited for the next ask, up to 20 seconds)."""
    cole = char(db, "Cole")
    before = copy.deepcopy(sheet)
    assert player.post(f"/characters/{cole.id}/conditions", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    db.commit()
    assert player.post(f"/characters/{cole.id}/conditions/end", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole, got=sheet_read(cole, before))  # (the older copy: not kept, nothing planned on it)
    assert batch and any("condition" in str(op) for op in batch["ops"])
    db.commit()
    db.expire_all()
    assert poisoned_on(db, cole)


def _confirmed_by_another_request(conn, cole_id, batch_id, after):
    """What a read-back's own request saves, all at once: D&D Beyond's new copy, and the change made."""
    conn.execute(text("UPDATE character_snapshots SET raw = CAST(:raw AS jsonb), summary = CAST(:summary AS jsonb), fetched_at = fetched_at + interval '1 second' "
                      "WHERE character_id = :c"), {"raw": json.dumps(after), "summary": json.dumps(characters.ddb.parse_character(copy.deepcopy(after))), "c": cole_id})
    conn.execute(text("UPDATE bridge_intents SET state = 'live' WHERE character_id = :c"), {"c": cole_id})
    conn.execute(text("UPDATE bridge_batches SET state = 'done' WHERE id = :b"), {"b": batch_id})


def test_a_press_as_the_change_before_it_lands_isnt_refused(player, db, sheet):
    """Dec 24, the live test's nightly miss, caught: Heroic Inspiration spent, "Give it" offered, then refused as "already
    has it". The press had read askdnd's copy just before the spend's read-back kept the new one, and its changes on the
    way just after: the old sheet, with nothing on its way. They're read together now."""
    cole = char(db, "Cole")
    sheet["inspiration"] = True
    characters.store(db, cole, sheet_read(cole, sheet))
    assert player.post(f"/characters/{cole.id}/inspiration", data={"to": "spend"}).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    assert cole.snapshot.summary["inspiration"]  # (read by this request before the read-back's saved)
    _confirmed_by_another_request(db.connection(), cole.id, batch["id"], {**sheet, "inspiration": False})
    assert player.post(f"/characters/{cole.id}/inspiration", data={"to": "gain"}).status_code == 200


def test_a_change_landing_as_the_page_is_drawn_counts_once(player, db, sheet):
    """The same, the other way round: the open change read first and the whole sheet after its read-back would count 5
    damage twice. The sheet is looked at again once it's read."""
    cole = char(db, "Cole")
    max_hp = cole.snapshot.summary["hit_points"]["max"]
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole takes 5")
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    was = ddb_bridge.as_shown(db, cole, characters.character_summary(cole))["hit_points"]["current"]
    after = make_copy(sheet, batch)
    db.expire_all()
    summary, landed = characters.character_summary(cole), []  # (the summary read; the whole sheet not yet)

    def lands(conn, cursor, statement, *_):
        if "character_snapshots.raw" in statement and not landed:
            landed.append(True)
            _confirmed_by_another_request(conn, cole.id, batch["id"], after)

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", lands)
    try:
        now = ddb_bridge.as_shown(db, cole, summary)["hit_points"]["current"]
    finally:
        event.remove(engine, "before_cursor_execute", lands)
    assert landed and now == was < max_hp


def test_party_reads_a_change_that_just_landed_with_its_sheet(player, db, sheet):
    """Party's own way of reading them (`as_shown_all`), the same."""
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole takes 5")
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    was = ddb_bridge.as_shown(db, cole, characters.character_summary(cole))["hit_points"]["current"]
    old = characters.character_summary(cole)
    _confirmed_by_another_request(db.connection(), cole.id, batch["id"], make_copy(sheet, batch))
    assert ddb_bridge.as_shown_all(db, [cole], [old])[0]["hit_points"]["current"] == was


def test_a_change_given_up_as_the_page_is_drawn_isnt_shown_as_made(player, db, sheet):
    """Its state is read again with the sheet, not kept from the first look (the review of Dec 24)."""
    cole = char(db, "Cole")
    before = cole.snapshot.summary["hit_points"]["current"]
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole takes 5")
    ddb_bridge.outbox(db, cole)
    db.commit()
    db.expire_all()
    summary, landed = characters.character_summary(cole), []

    def lands(conn, cursor, statement, *_):
        if "character_snapshots.raw" in statement and not landed:
            landed.append(True)
            conn.execute(text("UPDATE bridge_intents SET state = 'not_yet' WHERE character_id = :c"), {"c": cole.id})

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", lands)
    try:
        now = ddb_bridge.as_shown(db, cole, summary)
    finally:
        event.remove(engine, "before_cursor_execute", lands)
    assert landed and now["hit_points"]["current"] == before and now["sync"] == {"hp": "failed"}


def test_a_change_settled_as_the_page_is_drawn_keeps_its_mark_off(player, db, sheet):
    """Its ↻ went when D&D Beyond answered that it saved it; the read-back settling it while a page is drawn brought the
    mark back until the next draw (a browser test on GitHub, Dec 24)."""
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole takes 5")
    batch = ddb_bridge.outbox(db, cole)
    db.get(BridgeBatch, batch["id"]).written_at = time.time()
    db.commit()
    was = ddb_bridge.as_shown(db, cole, characters.character_summary(cole))
    landed = []

    def lands(conn, cursor, statement, *_):
        if "FROM bridge_batches" in statement and not landed:
            landed.append(True)
            _confirmed_by_another_request(conn, cole.id, batch["id"], make_copy(sheet, batch))

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", lands)
    try:
        now = ddb_bridge.as_shown(db, cole, characters.character_summary(cole))
    finally:
        event.remove(engine, "before_cursor_execute", lands)
    assert landed and not was.get("sync") and not now.get("sync")
    assert now["hit_points"]["current"] == was["hit_points"]["current"]


def test_aids_end_reads_the_sheet_with_its_changes(player, db, sheet):
    """The same race where an Aid is ended: its raise landing in between looked taken off already, and stayed on."""
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "use", {"field": "hpbonus", "delta": 5}, "Cole: Aid")
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    was = gifts._sheet_now(db, cole)
    assert cole.snapshot.raw and was["bonus"] == 5
    _confirmed_by_another_request(db.connection(), cole.id, batch["id"], make_copy(sheet, batch))
    assert gifts._sheet_now(db, cole) == was


def make_copy(sheet, batch):
    """The sheet as D&D Beyond has it once this batch is written, `sheet` left as it is."""
    after = copy.deepcopy(sheet)
    make(after, batch)
    return after


def test_a_public_read_trailing_the_sheets_own_doesnt_decide_a_change_is_made(player, db, sheet, monkeypatch):
    """The independent review of issue 366's fix (Dec 16): past JUST_WRITTEN, D&D Beyond's public copy can still trail
    the sheet's own read by a minute or two (characters.PUBLIC_TRAILS). Read to plan the End, it isn't kept over the
    sheet's copy, so the End is still sent."""
    cole = char(db, "Cole")
    before = copy.deepcopy(sheet)
    assert player.post(f"/characters/{cole.id}/conditions", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))  # (the sheet's own read-back)
    db.commit()
    monkeypatch.setattr(ddb_bridge, "JUST_WRITTEN", timedelta(seconds=0))  # (past the write's own window)
    assert player.post(f"/characters/{cole.id}/conditions/end", data={"name": "Poisoned"}, headers=HX).status_code == 200
    public = characters.Read(datetime.now(UTC), copy.deepcopy(before), characters.ddb.parse_character(copy.deepcopy(before)))
    batch = ddb_bridge.outbox(db, cole, got=public)
    assert batch and any("condition" in str(op) for op in batch["ops"])


def test_a_change_made_on_d_and_d_beyond_after_the_write_is_still_read(player, db, sheet, monkeypatch):
    """Only a pull that shows the field as it was before askdnd's write, within ddb_bridge.JUST_WRITTEN, is taken for an
    older read: a person's own save on the sheet is kept at once (Brett, Nov 3), a pull showing another number changed
    is kept, and a pull showing the same field back at its old value is kept once JUST_WRITTEN has passed."""
    cole = char(db, "Cole")
    assert player.post(f"/characters/{cole.id}/conditions", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    db.commit()
    sheet["removedHitPoints"] = 20  # a hit taken on D&D Beyond itself, the condition still there
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, sheet))
    db.commit()
    assert ddb_bridge.numbers(cole)["removed"] == 20

    sheet["conditions"] = []  # the condition off on D&D Beyond
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, sheet))  # (a pull, within JUST_WRITTEN)
    db.commit()
    db.expire_all()
    assert poisoned_on(db, cole)
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))  # (the player saved it off: theirs, at once)
    db.commit()
    db.expire_all()
    assert not poisoned_on(db, cole)

    sheet["conditions"] = [{"id": 11, "level": None}]
    characters.store(db, cole, sheet_read(cole, sheet))  # (on again, as the write left it)
    db.commit()
    db.expire_all()
    assert poisoned_on(db, cole)
    sheet["conditions"] = []
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, sheet))  # (a pull within JUST_WRITTEN: not kept)
    db.commit()
    db.expire_all()
    assert poisoned_on(db, cole)
    monkeypatch.setattr(ddb_bridge, "JUST_WRITTEN", timedelta(seconds=0))
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, sheet))  # (a pull after JUST_WRITTEN: kept)
    db.commit()
    db.expire_all()
    assert not poisoned_on(db, cole)


def test_a_pull_not_kept_still_counts_as_asked(player, db, sheet):
    """A pull taken for a read from before askdnd's write isn't kept, but it was asked: the snapshot's attempted_at moves,
    so opening pages doesn't start another D&D Beyond read each time (the refresh and the unwatched reader count it)."""
    cole = char(db, "Cole")
    before = copy.deepcopy(sheet)
    assert player.post(f"/characters/{cole.id}/conditions", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    db.commit()
    asked = cole.snapshot.attempted_at
    stale = sheet_read(cole, before)
    ddb_bridge.heard(db, cole, saved=False, fresh=stale)
    db.commit()
    db.refresh(cole.snapshot)
    assert poisoned_on(db, cole) and cole.snapshot.attempted_at == stale.at > asked


def test_a_pull_waiting_on_the_lock_compares_with_the_copy_kept_meanwhile(player, db, sheet):
    """The independent review of pull request 650: a pull that loaded askdnd's copy before the read-back kept the newer
    one, then waited for the lock, still compares with the newer copy (read again under the lock)."""
    from sqlalchemy.orm.attributes import set_committed_value

    cole = char(db, "Cole")
    before = copy.deepcopy(sheet)
    assert player.post(f"/characters/{cole.id}/conditions", data={"name": "Poisoned"}, headers=HX).status_code == 200
    old = (copy.deepcopy(cole.snapshot.raw), copy.deepcopy(cole.snapshot.summary))
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    db.commit()
    set_committed_value(cole.snapshot, "raw", old[0])  # (this request's copy, loaded before the read-back committed)
    set_committed_value(cole.snapshot, "summary", old[1])
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, before))
    db.commit()
    db.expire_all()
    assert poisoned_on(db, cole)


def signed_in_read(data):
    """The sheet as the extension sends it, read signed in (never with what askdnd adds to a public read)."""
    data = copy.deepcopy(data)
    data.pop("askdnd", None)
    return data


def test_a_read_made_before_the_write_and_sent_as_a_save_isnt_kept_over_the_read_back(player, db, sheet):
    """Issue 366, Dec 17 (the Mac Mini, with a recorder on the sheet page): the sheet asked D&D Beyond which features are
    on as it opened, which the extension took for a save; its read for askdnd began just before askdnd wrote Poisoned,
    waited behind another, and arrived after the write's read-back. Dated on arrival it replaced the read-back, and End
    looked made already and was never sent. Extension 0.15.1 says how old each read is: an older read isn't kept."""
    cole = char(db, "Cole")
    before = signed_in_read(sheet)
    assert player.post(f"/characters/{cole.id}/conditions", data={"name": "Poisoned"}, headers=HX).status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    make(sheet, batch)
    assert player.post(f"/bridge/delivered/{batch['id']}", json={"ok": True, "wrote": True, "data": signed_in_read(sheet), "age": 1}).status_code == 200
    assert player.post("/bridge/heard/75423618", json={"data": before, "age": 2500}).status_code == 200  # (a "save": read 2.5 s ago)
    db.expire_all()
    assert poisoned_on(db, cole)
    assert player.post(f"/characters/{cole.id}/conditions/end", data={"name": "Poisoned"}, headers=HX).status_code == 200
    assert [i.label for i in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id, BridgeIntent.state == "waiting"))] == ["Cole: no longer Poisoned"]


@pytest.mark.parametrize("age", [None, True, -5, 0, float("nan"), "2500", 2500.0, 600_000], ids=plain_id)
def test_a_reads_age_is_taken_only_when_it_is_a_plausible_number(player, db, sheet, age):
    """`age` comes from the browser: only a number of milliseconds dates the read earlier (a float too), and one over
    MAX_READ_AGE_MS a minute back, never as new (the independent review); anything else leaves it dated on arrival, as
    an older extension's."""
    cole = char(db, "Cole")
    user = {"email": "player@example.com", "role": "player"}
    with patch.object(ddb_bridge.picks, "can_edit", return_value=True):
        got = ddb_bridge.fresh_read(db, user, cole, signed_in_read(sheet), age)
    took = (datetime.now(UTC) - got.at).total_seconds()
    assert (2.4 < took < 4) if age == 2500.0 else (59.9 < took < 62) if age == 600_000 else took < 1


def test_the_extensions_read_back_decides_its_write_when_askdnd_kept_a_newer_read(player, db, sheet):
    """The independent review of issue 366's fix (Dec 17): with reads dated when they were made, a save's read made just
    after askdnd's write (the person changing the same number again) can be kept before the write's read-back arrives,
    which is then the older and isn't kept. The read-back still decides the write: made, not "isn't what askdnd wrote"
    (that would ask the person to make it by hand, twice over)."""
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    make(sheet, batch)
    after_write = signed_in_read(sheet)
    sheet["removedHitPoints"] = 30  # the person's own change, right after askdnd's
    assert player.post("/bridge/heard/75423618", json={"data": signed_in_read(sheet)}).status_code == 200  # (dated on arrival)
    assert player.post(f"/bridge/delivered/{batch['id']}", json={"ok": True, "wrote": True, "data": after_write, "age": 1500}).status_code == 200
    db.expire_all()
    assert db.get(BridgeBatch, batch["id"]).state == "done"
    assert ddb_bridge.numbers(cole)["removed"] == 30  # (the newer read stays askdnd's copy)


# ------------------------------------------------------------------ the sync batch (Dec 27)


def public_read(data):
    data = copy.deepcopy(data)
    return characters.Read(datetime.now(UTC), data, characters.ddb.parse_character(copy.deepcopy(data)))


def intents_of(db, cole):
    return list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id).order_by(BridgeIntent.id)))


def test_what_only_askdnds_copy_says_is_made_is_compared_on_the_sheet(player, db, sheet):
    """Issues 407 and 437: with the public read not kept (it trails the sheet's own), a change askdnd's copy has already
    went live unsent, on the copy's word. Its number goes along now, from and to the same: the extension writes nothing if
    the sheet has it, and says so if it doesn't, and the change is then worked out from the sheet itself and sent."""
    cole = char(db, "Cole")
    characters.store(db, cole, sheet_read(cole, sheet))
    before = copy.deepcopy(sheet)
    sheet["deathSaves"].update(failCount=1)  # (on the sheet, in neither copy)
    clear = {"field": "death", "value": {"successCount": 0, "failCount": 0}}
    ddb_bridge.add(db, cole, "set", clear, "Cole: death saves cleared")
    batch = ddb_bridge.outbox(db, cole, got=public_read(before))
    [op] = batch["ops"]
    assert op["field"] == "death" and op["from"] == op["to"]
    assert [i.state for i in intents_of(db, cole)] == ["sending"]
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=["death"], fresh=sheet_read(cole, sheet))
    [op] = ddb_bridge.outbox(db, cole)["ops"]
    assert op["from"]["failCount"] == 1 and op["to"]["failCount"] == 0


def test_a_compared_number_the_sheet_agrees_with_settles_the_change(player, db, sheet):
    cole = char(db, "Cole")
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "set", {"field": "death", "value": {"successCount": 0, "failCount": 0}}, "Cole: death saves cleared")
    batch = ddb_bridge.outbox(db, cole, got=public_read(sheet))
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["live"]


@pytest.mark.parametrize("then", [0, -3], ids=["alone", "with another behind it"])
def test_a_change_d_and_d_beyond_has_already_is_never_shown_twice(player, db, sheet, then):
    """Issue 447: 5 damage on its way, and a read that has it before the read-back settles it: 10 showed until then."""
    cole = char(db, "Cole")
    was = shown(db, cole)["hit_points"]["current"]
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    batch = ddb_bridge.outbox(db, cole)
    if then:
        ddb_bridge.add(db, cole, "hp", {"amount": then}, "Cole took 3")
    assert shown(db, cole)["hit_points"]["current"] == was - 5 + then
    characters.store(db, cole, sheet_read(cole, make_copy(sheet, batch)))
    db.commit()
    now = shown(db, cole)
    assert now["hit_points"]["current"] == was - 5 + then and now.get("sync", {}) == ({"hp": "on"} if then else {})
    assert ddb_bridge.coming(db, cole)[1].get("hp", {"removedHitPoints": 19})["removedHitPoints"] == 19 - then


def test_a_number_changed_on_the_sheet_meanwhile_still_counts_the_change_on_its_way(player, db, sheet):
    """The other side of issue 447: neither what it was nor what askdnd is writing, so the change is worked out on it."""
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    ddb_bridge.outbox(db, cole)
    sheet["removedHitPoints"] = 20
    characters.store(db, cole, sheet_read(cole, sheet))
    db.commit()
    assert ddb_bridge.coming(db, cole)[1]["hp"]["removedHitPoints"] == 25


def test_a_note_made_on_a_change_while_the_sheet_is_read_is_kept(player, db, sheet, monkeypatch):
    """Issue 454: a copied spell undone while askdnd read the sheet for its payment: the payment's "refunded" was saved
    over by the copy of it from before the read, so the same Undo gave the gold back twice."""
    cole = char(db, "Cole")
    pay = ddb_bridge.add(db, cole, "use", {"field": "coin:gp", "delta": -1}, "Cole paid")
    db.commit()
    read = characters.read_released

    def undone_meanwhile(db, ch, *a, **k):
        got = read(db, ch, *a, **k)
        db.connection().execute(text("UPDATE bridge_intents SET data = data || '{\"refunded\": true}'::jsonb WHERE id = :i"), {"i": pay})
        return got

    monkeypatch.setattr(characters, "read_released", undone_meanwhile)
    later = ddb_bridge.time.time() + ddb_bridge.COPY_SECONDS + 1
    monkeypatch.setattr(ddb_bridge.time, "time", lambda: later)
    assert ddb_bridge.outbox(db, cole)
    db.commit()
    kept = db.scalar(text("SELECT data FROM bridge_intents WHERE id = :i").bindparams(i=pay))
    assert kept["refunded"] is True and kept["fields"] == ["coin:gp"]


def test_open_pages_are_told_when_a_saved_change_is_never_read_back(player, db, sheet, monkeypatch):
    """Issue 458: the sheet closed after D&D Beyond answered saved: past SENDING_SECONDS its ↻ is back, and open pages
    showed it as made until something else redrew them. The round every 30 seconds tells them, once."""
    from app import realtime, unwatched

    monkeypatch.setattr(unwatched, "unwatched", lambda db: [])
    cole = char(db, "Cole")
    drink(db, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    saved(player, batch)
    sent = []
    monkeypatch.setattr(realtime, "publish", lambda cid, kind, **d: sent.append((kind, d)))
    unwatched.tick(db)
    assert sent == [] and shown(db, cole)["sync"] == {}
    db.get(BridgeBatch, batch["id"]).sent_at -= ddb_bridge.SENDING_SECONDS + 1
    db.commit()
    unwatched.tick(db)
    assert sent == [("character", {"id": cole.id})] and shown(db, cole)["sync"]["hp"] == "on"
    unwatched.tick(db)
    assert len(sent) == 1


def test_one_number_changed_on_the_sheet_doesnt_double_the_others(player, db, sheet):
    """The independent review of the sync batch: a batch with 5 damage, Heroic Inspiration and a gold piece landed, and the
    player gained 50 gp on the sheet: the gold fit neither number, so the whole batch counted again."""
    cole = char(db, "Cole")
    was, gold = shown(db, cole)["hit_points"]["current"], ddb_bridge._value(ddb_bridge.numbers(cole), "coin:gp")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    ddb_bridge.add(db, cole, "use", {"field": "coin:gp", "delta": -1}, "Cole paid 1 gp")
    batch = ddb_bridge.outbox(db, cole)
    after = make_copy(sheet, batch)
    after["currencies"]["gp"] = gold + 49
    characters.store(db, cole, sheet_read(cole, after))
    db.commit()
    assert shown(db, cole)["hit_points"]["current"] == was - 5


def test_a_change_that_landed_before_its_sheet_closed_isnt_made_twice(player, db, sheet):
    """The independent review of the sync batch (on the live version too): 5 damage written, the tab closed before the
    read-back, a routine read brought the new number, and the wait ran out: worked out again on it, the damage was sent
    a second time once the sheet opened."""
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    characters.store(db, cole, sheet_read(cole, sheet))
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=1)
    db.commit()
    ddb_bridge.awake(db)
    db.commit()
    assert [i.state for i in intents_of(db, cole)] == ["live"] and db.get(BridgeBatch, batch["id"]).state == "done"
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, sheet))
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()
    assert ddb_bridge.outbox(db, cole) is None


def test_a_change_that_never_landed_still_waits_for_its_closed_sheet(player, db, sheet):
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    ddb_bridge.outbox(db, cole)
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=1)
    db.commit()
    ddb_bridge.awake(db)
    db.commit()
    [it] = intents_of(db, cole)
    assert ddb_bridge._for_sheet(it) and it.data["want"]["hp"]["removedHitPoints"] == 19


def test_a_number_with_nothing_to_compare_is_taken_at_the_copys_word(player, db, sheet):
    """A Wild Shape form let go of that the sheet doesn't have: there's no request for it, so nothing goes along."""
    cole = char(db, "Cole")
    characters.store(db, cole, sheet_read(cole, sheet))
    n = ddb_bridge.numbers(cole)
    assert not ddb_bridge._comparable(cole, "wildshape:1", False, n, {}) and ddb_bridge._comparable(cole, "death", ddb_bridge._value(n, "death"), n, {})


def went_quiet_and_opened(db, cole, sheet):
    """Its sheet closed for the wait timer, askdnd gave up, and the sheet opened again."""
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=1)
    db.commit()
    ddb_bridge.awake(db)
    db.commit()
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, sheet))
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()


def hurt_and_paid(db, cole):
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    ddb_bridge.add(db, cole, "use", {"field": "coin:gp", "delta": -1}, "Cole paid 1 gp")
    return ddb_bridge.outbox(db, cole)


@pytest.mark.parametrize("gold, then", [(0, ("sending", ["coin:gp"])), (49, ("not_yet", None))], ids=["the gold never went", "gold gained since"])
def test_a_batch_that_landed_in_part_before_its_sheet_closed_makes_only_the_rest(player, db, sheet, gold, then):
    """The independent review of the sync batch: the tab closed between two writes, and the damage that had landed was
    sent again with the gold. Gold at neither number is left for a person: askdnd can't tell whether its change landed."""
    cole = char(db, "Cole")
    batch, had = hurt_and_paid(db, cole), sheet["currencies"]["gp"]
    make(sheet, batch)
    sheet["currencies"]["gp"] = had + gold
    characters.store(db, cole, sheet_read(cole, sheet))
    went_quiet_and_opened(db, cole, sheet)
    after = ddb_bridge.outbox(db, cole)
    hurt, paid = intents_of(db, cole)
    assert hurt.state == "live"
    assert (paid.state, after and [op["field"] for op in after["ops"]]) == then


def test_what_landed_on_a_try_before_isnt_listed_when_the_rest_stops(player, db, sheet):
    """The independent review of the sync batch: the damage landed, the gold didn't, and the gold changed on D&D Beyond
    before the next try: the damage was listed as not made too, with 5 more counted on it."""
    cole = char(db, "Cole")
    batch, had = hurt_and_paid(db, cole), sheet["currencies"]["gp"]
    make(sheet, batch)
    sheet["currencies"]["gp"] = had + 50
    db.get(BridgeBatch, batch["id"]).attempts = 2
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=["coin:gp"], fresh=sheet_read(cole, sheet))
    hurt, paid = intents_of(db, cole)
    assert (hurt.state, paid.state) == ("live", "not_yet")


def test_three_tries_that_made_only_the_damage_list_only_the_gold(player, db, sheet):
    cole = char(db, "Cole")
    batch, had = hurt_and_paid(db, cole), sheet["currencies"]["gp"]
    make(sheet, batch)
    sheet["currencies"]["gp"] = had
    characters.store(db, cole, sheet_read(cole, sheet))
    db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
    ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
    hurt, paid = intents_of(db, cole)
    assert (hurt.state, paid.state) == ("live", "not_yet") and paid.data["want"] == {"coin:gp": had - 1}


def test_a_slot_used_and_given_back_doesnt_double_the_damage_beside_it(player, db, sheet):
    """The independent review of the sync batch: planned alone, giving a slot back touches nothing, which read as
    touching everything, so gold changed on the sheet counted the damage again."""
    cole = char(db, "Cole")
    was, had = shown(db, cole)["hit_points"]["current"], sheet["currencies"]["gp"]
    ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": 1, "max": 4}, "cast")
    ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": -1, "max": 4}, "undone")
    make(sheet, hurt_and_paid(db, cole))
    assert all(i.data["fields"] for i in intents_of(db, cole))
    sheet["currencies"]["gp"] = had + 49
    characters.store(db, cole, sheet_read(cole, sheet))
    db.commit()
    assert shown(db, cole)["hit_points"]["current"] == was - 5


def test_giving_up_leaves_a_character_another_request_has_in_hand(db_engine):
    """Its answer may be coming in right now: given up under it, a change just made was marked as not made."""
    from sqlalchemy.orm import Session

    from app.models import Character

    with Session(db_engine) as setup:
        cole = Character(name="Held", ddb_id="999", sheet_heard_at=datetime.now(UTC) - timedelta(hours=1))
        setup.add(cole)
        setup.flush()
        cid, it = cole.id, BridgeIntent(character_id=cole.id, kind="hp", data={"amount": -5}, label="Held took 5", state="waiting")
        setup.add(it)
        setup.commit()
        iid = it.id
    try:
        for held, state in ((True, "waiting"), (False, "not_yet")):
            with Session(db_engine) as holder, Session(db_engine) as other:
                if held:
                    ddb_bridge._lock(holder, cid)
                ddb_bridge._give_up(other)
                other.commit()
                assert other.get(BridgeIntent, iid).state == state
    finally:
        with Session(db_engine) as done:
            done.delete(done.get(BridgeIntent, iid))
            done.flush()
            done.delete(done.get(Character, cid))
            done.commit()


@pytest.mark.parametrize("batch", ["landed", "never landed", "never sent"])
def test_a_cast_and_its_undo_given_up_together_spend_nothing(player, db, sheet, batch):
    """The third review of the sync batch: given up with its sheet closed, the cast went once it opened and its Undo,
    which planned alone comes to nothing, never did."""
    cole = char(db, "Cole")
    ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": 1, "max": 4}, "cast")
    ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": -1, "max": 4}, "undone")
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    if batch != "never sent":
        sent = ddb_bridge.outbox(db, cole)
        if batch == "landed":
            make(sheet, sent)
            characters.store(db, cole, sheet_read(cole, sheet))
    went_quiet_and_opened(db, cole, sheet)
    after = ddb_bridge.outbox(db, cole)
    assert (after is None) if batch == "landed" else [op["field"] for op in after["ops"] if op["from"] != op["to"]] == ["hp"]
    if after:
        make(sheet, after)
        ddb_bridge.delivered(db, after["id"], ok=True, fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["live"] * 3


def test_a_slow_read_on_a_later_try_doesnt_send_the_damage_twice(player, db, sheet):
    """The third review of the sync batch: the damage had landed, but the read with the changed gold didn't show it yet:
    worked out again, it went a second time. It keeps its total, which the extension then finds there."""
    cole = char(db, "Cole")
    batch, had = hurt_and_paid(db, cole), sheet["currencies"]["gp"]
    db.get(BridgeBatch, batch["id"]).attempts = 2
    slow = copy.deepcopy(sheet)
    make(sheet, batch)
    slow["currencies"]["gp"] = sheet["currencies"]["gp"] = had + 50
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=["coin:gp"], fresh=sheet_read(cole, slow))
    kept = db.get(BridgeBatch, batch["id"])
    assert (kept.state, [op["field"] for op in kept.ops], list(kept.target), list(kept.before)) == ("ready", ["hp"], ["hp"], ["hp"])
    assert [i.state for i in intents_of(db, cole)] == ["sending", "not_yet"]
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["live", "not_yet"] and ddb_bridge.outbox(db, cole) is None


def test_a_payment_that_landed_in_part_lists_only_the_rest(player, db, sheet):
    """The third review of the sync batch: the gold went and the platinum didn't; the list then asked for the gold again."""
    cole = char(db, "Cole")
    sheet["currencies"]["pp"] = 5
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -1, "coin:pp": -1}, "said": "paid"}, "Cole paid")
    ddb_bridge.outbox(db, cole)
    sheet["currencies"]["gp"] -= 1
    characters.store(db, cole, sheet_read(cole, sheet))
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=1)
    db.commit()
    ddb_bridge.awake(db)
    [paid] = intents_of(db, cole)
    assert paid.state == "not_yet" and paid.data["want"] == {"coin:pp": 4}


@pytest.fixture
def part_paid(player, db, sheet):
    """Cole paid 1 gp, 1 pp and 1 sp; the gold went and the rest didn't, so it's listed for a person."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 20, "pp": 5, "sp": 9}
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -1, "coin:pp": -1, "coin:sp": -1}, "said": "paid"}, "Cole paid")
    stops_after(db, cole, sheet, gp=19)
    return cole


def stops_after(db, cole, sheet, **went):
    """The change is sent; only `went` reaches D&D Beyond, and its last try fails."""
    batch = ddb_bridge.outbox(db, cole)
    sheet["currencies"] |= went
    characters.store(db, cole, sheet_read(cole, sheet))
    db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
    ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
    db.commit()
    return batch


def test_try_again_makes_only_what_didnt_go_through(player, db, sheet, part_paid):
    """Issue 467: Try again worked the whole payment out afresh, and the gold that had landed was taken a second time."""
    [paid] = intents_of(db, part_paid)
    assert paid.state == "not_yet" and paid.data["want"] == {"coin:pp": 4, "coin:sp": 8}
    assert player.post(f"/bridge/retry/{paid.id}").status_code == 200
    assert stops_after(db, part_paid, sheet, pp=4) and paid.data["want"] == {"coin:sp": 8}  # (in part again: both are remembered)
    player.post(f"/bridge/retry/{paid.id}")
    batch = ddb_bridge.outbox(db, part_paid)
    assert db.get(BridgeBatch, batch["id"]).target == {"coin:sp": 8}
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(part_paid, sheet))
    assert paid.state == "live" and [sheet["currencies"][c] for c in ("gp", "pp", "sp")] == [19, 4, 8]


def test_undo_gives_back_only_what_went(player, db, sheet, part_paid):
    """Issue 467: Undo of a payment that went in part dropped the rest and left the gold gone."""
    [paid] = intents_of(db, part_paid)
    assert player.post(f"/bridge/dismiss/{paid.id}").status_code == 200
    assert ddb_bridge.outbox(db, part_paid) is None  # (the sheet's read first: the rest may have gone too, issue 491)
    ddb_bridge.heard(db, part_paid, saved=True, fresh=sheet_read(part_paid, sheet))
    batch = ddb_bridge.outbox(db, part_paid)
    assert paid.state == "dismissed" and db.get(BridgeBatch, batch["id"]).target == {"coin:gp": 20}


def test_undo_pressed_twice_gives_back_once(player, db, sheet, part_paid):
    [paid] = intents_of(db, part_paid)
    for _ in range(2):
        player.post(f"/bridge/dismiss/{paid.id}")
    player.post(f"/bridge/retry/{paid.id}")  # (Try again pressed on another page: it's undone already)
    ddb_bridge.heard(db, part_paid, saved=True, fresh=sheet_read(part_paid, sheet))
    batch = ddb_bridge.outbox(db, part_paid)
    assert db.get(BridgeBatch, batch["id"]).target == {"coin:gp": 20} and "not_yet" not in [i.state for i in intents_of(db, part_paid)]


@pytest.mark.parametrize("quiet, then", [(True, "waiting"), (False, "not_yet")], ids=["its sheet had closed", "it had failed"])
def test_a_coin_found_gone_later_isnt_taken_again(player, db, sheet, quiet, then):
    """The independent review of issue 467: the gold went as the tab closed, so no read showed it when the payment
    stopped; the next one did, and Try again took it twice. With nothing else changed, a closed sheet's rest goes by itself."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 20, "pp": 5}
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -1, "coin:pp": -1}, "said": "paid"}, "Cole paid")
    batch = ddb_bridge.outbox(db, cole)
    if not quiet:
        db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
        ddb_bridge.delivered(db, batch["id"], ok=False, error="The tab closed")
    sheet["currencies"]["gp"] = 19
    if quiet:
        went_quiet_and_opened(db, cole, sheet)
    else:
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    [paid] = intents_of(db, cole)
    assert (paid.state, paid.data["landed"]) == (then, ["coin:gp"])
    ddb_bridge.retry(db, paid.id)
    assert db.get(BridgeBatch, ddb_bridge.outbox(db, cole)["id"]).target == {"coin:pp": 4}


def test_coins_spent_from_a_gain_beside_them_arent_made_unwritten(player, db, sheet):
    """The nightly review (issue 470): 100 gp gained and 50 spent with 5 in the purse; planned alone the spend can't be
    made, so it counted as touching nothing, and a change meanwhile on D&D Beyond marked it made: 105 gp, not 55."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 5}
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": 100}, "said": "gained"}, "Cole gained")
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -50}, "said": "spent"}, "Cole spent")
    batch = ddb_bridge.outbox(db, cole)
    sheet["currencies"]["gp"] = 6
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=["coin:gp"], fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["waiting", "waiting"]
    assert db.get(BridgeBatch, ddb_bridge.outbox(db, cole)["id"]).target == {"coin:gp": 56}


def test_most_of_a_purse_gone_in_part_is_remembered(player, db, sheet):
    """The nightly review (issue 471): 30 of 50 gp went and the silver didn't; 30 can't be paid from the 20 left, so
    nothing was noted, Try again was refused and Undo gave nothing back."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 50, "sp": 9}
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -30, "coin:sp": -5}, "said": "paid"}, "Cole paid")
    stops_after(db, cole, sheet, gp=20)
    [paid] = intents_of(db, cole)
    assert paid.data["landed"] == ["coin:gp"] and paid.data["want"] == {"coin:sp": 4}
    player.post(f"/bridge/retry/{paid.id}")
    assert db.get(BridgeBatch, ddb_bridge.outbox(db, cole)["id"]).target == {"coin:sp": 4}


@pytest.mark.parametrize("read_first", [False, True], ids=["told-first", "read-first"])
@pytest.mark.parametrize("silver", [1, 0], ids=["in-two-coins", "in-one"])
def test_a_later_payment_isnt_credited_to_one_that_stopped(player, db, sheet, silver, read_first):
    """The nightly review (issue 472): a move of 10 gp failed, 10 gp was then spent, and the move's gold counted as gone
    (all of it, in one coin: ticked off as made, and lost). The new numbers may come before the browser says it's done."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 50, "sp": 9}
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -10} | ({"coin:sp": silver} if silver else {}), "said": "changed"}, "Cole changed")
    stops_after(db, cole, sheet)
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -10}, "said": "spent"}, "Cole spent")
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    if read_first:
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    stopped, spent = intents_of(db, cole)
    assert (stopped.state, spent.state, stopped.data.get("landed")) == ("not_yet", "live", None)


def test_undo_says_so_when_the_change_had_gone(player, db, sheet):
    """The nightly review (issue 473): pressed as the change went to the browser, the page said undone, and it was made."""
    cole = char(db, "Cole")
    it = ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -1}, "said": "paid"}, "Cole paid")
    ddb_bridge.outbox(db, cole)
    assert ddb_bridge.dismiss(db, it) is False
    db.commit()
    assert player.post(f"/bridge/dismiss/{it}").json()["undone"] is False  # (the corner card says so)
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:sp": -1}, "said": "paid"}, "Cole paid")
    waiting = intents_of(db, cole)[1]
    assert ddb_bridge.dismiss(db, waiting.id) and ddb_bridge.dismiss(db, waiting.id)  # (pressed twice: undone is undone)


def test_two_stopped_changes_that_cancel_out_on_a_coin_are_both_still_to_make(player, db, sheet):
    """The second review of issue 467: 1 gp paid and 1 gp gained, neither made: the gold looked as if the gain had gone."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 20, "pp": 5, "sp": 5}
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -1, "coin:pp": -1}, "said": "paid"}, "Cole paid")
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": 1, "coin:sp": 1}, "said": "gained"}, "Cole gained")
    stops_after(db, cole, sheet)
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    assert [(i.state, i.data.get("landed")) for i in intents_of(db, cole)] == [("not_yet", None)] * 2


def test_an_undo_waiting_on_a_payment_that_went_in_part_gives_back_what_went(player, db, sheet):
    """The independent review of issue 467: undone while it was being made, the payment then stopped in part, and both
    were dropped with the gold gone. The Coins card's Undo sent the whole amount back whatever had gone."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 20, "pp": 5}
    characters.store(db, cole, sheet_read(cole, sheet))
    paid = ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -1, "coin:pp": -1}, "said": "paid"}, "Cole paid")
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    undo = {**coins.undo_of({"coin:gp": -1, "coin:pp": -1}, paid)}
    assert player.post(f"/characters/{cole.id}/coins", data=undo).status_code == 200
    assert player.post(f"/characters/{cole.id}/coins", data=undo).status_code == 409  # (undone already)
    sheet["currencies"]["gp"] = 19
    characters.store(db, cole, sheet_read(cole, sheet))
    db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
    ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
    assert ddb_bridge.outbox(db, cole) is None  # (nothing's given back on a guess: the sheet is read first)
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    # (both dropped, and the gold on its way back)
    assert db.get(BridgeBatch, ddb_bridge.outbox(db, cole)["id"]).target == {"coin:gp": 20}


def test_hit_dice_that_went_arent_spent_again(player, db, sheet):
    """The independent review of issue 467: a Short Rest spends each class's dice in a request of its own."""
    cole = char(db, "Cole")
    n = ddb_bridge.numbers(cole)
    cls = next(f[8:] for f in ddb_bridge.fields(n) if f.startswith("hitdice:"))
    rest = {"kind": "short_rest", "data": {"spend": {cls: 1, "999": 1}, "landed": ["hitdice:999"]}}
    target, _, impossible, _ = ddb_bridge.plan([rest], n, every=True)
    assert set(target) == {f"hitdice:{cls}"} and not impossible


def test_a_potion_drunk_in_part_is_healed_not_drunk_again(player, db, sheet):
    """Issue 467: its count went down and its healing didn't; one more was taken with it."""
    n = ddb_bridge.numbers(char(db, "Cole"))
    item = next(i for i, count in n["items"].items() if count > 0)
    drink = {"kind": "drink", "data": {"item": item, "name": "Potion", "heal": 3, "landed": [f"item:{item}"]}}
    assert set(ddb_bridge.plan([drink], n, every=True)[0]) == {"hp"}


def test_a_change_only_compared_isnt_made_by_a_read_that_isnt_the_sheets(player, db, sheet, monkeypatch):
    """The third review of the sync batch: askdnd's copy had Heroic Inspiration off already, so the change went along only
    to be compared, and the next public read, as old, marked it made with the sheet still showing it on."""
    cole = char(db, "Cole")
    sheet["inspiration"] = False
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "set", {"field": "inspiration", "value": False}, "Heroic Inspiration spent")
    monkeypatch.setattr(characters, "read_released", lambda db, character: public_read(sheet))
    assert ddb_bridge.outbox(db, cole)["ops"][0]["from"] is False
    ddb_bridge.heard(db, cole, saved=False)
    assert [i.state for i in intents_of(db, cole)] == ["sending"]
    ddb_bridge.heard(db, cole, saved=False, fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["live"]


# ------------------------------------------------------------------ several changes to one number (issue 485)

ONE_NUMBER = {  # a change by `d`, what the sheet shows of it, and the sheet as it starts
    "coins": (lambda d: ("coins", {"deltas": {"coin:gp": d}, "said": "changed"}), lambda n: ddb_bridge.fields(n)["coin:gp"]),
    "damage": (lambda d: ("hp", {"amount": -d}), lambda n: n["removed"]),
    "slots": (lambda d: ("use", {"field": "slot:1", "delta": 1 if d > 0 else -1}), lambda n: ddb_bridge.fields(n)["slot:1"]),
}
WORTH = {"coins": lambda d: d, "damage": lambda d: d, "slots": lambda d: 1 if d > 0 else -1}


def several(db, sheet, what, by):
    """Cole with room to go up and down in each number, and these changes to one of them asked for: (Cole, start)."""
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 50}
    sheet["removedHitPoints"], sheet["temporaryHitPoints"] = 12, 0
    next(s for s in sheet["spellSlots"] if s["level"] == 1)["used"] = 1
    characters.store(db, cole, sheet_read(cole, sheet))
    make_it, shows = ONE_NUMBER[what]
    for d in by:
        kind, data = make_it(d)
        ddb_bridge.add(db, cole, kind, data, f"Cole {what} {d}")
    return cole, shows(ddb_bridge.numbers(cole))


def adds_up(db, cole, what, by, start):
    """What the sheet shows and what's still listed come to every change once: none lost, none made twice."""
    left = sum(WORTH[what](d) for d, it in zip(by, intents_of(db, cole), strict=True) if it.state != "live")
    assert ONE_NUMBER[what][1](ddb_bridge.numbers(cole)) + left == start + sum(WORTH[what](d) for d in by)


BY = {"same-twice": (5, 5), "two": (5, 3), "cancel": (5, -5), "back-and-again": (5, -5, 3), "three": (4, 4, 4)}


@pytest.mark.parametrize("what", list(ONE_NUMBER))
@pytest.mark.parametrize("by", list(BY.values()), ids=list(BY))
@pytest.mark.parametrize("landed", [False, True], ids=["none-landed", "landed-unheard"])
def test_changes_to_one_number_that_stop_together_each_count_once(player, db, sheet, what, by, landed):
    """The weekly review (issue 485): judged one at a time, a change that never went was ticked off as made because the
    ones before it cancelled out, and of two that both went unheard the first was listed as not made."""
    if what == "slots" and len(by) == 3 and min(by) > 0:
        by = by[:2]  # (a slot more than Cole has)
    cole, start = several(db, sheet, what, by)
    batch = ddb_bridge.outbox(db, cole)
    if batch:
        db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
        ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
        if landed:
            make(sheet, batch)
    for _ in range(2):  # (a second read says no more than the first)
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
        adds_up(db, cole, what, by, start)
    if batch and landed and sum(by):  # (ones that cancel out leave the sheet as it was: nothing to tell by)
        assert {i.state for i in intents_of(db, cole)} == {"live"}


@pytest.mark.parametrize("what", list(ONE_NUMBER))
@pytest.mark.parametrize("stopped", [1, 2])
@pytest.mark.parametrize("read_first", [False, True], ids=["told-first", "read-first"])
def test_a_later_change_that_lands_isnt_credited_to_the_ones_that_stopped(player, db, sheet, what, stopped, read_first):
    """The weekly review (issue 485): a cast's slot never went, the next cast's did, and both were ticked off with one
    slot used. The same with damage, and with two payments that stopped before one that went."""
    cole, start = several(db, sheet, what, ())
    kind, data = ONE_NUMBER[what][0](1)
    for _ in range(stopped):
        ddb_bridge.add(db, cole, kind, dict(data), "Cole, stopped")
        stops_after(db, cole, sheet)
    ddb_bridge.add(db, cole, kind, dict(data), "Cole, made")
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    if read_first:
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    for _ in range(2):
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["not_yet"] * stopped + ["live"]
    adds_up(db, cole, what, (1,) * (stopped + 1), start)


def test_two_stops_of_the_same_payment_made_by_hand_once_tick_off_one(player, db, sheet):
    """Issue 485: 10 gp paid twice, stopped each time, then taken off by hand once: one payment is still to make, on
    the next read too."""
    cole, start = several(db, sheet, "coins", ())
    for _ in range(2):
        ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -10}, "said": "paid"}, "Cole paid")
        stops_after(db, cole, sheet)
    sheet["currencies"]["gp"] = 40
    for _ in range(3):
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    assert sorted(i.state for i in intents_of(db, cole)) == ["live", "not_yet"]
    sheet["currencies"]["gp"] = 30
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["live", "live"]


def test_a_gain_that_shares_unwritten_gold_with_a_stopped_payment_isnt_made(player, db, sheet):
    """The weekly review (issue 485): 10 gp paid for 1 sp beside 10 gp gained: only the silver changes, it came back
    wrong, and the gain counted as made; Try again on the payment then took 10 gp too many."""
    cole, _ = several(db, sheet, "coins", ())
    sheet["currencies"] |= {"sp": 5}
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -10, "coin:sp": 1}, "said": "paid"}, "Cole paid")
    ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": 10}, "said": "gained"}, "Cole gained")
    batch = ddb_bridge.outbox(db, cole)
    assert db.get(BridgeBatch, batch["id"]).target == {"coin:gp": 50, "coin:sp": 6}  # (the gold only to compare)
    sheet["currencies"]["sp"] = 9
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    assert [i.state for i in intents_of(db, cole)] == ["not_yet"] * 2


@pytest.mark.parametrize("what", ["coins", "damage"])
@pytest.mark.parametrize("a, b", [(1, 2), (1, 1), (2, 1), (1, -1), (3, -1)])
@pytest.mark.parametrize("next_one", ["conflicts", "fails"])
def test_a_change_that_landed_unheard_is_found_as_the_next_one_meets_it(player, db, sheet, what, a, b, next_one):
    """The review of issue 485: a hit landed with nobody told, and the next one found the number moved (or failed): the
    first stayed listed, its Try again a second hit; or the next, for as much, was taken for it."""
    cole, start = several(db, sheet, what, ())

    def ask(d):
        kind, data = ONE_NUMBER[what][0](d)
        ddb_bridge.add(db, cole, kind, data, f"Cole {what} {d}")
    ask(a)
    make(sheet, stops_after(db, cole, sheet))
    ask(b)
    batch = ddb_bridge.outbox(db, cole)
    if next_one == "fails":
        db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
        ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
    else:
        ddb_bridge.delivered(db, batch["id"], ok=False, error="changed", fresh=sheet_read(cole, sheet), conflicts=[batch["ops"][0]["field"]])
    while batch := ddb_bridge.outbox(db, cole):
        make(sheet, batch)
        ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    adds_up(db, cole, what, (a, b), start)
    if next_one == "conflicts":
        assert [i.state for i in intents_of(db, cole)] == ["live", "live"]


@pytest.mark.parametrize("seed", range(40))
def test_any_run_of_changes_each_counts_once(player, db, sheet, seed):
    """Issue 485, whatever the order: changes to one number that land, fail, land unheard, meet a sheet that moved, or
    wait for a closed one. What the sheet shows and what's listed always come to every change once."""
    r = random.Random(seed)
    what = r.choice(list(ONE_NUMBER))
    cole, start = several(db, sheet, what, ())
    asked = []
    for _ in range(r.randint(2, 6)):
        for d in (r.choice([1, 1, -1] if what == "slots" else [1, 1, -1, 2, 3, -2]) for _ in range(r.randint(1, 2))):
            if start + sum(asked) + d in (range(3) if what == "slots" else range(2, 70)):
                kind, data = ONE_NUMBER[what][0](d)
                ddb_bridge.add(db, cole, kind, data, f"Cole {what} {d}")
                asked.append(d)
        how = r.choice(["made", "read first", "conflict", "failed", "landed unheard", "closed", "closed, landed"])
        if batch := ddb_bridge.outbox(db, cole):
            if how in ("made", "read first", "landed unheard", "closed, landed"):
                make(sheet, batch)
            if how == "read first":
                ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
            if how.startswith("closed"):
                cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=3)
                db.flush()
                ddb_bridge._give_up(db)
                cole.sheet_heard_at = datetime.now(UTC)
                db.flush()
            elif how in ("failed", "landed unheard"):
                db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
                ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
            else:
                ddb_bridge.delivered(db, batch["id"], ok=how != "conflict", fresh=sheet_read(cole, sheet),
                                     conflicts=[batch["ops"][0]["field"]] if how == "conflict" else None)
        for _ in range(r.randint(0, 2)):
            ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    adds_up(db, cole, what, asked, start)
