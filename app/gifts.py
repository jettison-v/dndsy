"""Gifts: something given to a character that changes its D&D Beyond sheet (Roadmap item 19, steps 102 and 103).

- **Aid** (2024 rules: up to 3 creatures, each one's Hit Point maximum and current Hit Points up 5, and 5 more for each
  slot level above 2nd, for 8 hours; docs/mockups/choices-in-askdnd/ board 5). Cast from askdnd's Cast window
  (app/casting.py), the caster picks up to 3 of the party. D&D Beyond keeps the raise as the sheet's Hit Point Max
  Modifier (`hpbonus`, `PUT life/hp/bonus`, recorded Nov 30: docs/plans/2026-11-30-bridge-update-recorded.md), one number
  shared with anything else the player put there: askdnd only ever adds to it and takes off exactly what Aid added
  (`data.amount`, kept here). Current Hit Points need nothing: D&D Beyond keeps damage taken, so current rises with
  the maximum. It ends by itself after 8 hours (a job at its end, `aid_ends`), at the character's Long Rest (the Rest
  window, ticked), or by hand (Hit Points' panel), with a corner card; a cast's Undo takes it back off. 2024 Aid doesn't
  add up from the same spell: a target already under it is said so in the window, never stopped (the DM rules).
- **A homebrew item** from DM Tools (docs/mockups/item-builder/ board 4, Brett's 4A, Nov 16): Give to a character puts
  it on their sheet as a custom item by its name, its words in the description (`customitem:<name>`, `POST custom/item`);
  askdnd's homebrew item then plays for them by its name (app/homebrew.py). The DM takes it back (`DELETE custom/item`).

**A player changes only their own sheet** (the standing rule, as Healing given to someone: app/heals.py), so a gift to
another player's character waits for that character's player ("waiting") as a green corner card on every askdnd page
they have open (app.js "Healing for you", fed by `/heals/waiting`): Apply or Take it, or Not now. The caster's own
character takes Aid at once. The DM sees what waits under Needs you and can take it for them there. A card whose sheet
can't be reached says so instead of offering a button that would be refused ("Say it where it starts").
"""

from datetime import UTC, datetime, timedelta
from html import escape

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app import config, ddb_bridge, jobs, picks, realtime, web
from app.auth import current_user
from app.db import get_db
from app.models import BridgeIntent, Character, Gift

router = APIRouter()

AID, ITEM = "aid", "item"
WAITING, ON, ENDED, WITHDRAWN = "waiting", "on", "ended", "withdrawn"
AID_SPELL = "Aid"
AID_MOST = 3  # (up to 3 creatures)
AID_HOURS = timedelta(hours=8)
TOLD = timedelta(hours=2)  # (an Aid that ended is said on its player's pages for this long)
KIND = "aid_ends"  # (the job that ends Aid at its 8 hours: app/jobs.py)
QUEUE = "play"


def aid_amount(level: int) -> int:
    """What Aid adds at a slot level: 5, and 5 more for each level above 2nd."""
    return 5 * max(1, int(level or 2) - 1)


def _now() -> datetime:
    return datetime.now(UTC)


def _time(at: datetime | None) -> str:
    """"11:40 PM" at the table."""
    return at.astimezone(config.TABLE_TIME).strftime("%-I:%M %p") if at else ""


def _live(g: Gift) -> bool:
    """Still in its time (an Aid past its 8 hours is over, whether or not its job has run yet)."""
    return g.until is None or g.until > _now()


# ------------------------------------------------------------------ what's on now


def _aids(db: Session, campaign_id: int) -> dict[int, list[Gift]]:
    """{character id: the Aids on it} in a campaign, read once a request however many Hit Points tiles a page shows
    (Party: one read for the table, tests/test_page_speed.py); forgotten whenever a gift moves (`_forget`)."""
    seen = db.info.setdefault(KIND, {})
    if campaign_id not in seen:
        seen[campaign_id] = {}
        for g in db.scalars(select(Gift).where(Gift.campaign_id == campaign_id, Gift.kind == AID, Gift.state == ON).order_by(Gift.id)):
            seen[campaign_id].setdefault(g.character_id, []).append(g)
    return seen[campaign_id]


