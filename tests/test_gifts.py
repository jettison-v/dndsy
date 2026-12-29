"""Gifts (app/gifts.py; Roadmap item 19, steps 102 and 103): Aid's +5 to the Hit Point maximum, cast from askdnd, and a
homebrew item given from DM Tools, each onto the D&D Beyond sheet through the bridge (`hpbonus`, `customitem:<name>`)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app import access, casting, characters, ddb_bridge, ddb_fields, gifts, homebrew
from app import spellbook as sb
from app.models import BridgeBatch, BridgeIntent, Character, Gift
from tests.roles import set_role
from tests.table_setup import char, owned_by, sign_in

AID_KEY = "aid-test"


@pytest.fixture(autouse=True)
def table(db, sheet, monkeypatch):
    """dm@ is the campaign's DM, player@ plays Cole (the `sheet` fixture), other@ plays Trah; one of Cole's 2nd-level
    spells is Aid here (his sheet has none of its own), not Concentration."""
    set_role(db, "dm@example.com", "dm")
    set_role(db, "player@example.com", "player")
    owned_by(db, char(db, "Trah"), "other@example.com")
    set_role(db, "other@example.com", "player")
    db.flush()
    access.invalidate()
    homebrew.invalidate()
    real = sb.entries
    pick = {}

    def entries(summary, *a, **kw):
        out = real(summary, *a, **kw)
        if not pick:
            pick["key"] = next(e["key"] for e in out if e["level"] == 2)
        return [{**e, "name": gifts.AID_SPELL, "conc": False, "recipe": None, "attack": None} if e["key"] == pick["key"] else e for e in out]

    monkeypatch.setattr(casting.sb, "entries", entries)
    cole = char(db, "Cole")
    entries(characters.character_summary(cole))
    return pick


def cast_url(cole, table):
    return f"/characters/{cole.id}/cast?key={table['key']}"


def intents(db, ch):
    return [(i.kind, i.data) for i in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == ch.id).order_by(BridgeIntent.id))]


def test_aid_adds_5_and_5_more_for_each_slot_level_above_2nd():
    assert [gifts.aid_amount(n) for n in (2, 3, 4, 9)] == [5, 10, 15, 40]


def test_the_cast_window_lists_the_party_for_aid_up_to_3_with_the_caster_first(player, db, table):
    cole, trah = char(db, "Cole"), char(db, "Trah")
    page = player.get(cast_url(cole, table)).text
    assert 'data-aid data-most="3"' in page and page.index(f'value="{cole.id}"') < page.index(f'value="{trah.id}"')
    assert "they apply it" in page and "each +<span data-aid-n>5</span> maximum" in page


def test_aid_raises_the_casters_own_maximum_at_once_and_waits_for_another_players(player, db, table, monkeypatch):
    """A standing rule (Healing given to someone, Brett chose A on Healing and Costs, Nov 14): a player changes only their
    own sheet; Aid for another player's character waits for that player as a card."""
    cole, trah = char(db, "Cole"), char(db, "Trah")
    r = player.post(cast_url(cole, table), data={"way": "slot:2", "aid": f"{cole.id},{trah.id}"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert "+5 maximum Hit Points for Cole, Trah (their player applies it)" in j["text"] and j["undo"]["aid"]
    assert ("use", {"field": "hpbonus", "delta": 5}) in intents(db, cole)
    assert intents(db, trah) == []
    mine, theirs = (db.scalar(select(Gift).where(Gift.character_id == c.id)) for c in (cole, trah))
    assert mine.state == gifts.ON and theirs.state == gifts.WAITING and theirs.until - datetime.now(UTC) > timedelta(hours=7, minutes=59)
    # (Cole's player sees no card for Trah; Trah's does, and applies it with Undo)
    assert player.get("/heals/waiting").json()["gifts"] == []
    other = sign_in(monkeypatch, db, "other@example.com")
    card = other.get("/heals/waiting").json()["gifts"]
    assert [(c["kind"], c["for"], c["go"]) for c in card] == [("aid", trah.id, "Apply +5")] and card[0]["title"] == "Cole casts Aid on Trah"
    t = other.post(card[0]["url"])
    assert t.status_code == 200 and ("use", {"field": "hpbonus", "delta": 5}) in intents(db, trah)
    assert other.get("/heals/waiting").json()["gifts"] == []
    other.post(t.json()["undoUrl"], data=t.json()["undo"])
    assert [(d["field"], d["delta"], d["floor"]) for k, d in intents(db, trah) if k == "use" and d["delta"] < 0] == [("hpbonus", -5, 0)]
    assert not [1 for k, _ in intents(db, trah) if k == "hp"]  # (an Undo never heals: issue 352)
    db.refresh(theirs)
    assert theirs.state == gifts.WAITING


def test_undoing_the_cast_takes_aid_back_off_and_withdraws_what_waits(player, db, table):
    cole, trah = char(db, "Cole"), char(db, "Trah")
    j = player.post(cast_url(cole, table), data={"way": "slot:2", "aid": f"{cole.id},{trah.id}"}).json()
    assert player.post(j["undoUrl"], data=j["undo"]).status_code == 200
    assert [d["delta"] for k, d in intents(db, cole) if d.get("field") == "hpbonus"] == [5, -5]
    assert {g.state for g in db.scalars(select(Gift))} == {gifts.WITHDRAWN}


def test_undoing_the_cast_leaves_aid_another_player_applied(player, db, table, monkeypatch):
    """A standing rule (Healing given to someone): a player changes only their own sheet. The caster's Undo withdraws an
    Aid still waiting, but one another player already applied stays on their sheet until they end it (the review of #641)."""
    cole, trah = char(db, "Cole"), char(db, "Trah")
    j = player.post(cast_url(cole, table), data={"way": "slot:2", "aid": f"{cole.id},{trah.id}"}).json()
    other = sign_in(monkeypatch, db, "other@example.com")
    other.post(other.get("/heals/waiting").json()["gifts"][0]["url"])
    player = sign_in(monkeypatch, db, "player@example.com")
    held, lock = [], ddb_bridge._lock
    monkeypatch.setattr(ddb_bridge, "_lock", lambda db, cid: held.append(cid) or lock(db, cid))
    r = player.post(j["undoUrl"], data=j["undo"])
    assert r.status_code == 200
    assert cole.id in held and trah.id not in held  # (two casters undoing at once never wait on each other's sheets)
    assert [d["delta"] for _, d in intents(db, trah) if d.get("field") == "hpbonus"] == [5]
    assert db.scalar(select(Gift).where(Gift.character_id == trah.id)).state == gifts.ON


def target_of(n, **data):
    """What one change of the maximum's bonus comes to on D&D Beyond's numbers."""
    target, _, impossible, _ = ddb_bridge.plan([{"kind": "use", "data": {"field": "hpbonus", **data}}], n)
    assert not impossible
    return target


def with_sheet(db, sheet, **raw):
    """Cole with these on his D&D Beyond sheet (damage taken, the maximum's bonus, a maximum set by hand)."""
    sheet.update(raw)
    cole = char(db, "Cole")
    characters.refresh(db, cole)
    db.commit()
    return cole


def aid_on_cole(player, db, cole, table):
    r = player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(cole.id)})
    assert r.status_code == 200, r.text
    return db.scalar(select(Gift).order_by(Gift.id.desc())), r.json()


