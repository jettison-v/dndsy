"""Inventory in play (app/inventory.py, app/resources.py): equip, attune, counts and coins, through the bridge."""

import copy

import pytest
from sqlalchemy import select

from app import characters, conditions, ddb_bridge, ddb_fields
from app.models import BridgeIntent, Campaign
from tests.table_setup import char, plain_id


@pytest.fixture(autouse=True)
def test_campaign(db, sheet):
    """Live state comes with Sync with D&D Beyond (app/vtt.py), switched on for the campaign."""
    db.get(Campaign, char(db, "Cole").campaign_id).vtt_pieces = ["sync"]
    db.flush()


def item(cole, **want):
    inv = characters.character_summary(cole)["inventory"]
    return next(i for i in inv if i["key"].startswith("item:") and all(i.get(k) == v for k, v in want.items()))


def iid(it):
    return it["key"].split(":", 1)[1]


def test_equip_goes_to_d_and_d_beyond(player, db, sheet):
    cole = char(db, "Cole")
    it = item(cole, equipped=True)
    r = player.post(f"/characters/{cole.id}/items/{iid(it)}/equip", data={"on": ""})
    assert r.status_code == 204 and "bridgeDeliver" in r.headers["HX-Trigger"]
    change = db.scalar(select(BridgeIntent))
    assert change.kind == "set" and change.data == {"field": f"equipped:{iid(it)}", "value": False}


def test_an_items_count_goes_down_as_its_used(player, db, sheet):
    cole = char(db, "Cole")
    inv = next(i for i in sheet["inventory"] if (i.get("quantity") or 0) > 1)
    r = player.post(f"/characters/{cole.id}/count?field=item:{inv['id']}", data={"to": "use"})
    assert r.status_code == 200, r.text
    change = db.scalar(select(BridgeIntent))
    assert change.kind == "item" and change.data["delta"] == -1


def test_only_the_player_and_only_where_sync_is_on(player, dm, db, sheet):
    cole = char(db, "Cole")
    it = item(cole, equipped=True)
    assert dm.post(f"/characters/{cole.id}/items/{iid(it)}/equip", data={"on": "1"}).status_code == 404
    db.get(Campaign, cole.campaign_id).vtt_pieces = []
    db.flush()
    assert player.post(f"/characters/{cole.id}/items/{iid(it)}/equip", data={"on": "1"}).status_code == 404
    assert player.get(f"/characters/{cole.id}/coins").status_code == 404


def test_move_an_item_to_another_bag_or_carried(player, db, sheet):
    """Brett, Nov 3 (parity with D&D Beyond): an item's panel has Move to, listing the character's bags and Carried; a
    bag itself isn't moved, and only into a bag the character has."""
    cole = char(db, "Cole")
    bag = next(i for i in sheet["inventory"] if (i.get("definition") or {}).get("isContainer"))
    thing = next(i for i in sheet["inventory"] if not (i.get("definition") or {}).get("isContainer") and i["containerEntityId"] == sheet["id"])
    panel = player.get(f"/characters/{cole.id}/detail", params={"ref": f"item:{thing['id']}"}).text
    assert f'hx-post="/characters/{cole.id}/items/{thing["id"]}/move"' in panel and f'<option value="{bag["id"]}">' in panel
    r = player.post(f"/characters/{cole.id}/items/{thing['id']}/move", data={"to": str(bag["id"])})
    assert r.status_code == 204, r.text
    assert db.scalar(select(BridgeIntent)).data == {"field": f"container:{thing['id']}", "value": bag["id"]}
    assert player.post(f"/characters/{cole.id}/items/{thing['id']}/move", data={"to": "me"}).status_code == 204
    assert player.post(f"/characters/{cole.id}/items/{thing['id']}/move", data={"to": str(thing["id"])}).status_code == 404
    assert player.post(f"/characters/{cole.id}/items/{bag['id']}/move", data={"to": "me"}).status_code == 404


# ------------------------------------------------------------------ Remove, once it's used up (issue 440)


def spent(db, sheet, name="Potion of Healing", quantity=1, **use):
    """Cole's potion as D&D Beyond keeps one that's drunk: still there, its one use marked used."""
    row = next(i for i in sheet["inventory"] if i["definition"]["name"] == name)
    row["quantity"] = quantity
    row["limitedUse"] = {"maxUses": 1, "resetType": "Consumable", "numberUsed": 1, "resetTypeDescription": "", **use} if use is not None else None
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    db.commit()
    return cole, row


def changes(db, cole):
    return list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id).order_by(BridgeIntent.id)))