def _forget(db: Session) -> None:
    db.info.pop(KIND, None)


def aid_on(db: Session, ch: Character) -> list[Gift]:
    """The Aids on this character now, oldest first."""
    return [g for g in _aids(db, ch.campaign_id).get(ch.id, []) if g.state == ON and _live(g)]


def aid_now(ch: Character | None) -> dict | None:
    """What Aid adds to this character now, for its Hit Points tile and panel: {"amount", "each": [{"id", "amount",
    "from", "until"}]}, or None (templates: `aid_now(c)`, on every page that shows Hit Points)."""
    db = object_session(ch) if isinstance(ch, Character) and ch.id else None
    on = aid_on(db, ch) if db is not None else []
    if not on:
        return None
    by_hand = bool(((ch.snapshot.raw if ch.snapshot else None) or {}).get("overrideHitPoints"))  # (Aid doesn't raise that one: issue 357)
    each = [{"id": g.id, "by_hand": by_hand, "amount": int(g.data.get("amount") or 0), "from": g.from_name, "until": _time(g.until)} for g in on]
    return {"amount": 0 if by_hand else sum(a["amount"] for a in each), "each": each}


def under_aid(db: Session, ids: list[int]) -> set[int]:
    """Which of these characters are under Aid now or have one waiting (the Cast window says so: it doesn't add up)."""
    if not ids:
        return set()
    rows = db.scalars(select(Gift).where(Gift.character_id.in_(ids), Gift.kind == AID, Gift.state.in_((WAITING, ON))))
    return {g.character_id for g in rows if _live(g)}


def targets(db: Session, user: dict, caster: Character) -> list[dict]:
    """Aid's For: the party askdnd reaches (as a feature for one creature, app/feature_use.py), the caster first, each
    with its Hit Points, whether its player takes it (`own`), whether it's under Aid already and whether its sheet can be
    reached now."""
    from app.feature_use import _whom

    whom = _whom(db, user, caster)
    under = under_aid(db, [w["id"] for w in whom])
    reach = {c.id: ddb_bridge.reachable(c) for c in db.scalars(select(Character).where(Character.id.in_([w["id"] for w in whom])))} if whom else {}
    out = []
    for w in whom:
        own = picks.can_edit(db, user, db.get(Character, w["id"]))
        out.append({**w, "own": own, "under": w["id"] in under, "reachable": reach.get(w["id"], False)})
    picked = 0
    for w in out:  # (ready ticked as the window opens: the caster first, then whoever isn't under Aid yet, up to 3)
        w["on"] = picked < AID_MOST and not w["under"]
        picked += w["on"]
    return out


# ------------------------------------------------------------------ making it on the sheet


def _description(text: str) -> str:
    """An item's words as D&D Beyond shows a custom item's description (HTML): a paragraph each."""
    paras = [p.strip() for p in (text or "").split("\n\n") if p.strip()]
    return "".join(f"<p>{escape(p).replace(chr(10), '<br>')}</p>" for p in paras)


CHANGED = "its maximum was changed on D&D Beyond since, so check it there"


def _on_its_way(g: Gift, said: str) -> str:
    """What was done, and that it's on its way when something is (an Aid with nothing to take off sends nothing)."""
    return said if g.kind == AID and (g.data or {}).get("sent") is False else f"{said}, on its way to D&D Beyond"


def _floor(db: Session, g: Gift, ch: Character, bonus: int) -> int:
    """The maximum's bonus with no Aid at all, which this Aid's end never goes below: their own +10 included, so an Aid
    cleared by hand never has its end take from it (issue 442). Counted as their own only when no other Aid can be in it:
    - another Aid on the sheet, one past its 8 hours whose job hasn't run yet too: the bonus that one started from, never
      its amount taken off (it may have been cleared by hand since), and never more than there is now;
    - an Aid's end D&D Beyond hasn't made (refused, Try again still to press): nothing above 0 is surely theirs. One on
      its way is already counted in `bonus` (End Aid undone at once: issue 452)."""
    others = [int(o.data.get("floor") or 0) for o in _aids(db, ch.campaign_id).get(ch.id, []) if o.state == ON and o.id != g.id]
    unmade = db.scalar(select(BridgeIntent.id).where(BridgeIntent.character_id == ch.id, BridgeIntent.kind == "use",
                                                     BridgeIntent.data["field"].astext == "hpbonus", BridgeIntent.data["aid"].astext.is_not(None),
                                                     BridgeIntent.state == "not_yet").limit(1))
    return min([bonus, *others, *([0] if unmade else [])])