def coming(db, cole):
    """Damage taken and the maximum's bonus once every change on its way is made."""
    n, vals = ddb_bridge.coming(db, cole)
    return vals.get("hp", {}).get("removedHitPoints", n["removed"]), vals.get("hpbonus", n["raw"].get("bonusHitPoints") or 0)


@pytest.mark.parametrize("damage, left", [(0, 0), (3, 0), (10, 5)], ids=["unhurt", "hurt a little", "hurt more"])
def test_ending_aid_keeps_current_hit_points_where_they_fit_under_the_new_maximum(player, db, table, sheet, damage, left):
    """D&D Beyond keeps damage taken, so a lower maximum alone would be damage: ending Aid cuts the damage taken by up to
    its amount (the review of #641: 3 of 35 must not drop to 0)."""
    cole = with_sheet(db, sheet, removedHitPoints=damage, bonusHitPoints=None)
    g, _ = aid_on_cole(player, db, cole, table)
    assert coming(db, cole) == (damage, 5)
    r = player.post(f"/characters/{cole.id}/gifts/{g.id}/end")
    assert r.status_code == 200 and coming(db, cole) == (left, 0)


def test_undoing_aid_never_heals(player, db, table, sheet):
    """Issue 352: casting Aid and undoing it, or applying it and undoing that, leaves the Hit Points as they were."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    _, j = aid_on_cole(player, db, cole, table)
    assert player.post(j["undoUrl"], data=j["undo"]).status_code == 200
    assert coming(db, cole) == (10, 0)
    g = Gift(campaign_id=cole.campaign_id, character_id=cole.id, kind=gifts.AID, state=gifts.WAITING, from_name="Trah",
             data={"amount": 5, "level": 2, "spell": "Aid"}, until=datetime.now(UTC) + timedelta(hours=8))
    db.add(g)
    db.commit()
    for _ in range(2):  # (applied and undone, again and again)
        t = player.post(f"/characters/{cole.id}/gifts/{g.id}/take").json()
        assert coming(db, cole) == (10, 5)
        assert player.post(t["undoUrl"], data=t["undo"]).status_code == 200
        assert coming(db, cole) == (10, 0)


@pytest.mark.parametrize("planned", [False, True], ids=["seen as it ends", "found as it's sent"])
def test_ending_an_aid_someone_took_off_by_hand_heals_nothing(player, db, table, sheet, planned):
    """Issue 353: the maximum's bonus lowered on D&D Beyond meanwhile; the end changes nothing there, and says nothing of
    a maximum coming down."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    g, _ = aid_on_cole(player, db, cole, table)
    for it in db.scalars(select(BridgeIntent)):
        it.state = "live"
    if planned:
        n = ddb_bridge.numbers(with_sheet(db, sheet, bonusHitPoints=0))
        end = [{"kind": "hp", "data": {"amount": 5, "aid": 1}}, {"kind": "use", "data": {"field": "hpbonus", "delta": -5, "floor": 0, "aid": 1}}]
        assert ddb_bridge.plan(end, n)[:3] == ({}, [], [])
        return
    with_sheet(db, sheet, bonusHitPoints=0)
    r = player.post(f"/characters/{cole.id}/gifts/{g.id}/end")
    assert r.status_code == 200 and "back down" not in r.json()["text"]
    assert coming(db, cole) == (10, 0)


def aid_waiting(db, cole):
    g = Gift(campaign_id=cole.campaign_id, character_id=cole.id, kind=gifts.AID, state=gifts.WAITING, from_name="Trah",
             data={"amount": 5, "level": 2, "spell": "Aid"}, until=datetime.now(UTC) + timedelta(hours=8))
    db.add(g)
    db.commit()
    return g


@pytest.mark.parametrize("own", [None, 10])
def test_an_aid_d_and_d_beyond_refused_takes_nothing_off_when_it_ends(player, db, table, sheet, own):
    """The independent review, Dec 23: its end took 5 off a bonus of their own, or another Aid's, and Try again on the
    raise put it on for good."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=own)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    up = db.scalar(select(BridgeIntent))
    up.state, up.error = "not_yet", "D&D Beyond refused it."
    db.flush()
    assert gifts.end(db, g, "8 hours") and g.state == gifts.ENDED
    assert up.state == "dismissed" and coming(db, cole) == (10, own or 0)


@pytest.mark.parametrize("landed", [False, True], ids=["never landed", "landed unheard"])
def test_an_aid_ended_while_its_sheet_was_closed_is_off_once_it_opens(player, db, table, sheet, landed):
    """The sheet closed around the raise and Aid ended meanwhile: whichever way it went, no Aid is left on by itself."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    up = db.scalar(select(BridgeIntent))
    up.state = "not_yet"
    ddb_bridge._note_stopped(ddb_bridge.numbers(cole), [up], quiet={up.id})
    db.flush()
    gifts.end(db, g, "8 hours")
    with_sheet(db, sheet, bonusHitPoints=5 if landed else None)  # (the sheet opens)
    ddb_bridge._catch_up(db, cole, ddb_bridge.numbers(cole))
    db.flush()
    assert up.state == ("live" if landed else "waiting") and coming(db, cole) == (10, 0)


def test_an_end_queued_as_the_raise_goes_follows_it(player, db, table, sheet):
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    db.commit()
    first = ddb_bridge.outbox(db, cole)
    assert [(op["field"], op["to"]) for op in first["ops"]] == [("hpbonus", 5)]
    gifts.end(db, g, "ended by hand")
    db.commit()
    assert ddb_bridge.outbox(db, cole) is None and coming(db, cole) == (5, 0)  # (Aid's 5 stay, as the rules have it)


