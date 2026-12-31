"""An Undo of a change that failed, or whose number moved since: shown nowhere as still to make, never stuck behind a
closed sheet, and giving back what D&D Beyond kept, whichever Undo was pressed (issues 491 to 495, 500 to 502)."""
import copy
import random
from datetime import UTC, datetime, timedelta
from itertools import permutations
from urllib.parse import quote

import pytest
from sqlalchemy import update

from app import characters, ddb_bridge, feature_use, gifts, live, resources
from app.models import BridgeBatch, BridgeIntent
from tests.test_ddb_bridge import intents_of, make, public_read, put, sheet_read
from tests.test_gifts import aid_waiting, table, with_sheet
from tests.test_stopped_changes import all_made, cast, closed, cole, extension, fails, lands, read, slot, states


def numbers_on(cole, sheet):
    """What D&D Beyond holds now, whatever askdnd's copy says."""
    got = sheet_read(cole, sheet)
    return ddb_bridge._numbers(got.raw, got.summary)


def pay(player, cole, amount=10):
    return player.post(f"/characters/{cole.id}/coins", data={"to": "spend", "coin": "gp", "amount": str(amount)}).json()


def undo(player, done):
    return player.post(done["undoUrl"], data=done["undo"])


def failed(db, cole, sheet, kept=False):
    """What waits, sent and answered as failed on its last try; `kept`, though D&D Beyond has it."""
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    if kept:
        make(sheet, batch)
    fails(db, batch)


def shown(player, db, cole):
    """What says a change didn't go through: the corner card, the Live pill's count, the Live window."""
    db.expire_all()
    card = player.get(f"/bridge/follow/{cole.id}?upto={max(i.id for i in intents_of(db, cole))}").json()["state"]
    window = player.get(f"/live?c={cole.id}").text
    return card, [i.label for i in intents_of(db, cole) if f"/bridge/dismiss/{i.id}" in window]


@pytest.mark.parametrize("press", [cast, pay], ids=["a spell", "a payment"])
def test_a_failed_change_undone_is_shown_nowhere(player, db, sheet, cole, press):
    """Undone, its own card said it didn't go through, with Try again, until the sheet was read (issue 493)."""
    done = press(player, cole)
    failed(db, cole, sheet)
    card, listed = shown(player, db, cole)
    assert card == "failed" and listed
    assert undo(player, done).status_code == 200
    assert shown(player, db, cole) == ("done", [])
    with_bridge = next(r for r in live.rows_from(db) if r["id"] == cole.id)
    assert not with_bridge["by_hand"]
    icon = next(c for c in player.get("/bridge/links").json()["characters"] if c["page"] == f"/characters/{cole.id}/battle")
    assert (icon["failed"], icon["on_way"]) == (0, 0)  # (the extension's own card)
    all_made(db, cole, sheet)
    assert slot(sheet) == 1 and sheet["currencies"]["gp"] == 50


def test_a_failed_heal_undone_isnt_counted_as_coming(player, db, sheet, cole):
    """The end of Aid works out its healing from what's coming (`gifts._sheet_now`)."""
    ddb_bridge.add(db, cole, "hp", {"amount": 8}, "heal")
    failed(db, cole, sheet)
    it = intents_of(db, cole)[0]
    ddb_bridge.give_back(db, cole, it.id, "hp", {"amount": -8, "undo": True}, "heal undone")
    db.commit()
    _, vals = ddb_bridge.coming(db, cole)
    assert vals.get("hp", {"removedHitPoints": 12})["removedHitPoints"] == 12


@pytest.mark.parametrize("used", [0, 1])
@pytest.mark.parametrize("kept", [True, False], ids=["kept", "refused"])
@pytest.mark.parametrize("press", [cast, pay], ids=["a spell", "a payment"])
def test_an_undo_waits_out_a_closed_sheet(player, db, sheet, cole, press, kept, used):
    """The sheet closed before it was read again: the Undo was given up on its own, and never made or never let go
    (issue 494)."""
    slot(sheet, used)
    characters.store(db, cole, sheet_read(cole, sheet))
    db.commit()
    done = press(player, cole)
    failed(db, cole, sheet, kept)
    assert undo(player, done).status_code == 200
    closed(db, cole)
    db.expire_all()
    all_made(db, cole, sheet)
    assert slot(sheet) == used and sheet["currencies"]["gp"] == 50
    assert set(states(db, cole)) == ({"live"} if kept else {"dismissed"})


def test_an_undo_waiting_on_a_closed_sheet_keeps_nothing_awake(player, db, sheet, cole, monkeypatch):
    """It can wait all night for the sheet: askdnd would have gone on reading D&D Beyond for it."""
    done = cast(player, cole)
    failed(db, cole, sheet, kept=True)
    assert undo(player, done).status_code == 200
    closed(db, cole)
    assert not any(w in ddb_bridge.health(db)["text"] for w in ("didn't go through", "on the way")) and not [r for r in live.rows_from(db) if r.get("by_hand")]
    monkeypatch.setattr(ddb_bridge, "_wake_row", lambda db: (None, {"last": 0}))
    assert not ddb_bridge.awake(db)["awake"]
    monkeypatch.undo()
    all_made(db, cole, sheet)
    assert slot(sheet) == 1


@pytest.mark.parametrize("came_back,left_used", [(6, 0), (0, 0), (10, 0)])
def test_a_counters_undo_gives_back_what_fits(player, db, sheet, cole, came_back, left_used):
    """10 used and landed, some back on D&D Beyond since: the Undo asked for all 10, and got none (issue 495)."""
    field = next(f for f in ddb_bridge.fields(ddb_bridge.numbers(cole))
                 if f.startswith("uses:") and ((resources.count(resources._sheet(db, cole), f) or {}).get("max") or 0) >= 2)
    n = resources.count(resources._sheet(db, cole), field)
    most = n["max"]
    url = f"/characters/{cole.id}/count?field={quote(field)}"
    done = player.post(url, data={"to": "use", "n": str(most)}).json()
    lands(db, cole, sheet, ddb_bridge.outbox(db, cole))
    back = {6: most - 1, 0: 0, 10: most}[came_back]
    if back:
        player.post(url, data={"to": "back", "n": str(back)})
        all_made(db, cole, sheet)
    db.expire_all()
    answer = undo(player, done)
    assert answer.status_code == (409 if back == most else 200)
    all_made(db, cole, sheet)
    db.expire_all()
    assert resources.count(resources._sheet(db, cole), field)["left"] == most - left_used
    assert "not_yet" not in states(db, cole)