def _put_on(db: Session, g: Gift, ch: Character) -> str:
    """What the gift does on the sheet, on its way to D&D Beyond: Aid's amount added to the maximum's bonus, an item
    added as a custom item."""
    if g.kind == AID:
        n = int(g.data.get("amount") or 0)
        now, healed = _sheet_now(db, ch), int((g.data or {}).get("healed") or 0)
        floor = _floor(db, g, ch, now["bonus"] or 0)
        g.data = {k: v for k, v in g.data.items() if k not in ("healed", "off")} | {"sent": True, "floor": floor}
        if g.data.get("gone"):  # (its end found Aid's part already off, by hand: undoing that end adds nothing)
            g.data = {k: v for k, v in g.data.items() if k != "gone"} | {"sent": False}
            return f"Aid on {ch.name} again"
        again = {"again": g.id} if g.state == ENDED else {}  # (an end undone: nothing of it goes if that end finds nothing to take off, `found_off`)
        g.data = {**g.data, "raise": ddb_bridge.add(db, ch, "use", {"field": "hpbonus", "delta": n, **again}, f"{ch.name}: Aid, Hit Point maximum +{n}")}
        if healed:  # (an end undone: what its end kept off current Hit Points, back)
            ddb_bridge.add(db, ch, "hp", {"amount": -healed, "undo": True, **again, "ended": int(g.data.get("ends") or 0)}, f"{ch.name}: Aid back on")
        if now["by_hand"]:
            return f"Aid on {ch.name}: its maximum is set by hand on D&D Beyond, so Aid doesn't raise it"
        return f"Aid on {ch.name}: maximum and current Hit Points +{n}"
    name = g.data.get("name") or ""
    ddb_bridge.add(db, ch, "set", {"field": f"customitem:{name}", "value": True, "extra": {"description": _description(g.data.get("text") or "")}},
                   f"{ch.name}: {name} added (from {g.from_name or 'the DM'})")
    return f"{name} onto {ch.name}'s D&D Beyond sheet"


def _sheet_now(db: Session, ch: Character) -> dict:
    """The sheet's maximum bonus and damage taken with the changes on their way made, and whether its maximum is set by
    hand (then D&D Beyond's bonus doesn't move it: issue 357)."""
    n, vals = ddb_bridge.coming(db, ch)
    if not n:
        return {"bonus": None, "removed": 0, "most": None, "by_hand": False}  # (no copy of the sheet: the bridge decides when it's sent)
    return {"bonus": int(vals.get("hpbonus", ddb_bridge._value(n, "hpbonus")) or 0),
            "removed": max(0, int(vals.get("hp", {}).get("removedHitPoints", n["removed"]) or 0)),
            "most": ddb_bridge._most(n, vals), "by_hand": bool(n["raw"].get("overrideHitPoints"))}


def _unsettled(db: Session, ch: Character, put: BridgeIntent | None) -> bool:
    """Whether the maximum's bonus can't be judged yet: this Aid's raise is still on its way, or another change to it is
    tried again with the sheet not read since. An older Aid's end counted there looked like Aid lowered by hand, and the
    newer one was never taken off (issue 503). The end goes then, and takes nothing where there's nothing (its `floor`)."""
    if put is not None and put.state != "live":
        return True
    return any(ddb_bridge._unsure(it) or it.data.get("stood") for it in db.scalars(select(BridgeIntent).where(
        BridgeIntent.character_id == ch.id, BridgeIntent.kind == "use", BridgeIntent.data["field"].astext == "hpbonus", BridgeIntent.state.in_(ddb_bridge.OPEN))))