@pytest.mark.parametrize("which", ["hp", "use"])
def test_an_end_that_landed_halfway_makes_only_the_other_half(player, db, table, sheet, which):
    """Each half settles apart: Try again never heals twice, and never drops the heal."""
    cole = with_sheet(db, sheet, removedHitPoints=20, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    gifts.end(db, g, "ended by hand")
    halves = {i.kind: i for i in db.scalars(select(BridgeIntent))}
    halves[which].state = "live"
    with_sheet(db, sheet, **({"removedHitPoints": 15} if which == "hp" else {"bonusHitPoints": None}))
    assert coming(db, cole) == (15, 0)


def test_two_aids_ending_together_each_keep_their_hit_points(player, db, table, sheet):
    """The review of PR 665: the larger one's end, planned first, made the smaller one's look off already."""
    cole = with_sheet(db, sheet, removedHitPoints=20, bonusHitPoints=15)
    for n in (10, 5):
        g = aid_waiting(db, cole)
        g.state, g.data = gifts.ON, {**g.data, "amount": n}
        gifts._forget(db)
        gifts.end(db, g, "8 hours")
    assert coming(db, cole) == (5, 0)


def test_an_aid_whose_maximum_changed_says_to_check_it(player, db, table, sheet):
    """The review of PR 665: a life drain lowered it too, and the card said Aid's end was on its way."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=2)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    said = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()["text"]
    assert gifts.CHANGED in said and "on its way" not in said
    assert coming(db, cole) == (10, 2)


def test_the_floor_is_the_maximum_with_no_aid_at_all(player, db, table, sheet):
    """Their own −3 and two Aids: both come off, the second's floor not the first's +5."""
    cole = with_sheet(db, sheet, bonusHitPoints=-3)
    on = [aid_waiting(db, cole) for _ in range(2)]
    for g in on:
        gifts.take(db, g, cole)
    assert coming(db, cole)[1] == 7
    for g in on:
        gifts.end(db, g, "a Long Rest")
    assert coming(db, cole)[1] == -3


@pytest.mark.parametrize("cleared, after", [(False, 10), (True, 10)], ids=["still on", "cleared by hand"])
def test_ending_aid_never_touches_a_maximum_bonus_of_their_own(player, db, table, sheet, cleared, after):
    """Issue 442: with +10 of their own, an Aid someone had already taken off on D&D Beyond took 5 more off at its end."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=10)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    for it in db.scalars(select(BridgeIntent)):
        it.state = "live"
    with_sheet(db, sheet, bonusHitPoints=10 if cleared else 15)
    said = gifts.end(db, g, "ended by hand")
    assert coming(db, cole) == (10 if cleared else 5, after)
    assert (gifts.CHANGED in said) == cleared


def on_the_sheet(db, sheet, bonus):
    """Every change made, and the sheet read again with this bonus."""
    for it in db.scalars(select(BridgeIntent).where(BridgeIntent.state == "waiting")):
        it.state = "live"
    gifts._forget(db)
    return with_sheet(db, sheet, bonusHitPoints=bonus)


def test_an_aid_past_its_time_is_never_taken_for_their_own_bonus(player, db, table, sheet):
    """The review of issue 442's fix: a second Aid taken before the first one's job had run kept +5 on for good."""
    cole = with_sheet(db, sheet, bonusHitPoints=None)
    first, second = aid_waiting(db, cole), aid_waiting(db, cole)
    gifts.take(db, first, cole)
    first.until = datetime.now(UTC) - timedelta(seconds=1)
    on_the_sheet(db, sheet, 5)
    gifts.take(db, second, cole)
    gifts.end(db, first, "8 hours")
    gifts.end(db, second, "ended by hand")
    assert coming(db, cole)[1] == 0


def test_an_aid_whose_end_was_refused_is_never_taken_for_their_own_bonus(player, db, table, sheet):
    """The same review: Aid cast again, then Try again pressed on the first one's end."""
    cole = with_sheet(db, sheet, bonusHitPoints=None)
    first, second = aid_waiting(db, cole), aid_waiting(db, cole)
    gifts.take(db, first, cole)
    on_the_sheet(db, sheet, 5)
    gifts.end(db, first, "ended by hand")
    down = db.scalar(select(BridgeIntent).where(BridgeIntent.kind == "use").order_by(BridgeIntent.id.desc()))
    down.state = "not_yet"
    db.flush()
    gifts.take(db, second, cole)
    down.state = "waiting"
    db.flush()
    gifts.end(db, second, "ended by hand")
    assert coming(db, cole)[1] == 0


def test_aid_again_while_the_last_ones_end_is_on_its_way_keeps_their_own_bonus(player, db, table, sheet):
    """Issue 452: the end still on its way made the new Aid's floor 0, so cleared by hand it then took 5 of their +10."""
    cole = with_sheet(db, sheet, bonusHitPoints=10)
    first, second = aid_waiting(db, cole), aid_waiting(db, cole)
    gifts.take(db, first, cole)
    on_the_sheet(db, sheet, 15)
    gifts.end(db, first, "ended by hand")
    gifts.take(db, second, cole)
    on_the_sheet(db, sheet, 10)  # (cleared by hand)
    gifts.end(db, second, "8 hours")
    assert coming(db, cole)[1] == 10


def test_a_bonus_of_their_own_taken_off_while_aid_is_on_says_to_check_it(player, db, table, sheet):
    """askdnd can't tell their +10 taken off from Aid taken off, so it leaves the maximum and says so; a second Aid
    meanwhile still comes off whole."""
    cole = with_sheet(db, sheet, bonusHitPoints=10)
    first, second = aid_waiting(db, cole), aid_waiting(db, cole)
    gifts.take(db, first, cole)
    on_the_sheet(db, sheet, 5)
    gifts.take(db, second, cole)
    assert gifts.CHANGED in gifts.end(db, first, "8 hours")
    gifts.end(db, second, "ended by hand")
    assert coming(db, cole)[1] == 5


def test_a_second_aid_after_one_cleared_by_hand_never_ends_below_the_start(player, db, table, sheet):
    """The review of PR 665: the first, cleared on D&D Beyond, still counted, so the second's end went to −5."""
    cole = with_sheet(db, sheet, bonusHitPoints=None)
    first, second = aid_waiting(db, cole), aid_waiting(db, cole)
    first.state = gifts.ON  # (its +5 cleared by hand: the bonus is back at 0)
    gifts._forget(db)
    gifts.take(db, second, cole)
    assert coming(db, cole)[1] == 5
    assert gifts.long_rest(db, cole)
    assert coming(db, cole)[1] == 0


def test_a_long_rest_says_to_check_a_maximum_that_changed(player, db, table, sheet):
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=2)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    gifts._forget(db)
    assert gifts.CHANGED in gifts.long_rest(db, cole)
    assert coming(db, cole) == (10, 2)