def offers(client, cole, row):
    return "data-item-remove" in client.get(f"/characters/{cole.id}/detail", params={"ref": f"item:{row['id']}"}).text


def test_a_used_up_item_is_removed_from_the_d_and_d_beyond_sheet(player, db, sheet):
    """Mark's idea, Brett's yes (Dec 23): off D&D Beyond too, never hidden in askdnd alone; asked first."""
    cole, row = spent(db, sheet)
    url = f"/characters/{cole.id}/items/{row['id']}/remove"
    assert offers(player, cole, row)
    assert "data-use-go" in player.get(url).text and not changes(db, cole)  # (the window alone changes nothing)
    r = player.post(url)
    assert r.status_code == 200 and "undo" not in r.json(), r.text
    [it] = changes(db, cole)
    assert (it.kind, it.data) == ("remove_item", {"item": row["id"], "name": "Potion of Healing", "used_up": True})
    uses, op = ddb_bridge.outbox(db, cole)["ops"]
    assert (op["method"], op["body"]["id"], op["to"]) == ("DELETE", row["id"], None)
    assert uses["field"] == f"charges:{row['id']}" and uses["from"] == uses["to"] == 1  # (compared, never written: issue 453)
    assert not offers(player, cole, row)  # (its row stays, marked on its way, until D&D Beyond has it gone)
    assert player.post(url).status_code == 409 and len(changes(db, cole)) == 1  # (pressed twice: once)


@pytest.mark.parametrize("use", [{"numberUsed": 0}, {"resetType": 3}, {"resetType": "Other"}, {"maxUses": 3, "numberUsed": 2}],
                         ids=["not used", "back at dawn", "comes back some other way", "one charge left"])
def test_remove_is_only_for_an_item_nothing_brings_back(player, db, sheet, use):
    cole, row = spent(db, sheet, **use)
    url = f"/characters/{cole.id}/items/{row['id']}/remove"
    assert not offers(player, cole, row)
    assert player.get(url).status_code == 409 and player.post(url).status_code == 409 and not changes(db, cole)


def test_a_used_up_items_own_action_opens_the_same_panel(player, db, sheet):
    """An action an item gives is asked for as "item:12#turn-invisible": the item's panel, with Remove."""
    cole, row = spent(db, sheet)
    r = player.get(f"/characters/{cole.id}/detail", params={"ref": f"item:{row['id']}#drink"})
    assert r.status_code == 200 and "data-item-remove" in r.text


def test_a_stack_with_one_marked_used_is_not_used_up(player, db, sheet):
    cole, row = spent(db, sheet, quantity=2)
    assert not offers(player, cole, row)


def test_a_bag_is_never_removed(player, db, sheet):
    bag = next(i for i in sheet["inventory"] if (i.get("definition") or {}).get("isContainer"))
    cole, row = spent(db, sheet, name=bag["definition"]["name"], quantity=0)
    assert not offers(player, cole, row) and player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 409


def test_removing_waits_for_the_items_last_use_and_is_undone_with_it(player, db, sheet):
    """Drunk and removed at once: D&D Beyond gets the use first, in a batch of its own, then the removal."""
    cole, row = spent(db, sheet, numberUsed=0)
    assert player.post(f"/characters/{cole.id}/use/{row['id']}").status_code == 200
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    *_, used, gone = [i for i in changes(db, cole) if i.kind in ("use", "remove_item")]
    assert gone.kind == "remove_item" and gone.data["after"] == used.id
    assert ddb_bridge.follow(db, cole, gone.id)["says"] == ddb_bridge.SAYS["behind"]  # (never "the other sheet")
    assert all(op["method"] != "DELETE" for op in ddb_bridge.outbox(db, cole)["ops"])
    used.state = "dismissed"
    db.flush()
    assert ddb_bridge._due(db, [gone]) == [] and gone.state == "dismissed" and "other sheet" not in gone.error


@pytest.mark.parametrize("quantity, use", [(1, {"numberUsed": 0}), (1, None)], ids=["a one-use mark", "a count"])
@pytest.mark.parametrize("landed", [False, True], ids=["the drink on its way", "the drink on D&D Beyond"])
def test_undoing_the_drink_after_remove_keeps_the_item(player, db, sheet, quantity, use, landed):
    """Drink, Remove, then Undo on the drink's card: a potion with a use left is never deleted from D&D Beyond."""
    cole, row = spent(db, sheet, quantity=quantity, **(use or {}))
    if use is None:
        row["limitedUse"] = None
        characters.refresh(db, cole)
        db.commit()
    drunk = player.post(f"/characters/{cole.id}/use/{row['id']}").json()
    if landed:
        for it in changes(db, cole):
            it.state = "live"
        if use is None:
            row["quantity"] = 0
        else:
            row["limitedUse"]["numberUsed"] = 1
        characters.refresh(db, cole)
        db.commit()
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    r = player.post(f"/characters/{cole.id}/use/{row['id']}/undo", data=drunk["undo"])
    assert r.status_code == 200, r.text
    db.expire_all()
    [gone] = [i for i in changes(db, cole) if i.kind == "remove_item"]
    assert gone.state == "dismissed"
    assert all(op["method"] != "DELETE" for op in (ddb_bridge.outbox(db, cole) or {"ops": []})["ops"])