def _take_off(db: Session, g: Gift, ch: Character, why: str = "", undo: bool = False) -> str:
    """Exactly what the gift put on, taken off again (it waits for the sheet when it's closed); `undo`, as if it was
    never on."""
    if g.kind == AID:
        n = int(g.data.get("amount") or 0)
        # (D&D Beyond keeps damage taken, so a lower maximum alone is damage: an end keeps current Hit Points where they
        # fit under the new maximum, by cutting the damage taken by up to Aid's amount: the review of #641. An Undo, of the
        # cast or of taking it, keeps nothing: it's as if Aid was never there, so it can't heal: issue 352.)
        # What there is to take off is decided here, once, and the maximum and the Hit Points then go and settle apart: a
        # sheet takes one batch at a time in order, so an end never overtakes a raise still on its way.
        said = f"Aid on {ch.name} ended{f' ({why})' if why else ''}"
        now, floor = _sheet_now(db, ch), int(g.data.get("floor") or 0)
        put = db.get(BridgeIntent, g.data["raise"], populate_existing=True) if g.data.get("raise") else None
        late = put is not None and ddb_bridge._unsure(put)  # (it goes, or is found made, once its sheet is open again)
        g.data = {k: v for k, v in g.data.items() if k not in ("healed", "raise", "gone")} | {"off": False, "sent": False}
        if put is not None and put.state in ("not_yet", "dismissed") and not late:  # (D&D Beyond refused it, or it was undone: never on)
            put.state = "dismissed"
            return said
        if not late and now["bonus"] is not None and now["bonus"] - n < floor and not _unsettled(db, ch, put):  # (lowered by hand on D&D Beyond meanwhile: issue 353)
            g.data = {**g.data, "gone": True}  # (or something else lowered it, a life drain: askdnd can't tell which, so it says so)
            return f"{said}: {CHANGED}"
        g.data = {**g.data, "ends": int(g.data.get("ends") or 0) + 1}
        mine = {"aid": g.id, "end": g.data["ends"], **({"raise": put.id} if put is not None and put.state != "live" else {})}  # (dropped with a raise refused later: `_due`)
        healed = 0 if undo or late or now["by_hand"] else min(n, now["removed"])
        if healed:
            ddb_bridge.add(db, ch, "hp", {"amount": healed, **mine}, f"{ch.name}: Aid ended, current Hit Points kept")
        ddb_bridge.add(db, ch, "use", {"field": "hpbonus", "delta": -n, "floor": floor, **mine},
                       f"{ch.name}: Aid ended{f' ({why})' if why else ''}, Hit Point maximum −{n}")
        if undo and not now["by_hand"] and now["most"] is not None and now["removed"] > now["most"] - n:
            ddb_bridge.add(db, ch, "hp", {"amount": 0, "fit": True}, f"{ch.name}: at 0 Hit Points, without Aid")
        g.data = {**g.data, "healed": healed, "off": not now["by_hand"], "sent": True}
        return said if now["by_hand"] else f"{said}: its maximum is back down {n}"
    name = g.data.get("name") or ""
    ddb_bridge.add(db, ch, "set", {"field": f"customitem:{name}", "value": False}, f"{ch.name}: {name} taken back")
    return f"{name} taken back from {ch.name}"


def found_off(db: Session, gift_id: int, end: int | None = None) -> None:
    """An Aid's end that changed nothing on D&D Beyond (`ddb_bridge._went`): its part was cleared there before, where
    askdnd hadn't seen it yet, so nothing was healed either (issue 444: Undo then added 5 damage never healed). Its Undo
    adds nothing; one pressed already is dropped, before any of it goes, whatever was pressed after it (an end after that
    Undo goes with it: `ddb_bridge._due`). `end`: which of its ends (`ddb_bridge._ending`)."""
    g = _locked(db, gift_id)
    if g is None:
        return
    # (what hasn't gone, or was given up or stopped with it)
    open_ = db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == g.character_id, BridgeIntent.state.in_(("waiting", "not_yet")))).all()
    again = [it for it in open_ if it.data.get("again") == g.id]
    heals = [it for it in open_ if it.kind == "hp" and ddb_bridge._ending(it.data) == (g.id, end)]  # (the end's own: with nothing taken off, nothing to heal)
    for it in again + heals:
        it.state = "dismissed"
    if g.state == ENDED:
        g.data = {**g.data, "healed": 0, "gone": True, "off": False}
    elif again and g.state == ON:
        g.data = {k: v for k, v in g.data.items() if k != "raise"} | {"sent": False}
    realtime.announce(db, g.campaign_id, "gifts")