def test_an_aid_undone_after_it_was_cleared_by_hand_raises_again_when_applied(player, db, table, sheet):
    cole = with_sheet(db, sheet, bonusHitPoints=None)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    gifts._forget(db)
    gifts.end(db, g, state=gifts.WAITING)
    gifts.take(db, g, cole)
    assert coming(db, cole)[1] == 5


def test_an_aid_undone_before_d_and_d_beyond_refused_it_leaves_nothing_to_try_again(player, db, table, sheet):
    from tests.test_ddb_bridge import sheet_read

    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    db.commit()
    ddb_bridge.outbox(db, cole)
    gifts.end(db, g, state=gifts.WITHDRAWN)
    batch = db.scalar(select(BridgeBatch))
    ddb_bridge._stop(db, batch, "D&D Beyond refused it.")
    db.commit()
    assert ddb_bridge.outbox(db, cole) is None  # (the raise may be there all the same: its end waits for a read)
    ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
    assert ddb_bridge.outbox(db, cole) is None
    assert {i.state for i in db.scalars(select(BridgeIntent))} == {"dismissed"}


def test_undoing_aid_never_leaves_more_damage_than_the_maximum(player, db, table, sheet):
    cole = with_sheet(db, sheet, removedHitPoints=0, bonusHitPoints=None)
    most = ddb_bridge.numbers(cole)["max"]
    with_sheet(db, sheet, removedHitPoints=most + 2, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    gifts.end(db, g, state=gifts.WAITING)
    assert coming(db, cole) == (most, 0)


def test_undoing_an_end_that_found_nothing_to_take_off_adds_nothing(player, db, table, sheet):
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    g = aid_waiting(db, cole)
    g.state = gifts.ON  # (its raise made, then taken off by hand)
    db.commit()
    e = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
    assert player.post(e["undoUrl"], data=e["undo"]).status_code == 200
    assert coming(db, cole) == (10, 0)


def test_aid_over_a_lowered_maximum_comes_off_whole(player, db, table, sheet):
    """A bonus below none (the player keeps a curse there): Aid adds to it, and its end goes back to it."""
    cole = with_sheet(db, sheet, removedHitPoints=0, bonusHitPoints=-10)
    g, _ = aid_on_cole(player, db, cole, table)
    assert coming(db, cole) == (0, -5)
    player.post(f"/characters/{cole.id}/gifts/{g.id}/end")
    assert coming(db, cole) == (0, -10)


def test_aid_on_a_maximum_set_by_hand_says_so_and_never_heals(player, db, table, sheet):
    """Issue 357: D&D Beyond's bonus doesn't move a maximum set by hand, so there's nothing for the end to keep."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None, overrideHitPoints=40)
    g, _ = aid_on_cole(player, db, cole, table)
    assert "+5 maximum" not in player.get(f"/characters/{cole.id}/vital/hp").text
    r = player.post(f"/characters/{cole.id}/gifts/{g.id}/end")
    assert coming(db, cole) == (10, 0) and "back down" not in r.json()["text"]


def test_undoing_an_end_near_0_hit_points_gives_back_exactly_what_there_was(player, db, table, sheet):
    """Issue 361: at 3 of 40 with Aid, ending it by hand and undoing that comes back to 3 of 40, not 5."""
    cole = with_sheet(db, sheet, removedHitPoints=0, bonusHitPoints=None)
    most = ddb_bridge.numbers(cole)["max"]
    with_sheet(db, sheet, removedHitPoints=most + 2, bonusHitPoints=5)  # (3 left of the maximum with Aid)
    g = Gift(campaign_id=cole.campaign_id, character_id=cole.id, kind=gifts.AID, state=gifts.ON, from_name="Trah",
             data={"amount": 5, "level": 2, "spell": "Aid"}, until=datetime.now(UTC) + timedelta(hours=8))
    db.add(g)
    db.commit()
    e = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
    assert coming(db, cole) == (most - 3, 0)
    for it in db.scalars(select(BridgeIntent)):
        it.state = "live"
    with_sheet(db, sheet, removedHitPoints=most - 3, bonusHitPoints=0)
    assert player.post(e["undoUrl"], data=e["undo"]).status_code == 200
    assert coming(db, cole) == (most + 2, 5)


def test_a_long_rest_stops_an_aid_still_waiting_though_the_window_offered_nothing(player, db, table):
    """Issue 354: nothing of Aid is on yet, so the Rest window has no line to tick; the Long Rest still ends the wait."""
    cole = char(db, "Cole")
    g = Gift(campaign_id=cole.campaign_id, character_id=cole.id, kind=gifts.AID, state=gifts.WAITING, from_name="Trah",
             data={"amount": 5, "level": 2, "spell": "Aid"}, until=datetime.now(UTC) + timedelta(hours=8))
    db.add(g)
    db.commit()
    assert 'name="aid_ends"' not in player.get(f"/characters/{cole.id}/rest?kind=long").text
    assert "Aid" not in player.post(f"/characters/{cole.id}/rest?kind=long").json()["text"]
    db.expire_all()
    assert g.state == gifts.WITHDRAWN


def test_end_aid_isnt_offered_while_the_sheet_cant_be_reached(player, db, table, monkeypatch):
    """Issue 377: it would be refused."""
    cole = char(db, "Cole")
    aid_on_cole(player, db, cole, table)
    url = f"/characters/{cole.id}/vital/hp"
    assert "data-gift-end" in player.get(url).text
    monkeypatch.setattr(ddb_bridge, "reachable", lambda *a, **k: False)
    page = player.get(url).text
    assert "data-aid-on" in page and "data-gift-end" not in page


def test_an_aid_never_applied_ends_quietly_and_a_long_rest_stops_one_waiting(player, db, table, monkeypatch):
    """One never taken says nothing when its 8 hours pass (its maximum never went up), and a Long Rest withdraws one
    still waiting (the review of #641)."""
    cole, trah = char(db, "Cole"), char(db, "Trah")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": f"{trah.id}"})
    g = db.scalar(select(Gift))
    g.until = datetime.now(UTC) - timedelta(seconds=1)
    assert gifts._ends(db, {"gift": g.id}) == {"said": "it was never taken"}
    assert g.state == gifts.WITHDRAWN
    other = sign_in(monkeypatch, db, "other@example.com")
    assert other.get("/heals/waiting").json()["ended"] == []
    player = sign_in(monkeypatch, db, "player@example.com")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": f"{trah.id}"})
    waiting = db.scalar(select(Gift).where(Gift.state == gifts.WAITING))
    assert gifts.long_rest(db, trah) == "" and waiting.state == gifts.WITHDRAWN


def test_an_end_aid_undo_never_brings_back_one_a_long_rest_ended(player, db, table):
    cole = char(db, "Cole")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(cole.id)})
    g = db.scalar(select(Gift))
    r = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
    db.refresh(g)
    g.data = {**g.data, "why": "a Long Rest"}
    db.commit()
    assert player.post(r["undoUrl"], data=r["undo"]).status_code == 409