@pytest.mark.parametrize("how", ["undone in askdnd", "put back on D&D Beyond"])
def test_a_removal_that_failed_never_deletes_an_item_used_less_since(player, db, sheet, how):
    """The independent review, Dec 23: the removal didn't go through, the drink was undone, and Try again would have
    deleted a potion with its use left."""
    cole, row = spent(db, sheet, numberUsed=0)
    drunk = player.post(f"/characters/{cole.id}/use/{row['id']}").json()
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    [gone] = [i for i in changes(db, cole) if i.kind == "remove_item"]
    for it in changes(db, cole):
        it.state = "live"
    gone.state = "not_yet"
    row["limitedUse"]["numberUsed"] = 1 if how == "undone in askdnd" else 0
    characters.refresh(db, cole)
    db.commit()
    if how == "undone in askdnd":
        assert player.post(f"/characters/{cole.id}/use/{row['id']}/undo", data=drunk["undo"]).status_code == 200
        db.expire_all()
        assert gone.state == "dismissed"
        return
    ddb_bridge.retry(db, gone.id)
    db.commit()
    assert ddb_bridge.outbox(db, cole) is None and gone.state == "not_yet" and "isn't used up any more" in gone.error


def test_a_removal_waits_for_its_sheet_with_the_drink_before_it(player, db, sheet):
    """The independent review, Dec 23: planned without the drink it follows, it looked impossible and never resumed."""
    cole, row = spent(db, sheet, numberUsed=0)
    player.post(f"/characters/{cole.id}/use/{row['id']}")
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    its = changes(db, cole)
    for it in its:
        it.state = "not_yet"
    ddb_bridge._note_stopped(ddb_bridge.numbers(cole), its, quiet={i.id for i in its})
    ddb_bridge._catch_up(db, cole, ddb_bridge.numbers(cole))
    assert {it.state for it in its} == {"waiting"}


@pytest.mark.parametrize("more", [{"count": 2}, {"damage": "1d8 slashing"}, {"armor_class": 14}, {"attunement": "attuned"}], ids=plain_id)
def test_what_is_still_worth_having_is_never_used_up(more):
    """The review of PR 665: two of something with 3 charges each, or a weapon whose charges never come back."""
    it = {"count": 1, "quantity": 1, "charges": {"max": 3, "used": 3, "left": 0, "reset": "Used up"}, "damage": "", "armor_class": None, "attunement": ""}
    assert conditions.used_up(it) and not conditions.used_up({**it, **more})


def test_only_its_player_removes_an_item_and_only_with_the_sheet_open(player, dm, db, sheet, monkeypatch):
    cole, row = spent(db, sheet)
    url = f"/characters/{cole.id}/items/{row['id']}/remove"
    assert dm.post(url).status_code == 404 and not offers(dm, cole, row)
    monkeypatch.setattr(ddb_bridge, "reachable", lambda *a, **k: False)
    assert "data-use-go" not in player.get(url).text
    assert player.post(url).status_code == 409 and not changes(db, cole)


# ------------------------------------------------------------------ the sync batch (Dec 27)


def test_a_drink_isnt_undone_once_its_item_is_being_removed(player, db, sheet):
    """Issue 453: the removal was with the browser already, so Undo said the potion was put back and it was deleted."""
    cole, row = spent(db, sheet, numberUsed=0)
    drunk = player.post(f"/characters/{cole.id}/use/{row['id']}").json()
    for it in changes(db, cole):
        it.state = "live"
    row["limitedUse"]["numberUsed"] = 1
    characters.refresh(db, cole)
    db.commit()
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    assert ddb_bridge.outbox(db, cole)
    db.commit()
    many = len(changes(db, cole))
    r = player.post(f"/characters/{cole.id}/use/{row['id']}/undo", data=drunk["undo"])
    assert r.status_code == 409 and "being removed" in r.json()["detail"]
    db.rollback()  # (a refused press saves nothing)
    db.expire_all()
    assert len(changes(db, cole)) == many and changes(db, cole)[-1].state == "sending"