def _moved(db: Session, g: Gift, state: str, why: str = "") -> None:
    _forget(db)
    g.state = state
    if state in (ENDED, WITHDRAWN):
        g.ended_at = _now()
        g.data = {**(g.data or {}), "why": why}
    elif state == WAITING:
        g.ended_at = None
        g.data = {k: v for k, v in (g.data or {}).items() if k not in ("why", "gone")}
    realtime.announce(db, g.campaign_id, "gifts")  # (the cards on every open page look again)


def take(db: Session, g: Gift, ch: Character) -> str:
    """A waiting gift taken onto the sheet (or, undone, an ended one put back)."""
    ddb_bridge.reach(ch)
    said = _put_on(db, g, ch)
    _moved(db, g, ON)
    return said


def not_healed(db: Session, gift_id: int, end: int | None) -> None:
    """An Aid's end let go with the raise D&D Beyond refused (`ddb_bridge._due`): it kept no Hit Points, so its Undo has no
    damage to put back, pressed already or still to come (issue 492: 5 damage nobody took)."""
    g = _locked(db, gift_id)
    if g is None:
        return
    for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == g.character_id, BridgeIntent.kind == "hp",
                                                    BridgeIntent.state.in_(("waiting", "not_yet")))):
        if it.data.get("again") == g.id and it.data.get("ended") == end:
            it.state = "dismissed"
    if g.data.get("healed") and int(g.data.get("ends") or 0) == end:
        g.data = {**g.data, "healed": 0}


def end(db: Session, g: Gift, why: str = "", state: str = ENDED) -> str:
    """A gift over: what it put on the sheet taken off (if it was on), and it's `state` (ended, withdrawn, or back to
    waiting for an Undo of taking it)."""
    ch = g.character
    said = _take_off(db, g, ch, why, undo=state in (WAITING, WITHDRAWN)) if g.state == ON else ""
    _moved(db, g, state, why)
    return said


def give_aid(db: Session, user: dict, caster: Character, level: int, ids: list[int]) -> tuple[list[int], list[str]]:
    """Aid cast on these characters (ids from the caster's party): the caster's own character takes it now, another
    player's waits for them. ([the gifts made], [what to say])."""
    party = {w["id"]: w for w in targets(db, user, caster)}
    chosen = list(dict.fromkeys(i for i in ids if i in party))[:AID_MOST]
    n, until, made, said = aid_amount(level), _now() + AID_HOURS, [], []
    for cid in chosen:
        ch = db.get(Character, cid)
        g = Gift(campaign_id=caster.campaign_id, character_id=ch.id, kind=AID, state=WAITING, from_character_id=caster.id,
                 from_name=caster.name, data={"amount": n, "level": level, "spell": AID_SPELL}, until=until)
        db.add(g)
        db.flush()
        if picks.can_edit(db, user, ch) and ddb_bridge.reachable(ch):  # (theirs, and its sheet open: now)
            take(db, g, ch)
            by_hand = ((ch.snapshot.raw if ch.snapshot else None) or {}).get("overrideHitPoints")
            said.append(f"{ch.name} (set by hand on D&D Beyond, so not raised)" if by_hand else ch.name)
        elif picks.can_edit(db, user, ch):
            said.append(f"{ch.name} (apply it once its sheet is open)")
        else:
            said.append(f"{ch.name} (their player applies it)")
        jobs.enqueue(db, KIND, {"gift": g.id}, f"{KIND}:{g.id}", campaign_id=caster.campaign_id,
                     label=f"Aid on {ch.name} ends", by=caster.name, run_at=until)
        made.append(g.id)
        realtime.announce(db, caster.campaign_id, "gifts")
    return made, said