def test_aid_at_3rd_level_adds_10_and_more_than_3_are_never_taken(player, db, table, sheet):
    cole = char(db, "Cole")
    ids = [c.id for c in db.scalars(select(Character))][:5]
    player.post(cast_url(cole, table), data={"way": "slot:3", "aid": ",".join(map(str, [cole.id, *ids]))})
    assert ("use", {"field": "hpbonus", "delta": 10}) in intents(db, cole)
    assert db.query(Gift).count() <= gifts.AID_MOST


def test_someone_already_under_aid_is_said_never_stopped(player, db, table):
    """2024 Aid doesn't add up from the same spell: said, not enforced (the DM rules)."""
    cole = char(db, "Cole")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(cole.id)})
    page = player.get(cast_url(cole, table)).text
    assert "under Aid" in page and "doesn't add up: the DM rules" in page
    assert player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(cole.id)}).status_code == 200
    assert db.query(Gift).filter_by(character_id=cole.id, state=gifts.ON).count() == 2


def test_aid_shows_on_the_hit_points_tile_and_panel_with_end_aid(player, db, table):
    cole = char(db, "Cole")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(cole.id)})
    assert "+5 Aid" in player.get(f"/characters/{cole.id}/battle").text
    panel = player.get(f"/characters/{cole.id}/vital/hp").text
    g = db.scalar(select(Gift))
    assert "data-gift-end" in panel and f"/gifts/{g.id}/end" in panel
    r = player.post(f"/characters/{cole.id}/gifts/{g.id}/end")
    assert r.status_code == 200 and "Aid on Cole ended (ended by hand)" in r.json()["text"]
    assert [d["delta"] for _, d in intents(db, cole) if d.get("field") == "hpbonus"] == [5, -5]
    player.post(r.json()["undoUrl"], data=r.json()["undo"])
    db.refresh(g)
    assert g.state == gifts.ON
    assert "+5 Aid" in player.get(f"/characters/{cole.id}/battle").text


def test_aid_ends_by_itself_after_8_hours_with_a_card(player, db, table):
    cole = char(db, "Cole")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(cole.id)})
    g = db.scalar(select(Gift))
    with pytest.raises(gifts.jobs.Expected):  # (run early: tried again, never finished with the Aid still on)
        gifts._ends(db, {"gift": g.id})
    g.until = datetime.now(UTC) - timedelta(seconds=1)
    assert "ended (8 hours)" in gifts._ends(db, {"gift": g.id})["said"]
    assert [d["delta"] for _, d in intents(db, cole) if d.get("field") == "hpbonus"] == [5, -5]
    assert gifts._ends(db, {"gift": g.id}) == {"skipped": "already over"}
    ended = player.get("/heals/waiting").json()["ended"]
    assert ended and "Aid on Cole ended (8 hours)" in ended[0]["text"]


def test_a_long_rest_ends_aid_when_ticked(player, db, table):
    cole = char(db, "Cole")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(cole.id)})
    assert 'name="aid_ends"' in player.get(f"/characters/{cole.id}/rest?kind=long").text
    assert 'name="aid_ends"' not in player.get(f"/characters/{cole.id}/rest?kind=short").text
    player.post(f"/characters/{cole.id}/rest?kind=long")  # (unticked: the DM ruled it lasts)
    assert db.scalar(select(Gift)).state == gifts.ON
    r = player.post(f"/characters/{cole.id}/rest?kind=long", data={"aid_ends": "1"})
    assert "Aid ended" in r.json()["text"] and db.scalar(select(Gift)).state == gifts.ENDED


def test_the_dm_sees_what_waits_and_can_apply_it_for_them(player, dm, db, table):
    cole, trah = char(db, "Cole"), char(db, "Trah")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(trah.id)})
    page = dm.get("/c/main/manage").text
    g = db.scalar(select(Gift))
    assert "applied Aid from Cole" in page and f"/characters/{trah.id}/gifts/{g.id}/take" in page
    assert dm.get("/heals/waiting").json()["gifts"] == []  # (the DM's are on Needs you, not cards)
    r = dm.post(f"/characters/{trah.id}/gifts/{g.id}/take", data={"back": "manage"}, follow_redirects=False)
    assert r.status_code == 303 and ("use", {"field": "hpbonus", "delta": 5}) in intents(db, trah)


def test_a_player_cant_take_or_end_another_players_gift(player, db, table):
    """A standing rule (as Healing given to someone): Aid for Trah is Trah's player's to apply (or the DM's), never the
    caster's."""
    cole, trah = char(db, "Cole"), char(db, "Trah")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(trah.id)})
    g = db.scalar(select(Gift))
    assert g.character_id == trah.id and g.state == gifts.WAITING
    for path in ("take", "end"):
        assert player.post(f"/characters/{trah.id}/gifts/{g.id}/{path}").status_code == 404
    assert player.post(f"/characters/{cole.id}/gifts/{g.id}/take").status_code == 404  # (not Cole's gift)
    db.refresh(g)
    assert g.state == gifts.WAITING and intents(db, trah) == []


def test_a_closed_sheet_says_so_on_the_card_and_refuses_taking(player, db, table, monkeypatch):
    cole, trah = char(db, "Cole"), char(db, "Trah")
    player.post(cast_url(cole, table), data={"way": "slot:2", "aid": str(trah.id)})
    trah.sheet_heard_at = trah.sheet_seen_at = None
    db.flush()
    other = sign_in(monkeypatch, db, "other@example.com")
    card = other.get("/heals/waiting").json()["gifts"][0]
    assert "can't be reached" in card["says"]
    assert other.post(card["url"]).status_code == 409 and intents(db, trah) == []


