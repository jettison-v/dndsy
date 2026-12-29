"""An Undo of a change that failed, or whose number moved since: shown nowhere as still to make, never stuck behind a
closed sheet, and giving back what D&D Beyond kept, whichever Undo was pressed (issues 491 to 495)."""
import random
from datetime import UTC, datetime
from urllib.parse import quote

import pytest

from app import characters, ddb_bridge, gifts, live, resources
from tests.test_ddb_bridge import intents_of, make, sheet_read
from tests.test_gifts import aid_waiting, table, with_sheet
from tests.test_stopped_changes import all_made, cast, closed, cole, extension, fails, lands, read, slot, states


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
AID_EVENINGS = (27, 39, 60, 72, 107, 315, 326, 365, 369, 377, 386, 414, 424, 461, 469, 1380)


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