CHANGES = {
    "a slot": ("use", {"field": "slot:1", "delta": 1}),
    "coins": ("coins", {"deltas": {"coin:gp": -10}, "said": "10 gp"}),
    "damage": ("hp", {"amount": -5}),
    "a heal": ("hp", {"amount": 30}),
    "Inspiration": ("set", {"field": "inspiration", "value": True}),
}


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "refused"])
@pytest.mark.parametrize("sent_again", [False, True], ids=["as it failed", "tried again"])
@pytest.mark.parametrize("what", CHANGES)
def test_the_lists_undo_gives_back_what_d_and_d_beyond_kept(player, db, sheet, cole, what, sent_again, kept):
    """Undone from the list before the sheet was read, the change was let go though D&D Beyond had it (issue 491)."""
    sheet["inspiration"] = False
    characters.store(db, cole, sheet_read(cole, sheet))
    now = lambda: (slot(sheet), sheet["currencies"]["gp"], sheet["removedHitPoints"], bool(sheet["inspiration"]))
    was = now()
    ddb_bridge.add(db, cole, *CHANGES[what], what)
    failed(db, cole, sheet, kept)
    it = intents_of(db, cole)[0]
    if sent_again:
        ddb_bridge.retry(db, it.id)
        db.commit()
    assert player.post(f"/bridge/dismiss/{it.id}").json()["undone"] is True
    assert shown(player, db, cole) == ("done", [])
    again = player.post(f"/bridge/dismiss/{it.id}")  # (a second press changes nothing)
    assert again.status_code == 200
    all_made(db, cole, sheet)
    assert now() == was and not {"waiting", "sending", "not_yet"} & set(states(db, cole))


def press(player, db, cole, it):
    assert player.post(f"/bridge/dismiss/{it.id}").json()["undone"] is True
    db.expire_all()


@pytest.mark.parametrize("own", [None, 10], ids=["no bonus", "their own 10"])
@pytest.mark.parametrize("ended", [True, False], ids=["ended", "still on"])
def test_the_lists_undo_of_aids_raise_leaves_their_own_bonus(player, db, table, sheet, own, ended):
    """Undone after its end, it took 5 off a bonus that was never Aid's (the independent review of #683)."""
    cole = with_sheet(db, sheet, removedHitPoints=0, bonusHitPoints=own)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    db.commit()
    failed(db, cole, sheet, kept=True)
    if ended:
        gifts.end(db, g)
        db.commit()
    press(player, db, cole, intents_of(db, cole)[0])
    all_made(db, cole, sheet)
    assert (sheet.get("bonusHitPoints") or 0) == (own or 0) and "not_yet" not in states(db, cole)


@pytest.mark.parametrize("where", ["the list", "its card"])
def test_an_undo_of_what_never_went_leaves_what_they_did_by_hand(player, db, sheet, cole, where):
    """Given up with its sheet closed before it was ever sent, then marked by hand: the Undo gave their own slot back."""
    slot(sheet, 1)
    characters.store(db, cole, sheet_read(cole, sheet))
    db.commit()
    done = cast(player, cole)
    closed(db, cole)
    ddb_bridge.awake(db)
    db.commit()
    assert states(db, cole) == ["not_yet"]
    slot(sheet, 2)
    if where == "the list":
        press(player, db, cole, intents_of(db, cole)[0])
    else:
        cole.sheet_heard_at = datetime.now(UTC)  # (open again, not read yet)
        db.commit()
        assert undo(player, done).status_code == 200
    all_made(db, cole, sheet)
    assert slot(sheet) == 2 and states(db, cole) == ["dismissed"]


@pytest.mark.parametrize("where", ["the list", "its card"])
@pytest.mark.parametrize("before", ["refused", "moved"])
def test_an_undo_after_a_try_that_wrote_nothing_leaves_what_they_did_by_hand(player, db, sheet, cole, before, where):
    """The same once an earlier try is known to have written nothing: refused and tried again, or its number had moved."""
    done = cast(player, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    if before == "refused":
        fails(db, batch)
        read(db, cole, sheet)
        ddb_bridge.retry(db, intents_of(db, cole)[0].id)
    else:
        slot(sheet, 1)
        ddb_bridge.delivered(db, batch["id"], False, "", [batch["ops"][0]["field"]], fresh=sheet_read(cole, sheet))
    db.commit()
    closed(db, cole)
    ddb_bridge.awake(db)
    db.commit()
    db.expire_all()
    assert states(db, cole) == ["not_yet"]
    by_hand = slot(sheet) + 1
    slot(sheet, by_hand)
    if where == "the list":
        press(player, db, cole, intents_of(db, cole)[0])
    else:
        cole.sheet_heard_at = datetime.now(UTC)
        db.commit()
        assert undo(player, done).status_code == 200
    all_made(db, cole, sheet)
    assert slot(sheet) == by_hand and states(db, cole) == ["dismissed"]


@pytest.mark.parametrize("order", [1, -1], ids=["first to last", "last to first"])
@pytest.mark.parametrize("kept", [True, False], ids=["kept", "refused"])
def test_two_undone_from_the_list_come_back_to_where_they_were(player, db, sheet, cole, kept, order):
    """Each gave back the value it found, so undone first to last the second put the first's back."""
    sheet["inspiration"], sheet["temporaryHitPoints"] = False, 10
    characters.store(db, cole, sheet_read(cole, sheet))
    for kind, data in (("set", {"field": "inspiration", "value": True}), ("set", {"field": "inspiration", "value": False}),
                       ("hp", {"amount": -5}), ("hp", {"amount": -3})):
        ddb_bridge.add(db, cole, kind, data, "a change")
    failed(db, cole, sheet, kept)
    for it in intents_of(db, cole)[:4][::order]:
        press(player, db, cole, it)
    all_made(db, cole, sheet)
    assert (sheet["inspiration"], sheet["temporaryHitPoints"], sheet["removedHitPoints"]) == (False, 10, 12) and "not_yet" not in states(db, cole)


def test_a_hit_undone_after_a_later_gain_was_brings_back_what_it_took(player, db, sheet, cole):
    """A gain undone already kept the hit from giving its Temporary Hit Points back (the second look at #683)."""
    sheet["temporaryHitPoints"] = 4
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "hp", {"amount": -6}, "a hit")
    failed(db, cole, sheet, kept=True)
    ddb_bridge.add(db, cole, "temp", {"value": 8}, "a gain")
    failed(db, cole, sheet, kept=True)
    for it in intents_of(db, cole)[1::-1]:
        press(player, db, cole, it)
    all_made(db, cole, sheet)
    assert (sheet["temporaryHitPoints"], sheet["removedHitPoints"]) == (4, 12)


def test_one_that_landed_sent_again_as_the_sheet_closes_isnt_made_twice(player, db, sheet, cole):
    """Given up then, it was worked out again from the old copy; with the heal beside it undone, the hit went twice."""
    sheet["temporaryHitPoints"] = 100
    characters.store(db, cole, sheet_read(cole, sheet))
    for amount in (3, -4):
        ddb_bridge.add(db, cole, "hp", {"amount": amount}, "a change")
    failed(db, cole, sheet, kept=True)
    heal, hit = intents_of(db, cole)
    ddb_bridge.retry(db, hit.id)
    db.commit()
    closed(db, cole)
    ddb_bridge.awake(db)
    db.commit()
    press(player, db, cole, heal)
    all_made(db, cole, sheet)
    assert (sheet["temporaryHitPoints"], sheet["removedHitPoints"]) == (96, 12) and "not_yet" not in states(db, cole)