def test_the_maximums_bonus_goes_to_d_and_d_beyond_as_its_hit_points_panel_sends_it(db, sheet):
    cole = char(db, "Cole")
    n = ddb_bridge.numbers(cole)
    target, lines, impossible, _ = ddb_bridge.plan([{"kind": "use", "data": {"field": "hpbonus", "delta": 5}}], n)
    assert target == {"hpbonus": (n["raw"].get("bonusHitPoints") or 0) + 5} and not impossible
    assert ddb_bridge.describe("use", {"field": "hpbonus", "delta": 5}, n) == "Hit Point maximum bonus: +5"
    w = ddb_fields.write(int(cole.ddb_id), "hpbonus", 5, n["raw"])
    assert w["method"] == "PUT" and w["path"].endswith("life/hp/bonus") and w["body"]["bonusHitPoints"] == 5
    _, _, impossible, _ = ddb_bridge.plan([{"kind": "use", "data": {"field": "hpbonus", "delta": -5}}], n)
    _, _, impossible, _ = ddb_bridge.plan([{"kind": "use", "data": {"field": "hpbonus", "delta": -5}}], n)
    assert impossible  # (never below none)
    assert target_of(n, delta=-5, floor=0) == {}  # (Aid's end, its part taken off by hand: off already, and that's no miss)


# ------------------------------------------------------------------ a homebrew item given from DM Tools

ITEM = {"name": "Leviathan Compass", "category": "Wondrous Item", "rarity": "Rare", "text": "Its needle points north.\n\nAnd to the heart."}


def made(dm, db):
    dm.post("/c/main/dm/items", data=ITEM)
    return homebrew._row(db, char(db, "Cole").campaign_id, "leviathan-compass")


def test_the_dm_gives_a_homebrew_item_and_its_player_takes_it_onto_their_sheet(dm, player, db):
    cole = char(db, "Cole")
    row = made(dm, db)
    assert "Give to a character" in dm.get(f"/c/main/dm/items/{row.key}?part=1").text
    window = dm.get(f"/c/main/dm/items/{row.key}/give").text
    assert 'data-dm-give' in window and f'data-give-to="{cole.id}"' in window
    r = dm.post(f"/c/main/dm/items/{row.key}/give", data={"character": str(cole.id)}, follow_redirects=False)
    assert r.status_code == 303 and intents(db, cole) == []
    tools = dm.get("/c/main/dm").text
    assert "waiting for Cole to take it" in tools
    assert f'data-item="{row.key}"' in tools and 'data-state="offered"' in tools and 'data-state="unused"' not in tools  # (issue 379)
    card = player.get("/heals/waiting").json()["gifts"]
    assert [(c["kind"], c["go"]) for c in card] == [("item", "Take it")] and "Leviathan Compass" in card[0]["title"]
    t = player.post(card[0]["url"])
    assert t.status_code == 200
    (kind, data), = intents(db, cole)
    assert kind == "set" and data["field"] == "customitem:Leviathan Compass" and data["value"] is True
    assert data["extra"]["description"] == "<p>Its needle points north.</p><p>And to the heart.</p>"
    n = ddb_bridge.numbers(cole)
    target, _, impossible, extra = ddb_bridge.plan([{"kind": kind, "data": data}], n)
    assert not impossible and extra["customitem:Leviathan Compass"]["description"].startswith("<p>")
    w = ddb_fields.write(int(cole.ddb_id), "customitem:Leviathan Compass", True, n["raw"], extra["customitem:Leviathan Compass"])
    assert w["method"] == "POST" and w["body"]["name"] == "Leviathan Compass" and "<p>And to the heart.</p>" in w["body"]["description"]
    # (on their sheet with the sheet out of reach: the Give window says so in the shared can't-be-reached line, issue 378)
    g = db.scalar(select(Gift))
    g.state = gifts.ON
    db.commit()
    with patch.object(ddb_bridge, "reachable", lambda ch: False):
        shut = dm.get(f"/c/main/dm/items/{row.key}/give").text
    assert 'class="unreached"' in shut and "take it back" in shut and 'data-do="hb-take-back" disabled' in shut
    # (given twice: refused while it's theirs)
    dm.post(f"/c/main/dm/items/{row.key}/give", data={"character": str(cole.id)})
    assert db.query(Gift).count() == 1
    # (taken back by the DM: off the sheet)
    g = db.scalar(select(Gift))
    dm.post(f"/c/main/dm/items/{row.key}/take-back", data={"gift": str(g.id)})
    assert intents(db, cole)[-1] == ("set", {"field": "customitem:Leviathan Compass", "value": False})
    db.refresh(g)
    assert g.state == gifts.ENDED


def test_words_in_a_given_items_description_are_escaped(dm, db):
    assert gifts._description("<script>x</script>\nline") == "<p>&lt;script&gt;x&lt;/script&gt;<br>line</p>"


def test_a_waiting_item_can_be_withdrawn_and_only_the_dm_gives(dm, player, db):
    cole = char(db, "Cole")
    row = made(dm, db)
    assert player.post(f"/c/main/dm/items/{row.key}/give", data={"character": str(cole.id)}).status_code == 403
    dm.post(f"/c/main/dm/items/{row.key}/give", data={"character": str(cole.id)})
    g = db.scalar(select(Gift))
    dm.post(f"/c/main/dm/items/{row.key}/take-back", data={"gift": str(g.id)})
    db.refresh(g)
    assert g.state == gifts.WITHDRAWN and intents(db, cole) == [] and player.get("/heals/waiting").json()["gifts"] == []


# ------------------------------------------------------------------ the sync batch (Dec 27)


def raised_unheard(db, sheet, cole, end=True):
    """Aid put on, its raise given up while the sheet was closed (it waits for the next read), and Aid ended meanwhile."""
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    up = db.scalar(select(BridgeIntent))
    up.state = "not_yet"
    ddb_bridge._note_stopped(ddb_bridge.numbers(cole), [up], quiet={up.id})
    db.flush()
    if end:
        gifts.end(db, g, "8 hours")
        db.commit()
    return g, up