def items_given(db: Session, campaign_id: int, key: str) -> dict[int, Gift]:
    """{character id: its gift} for a homebrew item waiting for a character's player or on their sheet now."""
    rows = db.scalars(select(Gift).where(Gift.campaign_id == campaign_id, Gift.kind == ITEM, Gift.state.in_((WAITING, ON))).order_by(Gift.id))
    return {g.character_id: g for g in rows if (g.data or {}).get("key") == key}


def give_item(db: Session, ch: Character, key: str, name: str, text: str, says: str) -> Gift:
    """A homebrew item given from DM Tools: it waits for the character's player to take it onto their sheet."""
    g = Gift(campaign_id=ch.campaign_id, character_id=ch.id, kind=ITEM, state=WAITING, from_name="the DM",
             data={"key": key, "name": name, "text": text, "says": says})
    db.add(g)
    realtime.announce(db, ch.campaign_id, "gifts")
    return g


def take_back(db: Session, g: Gift) -> str:
    """The DM takes a given item back: off the sheet if it was taken (its sheet must be reachable), or no longer waiting."""
    if g.state == ON:
        ddb_bridge.reach(g.character)
        return end(db, g, "taken back")
    end(db, g, "withdrawn", WITHDRAWN)
    return f"{g.data.get('name')} no longer waits for {g.character.name}"


def withdraw(db: Session, ids: list[int], caster: Character, user: dict | None = None) -> list[str]:
    """A cast undone: each Aid it gave no longer waiting, and taken back off a sheet this person plays. One another
    player already applied stays on: only its own player changes their sheet (they end it with End Aid)."""
    said = []
    for ch in db.scalars(select(Character).where(Character.id.in_(select(Gift.character_id).where(Gift.id.in_(ids)))).order_by(Character.id)).all():
        if picks.can_edit(db, user, ch):  # (only a sheet this may change: two casters undoing at once never wait on each other)
            ddb_bridge._lock(db, ch.id)  # (the character, then its gift: `_locked`)
    for g in db.scalars(select(Gift).where(Gift.id.in_(ids), Gift.from_character_id == caster.id, Gift.kind == AID,
                                           Gift.state.in_((WAITING, ON))).with_for_update().execution_options(populate_existing=True)):
        if g.state == ON and not picks.can_edit(db, user, g.character):
            said.append(f"Aid on {g.character.name} stays: their player applied it, and ends it with End Aid")
            continue
        said.append(end(db, g, "undone", WITHDRAWN) or f"Aid for {g.character.name} withdrawn")
    return said


def _locked(db: Session, gift_id: int) -> Gift | None:
    """A gift read afresh and locked until this transaction ends (the review of #641: two at once never both move it).
    Its character first, as the bridge holds it when it settles an Aid's end (`found_off`, `not_healed`): taken the other
    way round, an Undo pressed as the sheet asked for its changes could stop both."""
    if cid := db.scalar(select(Gift.character_id).where(Gift.id == gift_id)):
        ddb_bridge._lock(db, cid)
    return db.get(Gift, gift_id, with_for_update=True, populate_existing=True)


def _ends(db: Session, payload: dict) -> dict:
    """The job at Aid's 8 hours: taken off, with a corner card on its player's pages (`notices`); one never applied just
    stops waiting (nothing to say: its maximum never went up)."""
    g = _locked(db, int(payload.get("gift") or 0))
    if g is None or g.state not in (WAITING, ON):
        return {"skipped": "already over"}
    if g.until and g.until > _now() + timedelta(seconds=5):  # (run early, the clocks apart: tried again, never left on)
        raise jobs.Expected(f"Aid on {g.character.name} isn't over until {_time(g.until)}")
    if g.state == WAITING:
        end(db, g, "8 hours", WITHDRAWN)
        return {"said": "it was never taken"}
    said = end(db, g, "8 hours")  # (a sheet that's closed: made by itself once it's open again, ddb_bridge._catch_up)
    return {"said": said or "it was never taken"}