def test_a_change_that_went_in_part_still_counts_as_sent(db, cole):
    """Its item gone and its healing still to make, then given up with the sheet closed: the Undo gives the item back."""
    now = {"kind": "drink", "state": "waiting", "label": "a potion"}
    part, none = (BridgeIntent(character_id=cole.id, **now, data={"item": 1, "by": "sheet", "unread": 1, **d}) for d in ({"landed": ["item:1"]}, {}))
    for it in (part, none):
        ddb_bridge._to_send(it)
        it.data = {**it.data, "unread": 1}  # (given up: nobody has read the sheet since)
        it.state = "not_yet"
    assert ddb_bridge._maybe_there(part) and not ddb_bridge._maybe_there(none)


@pytest.mark.parametrize("since,left", [(("hp", {"amount": -3}), 7), (("temp", {"value": 12}), 12)], ids=["a hit", "more taken"])
def test_a_hits_undo_leaves_the_temporary_hit_points_since(player, db, sheet, cole, since, left):
    sheet["temporaryHitPoints"] = 10
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "hp", {"amount": -5}, "a hit")
    failed(db, cole, sheet, kept=True)
    ddb_bridge.add(db, cole, *since, "since")
    db.commit()
    press(player, db, cole, intents_of(db, cole)[0])
    all_made(db, cole, sheet)
    assert (sheet["temporaryHitPoints"], sheet["removedHitPoints"]) == (left, 12)


@pytest.mark.parametrize("kind,data", [("set", {"field": "customitem:The Moon Blade", "value": False}), ("item", {"item": 1, "delta": -1, "name": "Rope", "after": 1})],
                         ids=["a homebrew item taken back", "some of a stack given away"])
def test_what_the_list_cant_give_back_right_is_let_go(db, cole, kind, data):
    """Put back, a homebrew item had lost its words, and an item given away was on both sheets."""
    it = BridgeIntent(character_id=cole.id, kind=kind, state="not_yet", label="gone", data={
        **data, "by": "sheet", "unread": 1, "was": {"customitem:The Moon Blade": True, "item:1": 2}, "want": {"customitem:The Moon Blade": False, "item:1": 1}})
    db.add(it)
    db.flush()
    assert ddb_bridge.let_go(db, it.id) and it.state == "dismissed" and len(intents_of(db, cole)) == 1


def test_the_sync_pages_cancel_gives_it_back_too(player, db, sheet, cole):
    from app import sync_page

    ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": 1}, "cast")
    failed(db, cole, sheet, kept=True)
    key = f"c{intents_of(db, cole)[0].id}"
    row = lambda: next(r for r in sync_page.rows(db) if r["key"] == key)
    assert row()["trouble"] and sync_page.needs(db)
    assert sync_page.act(db, key, "cancel", "a person")
    db.commit()
    assert not row()["trouble"] and row()["state"] == "cancelled" and sync_page.needs(db) is None
    assert not sync_page.act(db, key, "retry", "a person")  # (undone: nothing left to press)
    back = f"c{max(i.id for i in intents_of(db, cole))}"  # (what gives it back, waiting for the next read: as settled)
    assert back != key and not sync_page.story(db, back)["cancel"] and not sync_page.act(db, back, "cancel", "a person")
    all_made(db, cole, sheet)
    assert slot(sheet) == 1


def test_the_lists_undo_after_the_read_only_lets_it_go(player, db, sheet, cole):
    """The sheet read since shows it never went: nothing to give back."""
    ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": 1}, "cast")
    failed(db, cole, sheet)
    cole.sheet_heard_at = datetime.now(UTC)
    read(db, cole, sheet)
    player.post(f"/bridge/dismiss/{intents_of(db, cole)[0].id}")
    assert states(db, cole) == ["dismissed"]


# (evenings that went wrong, each in its own way, before Aid's end waited for its raise: issue 492; 0 to 2900 were run)
AID_EVENINGS = (27, 39, 60, 72, 107, 315, 326, 365, 369, 377, 386, 414, 424, 461, 469, 1380,
                30347)  # (an older Aid's end tried again looked like the newest one lowered by hand: issue 503)


def test_nothing_of_a_second_aid_goes_before_the_first_ones_end(db, table, sheet):
    """A second Aid put on and ended while the first one's end waits: its Hit Points went alone, ahead of its raise."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    for refused in (True, False):
        g = aid_waiting(db, cole)
        gifts.take(db, g, cole)
        db.commit()
        if refused:
            failed(db, cole, sheet)
        gifts.end(db, g)
        db.commit()
    assert ddb_bridge.outbox(db, cole) is None
    all_made(db, cole, sheet)
    assert not sheet.get("bonusHitPoints") and sheet["removedHitPoints"] == 5 and set(states(db, cole)) == {"live", "dismissed"}


@pytest.mark.parametrize("seed", AID_EVENINGS)
def test_whatever_happens_aid_leaves_the_sheet_right(db, table, sheet, seed, monkeypatch):
    """Aid taken, ended and undone in any order while D&D Beyond refuses, half lands or never answers: once everything's
    sent, the maximum has it only while it's on, and nobody has damage or healing they never took."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    rnd = random.Random(seed)
    own = rnd.choice([None, None, 10])
    hurt = rnd.choice([0, 10])
    cole = with_sheet(db, sheet, removedHitPoints=hurt, bonusHitPoints=own)
    g = aid_waiting(db, cole)
    log = []
    stopped = lambda: [i for i in intents_of(db, cole) if i.state == "not_yet" and not i.data.get("refunded")]
    for _ in range(rnd.randint(4, 10)):
        do = rnd.choice(["aid", "aid", "aid", "send", "send", "send", "read", "close", "again"])
        if do == "aid":
            cole.sheet_heard_at = datetime.now(UTC)
            db.commit()
            if g.state == gifts.WAITING:
                do = "take"
                gifts.take(db, g, cole)
            elif g.state == gifts.ON:
                do = rnd.choice(["end", "untake"])
                gifts.end(db, g, "", gifts.ENDED if do == "end" else gifts.WAITING)
            elif g.state == gifts.ENDED:
                do = "unend"
                gifts.take(db, g, cole)
            db.commit()
        elif do == "send":
            how, wrote = rnd.choice(["ok", "refused", "refused", "lost", "never"]), rnd.randint(0, 2)
            do = f"send {how} {wrote}"
            for _ in range(1 if how == "ok" else ddb_bridge.MAX_ATTEMPTS):
                extension(db, cole, sheet, how, wrote)
        elif do == "close":
            closed(db, cole)
        elif do == "read":
            read(db, cole, sheet)
        elif do == "again" and stopped():
            ddb_bridge.retry(db, rnd.choice(stopped()).id)
            db.commit()
        db.expire_all()
        log.append((do, sheet.get("bonusHitPoints"), sheet["removedHitPoints"], [(i.kind, i.state) for i in intents_of(db, cole)]))
    for _ in range(8):
        read(db, cole, sheet)
        while extension(db, cole, sheet):
            pass
        read(db, cole, sheet)
        for it in stopped():
            ddb_bridge.retry(db, it.id)
        db.commit()
    db.expire_all()
    want = (own or 0) + (5 if g.state == gifts.ON else 0)
    assert (sheet.get("bonusHitPoints") or 0) == want, "\n".join(map(str, [own, g.state, g.data] + log))
    assert sheet["removedHitPoints"] in ({hurt} if g.state != gifts.ENDED else {hurt, max(0, hurt - 5)}), "\n".join(map(str, [hurt, sheet["removedHitPoints"], g.state, g.data] + log))
    assert set(states(db, cole)) <= {"live", "dismissed"}, "\n".join(map(str, log))