def test_an_end_never_goes_before_the_raise_waiting_for_its_sheet(player, db, table, sheet):
    """Issue 443: the sheet's open page asked for changes before its read had brought the raise back: the end went first,
    found nothing to take off, and the raise then put Aid on for good."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    _, up = raised_unheard(db, sheet, cole)
    assert ddb_bridge.outbox(db, cole) is None
    down = db.scalar(select(BridgeIntent).where(BridgeIntent.kind == "use").order_by(BridgeIntent.id.desc()))
    assert down.id != up.id and down.state == "waiting" and up.state == "not_yet"
    ddb_bridge._catch_up(db, cole, ddb_bridge.numbers(cole))
    db.commit()
    assert up.state == "waiting" and coming(db, cole) == (10, 0)


def test_an_end_given_up_too_goes_once_its_raise_turns_out_to_have_landed(player, db, table, sheet):
    """Issue 452: both given up with the sheet closed, the raise having landed: the maximum had changed "since", so the end
    was left for Try again and Aid stayed on. What changed is the raise itself."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    _, up = raised_unheard(db, sheet, cole)
    downs = list(db.scalars(select(BridgeIntent).where(BridgeIntent.id != up.id)))
    for it in downs:
        it.state = "not_yet"
    ddb_bridge._note_stopped(ddb_bridge.numbers(cole), downs, quiet={d.id for d in downs})
    db.commit()
    with_sheet(db, sheet, bonusHitPoints=5)
    ddb_bridge._catch_up(db, cole, ddb_bridge.numbers(cole))
    db.commit()
    assert up.state == "live" and {it.state for it in downs} == {"waiting"}
    assert coming(db, cole)[1] == 0


@pytest.mark.parametrize("when", ["after it's sent", "before it's sent"])
def test_undoing_an_end_that_took_nothing_off_adds_nothing(player, db, table, sheet, when):
    """Issue 444: Aid cleared on D&D Beyond by hand, not yet seen by askdnd: its end changed nothing there, and its Undo
    then put +5 and 5 damage on."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    ended = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
    with_sheet(db, sheet, bonusHitPoints=None)
    if when == "before it's sent":
        assert player.post(ended["undoUrl"], data=ended["undo"]).status_code == 200
        assert db.get(Gift, g.id).state == gifts.ON
    assert ddb_bridge.outbox(db, cole) is None  # (nothing to take off, nothing to give back)
    db.commit()
    if when == "after it's sent":
        assert db.get(Gift, g.id).data["gone"]
        assert player.post(ended["undoUrl"], data=ended["undo"]).status_code == 200
    db.expire_all()
    assert ddb_bridge.outbox(db, cole) is None and coming(db, cole) == (10, 0)
    assert db.get(Gift, g.id).state == gifts.ON
    # (and ending it again still takes nothing off)
    assert player.post(f"/characters/{cole.id}/gifts/{g.id}/end").status_code == 200
    assert coming(db, cole) == (10, 0)


def test_undoing_an_end_that_did_take_aid_off_puts_it_back(player, db, table, sheet):
    """The other side of issue 444: a real end, undone before it went."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    ended = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
    assert player.post(ended["undoUrl"], data=ended["undo"]).status_code == 200
    assert coming(db, cole) == (10, 5)
    assert ddb_bridge.outbox(db, cole) is None  # (an end and its Undo: nothing to write)
    db.expire_all()
    assert coming(db, cole) == (10, 5) and db.get(Gift, g.id).state == gifts.ON


def test_an_end_that_took_nothing_off_undone_and_ended_again_adds_nothing(player, db, table, sheet):
    """Issue 444, pressed again: End, Undo, End, all before any of it goes. The Undo's part, held for the first end, went by
    itself afterwards and put Aid on for good."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    for press in ("end", "undo", "end"):
        if press == "end":
            ended = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
        else:
            assert player.post(ended["undoUrl"], data=ended["undo"]).status_code == 200
    with_sheet(db, sheet, bonusHitPoints=None)
    for _ in range(3):
        assert ddb_bridge.outbox(db, cole) is None
        db.commit()
    db.expire_all()
    assert coming(db, cole) == (10, 0) and db.get(Gift, g.id).state == gifts.ENDED
    assert not list(db.scalars(select(BridgeIntent).where(BridgeIntent.state.in_(("waiting", "sending", "not_yet")))))


@pytest.mark.parametrize("how", ["made", "stopped"])
def test_an_end_that_took_nothing_off_is_found_however_its_batch_ends(player, db, table, sheet, how):
    """Issue 444 with something else in the same batch: made, or stopped and then found on the sheet by the next read."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    ended = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
    with_sheet(db, sheet, bonusHitPoints=None)
    ddb_bridge.add(db, cole, "set", {"field": "inspiration", "value": not sheet["inspiration"]}, "Heroic Inspiration")
    batch = ddb_bridge.outbox(db, cole)
    assert [op["field"] for op in batch["ops"]] == ["inspiration"]
    if how == "made":
        sheet["inspiration"] = not sheet["inspiration"]
        ddb_bridge.delivered(db, batch["id"], ok=True)
    else:
        ddb_bridge.delivered(db, batch["id"], ok=False, error=ddb_bridge.TOO_OLD)
        ddb_bridge.heard(db, cole, saved=False)
    db.commit()
    assert db.get(Gift, g.id).data["gone"]
    assert player.post(ended["undoUrl"], data=ended["undo"]).status_code == 200
    assert coming(db, cole) == (10, 0)
    assert not [i for i in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id, BridgeIntent.kind == "hp")) if i.state == "not_yet"]


def own_read(cole, sheet):
    """The extension's read of the open sheet."""
    got = characters.read(cole.ddb_id, fetch=lambda _id: sheet)
    got.sheet = True
    return got