jobs.register(jobs.Kind(KIND, QUEUE, _ends, max_attempts=6, timeout=timedelta(seconds=30), backoff=(10, 60, 300), keep_done=timedelta(days=1)))


def long_rest(db: Session, ch: Character) -> str:
    """A Long Rest ends each Aid on the character (8 hours pass), and one still waiting for its player stops waiting. What
    to say ("" when none was on)."""
    ended = []
    ddb_bridge._lock(db, ch.id)  # (the character, then its gifts, as a batch's read-back does: the rest's own changes take it too)
    for g in db.scalars(select(Gift).where(Gift.character_id == ch.id, Gift.kind == AID, Gift.state.in_((WAITING, ON)))
                        .order_by(Gift.id).with_for_update().execution_options(populate_existing=True)):
        on = g.state == ON
        end(db, g, "a Long Rest", ENDED if on else WITHDRAWN)
        ended += [g] if on else []
    return ("Aid ended" + (f": {CHANGED}" if any(g.data.get("gone") for g in ended) else "")) if ended else ""


# ------------------------------------------------------------------ the cards, and Needs you


def waiting(db: Session, user: dict | None, campaign_id: int) -> list[dict]:
    """The gifts waiting for this person, as corner cards: for characters they play only (the DM's are under Needs you)."""
    if not user:
        return []
    out = []
    for g in db.scalars(select(Gift).where(Gift.campaign_id == campaign_id, Gift.state == WAITING).order_by(Gift.id)):
        ch = g.character
        if not _live(g) or not picks.can_edit(db, user, ch):
            continue
        out.append(card(g, ch))
    return out


def card(g: Gift, ch: Character) -> dict:
    """One gift as its card says it (and Needs you)."""
    reach = ddb_bridge.reachable(ch)
    url = f"/characters/{ch.id}/gifts/{g.id}/take"
    if g.kind == AID:
        n = int(g.data.get("amount") or 0)
        by_hand = bool(((ch.snapshot.raw if ch.snapshot else None) or {}).get("overrideHitPoints"))
        out = {"title": f"{g.from_name or 'Someone'} casts Aid on {ch.name}", "sub": "This sheet's maximum is set by hand on D&D Beyond, so Aid doesn't raise it" if by_hand else f"+{n} maximum and current Hit Points until {_time(g.until)}",
               "go": "Apply" if by_hand else f"Apply +{n}"}
        what = "apply it"
    else:
        out = {"title": f"From {g.from_name or 'the DM'} for {ch.name}: {g.data.get('name')}", "sub": (g.data.get("says") or "") + " · onto the D&D Beyond sheet",
               "go": "Take it"}
        what = "take it"
    return {"id": g.id, "for": ch.id, "name": ch.name, "kind": g.kind, "url": url, **out,
            "says": "" if reach else f"{ch.name}'s D&D Beyond sheet can't be reached: open it in Chrome with the askdnd bridge to {what}."}


def notices(db: Session, user: dict | None, campaign_id: int) -> list[dict]:
    """An Aid that ended by itself lately, said once on its player's pages: {"id", "text"}."""
    if not user:
        return []
    since = _now() - TOLD
    out = []
    for g in db.scalars(select(Gift).where(Gift.campaign_id == campaign_id, Gift.kind == AID, Gift.state == ENDED, Gift.ended_at >= since)
                        .order_by(Gift.id)):
        if (g.data or {}).get("why") == "8 hours" and picks.can_edit(db, user, g.character):
            out.append({"id": g.id, "text": f"Aid on {g.character.name} ended (8 hours)" + (f": {CHANGED}" if g.data.get("gone") else "" if g.data.get("off") is False else f": its maximum Hit Points are back down {g.data.get('amount')}")})
    return out


def open_for_dm(db: Session, campaign_id: int) -> list[tuple[Gift, Character]]:
    """Every gift in the campaign still waiting for its player (Needs you)."""
    rows = db.scalars(select(Gift).where(Gift.campaign_id == campaign_id, Gift.state == WAITING).order_by(Gift.id))
    return [(g, g.character) for g in rows if _live(g)]