def test_one_that_landed_tried_again_in_vain_isnt_made_twice(player, db, sheet, cole, monkeypatch):
    """Two casts failed but both were there; one's second try, on a sheet not read since, failed too. Worked out again
    from askdnd's old copy, neither was found there, and both were cast twice (issue 501)."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    slot(sheet, 0)
    characters.store(db, cole, sheet_read(cole, sheet))
    for _ in range(2):
        ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": 1}, "a cast")
    failed(db, cole, sheet, kept=True)
    ddb_bridge.retry(db, intents_of(db, cole)[1].id)
    db.commit()
    for _ in range(ddb_bridge.MAX_ATTEMPTS):
        extension(db, cole, sheet, "never")
    all_made(db, cole, sheet)
    all_made(db, cole, sheet)  # (the first ends the try nobody answered)
    assert slot(sheet) == 2 and states(db, cole) == ["live", "live"]


@pytest.mark.parametrize("read_first", [False, True], ids=["before the read", "after it"])
@pytest.mark.parametrize("kept", [True, False], ids=["kept", "refused"])
@pytest.mark.parametrize("row", [0, 1], ids=["the potion", "its healing"])
def test_the_cards_undo_goes_on_after_one_piece_was_undone_from_the_list(player, db, sheet, cole, row, kept, read_first):
    """A potion's count and its healing failed; one undone in the Live window, the card's Undo was refused whole, and the
    other stayed (issue 500). Pressed twice, the card is still told it was undone."""
    from tests.test_item_use import hurt
    from tests.test_item_use import row as item_row

    _, pid = hurt(db, sheet)
    characters.store(db, cole, sheet_read(cole, sheet))
    db.commit()
    done = player.post(f"/characters/{cole.id}/use/{pid}").json()
    failed(db, cole, sheet, kept)
    its = intents_of(db, cole)
    assert len(its) == 2
    press(player, db, cole, its[row])
    if read_first:
        all_made(db, cole, sheet)
    assert undo(player, done).status_code == 200
    assert undo(player, done).status_code == 409
    all_made(db, cole, sheet)
    assert (sheet["removedHitPoints"], item_row(sheet, pid)["quantity"]) == (20, 2) and "not_yet" not in states(db, cole)


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "refused"])
@pytest.mark.parametrize("undone", [1, 2], ids=["the newest", "both"])
def test_the_newest_of_two_values_undone_goes_back_to_the_one_before(player, db, sheet, cole, undone, kept):
    """Exhaustion 1, then 2: the newest undone first gave nothing back, as another change had set the number too (issue 502)."""
    sheet["conditions"] = []
    characters.store(db, cole, sheet_read(cole, sheet))
    for level in (1, 2):
        ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": level}, f"Exhaustion {level}")
    failed(db, cole, sheet, kept)
    for it in intents_of(db, cole)[:2][::-1][:undone]:
        press(player, db, cole, it)
    all_made(db, cole, sheet)
    for it in intents_of(db, cole):
        if it.state == "not_yet":
            ddb_bridge.retry(db, it.id)
    all_made(db, cole, sheet)
    now = numbers_on(cole, sheet)
    assert ddb_bridge._value(now, "exhaustion") == 2 - undone


@pytest.mark.parametrize("what", ["exhaustion", "creature"])
@pytest.mark.parametrize("order", [1, -1], ids=["oldest first", "newest first"])
@pytest.mark.parametrize("later", ["kept", "refused", "waiting", "stands"])
def test_two_values_undone_in_any_order_go_back_to_the_first(player, db, sheet, cole, what, order, later):
    """3, then 6 that landed unheard, then 1 (which landed, was refused, or never went yet): undone oldest first, the 6 had
    been let go with nothing to give it back, and stayed (issue 504). Only the 6 undone, a 1 that landed `stands`."""
    sheet["conditions"] = [{"id": 4, "level": 3}]
    sheet["creatures"] = [{"id": 71, "removedHitPoints": 0, "temporaryHitPoints": 3, "isActive": True, "groupId": 2, "definition": {"id": 5}}]
    characters.store(db, cole, sheet_read(cole, sheet))
    ids = []
    for v, kept in ((6, True), (1, later in ("kept", "stands"))):
        ids.append(ddb_bridge.add(db, cole, *(("set", {"field": "exhaustion", "value": v}) if what == "exhaustion" else
                                              ("creature_hp", {"creature": 71, "name": "Owl", "max": 9, "temp": v})), f"to {v}"))
        db.commit()
        if v == 6 or later != "waiting":
            failed(db, cole, sheet, kept)
    for i in ids[:1] if later == "stands" else ids[::order]:
        assert player.post(f"/bridge/dismiss/{i}").json()["undone"]
    all_made(db, cole, sheet)
    now = numbers_on(cole, sheet)
    left = ddb_bridge._value(now, "exhaustion") if what == "exhaustion" else ddb_bridge._value(now, "creature:71")["temporaryHitPoints"]
    assert left == (1 if later == "stands" else 3)


@pytest.mark.parametrize("undone,left", [([0], 4), ([1], 2), ([0, 1], 5), ([1, 0], 5)], ids=["the first", "the second", "oldest first", "newest first"])
@pytest.mark.parametrize("then", [None, 6], ids=["two hits", "more taken since"])
def test_a_creatures_hit_undone_gives_back_the_temporary_hit_points_it_took(player, db, sheet, cole, undone, left, then):
    """5, a hit for 3, a hit for 1, both landed unheard: as a character's own, each gives back its part, unless more were
    taken since."""
    sheet["creatures"] = [{"id": 71, "removedHitPoints": 0, "temporaryHitPoints": 5, "isActive": True, "groupId": 2, "definition": {"id": 5}}]
    characters.store(db, cole, sheet_read(cole, sheet))
    ids = [ddb_bridge.add(db, cole, "creature_hp", {"creature": 71, "name": "Owl", "max": 9, **more}, str(more))
           for more in ({"amount": -3}, {"amount": -1}, *([{"temp": then}] if then else []))]
    failed(db, cole, sheet, True)
    for i in undone:
        assert player.post(f"/bridge/dismiss/{ids[i]}").json()["undone"]
    all_made(db, cole, sheet)
    assert ddb_bridge._value(numbers_on(cole, sheet), "creature:71") == {"removedHitPoints": 0, "temporaryHitPoints": then or left}


def test_a_page_keeps_the_newer_value_while_the_older_ones_undo_waits(player, db, sheet, cole):
    """3, a 6 that landed unheard, a 1 on its way: the 6 undone, every page showed 3 until D&D Beyond had the 1 (the code
    review of #686)."""
    sheet["conditions"] = [{"id": 4, "level": 3}]
    characters.store(db, cole, sheet_read(cole, sheet))
    six = ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": 6}, "6")
    failed(db, cole, sheet, True)
    ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": 1}, "1")
    db.commit()
    def level():
        db.expire_all()
        party = next(r for r in live.rows_from(db) if r["id"] == cole.id)["conditions"]
        return [c["level"] for c in ddb_bridge.as_shown(db, cole, characters.character_summary(cole))["conditions"]], [c for c in party if "xhaustion" in c]
    before = level()
    assert before[0] == [1]
    assert player.post(f"/bridge/dismiss/{six}").json()["undone"]
    assert level() == before
    read(db, cole, sheet)
    assert level() == before
    extension(db, cole, sheet)
    assert level() == before
    ddb_bridge.outbox(db, cole)
    assert level() == before and set(states(db, cole)) == {"live", "dismissed"}


@pytest.mark.parametrize("hit,left", [(2, 1), (4, 0)])
def test_a_creatures_temporary_hit_points_undone_keep_the_hit_since(player, db, sheet, cole, hit, left):
    """3, then 6, then a hit, all landed unheard: the 6 undone doesn't set 3 again over the hit, as a character's own."""
    temps_from(db, sheet, cole, "creature", 3)
    ids = [change_temps(db, cole, "creature", d) for d in (6, -hit)]
    failed(db, cole, sheet, True)
    assert player.post(f"/bridge/dismiss/{ids[0]}").json()["undone"]
    all_made(db, cole, sheet)
    assert temps_on(cole, sheet, "creature") == (left, 0)


def temps_from(db, sheet, cole, whose, n):
    sheet["creatures"] = [{"id": 71, "removedHitPoints": 0, "temporaryHitPoints": n, "isActive": True, "groupId": 2, "definition": {"id": 5}}]
    sheet["temporaryHitPoints"], sheet["removedHitPoints"] = n, 0
    characters.store(db, cole, sheet_read(cole, sheet))


def change_temps(db, cole, whose, n):
    """Taken (more than 0: the number they have then), or a hit for as many."""
    if whose == "creature":
        return ddb_bridge.add(db, cole, "creature_hp", {"creature": 71, "name": "Owl", "max": 9, **({"amount": 0, "temp": n} if n > 0 else {"amount": n})}, str(n))
    return ddb_bridge.add(db, cole, *(("temp", {"value": n}) if n > 0 else ("hp", {"amount": n})), str(n))


def temps_on(cole, sheet, whose):
    hp = ddb_bridge._value(numbers_on(cole, sheet), "creature:71" if whose == "creature" else "hp")
    return hp["temporaryHitPoints"], hp["removedHitPoints"]


@pytest.mark.parametrize("whose", ["creature", "own"])
@pytest.mark.parametrize("changes", [(6, -2), (6, -4), (6, -6), (-2, 6, -1), (6, -2, 8), (-1, -1, 6)], ids=str)
def test_every_order_of_undoing_temporary_hit_points_comes_to_what_there_was(player, db, sheet, cole, whose, changes):
    """Taken and hit, all landed unheard, all undone: some orders left 7, or 2, of the 3 there were (the independent review
    of #686). And with one of them kept, every order of the rest comes to the same."""
    for kept in (None, *range(len(changes))):
        came = set()
        for order in permutations(k for k in range(len(changes)) if k != kept):
            temps_from(db, sheet, cole, whose, 3)
            ids = [change_temps(db, cole, whose, n) for n in changes]
            failed(db, cole, sheet, True)
            for k in order:
                assert player.post(f"/bridge/dismiss/{ids[k]}").json()["undone"]
            all_made(db, cole, sheet)
            assert "not_yet" not in states(db, cole)
            came.add(temps_on(cole, sheet, whose))
        assert len(came) == 1 and (kept is not None or came == {(3, 0)}), (kept, came)


def test_a_value_set_after_an_undo_stays(player, db, sheet, cole):
    """3, a 6 that landed unheard, a 1 that never went; the 6 undone, and a 5 set before the sheet itself is read: the Undo
    put 3 over the 5 once the 1 was known not to be there (the independent review of #686)."""
    sheet["conditions"] = [{"id": 4, "level": 3}]
    characters.store(db, cole, public_read(sheet))
    level = lambda: ddb_bridge._value(numbers_on(cole, sheet), "exhaustion")
    to = lambda v: ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": v}, str(v))
    six = to(6)
    failed(db, cole, sheet, True)
    to(1)
    failed(db, cole, sheet, False)
    assert player.post(f"/bridge/dismiss/{six}").json()["undone"]
    to(5)
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()
    for _ in range(4):  # (D&D Beyond's public copy: it may trail, so the 1 isn't known yet)
        ddb_bridge.heard(db, cole, saved=False, fresh=public_read(sheet))
        if batch := ddb_bridge.outbox(db, cole, got=public_read(sheet)):
            make(sheet, batch)
            ddb_bridge.delivered(db, batch["id"], ok=True, fresh=public_read(sheet))
        db.commit()
    assert level() == 5
    all_made(db, cole, sheet)
    assert level() == 5 and states(db, cole).count("waiting") == 0


@pytest.mark.parametrize("whose", ["creature", "own"])
def test_a_number_set_twice_stands_when_the_first_is_undone(player, db, sheet, cole, whose):
    """3, then 5 and 4 landed unheard, and 4 again: the first 4 undone, the second still stands."""
    temps_from(db, sheet, cole, whose, 3)
    ids = [change_temps(db, cole, whose, n) for n in (5, 4)]
    failed(db, cole, sheet, True)
    change_temps(db, cole, whose, 4)
    failed(db, cole, sheet, True)
    assert player.post(f"/bridge/dismiss/{ids[1]}").json()["undone"]
    all_made(db, cole, sheet)
    assert temps_on(cole, sheet, whose) == (4, 0)


def test_a_page_shows_what_an_undo_gives_back_once_the_newer_value_was_refused(player, db, sheet, cole):
    """3, a 6 that landed unheard, a 1 refused, the 6 undone: read, the 3 is on its way, and pages say so."""
    sheet["conditions"] = [{"id": 4, "level": 3}]
    characters.store(db, cole, sheet_read(cole, sheet))
    six = ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": 6}, "6")
    failed(db, cole, sheet, True)
    ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": 1}, "1")
    failed(db, cole, sheet, False)
    assert player.post(f"/bridge/dismiss/{six}").json()["undone"]
    read(db, cole, sheet)
    db.expire_all()
    assert [c["level"] for c in ddb_bridge.as_shown(db, cole, characters.character_summary(cole))["conditions"]] == [3]


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "refused"])
@pytest.mark.parametrize("had", [0, 2])
def test_a_death_saves_mark_undone_comes_off(player, db, sheet, cole, had, kept):
    """It said undone, and the mark stayed on D&D Beyond (issue 502)."""
    sheet["deathSaves"].update(failCount=had, successCount=1)
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "death", {"fail": 2}, "two failures")
    failed(db, cole, sheet, kept)
    press(player, db, cole, intents_of(db, cole)[0])
    all_made(db, cole, sheet)
    assert (sheet["deathSaves"]["failCount"], sheet["deathSaves"]["successCount"]) == (had, 1)


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "refused"])
@pytest.mark.parametrize("change,before,after", [
    ({"amount": -5}, (0, 3), (2, 0)), ({"amount": 4}, (6, 0), (2, 0)), ({"temp": 7}, (0, 3), (0, 7)),
], ids=["a hit through its Temporary Hit Points", "healed", "Temporary Hit Points set"])
def test_a_creatures_hit_points_undone_go_back(player, db, sheet, cole, change, before, after, kept):
    """It said undone, and the creature's Hit Points stayed as they were on D&D Beyond (issue 502)."""
    sheet["creatures"] = [{"id": 71, "removedHitPoints": before[0], "temporaryHitPoints": before[1], "isActive": True, "groupId": 2, "definition": {"id": 5}}]
    characters.store(db, cole, sheet_read(cole, sheet))
    ddb_bridge.add(db, cole, "creature_hp", {"creature": 71, "name": "Owl", "max": 9, **change}, "the Owl")
    failed(db, cole, sheet, kept)
    has = lambda: (sheet["creatures"][0]["removedHitPoints"], sheet["creatures"][0]["temporaryHitPoints"])
    assert has() == (after if kept else before)
    press(player, db, cole, intents_of(db, cole)[0])
    all_made(db, cole, sheet)
    assert has() == before and "not_yet" not in states(db, cole)