def test_a_removal_goes_with_the_items_uses_to_compare(player, db, sheet):
    """Issue 453: a use put back on D&D Beyond since askdnd's last look: the extension finds it, and the item stays."""
    cole, row = spent(db, sheet)
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    assert next((op["field"], op["from"], op["to"]) for op in batch["ops"]) == (f"charges:{row['id']}", 1, 1)
    row["limitedUse"]["numberUsed"] = 0
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=[f"charges:{row['id']}"])
    assert ddb_bridge.outbox(db, cole) is None
    [gone] = changes(db, cole)
    assert gone.state == "not_yet" and "isn't used up any more" in gone.error


@pytest.mark.parametrize("attempts", [1, 2], ids=["deleted by hand", "landed on the try before"])
def test_a_removal_whose_item_is_gone_already_is_settled(player, db, sheet, attempts):
    """The item gone with its uses: only the compared number differs, and the removal is made. (The independent review of
    the sync batch: deleted by hand on D&D Beyond first, Remove failed for good.)"""
    cole, row = spent(db, sheet)
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    batch = ddb_bridge.outbox(db, cole)
    db.get(ddb_bridge.BridgeBatch, batch["id"]).attempts = attempts
    sheet["inventory"] = [i for i in sheet["inventory"] if i["id"] != row["id"]]
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=[f"charges:{row['id']}"])
    [gone] = changes(db, cole)
    assert gone.state == "live"


@pytest.mark.parametrize("landed", [False, True], ids=["nothing landed", "the damage landed"])
def test_a_use_put_back_before_a_later_try_stops_only_the_removal(player, db, sheet, landed):
    """The removal is never marked made, and damage in the same batch is made once."""
    cole, row = spent(db, sheet)
    was = ddb_bridge.numbers(cole)["removed"]
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    batch = ddb_bridge.outbox(db, cole)
    db.get(ddb_bridge.BridgeBatch, batch["id"]).attempts = 2
    row["limitedUse"]["numberUsed"] = 0
    if landed:
        sheet["removedHitPoints"] = was + 5
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=[f"charges:{row['id']}"])
    db.get(ddb_bridge.BridgeBatch, batch["id"]).next_at = 0  # (its next try waits a few seconds)
    after = ddb_bridge.outbox(db, cole)
    gone, hurt = changes(db, cole)
    if landed:
        assert after is None and (gone.state, hurt.state) == ("not_yet", "live")
        return
    assert [(op["field"], op["to"]["removedHitPoints"]) for op in after["ops"]] == [("hp", was + 5)] and hurt.state == "sending"
    sheet["removedHitPoints"] = was + 5
    ddb_bridge.delivered(db, after["id"], ok=True)
    assert ddb_bridge.outbox(db, cole) is None and (gone.state, hurt.state) == ("not_yet", "live")


def test_undoing_a_drink_waits_for_a_removal_another_page_is_saving(player, db, sheet, monkeypatch):
    """The independent review of the sync batch: looked before Remove had saved, the Undo missed it, and both went."""
    cole, row = spent(db, sheet)
    lock, first = ddb_bridge._lock, []

    def the_other_page_first(db, character_id):
        lock(db, character_id)
        if not first:
            first.append(BridgeIntent(character_id=cole.id, kind="remove_item", data={"item": row["id"], "name": "Potion of Healing", "used_up": True}, label="removed"))
            db.add(first[0])
            db.flush()

    monkeypatch.setattr(ddb_bridge, "_lock", the_other_page_first)
    ddb_bridge.add(db, cole, "use", {"field": f"charges:{row['id']}", "delta": -1}, "put back")
    assert first[0].state == "dismissed"


def test_remove_pressed_on_two_pages_at_once_makes_one_removal(player, db, sheet, monkeypatch):
    """Issue 453: both looked before either had saved. The second waits for the character, then looks."""
    cole, row = spent(db, sheet)
    lock, first = ddb_bridge._lock, []

    def the_other_page_first(db, character_id):
        lock(db, character_id)
        if not first:
            first.append(ddb_bridge.add(db, cole, "remove_item", {"item": row["id"], "name": "Potion of Healing", "used_up": True}, "removed"))

    monkeypatch.setattr(ddb_bridge, "_lock", the_other_page_first)
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 409
    assert first and len(changes(db, cole)) == 1


