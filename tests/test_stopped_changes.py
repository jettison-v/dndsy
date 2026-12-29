"""Changes that stopped, and what's settled about them later: one that landed though its answer never came, one made by
hand, one undone, one sent again (the independent review of issue 485's fix). Nothing's judged before the sheet is read,
and the ones still listed always count from what D&D Beyond has."""
import copy
import random
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import pytest

from app import characters, coins, ddb_bridge, gifts, resources
from app.models import BridgeBatch
from tests.table_setup import char
from tests.test_ddb_bridge import intents_of, make, public_read, put, sheet_read
from tests.test_dm_backup import carry
from tests.test_dm_backup import table as dm_table
from tests.test_gifts import aid_waiting, table, with_sheet
from tests.test_item_use import hurt

SLOT = {"field": "slot:1", "delta": 1}


@pytest.fixture
def cole(db, sheet):
    cole = char(db, "Cole")
    sheet["currencies"] |= {"gp": 50, "sp": 0}
    sheet["removedHitPoints"], sheet["temporaryHitPoints"] = 12, 0
    slot(sheet, 1)
    characters.store(db, cole, sheet_read(cole, sheet))
    db.commit()
    return cole


def slot(sheet, used=None):
    s = next(s for s in sheet["spellSlots"] if s["level"] == 1)
    if used is not None:
        s["used"] = used
    return s["used"]


def cast(player, cole):
    return player.post(f"/characters/{cole.id}/cast?key={quote('spell:Cure Wounds')}", data={"way": "slot:1"}).json()


def fails(db, batch):
    """Its last try: the extension says it failed, whatever D&D Beyond kept."""
    db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
    ddb_bridge.delivered(db, batch["id"], ok=False, error="D&D Beyond answered 500")
    db.commit()


def lands(db, cole, sheet, batch):
    make(sheet, batch)
    ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    db.commit()


def read(db, cole, sheet):
    cole.sheet_heard_at = datetime.now(UTC)
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    db.commit()


def closed(db, cole):
    """The sheet isn't heard for hours, and askdnd gives up waiting."""
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=3)
    db.commit()
    ddb_bridge._give_up(db)
    db.commit()


def all_made(db, cole, sheet):
    for _ in range(6):
        read(db, cole, sheet)
        if not (batch := ddb_bridge.outbox(db, cole)):
            return
        lands(db, cole, sheet, batch)


def states(db, cole):
    db.expire_all()
    return [i.state for i in intents_of(db, cole)]


def to_make(player, cole):
    return player.get(f"/bridge/state/{cole.id}").json()["to_make"]