def test_a_number_from_an_old_copy_isnt_taken_for_the_first_try(player, db, sheet, cole, monkeypatch):
    """A slot given back, then two used, the first of them refused and tried again with the second: D&D Beyond's public
    copy from before the slot was given back shows the first one's number, and it was marked made (the independent
    review of #685)."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    slot(sheet, 2)
    cole.snapshot.sheet_at = None
    characters.store(db, cole, public_read(sheet))
    db.commit()
    before = copy.deepcopy(sheet)
    use = lambda delta, label: ddb_bridge.add(db, cole, "use", {"field": "slot:1", "delta": delta, "max": 4}, label)
    use(-1, "given back")
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=public_read(sheet))
    db.commit()
    db.execute(update(BridgeBatch).values(updated_at=datetime.now(UTC) - timedelta(seconds=40)))
    db.commit()
    first = use(1, "the first")
    for _ in range(ddb_bridge.MAX_ATTEMPTS):
        extension(db, cole, sheet, "refused", 0)
    ddb_bridge.retry(db, first)
    use(1, "the second")
    db.commit()
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    ddb_bridge.heard(db, cole, saved=False, fresh=public_read(before))
    db.commit()
    ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500.")
    db.commit()
    for _ in range(ddb_bridge.MAX_ATTEMPTS):
        extension(db, cole, sheet, "refused", 0)
    for _ in range(4):
        all_made(db, cole, sheet)
        for it in intents_of(db, cole):
            if it.state == "not_yet":
                ddb_bridge.retry(db, it.id)
    assert slot(sheet) == 3 and set(states(db, cole)) == {"live"}


def test_a_features_undo_before_the_read_gives_back_what_fits(player, db, sheet, cole):
    """As a counter's: the Use window's own Undo asked for all of it, there was no room, and none came back."""
    field = next(f for f in ddb_bridge.fields(ddb_bridge.numbers(cole))
                 if f.startswith("uses:") and ((resources.count(resources._sheet(db, cole), f) or {}).get("max") or 0) >= 2)
    put(sheet, field, 0)
    characters.store(db, cole, sheet_read(cole, sheet))
    spent = feature_use._spend(db, cole, field, 2, "used 2")
    failed(db, cole, sheet, kept=True)
    feature_use._spend(db, cole, field, -2, "undone", spent)
    read(db, cole, sheet)
    put(sheet, field, 1)  # (one back by hand)
    all_made(db, cole, sheet)
    assert ddb_bridge._value(numbers_on(cole, sheet), field) == 0 and "not_yet" not in states(db, cole)


def test_a_counters_undo_before_the_read_gives_back_what_fits(player, db, sheet, cole):
    """All of it used and landed unheard, one back by hand on D&D Beyond, and Undo pressed before askdnd read that: all
    of it was asked for, there was no room, and none came back (issue 502)."""
    field = next(f for f in ddb_bridge.fields(ddb_bridge.numbers(cole))
                 if f.startswith("uses:") and ((resources.count(resources._sheet(db, cole), f) or {}).get("max") or 0) >= 2)
    n = resources.count(resources._sheet(db, cole), field)
    done = player.post(f"/characters/{cole.id}/count?field={quote(field)}", data={"to": "use", "n": str(n["left"])}).json()
    failed(db, cole, sheet, kept=True)
    now = numbers_on(cole, sheet)
    assert undo(player, done).status_code == 200
    read(db, cole, sheet)
    put(sheet, field, ddb_bridge._value(now, field) - 1)
    all_made(db, cole, sheet)
    db.expire_all()
    assert resources.count(resources._sheet(db, cole), field)["left"] == n["max"] and "not_yet" not in states(db, cole)


TAKES = [("coins", {"deltas": {"coin:gp": -d}, "said": str(d)}) for d in (10, 7, 25)] + [("hp", {"amount": -4}), ("hp", {"amount": -9}), ("use", {"field": "slot:1", "delta": 1})]


@pytest.mark.parametrize("seed", [*range(6), 131, 196, 376, 507, 546, 1000, 1123])
def test_whatever_is_tried_again_unread_is_made_once(player, db, sheet, cole, seed, monkeypatch):
    """Tried again, once or many times, before D&D Beyond is read, with others beside it: each change is there once and an
    undone one not at all (issue 501; the last seven went wrong before it)."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    rnd = random.Random(seed)
    sheet["temporaryHitPoints"], sheet["removedHitPoints"] = 0, 5
    slot(sheet, 0)
    sheet["currencies"]["gp"] = 500
    characters.store(db, cole, sheet_read(cole, sheet))
    db.commit()
    asked, log = {}, []
    mine = lambda: [i for i in intents_of(db, cole) if i.id in asked]
    kinds = rnd.sample(TAKES[:3], 3) if rnd.random() < .6 else TAKES
    def ask():
        k = rnd.choice(kinds)
        if k[0] == "use" and sum(x[0] == "use" for x in asked.values()) > 1:
            return
        cole.sheet_heard_at = datetime.now(UTC)
        asked[ddb_bridge.add(db, cole, *k, k[0])] = k
        db.commit()
    def fail():
        how, wrote = rnd.choice(["refused", "lost", "never", "lost", "never"]), rnd.choice([0, 1, 2, 2])
        for _ in range(ddb_bridge.MAX_ATTEMPTS):
            extension(db, cole, sheet, how, wrote)
        return f"{how} {wrote}"
    for _ in range(rnd.randint(1, 3)):
        ask()
    log.append(("start", fail(), sheet["currencies"], sheet["removedHitPoints"], slot(sheet)))
    for _ in range(rnd.randint(2, 7)):
        do = rnd.choice(["again", "again", "again", "fail", "fail", "ask", "close", "read", "undo"])
        open_ = [i for i in mine() if i.state in ("not_yet", "waiting") and not i.data.get("refunded")]
        if do == "ask":
            ask()
        elif do == "fail":
            do = fail()
        elif do == "close":
            closed(db, cole)
            ddb_bridge.awake(db)
            db.commit()
            cole.sheet_heard_at = datetime.now(UTC)
            db.commit()
        elif do == "read":
            read(db, cole, sheet)
        elif do == "undo" and open_:
            i = rnd.choice(open_)
            if player.post(f"/bridge/dismiss/{i.id}").json()["undone"]:
                asked.pop(i.id)
        elif do == "again" and [i for i in open_ if i.state == "not_yet"]:
            ddb_bridge.retry(db, rnd.choice([i for i in open_ if i.state == "not_yet"]).id)
            db.commit()
        db.expire_all()
        log.append((do, sheet["currencies"]["gp"], sheet["removedHitPoints"], slot(sheet), [(i.id, i.kind, i.state) for i in intents_of(db, cole)]))
    for _ in range(8):
        read(db, cole, sheet)
        while extension(db, cole, sheet):
            pass
        read(db, cole, sheet)
        for it in intents_of(db, cole):
            if it.state == "not_yet" and not it.data.get("refunded"):
                ddb_bridge.retry(db, it.id)
        db.commit()
    db.expire_all()
    gp = 500 + sum(k[1]["deltas"]["coin:gp"] for k in asked.values() if k[0] == "coins")
    hp = 5 - sum(k[1]["amount"] for k in asked.values() if k[0] == "hp")
    assert (sheet["currencies"]["gp"], sheet["removedHitPoints"], slot(sheet)) == (gp, hp, sum(k[0] == "use" for k in asked.values())), "\n".join(map(str, [asked] + log))