@pytest.mark.parametrize("drunk_after", [False, True], ids=["drunk, then given", "given, then drunk"])
def test_removing_a_stack_waits_for_one_given_to_someone(player, db, sheet, drunk_after):
    """Issue 445: 2 potions, one given to someone whose sheet is closed and one drunk: Remove went by itself, D&D Beyond
    still counted the given one, and the removal was refused."""
    cole, row = spent(db, sheet, quantity=2)
    row["limitedUse"] = None
    characters.refresh(db, cole)
    trah = char(db, "Trah")
    got = ddb_bridge.add(db, trah, "add_item", {"definition": 1, "entityTypeId": 1, "quantity": 1, "name": "Potion of Healing"}, "Trah got one")

    def gives():
        ddb_bridge.add(db, cole, "item", {"item": row["id"], "delta": -1, "name": "Potion of Healing", "after": got}, "Cole gave one")

    def drinks():
        assert player.post(f"/characters/{cole.id}/use/{row['id']}").status_code == 200

    for step in (gives, drinks) if drunk_after else (drinks, gives):
        step()
    db.commit()
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    gone = changes(db, cole)[-1]
    assert gone.kind == "remove_item"
    first = ddb_bridge.outbox(db, cole)  # (the drink alone: the gift waits for Trah's sheet)
    assert first and all(op["method"] != "DELETE" for op in first["ops"])
    for op in first["ops"]:
        if op["field"] == f"item:{row['id']}":
            row["quantity"] = op["to"]
        elif op["field"] == "hp":
            sheet.update(op["to"])
    ddb_bridge.delivered(db, first["id"], ok=True)
    assert ddb_bridge.outbox(db, cole) is None and gone.state == "waiting"  # (never refused)
    assert ddb_bridge.progress(db, cole, [gone])[gone.id]["state"] == "behind"
    db.get(BridgeIntent, got).state = "live"
    db.commit()
    second = ddb_bridge.outbox(db, cole)
    row["quantity"] = 0
    ddb_bridge.delivered(db, second["id"], ok=True)
    assert [op["method"] for op in ddb_bridge.outbox(db, cole)["ops"]][-1] == "DELETE"


def the_sheet(cole, sheet):
    """The extension's own read of the sheet, as it is now."""
    got = characters.read(cole.ddb_id, fetch=lambda _id: copy.deepcopy(sheet))
    got.sheet = True
    return got


def the_extension(db, cole, sheet, batch):
    """What ddb-page.js `run` does with a batch: nothing with a number at neither value, else each one still to make."""
    todo, conflicts = [], []
    for op in batch["ops"]:
        v = ddb_fields.pick(sheet, op["read"])
        if v != op["to"]:
            (todo if v == op["from"] else conflicts).append(op)
    for op in [] if conflicts else todo:
        if op["field"] == "hp":
            sheet.update(op["to"])
        elif op["field"].startswith("item:"):
            sheet["inventory"] = [i for i in sheet["inventory"] if f"item:{i['id']}" != op["field"]]
    ddb_bridge.delivered(db, batch["id"], ok=not conflicts, conflicts=[op["field"] for op in conflicts], fresh=the_sheet(cole, sheet))
    db.commit()


@pytest.mark.parametrize("attempts, landed", [(1, False), (2, False), (2, True)], ids=["first try", "second try", "second try, damage in"])
@pytest.mark.parametrize("item", ["gone", "put back"])
def test_a_removal_and_damage_in_one_batch_each_end_as_they_should(player, db, sheet, monkeypatch, item, attempts, landed):
    """The independent review of the sync batch: judged whole, an item gone already was listed as not removed, or took the
    damage beside it down with it."""
    cole, row = spent(db, sheet)
    was = ddb_bridge.numbers(cole)["removed"]
    assert player.post(f"/characters/{cole.id}/items/{row['id']}/remove").status_code == 200
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "Cole took 5")
    batch = ddb_bridge.outbox(db, cole)
    db.get(ddb_bridge.BridgeBatch, batch["id"]).attempts = attempts
    if landed:
        sheet["removedHitPoints"] = was + 5
    if item == "gone":
        sheet["inventory"] = [i for i in sheet["inventory"] if i["id"] != row["id"]]
    else:
        row["limitedUse"]["numberUsed"] = 0
    monkeypatch.setattr(characters, "read_released", lambda db, character: the_sheet(character, sheet))
    for _ in range(6):
        if batch:
            the_extension(db, cole, sheet, batch)
            db.get(ddb_bridge.BridgeBatch, batch["id"]).next_at = 0  # (its next try waits a few seconds)
        batch = ddb_bridge.outbox(db, cole)
    removed, hurt = changes(db, cole)
    assert (removed.state, hurt.state) == ("live" if item == "gone" else "not_yet", "live")
    assert sheet["removedHitPoints"] == was + 5 and any(i["id"] == row["id"] for i in sheet["inventory"]) == (item == "put back")