# ------------------------------------------------------------------ the routes


def _guard(db: Session, request: Request, character_id: int, gift_id: int) -> tuple[Gift, Character, dict]:
    """The character's player, or its campaign's DM (and admins), as for healing given to someone. The gift is locked
    until the answer commits: two pressing at once (its player's Apply, the DM's for them) never add it twice."""
    from app.hit_points import can_apply

    user, ch = current_user(request), db.get(Character, character_id)
    g = _locked(db, gift_id)
    if not user or ch is None or g is None or g.character_id != ch.id or not can_apply(db, user, ch) or not ddb_bridge.on_for(db, ch):
        raise HTTPException(404)
    return g, ch, user


def _answer(request: Request, ch: Character, text: str, undo: dict | None = None, back: str = ""):
    """JSON for a card or a window; a form posted from Needs you goes back there with its corner card."""
    if back == "manage":
        request.session["toast"] = web.notice(text)
        return RedirectResponse(web.base() + "/manage", status_code=303)
    out = {"text": text, "deliver": web.deliver_now(ch)}
    if undo:
        undo["sig"] = web.seal(undo, f"gift-undo:{ch.id}")
        out |= {"undo": undo, "undoUrl": f"/characters/{ch.id}/gifts/{undo['gift']}/undo"}
    return JSONResponse(out, headers={"HX-Trigger": web.changed(ch)})


@router.post("/characters/{character_id:int}/gifts/{gift_id:int}/take")
def take_route(request: Request, character_id: int, gift_id: int, back: str = Form(""), db: Session = Depends(get_db)):
    """Take a gift onto the sheet (Apply on Aid's card, Take it on an item's): its player, or the DM for them."""
    g, ch, _ = _guard(db, request, character_id, gift_id)
    if g.state != WAITING or not _live(g):
        raise HTTPException(409, "That's no longer waiting: it was taken, or it's over.")
    said = take(db, g, ch)
    db.commit()
    return _answer(request, ch, _on_its_way(g, said), {"gift": str(g.id), "to": WAITING}, back)


@router.post("/characters/{character_id:int}/gifts/{gift_id:int}/end")
def end_route(request: Request, character_id: int, gift_id: int, db: Session = Depends(get_db)):
    """End Aid by hand (Hit Points' panel): what it added taken off, with Undo."""
    g, ch, _ = _guard(db, request, character_id, gift_id)
    if g.kind != AID or g.state != ON:
        raise HTTPException(409, "That Aid has already ended.")
    ddb_bridge.reach(ch)
    said = end(db, g, "ended by hand")
    db.commit()
    return _answer(request, ch, _on_its_way(g, said), {"gift": str(g.id), "to": ON})


@router.post("/characters/{character_id:int}/gifts/{gift_id:int}/undo")
def undo_route(request: Request, character_id: int, gift_id: int, to: str = Form(...), sig: str = Form(""), db: Session = Depends(get_db)):
    """A corner card's Undo: taking it undone (back to waiting, taken off again), or ending it undone (on again, while
    its 8 hours last). Only what askdnd answered (`sig`)."""
    g, ch, _ = _guard(db, request, character_id, gift_id)
    if not web.sealed({"gift": str(gift_id), "to": to}, f"gift-undo:{ch.id}", sig):
        raise HTTPException(409, "That Undo isn't one askdnd gave.")
    ddb_bridge.reach(ch)
    if to == WAITING and g.state == ON:
        end(db, g, state=WAITING)
        said = f"{'Aid' if g.kind == AID else g.data.get('name')} for {ch.name} undone: it waits again"
    elif to == ON and g.state == ENDED and _live(g) and (g.data or {}).get("why") == "ended by hand":  # (not one a Long Rest ended since)
        said = take(db, g, ch)
    else:
        raise HTTPException(409, "That has changed since: nothing to undo.")
    db.commit()
    return _answer(request, ch, _on_its_way(g, said))