@pytest.mark.parametrize("shut", [False, True], ids=["open", "closed"])
@pytest.mark.parametrize("again", ["before the undo", "after the undo", "after the read"])
@pytest.mark.parametrize("whose", ["exhaustion", "creature", "own"])
def test_a_later_value_sent_again_stands_over_an_undo(player, db, sheet, cole, whose, again, shut):
    """3, a 6 that landed unheard, a 1 refused; the 6 undone, and Try again on the 1: the Undo went after it, with 3 (the
    second independent review of #686)."""
    temps_from(db, sheet, cole, whose, 3)
    put(sheet, "exhaustion", 3)
    read(db, cole, sheet)
    to = lambda v: ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": v}, str(v)) if whose == "exhaustion" else change_temps(db, cole, whose, v)
    six = to(6)
    failed(db, cole, sheet, True)
    one = to(1)
    failed(db, cole, sheet, False)
    if again == "before the undo":
        ddb_bridge.retry(db, one)
    assert player.post(f"/bridge/dismiss/{six}").json()["undone"]
    if again == "after the undo":
        db.expire_all()
        ddb_bridge.retry(db, one)
    if shut:
        closed(db, cole)
        ddb_bridge.awake(db)
    read(db, cole, sheet)
    if again == "after the read":
        db.expire_all()
        ddb_bridge.retry(db, one)
    all_made(db, cole, sheet)
    if shut and again != "after the read":  # (D&D Beyond's number wasn't the one it stopped at: listed, for a person to say)
        assert states(db, cole).count("not_yet") == 1
        ddb_bridge.retry(db, one)
        all_made(db, cole, sheet)
    assert "not_yet" not in states(db, cole)
    assert (ddb_bridge._value(numbers_on(cole, sheet), "exhaustion") if whose == "exhaustion" else temps_on(cole, sheet, whose)[0]) == 1