@pytest.mark.parametrize("when", ["after it failed", "on its way"])
def test_an_undo_of_a_change_that_landed_unheard_gives_it_back(player, db, sheet, cole, when):
    """The slot was spent on D&D Beyond though the answer said it failed; the Undo dropped it, and the slot stayed spent."""
    done = cast(player, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    make(sheet, batch)
    if when == "after it failed":
        fails(db, batch)
    assert player.post(done["undoUrl"], data=done["undo"]).status_code == 200
    db.expire_all()
    if when == "on its way":
        fails(db, batch)
    assert ddb_bridge.outbox(db, cole) is None  # (the sheet's read first)
    all_made(db, cole, sheet)
    assert slot(sheet) == 1 and states(db, cole) == ["live", "live"]


@pytest.mark.parametrize("closes", [False, True])
def test_an_undone_failure_is_never_counted_nor_made(player, db, sheet, cole, closes):
    """Undone, a slot that failed showed as one more than there was until the next read; and undone on its way as its
    sheet closed, it was made and then given back once the sheet opened."""
    left = lambda: resources.count(resources._sheet(db, cole), "slot:1")["left"]
    was = left()
    done = cast(player, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    if not closes:
        fails(db, batch)
    assert player.post(done["undoUrl"], data=done["undo"]).status_code == 200
    if closes:
        closed(db, cole)
    db.expire_all()
    state = player.get(f"/bridge/state/{cole.id}").json()
    assert (left(), state["changes"], state["to_make"]) == (was, [], [])
    read(db, cole, sheet)
    assert left() == was and states(db, cole) == ["dismissed", "dismissed"] and ddb_bridge.outbox(db, cole) is None


@pytest.mark.parametrize("other", ["a new one", "tried again"])
def test_one_made_by_hand_as_listed_is_ticked_off_after_another_landed(player, db, sheet, cole, other):
    """The slot marked by hand, just as the panel said, stayed listed: it still counted from before the other landed."""
    ddb_bridge.add(db, cole, "use", dict(SLOT), "cast 1")
    if other == "tried again":
        ddb_bridge.add(db, cole, "use", dict(SLOT), "cast 2")
    fails(db, ddb_bridge.outbox(db, cole))
    if other == "a new one":
        ddb_bridge.add(db, cole, "use", dict(SLOT), "cast 2")
    else:
        ddb_bridge.retry(db, intents_of(db, cole)[0].id)
    lands(db, cole, sheet, ddb_bridge.outbox(db, cole))
    read(db, cole, sheet)
    assert slot(sheet) == 2 and to_make(player, cole) == ["1st-level slots 3 used (D&D Beyond has 2 used)"]
    slot(sheet, 3)
    read(db, cole, sheet)
    assert states(db, cole) == ["live", "live"] and to_make(player, cole) == []


@pytest.mark.parametrize("read_first", [True, False])
def test_the_list_doesnt_count_a_change_undone_since(player, db, sheet, cole, read_first):
    """Two slots failed and the first was undone: the panel still said 3 used."""
    done = cast(player, cole)
    ddb_bridge.add(db, cole, "use", dict(SLOT), "cast 2")
    fails(db, ddb_bridge.outbox(db, cole))
    if read_first:
        read(db, cole, sheet)
    player.post(done["undoUrl"], data=done["undo"])
    db.expire_all()
    assert to_make(player, cole) == ["1st-level slots 2 used (D&D Beyond has 1 used)"]
    read(db, cole, sheet)
    ddb_bridge.outbox(db, cole)
    db.commit()
    slot(sheet, 2)
    read(db, cole, sheet)
    assert to_make(player, cole) == [] and "not_yet" not in states(db, cole)


def test_a_potions_heal_undone_leaves_the_damage_beside_it_right(player, db, sheet):
    cole, pid = hurt(db, sheet)
    db.commit()
    was = sheet["removedHitPoints"]
    done = player.post(f"/characters/{cole.id}/use/{pid}").json()
    db.expire_all()
    ddb_bridge.add(db, cole, "hp", {"amount": -3}, "took 3")
    fails(db, ddb_bridge.outbox(db, cole))
    player.post(done["undoUrl"], data=done["undo"])
    all_made(db, cole, sheet)
    full = characters.character_summary(cole)["hit_points"]["max"]
    assert to_make(player, cole) == [f"Hit points {full - was - 3} (D&D Beyond has {full - was})"]


def test_a_closed_sheets_change_dismissed_leaves_the_next_one_to_be_made(player, db, sheet, cole):
    for name in ("cast 1", "cast 2"):
        ddb_bridge.add(db, cole, "use", dict(SLOT), name)
    closed(db, cole)
    ddb_bridge.dismiss(db, intents_of(db, cole)[0].id)
    db.commit()
    all_made(db, cole, sheet)
    assert slot(sheet) == 2 and states(db, cole) == ["dismissed", "live"]


def test_a_closed_sheets_change_that_landed_in_part_isnt_made_twice(player, db, sheet, cole):
    """Its silver had landed; the change before it went first, and the silver was then taken for still to make."""
    for deltas in ({"coin:gp": -10}, {"coin:gp": -5, "coin:sp": 1}):
        ddb_bridge.add(db, cole, "coins", {"deltas": deltas, "said": "x"}, "x")
    assert ddb_bridge.outbox(db, cole)
    closed(db, cole)
    sheet["currencies"]["sp"] = 1
    all_made(db, cole, sheet)
    assert (sheet["currencies"]["gp"], sheet["currencies"]["sp"]) == (35, 1)


@pytest.mark.parametrize("again", ["the raise", "both", "neither"])
def test_aids_end_waits_for_its_raise_however_its_sent_again(player, db, table, sheet, again):
    """Its raise tried again while its end was listed: the end was ticked off as nothing to do, and Aid stayed on."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    aid = aid_waiting(db, cole)
    gifts.take(db, aid, cole)
    db.commit()
    closed(db, cole)
    gifts.end(db, aid, "8 hours")
    db.commit()
    closed(db, cole)
    for it in intents_of(db, cole)[:{"neither": 0, "the raise": 1, "both": 2}[again]]:
        ddb_bridge.retry(db, it.id)
    db.commit()
    all_made(db, cole, sheet)
    all_made(db, cole, sheet)
    assert not sheet["bonusHitPoints"] and aid.state == gifts.ENDED and "not_yet" not in states(db, cole)


@pytest.mark.parametrize("read_first", [True, False])
def test_a_change_after_one_that_landed_unheard_is_still_made(player, db, sheet, cole, read_first, monkeypatch):
    """The second cast met the first one's slot, was taken for made, and was never written."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    ddb_bridge.add(db, cole, "use", dict(SLOT), "cast 1")
    for _ in range(ddb_bridge.MAX_ATTEMPTS):  # (no answer to any try; the last one landed)
        db.get(BridgeBatch, ddb_bridge.outbox(db, cole)["id"]).sent_at = ddb_bridge.time.time() - ddb_bridge.SENDING_SECONDS
        db.commit()
    slot(sheet, 2)
    assert ddb_bridge.outbox(db, cole) is None
    db.commit()
    ddb_bridge.add(db, cole, "use", dict(SLOT), "cast 2")
    if read_first:
        read(db, cole, sheet)
    for _ in range(4):
        extension(db, cole, sheet)
    assert slot(sheet) == 3 or to_make(player, cole) == ["1st-level slots 3 used (D&D Beyond has 2 used)"]


@pytest.mark.parametrize("landed", [False, True])
@pytest.mark.parametrize("by", ["the DM's browser", "a page left open"])
def test_an_undo_settles_while_the_dms_browser_stands_in(player, dm, db, dm_table, sheet, landed, by, monkeypatch):
    """The second independent review: with the player's sheet closed, nothing weighed the failed cast, so its Undo waited
    for good and a slot D&D Beyond had spent stayed spent. The DM's browser asks for a read; a page's tick will do too."""
    cole = dm_table
    if not landed:  # (D&D Beyond's public copy says so only once it can't be trailing)
        monkeypatch.setattr(characters, "PUBLIC_TRAILS", timedelta(0))
    slot(sheet, 1)
    characters.refresh(db, cole)
    db.commit()
    carry(dm)
    done = cast(player, cole)
    batch = dm.post(f"/bridge/outbox/{cole.ddb_id}").json()["batch"]
    db.expire_all()
    db.get(BridgeBatch, batch["id"]).attempts = ddb_bridge.MAX_ATTEMPTS
    db.commit()
    if landed:
        make(sheet, batch)
    dm.post(f"/bridge/delivered/{batch['id']}", json={"ok": False, "error": "D&D Beyond answered 500"})
    assert player.post(done["undoUrl"], data=done["undo"]).status_code == 200
    ddb_bridge._carry_read.clear()
    if by == "a page left open":
        ddb_bridge._carry_read[cole.id] = ddb_bridge.time.time()  # (the DM's browser read it a moment ago)
        monkeypatch.setattr(ddb_bridge, "COPY_SECONDS", 0)  # (that tick was a minute ago)
        db.expire_all()
        characters.refresh(db, cole)
        db.commit()
    for _ in range(3):
        carry(dm)
        if sent := dm.post(f"/bridge/outbox/{cole.ddb_id}").json()["batch"]:
            make(sheet, sent)
            dm.post(f"/bridge/delivered/{sent['id']}", json={"ok": True})
    assert slot(sheet) == 1 and states(db, cole) == (["live"] * 2 if landed else ["dismissed"] * 2)


@pytest.mark.parametrize("again", [False, True], ids=["left", "tried again"])
@pytest.mark.parametrize("shows", ["the old number", "the change"])
def test_a_public_read_soon_after_a_failure_only_says_what_landed(player, db, sheet, cole, shows, again):
    """The second independent review: D&D Beyond's public copy can trail a write by a minute or two, so a slot still
    unspent there isn't an answer until then (an Undo was dropped on it, and the slot stayed spent). One spent is."""
    ddb_bridge.add(db, cole, "use", dict(SLOT), "cast")
    batch = ddb_bridge.outbox(db, cole)
    fails(db, batch)
    [it] = intents_of(db, cole)
    if again:
        ddb_bridge.retry(db, it.id)
    if shows == "the change":
        make(sheet, batch)
    cole.snapshot.sheet_at = None
    characters.store(db, cole, public_read(sheet))
    before = it.data
    ddb_bridge._catch_up(db, cole, ddb_bridge.numbers(cole))
    assert it.state == ("live" if shows == "the change" else "waiting" if again else "not_yet")
    if shows == "the change":
        return
    assert it.data == before
    stopped = dict(before.get("stood") or before)
    stopped["unread"] -= characters.PUBLIC_TRAILS.total_seconds() + 1
    it.data = {**before, "stood": stopped} if again else stopped
    db.flush()
    ddb_bridge._catch_up(db, cole, ddb_bridge.numbers(cole))
    assert "unread" not in it.data and "stood" not in it.data and it.state == ("waiting" if again else "not_yet")


def test_a_public_read_showing_a_number_that_was_there_a_moment_before_says_nothing(player, db, sheet, cole):
    """A slot used, given back, then used again and refused: a copy from before the give-back shows it used too."""
    for delta in (1, -1):
        ddb_bridge.add(db, cole, "use", {**SLOT, "delta": delta}, "a slot")
        lands(db, cole, sheet, ddb_bridge.outbox(db, cole))
    old = copy.deepcopy(sheet)
    put(old, "slot:1", slot(sheet) + 1)
    ddb_bridge.add(db, cole, "use", dict(SLOT), "again")
    fails(db, ddb_bridge.outbox(db, cole))
    cole.snapshot.sheet_at = None
    characters.store(db, cole, public_read(old))
    ddb_bridge._catch_up(db, cole, ddb_bridge.numbers(cole))
    assert intents_of(db, cole)[-1].state == "not_yet" and intents_of(db, cole)[-1].data["unread"]


@pytest.mark.parametrize("age", [30, 80])
def test_a_parked_change_made_by_hand_isnt_made_again(player, db, sheet, cole, age):
    """The second independent review: a cast waited for a closed sheet while a page's ticks kept reading it; its player
    marked the slot in D&D Beyond's app, then opened the sheet, and a second slot went: it was weighed on a copy from
    before that, then planned on a read from after it."""
    slot(sheet, 1)
    read(db, cole, sheet)
    cast(player, cole)
    db.expire_all()
    closed(db, cole)
    characters.store(db, cole, public_read(sheet))
    slot(sheet, 2)
    cole.snapshot.fetched_at = datetime.now(UTC) - timedelta(seconds=age)
    cole.snapshot.sheet_at = None
    [it] = intents_of(db, cole)
    it.data = {**it.data, "unread": it.data["unread"] - 600}  # (it was parked well before that tick)
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()
    extension(db, cole, sheet)
    read(db, cole, sheet)  # (the sheet's own read, half a minute after it opens)
    extension(db, cole, sheet)
    assert slot(sheet) == 2 and states(db, cole) == ["live"]


def test_a_parked_change_made_by_hand_isnt_made_again_beside_ones_that_come_to_nothing(player, db, sheet, cole, monkeypatch):
    """The last look at the same review: 5 taken and 5 healed beside the cast come to nothing, so askdnd read the sheet
    again before sending; the cast, weighed on the copy before that, no longer knew where it started."""
    slot(sheet, 1)
    sheet["removedHitPoints"] = 20
    read(db, cole, sheet)
    cast(player, cole)
    db.expire_all()
    for amount in (-5, 5):
        ddb_bridge.add(db, cole, "hp", {"amount": amount}, "Hit Points")
    closed(db, cole)
    characters.store(db, cole, public_read(sheet))
    slot(sheet, 2)
    monkeypatch.setattr(characters, "FETCH", lambda _id: copy.deepcopy(sheet))
    cole.snapshot.sheet_at = None
    for it in intents_of(db, cole):
        it.data = {**it.data, "unread": it.data["unread"] - 600}
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()
    extension(db, cole, sheet)
    read(db, cole, sheet)
    for _ in range(3):
        extension(db, cole, sheet)
    assert slot(sheet) == 2 and sheet["removedHitPoints"] == 20 and set(states(db, cole)) == {"live"}


def test_a_give_back_said_refused_counts_once_the_next_use_is_built_on_it(player, db, sheet, cole, monkeypatch):
    """A slot used and given back, the give-back said refused though it landed; D&D Beyond's public copy shows it back,
    which may be from before the use. The next cast was sent from there, the give-back listed as not made, and Try again
    gave a second slot back."""
    slot(sheet, 0)
    read(db, cole, sheet)
    done = cast(player, cole)
    db.expire_all()
    lands(db, cole, sheet, ddb_bridge.outbox(db, cole))
    assert player.post(done["undoUrl"], data=done["undo"]).status_code == 200
    db.expire_all()
    batch = ddb_bridge.outbox(db, cole)
    make(sheet, batch)
    fails(db, batch)
    monkeypatch.setattr(characters, "FETCH", lambda _id: copy.deepcopy(sheet))
    cole.snapshot.sheet_at = None
    characters.store(db, cole, public_read(sheet))  # (a page's tick)
    db.commit()
    cast(player, cole)
    db.expire_all()
    extension(db, cole, sheet)
    read(db, cole, sheet)
    for it in intents_of(db, cole):
        ddb_bridge.retry(db, it.id)
    all_made(db, cole, sheet)
    assert slot(sheet) == 1 and set(states(db, cole)) == {"live"}


@pytest.mark.parametrize("then", ["nothing", "undone"])
def test_trying_again_a_change_that_landed_unheard_doesnt_make_it_twice(player, db, sheet, cole, then):
    """Tried again before the sheet was read, the slot was spent twice; undone after that, it stayed spent."""
    done = cast(player, cole)
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    make(sheet, batch)
    fails(db, batch)
    ddb_bridge.retry(db, intents_of(db, cole)[0].id)
    db.commit()
    if then == "undone":
        assert player.post(done["undoUrl"], data=done["undo"]).status_code == 200
        db.expire_all()
    all_made(db, cole, sheet)
    assert slot(sheet) == (2 if then == "nothing" else 1) and set(states(db, cole)) == {"live"}


def test_a_payment_that_cant_be_worked_out_is_let_go_once_undone(player, db, sheet, cole):
    """40 gp paid of 50, 20 of it spent on D&D Beyond first: undone, it stayed open for good."""
    done = player.post(f"/characters/{cole.id}/coins", data={"to": "spend", "coin": "gp", "amount": "40"}).json()
    db.expire_all()
    sheet["currencies"]["gp"] = 30
    read(db, cole, sheet)
    closed(db, cole)
    assert player.post(done["undoUrl"], data=done["undo"]).status_code in (200, 409)
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()
    player.post(done["undoUrl"], data=done["undo"])
    all_made(db, cole, sheet)
    assert sheet["currencies"]["gp"] == 30 and "live" not in states(db, cole) and set(states(db, cole)) == {"dismissed"}


def test_an_undo_with_nothing_left_to_give_back_says_so(player, db, sheet, cole):
    """Its use landed and came back since (a rest): the Undo said it was done, then showed as one that failed."""
    field = next(f for f in ddb_bridge.fields(ddb_bridge.numbers(cole)) if f.startswith("uses:") and (resources.count(resources._sheet(db, cole), f) or {}).get("max"))
    url = f"/characters/{cole.id}/count?field={quote(field)}"
    before = copy.deepcopy(sheet)
    n = resources.count(resources._sheet(db, cole), field)
    if n["left"] < n["max"]:
        pytest.fail("the test sheet should have them all")
    done = player.post(url, data={"to": "use"}).json()
    lands(db, cole, sheet, ddb_bridge.outbox(db, cole))
    sheet.clear()
    sheet.update(before)
    read(db, cole, sheet)
    refused = player.post(done["undoUrl"], data=done["undo"])
    assert refused.status_code == 409 and "none to give back" in refused.text
    assert states(db, cole) == ["live"]


def extension(db, cole, sheet, how="ok", wrote=0):
    """One visit of the extension, as ddb-page.js `run` works: every number compared, then written. `how`: "refused" (the
    first `wrote` requests land, then D&D Beyond refuses one), "lost" (it lands, the answer never comes), "never"."""
    batch = ddb_bridge.outbox(db, cole)
    db.commit()
    if not batch:
        return False
    b, got = db.get(BridgeBatch, batch["id"]), sheet_read(cole, sheet)
    n = ddb_bridge._numbers(got.raw, got.summary)
    now = {op["field"]: ddb_bridge._value(n, op["field"]) for op in batch["ops"]}
    todo = [f for f, v in now.items() if v != b.target[f] and v == b.before[f]]
    changed = [f for f, v in now.items() if v not in (b.target[f], b.before[f])]
    if how == "never":
        b.sent_at = ddb_bridge.time.time() - ddb_bridge.SENDING_SECONDS
    elif changed:
        ddb_bridge.delivered(db, b.id, ok=False, conflicts=changed, fresh=got)
    else:
        for f in todo[:wrote] if how == "refused" else todo:
            put(sheet, f, b.target[f])
        if how == "lost":
            b.sent_at = ddb_bridge.time.time() - ddb_bridge.SENDING_SECONDS
        elif how == "refused":
            ddb_bridge.delivered(db, b.id, ok=False, error="D&D Beyond answered 500.")
        else:
            ddb_bridge.delivered(db, b.id, ok=True, fresh=sheet_read(cole, sheet))
    db.commit()
    return True


@pytest.mark.parametrize("undoes", [False, True])
@pytest.mark.parametrize("seed", range(25))
def test_whatever_happens_the_sheet_ends_as_the_table_played_it(player, db, sheet, cole, seed, undoes, monkeypatch):
    """Payments made, refused, half landed, never answered, undone and tried again in any order: once everything's sent,
    D&D Beyond has each one once, less the ones undone."""
    monkeypatch.setattr(ddb_bridge, "RETRY_SECONDS", (0, 0, 0))
    rnd = random.Random(seed)
    sheet["currencies"] |= {"gp": 500, "sp": 500}
    read(db, cole, sheet)
    played = {}
    stopped = lambda: [i for i in intents_of(db, cole) if i.state == "not_yet"]
    for _ in range(rnd.randint(4, 9)):
        do = rnd.choice(["pay", "pay", "send", "send", "send", "close", "read", "again"] + ["undo"] * 2 * undoes)
        if do == "pay":
            deltas = rnd.choice([{"coin:gp": -10}, {"coin:gp": 10}, {"coin:gp": -10, "coin:sp": 5}, {"coin:sp": -5}])
            played[ddb_bridge.add(db, cole, "coins", {"deltas": dict(deltas), "said": "x"}, "x")] = deltas
            db.commit()
        elif do == "send":
            how, wrote = rnd.choice(["ok", "refused", "refused", "lost", "never"]), rnd.randint(0, 1)
            for _ in range(1 if how == "ok" else ddb_bridge.MAX_ATTEMPTS):
                extension(db, cole, sheet, how, wrote)
        elif do == "close":
            closed(db, cole)
        elif do == "read":
            read(db, cole, sheet)
        elif do == "again" and stopped():
            read(db, cole, sheet)
            if listed := stopped():
                ddb_bridge.retry(db, rnd.choice(listed).id)
                db.commit()
        elif do == "undo" and any(played.values()):
            one = rnd.choice([i for i, d in played.items() if d])
            after = coins.refund(db, cole, one, drop=True)
            if after is not None:
                coins.make(db, cole, {f: -v for f, v in played[one].items()}, "back", after=after)
            db.commit()
            played[one] = {}
    for _ in range(8):
        read(db, cole, sheet)
        while extension(db, cole, sheet):
            pass
        read(db, cole, sheet)
        for it in stopped():
            ddb_bridge.retry(db, it.id)
        db.commit()
    assert set(states(db, cole)) <= {"live", "dismissed"}
    assert {c: sheet["currencies"][c] for c in ("gp", "sp")} == {c: 500 + sum(d.get(f"coin:{c}", 0) for d in played.values()) for c in ("gp", "sp")}