@pytest.mark.parametrize("undone", [True, False], ids=["undone", "not undone"])
@pytest.mark.parametrize("sent", [True, False], ids=["sent", "never sent"])
def test_an_end_that_took_nothing_off_given_up_changes_nothing(player, db, table, sheet, sent, undone):
    """The independent review of the sync batch: the end given up while its sheet was closed; once it opened, the end was
    found made, and the 5 it would have healed (or its Undo's +5) still went."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    ended = player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()
    with_sheet(db, sheet, bonusHitPoints=None)
    ddb_bridge.add(db, cole, "set", {"field": "inspiration", "value": not sheet["inspiration"]}, "Heroic Inspiration")
    if sent:
        ddb_bridge.outbox(db, cole)
    if undone:
        assert player.post(ended["undoUrl"], data=ended["undo"]).status_code == 200
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=1)
    db.commit()
    ddb_bridge.awake(db)
    db.commit()
    ddb_bridge.heard(db, cole, saved=False, fresh=own_read(cole, sheet))
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()
    assert coming(db, cole) == (10, 0) and db.get(Gift, g.id).data.get("gone", undone)
    batch = ddb_bridge.outbox(db, cole)
    assert [op["field"] for op in batch["ops"]] == ["inspiration"]


def test_a_long_rest_takes_the_character_before_its_gifts(player, db, table, sheet, monkeypatch):
    """As a batch's read-back does (`found_off`): the other way round, the two could wait for each other (the independent
    review of the sync batch)."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    seen, ending = [], gifts.end
    monkeypatch.setattr(ddb_bridge, "_lock", lambda db, character_id: seen.append("character"))
    monkeypatch.setattr(gifts, "end", lambda *a, **k: (seen.append("gift"), ending(*a, **k))[1])
    gifts.long_rest(db, cole)
    assert seen[:2] == ["character", "gift"]


@pytest.mark.parametrize("how", ["given up", "kept for a later try, then given up", "stopped, then Try again", "a number changed on the first try"])
def test_an_end_that_took_nothing_off_heals_nothing_beside_damage(player, db, table, sheet, how):
    """The last review of the sync batch: the end shares no number with its batch, so it was made at once, and the 5 it
    would have healed, which shares Hit Points with the damage, went by itself later."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()
    player.post(f"/characters/{cole.id}/gifts/{g.id}/end")
    with_sheet(db, sheet, bonusHitPoints=None)
    ddb_bridge.add(db, cole, "hp", {"amount": -3}, "Cole took 3")
    ddb_bridge.add(db, cole, "use", {"field": "coin:gp", "delta": -1}, "Cole paid 1 gp")
    batch = db.get(BridgeBatch, ddb_bridge.outbox(db, cole)["id"])
    now = lambda: own_read(cole, sheet)
    if how.startswith("stopped"):
        ddb_bridge.delivered(db, batch.id, ok=False, error=ddb_bridge.TOO_OLD)
        for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cole.id)).all():
            ddb_bridge.retry(db, it.id)
    elif how != "given up":
        sheet["currencies"]["gp"] += 50
        batch.attempts = 2 if how.startswith("kept") else 1
        ddb_bridge.delivered(db, batch.id, ok=False, conflicts=["coin:gp"], fresh=now())
    if how.endswith("given up"):
        cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=1)
        db.commit()
        ddb_bridge.awake(db)
        db.commit()
        ddb_bridge.heard(db, cole, saved=False, fresh=now())
        cole.sheet_heard_at = datetime.now(UTC)
    db.commit()
    assert coming(db, cole) == (13, 0)


def closed(db, cole):
    """The sheet's been closed past the wait: what waits is given up, to be made once it's open again."""
    cole.sheet_heard_at = datetime.now(UTC) - timedelta(hours=3)
    db.commit()
    ddb_bridge._give_up(db)
    cole.sheet_heard_at = datetime.now(UTC)
    db.commit()


def opened(db, cole, sheet):
    """The sheet's open again: read, and everything waiting made."""
    from tests.test_ddb_bridge import make, sheet_read

    for _ in range(6):
        ddb_bridge.heard(db, cole, saved=True, fresh=sheet_read(cole, sheet))
        if not (batch := ddb_bridge.outbox(db, cole)):
            break
        make(sheet, batch)
        ddb_bridge.delivered(db, batch["id"], ok=True, fresh=sheet_read(cole, sheet))
    db.commit()
    db.expire_all()


@pytest.mark.parametrize("landed", [False, True], ids=["never landed", "landed unheard"])
def test_an_aid_that_ran_out_while_its_sheet_was_closed_twice_over_is_off(player, db, table, sheet, landed):
    """Found with issue 487: the raise given up as the sheet closed, then the end (its 8 hours up): looked at alone, the
    end had nothing to take off and was ticked off, and the raise then went and left Aid on for good."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    db.commit()
    closed(db, cole)
    gifts.end(db, g, "8 hours")
    db.commit()
    closed(db, cole)
    if landed:
        sheet["bonusHitPoints"] = 5
    opened(db, cole, sheet)
    assert coming(db, cole)[1] == 0 and g.state == gifts.ENDED
    assert not list(db.scalars(select(BridgeIntent).where(BridgeIntent.state.in_(("waiting", "sending", "not_yet")))))


def test_aid_ended_again_around_a_closed_sheet_keeps_its_hit_points(player, db, table, sheet):
    """Issue 487: ended, undone and ended again, one end's healing was matched to the other by the gift: it looked like
    nothing to do, and Cole was left 5 Hit Points short."""
    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=5)
    g = aid_waiting(db, cole)
    g.state = gifts.ON
    db.commit()

    def end():
        return player.post(f"/characters/{cole.id}/gifts/{g.id}/end").json()

    first = end()
    assert player.post(first["undoUrl"], data=first["undo"]).status_code == 200
    end()
    ends = [i.data.get("end") for i in db.scalars(select(BridgeIntent).order_by(BridgeIntent.id)) if i.data.get("aid") == g.id]
    assert ends == [1, 1, 2, 2]  # (each heal with the end it's part of)
    closed(db, cole)
    opened(db, cole, sheet)
    assert coming(db, cole) == (5, 0) and not g.data.get("gone")


@pytest.mark.parametrize("landed", [False, True], ids=["none landed", "landed unheard"])
def test_aid_taken_undone_and_taken_again_in_one_stopped_batch_is_on_once(player, db, table, sheet, landed):
    """The weekly review (issue 485): it ended with 10 more, not 5."""
    from tests.test_ddb_bridge import make, stops_after

    cole = with_sheet(db, sheet, removedHitPoints=10, bonusHitPoints=None)
    g = aid_waiting(db, cole)
    gifts.take(db, g, cole)
    gifts.end(db, g, state=gifts.WAITING)
    gifts.take(db, g, cole)
    db.commit()
    batch = stops_after(db, cole, sheet)
    if landed:
        make(sheet, batch)
    opened(db, cole, sheet)
    for it in db.scalars(select(BridgeIntent).where(BridgeIntent.state == "not_yet").order_by(BridgeIntent.id)).all():
        ddb_bridge.retry(db, it.id)
    db.commit()
    opened(db, cole, sheet)
    assert coming(db, cole)[1] == 5