@pytest.mark.parametrize("number,on,then,off", [("inspiration", True, False, False), ("exhaustion", 6, 1, 3), ("condition:11", True, False, False)])
def test_an_undo_from_days_ago_is_no_part_of_todays(player, db, sheet, cole, number, on, then, off):
    """On, landed unheard and undone; days later on again by hand on D&D Beyond, turned off in askdnd, landed unheard and
    undone: it goes back to on, not to what the first began from (the second independent review of #686)."""
    put(sheet, number, off)
    read(db, cole, sheet)
    has = lambda: ddb_bridge._value(numbers_on(cole, sheet), number)
    for start, to in ((off, on), (on, then)):
        put(sheet, number, start)
        read(db, cole, sheet)
        change = ddb_bridge.add(db, cole, "set", {"field": number, "value": to}, "x")
        failed(db, cole, sheet, True)
        assert player.post(f"/bridge/dismiss/{change}").json()["undone"]
        all_made(db, cole, sheet)
        assert has() == start


def test_aids_undo_at_0_hit_points_doesnt_stop_the_sync(player, db, sheet, table):
    """A hit that Temporary Hit Points took landed unheard and undone, and Aid undone at 0 Hit Points: working the hit's
    Undo out failed on Aid's, and nothing more of that character's went (the second independent review of #686)."""
    cole = with_sheet(db, sheet, removedHitPoints=0, bonusHitPoints=None)
    most = numbers_on(cole, sheet)["max"]
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    db.commit()
    all_made(db, cole, sheet)
    sheet["temporaryHitPoints"], sheet["removedHitPoints"] = 5, most + 2
    read(db, cole, sheet)
    hit = ddb_bridge.add(db, cole, "hp", {"amount": -3}, "hit")
    failed(db, cole, sheet, True)
    assert player.post(f"/bridge/dismiss/{hit}").json()["undone"]
    gifts.end(db, g, "", gifts.WAITING)
    assert any(x.data.get("fit") for x in intents_of(db, cole))
    ddb_bridge.add(db, cole, "set", {"field": "inspiration", "value": True}, "inspiration")
    db.commit()
    all_made(db, cole, sheet)
    assert sheet["temporaryHitPoints"] == 5 and sheet["inspiration"] and "waiting" not in states(db, cole)


def test_an_undo_held_as_the_sheet_closes_is_never_a_failure_with_nothing_to_press(player, db, sheet, cole):
    """A 6 that landed is undone while a 1 waits; read, then closed for hours, and the number changed by hand meanwhile: the
    Live count said 1 didn't go through, and listed nothing (the second independent review of #686)."""
    put(sheet, "exhaustion", 3)
    read(db, cole, sheet)
    six = ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": 6}, "6")
    failed(db, cole, sheet, True)
    assert player.post(f"/bridge/dismiss/{six}").json()["undone"]
    one = ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": 1}, "1")
    read(db, cole, sheet)
    closed(db, cole)
    put(sheet, "exhaustion", 5)
    all_made(db, cole, sheet)
    player.post(f"/bridge/dismiss/{one}")
    all_made(db, cole, sheet)
    db.expire_all()
    count = next(r for r in live.rows_from(db) if r["id"] == cole.id)["by_hand"]
    listed = [i for i in intents_of(db, cole) if i.state == "not_yet"]
    assert count == len(ddb_bridge._not_undone(listed)) == len(listed)


def shown_level(db, cole):
    db.expire_all()
    return [c["level"] for c in ddb_bridge.as_shown(db, cole, characters.character_summary(cole))["conditions"]]


@pytest.mark.parametrize("which", ["another change", "the undo itself"])
def test_try_again_doesnt_bring_the_undone_value_back_on_pages(player, db, sheet, cole, which):
    """3, a 6 that landed unheard and was undone, read: pages say 3, and Try again on something else, or on that Undo once
    refused, showed 6 till the next send (the recheck of #686)."""
    put(sheet, "exhaustion", 3)
    read(db, cole, sheet)
    again = ddb_bridge.add(db, cole, "coins", {"deltas": {"coin:gp": -10}, "said": "x"}, "x")
    failed(db, cole, sheet, False)
    read(db, cole, sheet)
    six = ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": 6}, "6")
    failed(db, cole, sheet, True)
    assert player.post(f"/bridge/dismiss/{six}").json()["undone"]
    read(db, cole, sheet)
    if which == "the undo itself":
        failed(db, cole, sheet, False)
        read(db, cole, sheet)
        again = next(i.id for i in intents_of(db, cole) if "back" in i.data)
    else:
        assert shown_level(db, cole) == [3]
    assert player.post(f"/bridge/retry/{again}").status_code == 200
    assert shown_level(db, cole) == [3]
    all_made(db, cole, sheet)
    assert ddb_bridge._value(numbers_on(cole, sheet), "exhaustion") == 3


@pytest.mark.parametrize("whose,by_hand", [("exhaustion", 5), ("own", 10), ("creature", 10)])
def test_a_number_changed_by_hand_while_closed_stays_over_a_held_undo(player, db, sheet, cole, whose, by_hand):
    """A 6 that landed is undone while a 1 waits; read, then closed for hours, and the number changed on D&D Beyond: theirs
    stays, and both are listed for a person (the recheck of #686)."""
    temps_from(db, sheet, cole, whose, 3)
    put(sheet, "exhaustion", 3)
    read(db, cole, sheet)
    to = lambda v: ddb_bridge.add(db, cole, "set", {"field": "exhaustion", "value": v}, str(v)) if whose == "exhaustion" else change_temps(db, cole, whose, v)
    six = to(6)
    failed(db, cole, sheet, True)
    assert player.post(f"/bridge/dismiss/{six}").json()["undone"]
    to(1)
    read(db, cole, sheet)
    closed(db, cole)
    if whose == "exhaustion":
        put(sheet, "exhaustion", by_hand)
    elif whose == "own":
        sheet["temporaryHitPoints"] = by_hand
    else:
        sheet["creatures"][0]["temporaryHitPoints"] = by_hand
    all_made(db, cole, sheet)
    assert (ddb_bridge._value(numbers_on(cole, sheet), "exhaustion") if whose == "exhaustion" else temps_on(cole, sheet, whose)[0]) == by_hand
    listed = [i for i in intents_of(db, cole) if i.state == "not_yet"]
    assert len(listed) == 2 == len(ddb_bridge._not_undone(listed))


def test_a_card_undo_doesnt_hide_an_earlier_ones(player, db, sheet, cole):
    """Inspiration spent, landed unheard; given, which found the sheet moved; spent again, refused; the third undone from
    its card, then the second from its row: only the first spend stands (the recheck of #686)."""
    put(sheet, "inspiration", True)
    read(db, cole, sheet)
    to = lambda on: ddb_bridge.add(db, cole, "set", {"field": "inspiration", "value": on}, "x")
    to(False)
    failed(db, cole, sheet, True)
    given = to(True)
    batch = ddb_bridge.outbox(db, cole)
    ddb_bridge.delivered(db, batch["id"], ok=False, conflicts=["inspiration"], fresh=sheet_read(cole, sheet))
    db.commit()
    spent = to(False)
    failed(db, cole, sheet, False)
    assert player.post(f"/characters/{cole.id}/inspiration", data={"to": "gain", "undo": str(spent)}).status_code == 200
    assert player.post(f"/bridge/dismiss/{given}").json()["undone"]
    all_made(db, cole, sheet)
    assert sheet["inspiration"] is False


@pytest.mark.parametrize("whose", ["own", "creature"])
@pytest.mark.parametrize("older_first", [True, False], ids=["older-first", "newer-first"])
def test_refused_undos_tried_again_one_at_a_time_keep_the_temporary_hit_points(player, db, sheet, cole, whose, older_first):
    """3 Temporary Hit Points; a hit for 5 and 6 gained, both landed unheard in one go, both undone, the Undos refused, then each
    tried again by itself: 3, not 0 (issue 509)."""
    temps_from(db, sheet, cole, whose, 3)
    read(db, cole, sheet)
    ids = [change_temps(db, cole, whose, amount) for amount in (-5, 6)]
    failed(db, cole, sheet, True)
    for i in ids if older_first else ids[::-1]:
        assert player.post(f"/bridge/dismiss/{i}").json()["undone"]
    read(db, cole, sheet)
    failed(db, cole, sheet, False)
    read(db, cole, sheet)
    for i in [i.id for i in intents_of(db, cole) if i.state == "not_yet" and i.data.get("after")]:
        db.commit()
        assert player.post(f"/bridge/retry/{i}").status_code == 200
        all_made(db, cole, sheet)
    assert temps_on(cole, sheet, whose)[0] == 3
    assert "not_yet" not in states(db, cole)
