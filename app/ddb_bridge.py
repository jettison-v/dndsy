"""The D&D Beyond bridge, a proof (Brett, 2026-10-27; docs/mockups/ddb-overlay.html, docs/plans/2026-10-27-data-strategy.md).

askdnd's browser extension (extension/askdnd-bridge/) runs in a person's own signed-in D&D Beyond tab. It tells askdnd
the moment the sheet saves, and makes askdnd's changes there, as that person, with the requests the sheet itself sends.
It works like middleware between askdnd and D&D Beyond, and repairs itself:

1. **What you did, not numbers.** askdnd keeps intents ("drank a Potion of Healing, rolled 7"). The D&D Beyond totals
   are worked out from a fresh read of D&D Beyond when they're sent, so a sheet that changed meanwhile is built on, not
   written over.
2. **One outbox per character, end state only.** Everything waiting for a character goes as one batch of final totals
   (the newest absolute value is the only one that matters), one batch at a time per character.
3. **Delivered on its own.** Whenever the extension has the character's sheet open it collects the outbox: when the
   sheet opens, after every save, and every 30 seconds. A batch that fails is tried again later, by itself.
4. **Read back, field by field.** D&D Beyond can drop a write and still answer OK (DDB Importer, src/updater/
   syncQueue.ts), so a change counts only once askdnd reads it back. A field still at its old value is sent again, up to
   MAX_ATTEMPTS times. Just before writing, the extension reads the sheet itself: a field already at its new value is
   skipped (no double drink), and if D&D Beyond changed in the moment since askdnd read it, the batch is worked out
   again from the new numbers. **Reads come from the sheet itself** where it's open (extension 0.9.9; Brett, Nov 3): the
   extension reads it signed in, as the sheet does, after the sheet saves, right after writing (the read-back) and on
   the regular pull, and askdnd keeps that read (`fresh_read`). D&D Beyond's public copy, read otherwise, can trail a
   save by minutes. A read-back that doesn't show the change yet is read again a few times: D&D Beyond's servers can
   disagree for a few seconds, the signed-in read too, and its `dateModified` goes back and forth, so it's never used to
   choose between copies (Nov 3). A field askdnd just wrote that D&D Beyond holds at anything else was changed there after.
5. **Never a guess.** A field D&D Beyond holds at a value askdnd can't explain after writing to it isn't written over:
   the change stops as "not on D&D Beyond yet", with the end state to make by hand.
6. **Awake whenever someone is using it, with no switch** (Brett, 2026-10-27: always active when it needs to be,
   without wasting D&D Beyond's resources). Anyone opening or using an askdnd page or a D&D Beyond sheet wakes it for
   the idle timer (30 minutes); a save on a D&D Beyond sheet is always read and recorded, awake or not; an askdnd
   character page re-reads that character when askdnd's copy is older than live.AUTO_MIN_AGE. A running fight keeps it
   awake however quiet the table is.
   Asleep, only the extension's background pull and the hourly check stop. **A change from askdnd only while its sheet
   can be reached** (decided 2026-10-28; `reachable`: its extension heard the sheet in the last live.REACH): otherwise
   it's refused, saying how, and nothing is queued. A change still waiting keeps it awake until its sheet has gone
   quiet for the wait timer (3 minutes); then it's listed to make by hand (`_give_up`), and made by itself on the
   sheet's next read if D&D Beyond still holds what it did, or ticked off if it was made there by hand (`_catch_up`). Admins set the timers on
   Manage › askdnd › D&D Beyond bridge (TIMERS); the state is in tool_settings (bridge_awake).
7. **Health.** The extension reports in every minute; askdnd reads the test character every hour (no sign-in needed);
   a round trip on the test character (1 hit point and a Candle out and back) runs from the status pill before a game,
   and Check everything (Manage › askdnd › D&D Beyond bridge) runs every kind of change out and back; every page's
   menu bar shows how it stands.
8. **Everything a player changes in play** (ddb_fields: what each field is, where D&D Beyond keeps it, the request
   that writes it): hit points, death saves, Heroic Inspiration, conditions, Exhaustion, Hit Dice (as a Short Rest),
   spell and Pact Magic slots, limited uses, an item's count, equipped, attuned, charges, container,
   coins, adding and removing an item. A roll made on the sheet is only heard, into Table rolls ("on D&D Beyond").
   After a change, every open copy of the sheet shows D&D Beyond's numbers in place (ddb-page.js `show`).
9. **The DM as a backup** (the VTT piece "dm_backup"; DM Backup Option A, Brett 2026-11-02, docs/mockups/dm-backup/).
   A D&D Beyond campaign's DM can change its players' sheets (tested on the real D&D Beyond, 2026-11-01 and 11-02, from
   the campaign page and the VTT with the sheet closed). So when a character's own sheet is closed, a browser of its
   campaign's DM with any D&D Beyond page open makes its changes on its own (`carried`: the extension says so through
   `/bridge/carry` every few seconds). The player's own open sheet always goes first, the same one batch at a time per
   character keeps two browsers from doubling a change, askdnd's log says which were made through the DM (D&D Beyond
   doesn't say who), and the Live pill keeps asking the player to open their sheet: only it sends rolls to the Game Log.

States for a change: waiting (and sending), live (D&D Beyond has it), not_yet (can't be made; the end state is listed
to make by hand), plus seen in the log (changed on D&D Beyond itself). The outbox, the batches, the log and the
extension's key are in the database (BridgeIntent, BridgeBatch, BridgeLog, BridgeKey), so a restart, a crash or a
second copy of the app loses and doubles nothing; each character's row is locked while its batch is built or settled,
so two copies never build two batches for one character. Only the extension's heartbeat is kept in memory (it comes
back within 30 seconds). Local only: on where DDB_BRIDGE=1, never in production.

The extension makes only the requests it knows (ddb_fields.WRITES), so a page can't ask it to change anything else; it calls
askdnd with a key from an askdnd page you're signed in to (`/bridge/connect`), since to Chrome it's a third party and a
browser blocking third-party cookies sends it no cookie.
"""

import copy
import hashlib
import json
import math
import secrets
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import and_, event, func, inspect, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from app import access, config, ddb, ddb_fields, ddb_sheet, live, picks, realtime, states, table_rolls, timing, web
from app import characters as chars
from app import conditions as cond
from app.auth import current_user, is_admin, is_dm
from app.db import get_db
from app.models import BridgeBatch, BridgeIntent, BridgeKey, BridgeLog, Campaign, Character, CharacterSnapshot, TableRoll, ToolSetting
from app.templating import templates

router = APIRouter()

HEALING = {"Potion of Healing": "2d4+2", "Potion of Greater Healing": "4d4+4", "Potion of Superior Healing": "8d4+8",
           "Potion of Supreme Healing": "10d4+20"}  # SRD 5.2.1
TEST_DDB_ID = config.BRIDGE_TEST_DDB_ID  # the test character on D&D Beyond (not in the table's campaign): docs/testing-setup.md
TEST_ITEM = "Candle"  # the round trip takes one and puts it back
MAX_ATTEMPTS = 3
RETRY_SECONDS = (0, 5, 20)  # how long a batch that didn't land waits before it's sent again
SENDING_SECONDS = 30  # a batch the extension took but never answered for is offered again
# A batch may build on askdnd's copy of the sheet this recent instead of reading it first (Brett, 2026-10-29: a second
# faster): the extension checks every number it writes against D&D Beyond right before writing and writes nothing if
# one changed (askdnd works it out again), so an older copy only costs a retry. What that check doesn't cover is read
# fresh first: a hit down to 0 (worked out from maximum hit points) and a change the copy says can't be made.
COPY_SECONDS = 60
EXTENSION_FRESH_SECONDS = 90  # the extension reports every 30 seconds
READ_CHECK_SECONDS = 3600
OPEN = ("waiting", "sending", "not_yet")
AWAKE_KEY = "bridge_awake"
TIMERS_KEY = "bridge_timers"  # admins change these on Manage › askdnd › D&D Beyond bridge; askdnd's own below
# (key, label, what it's for, unit in seconds, unit's name, default, lowest, highest)
TIMERS = (
    ("idle", "Stays awake after anyone was here", "After someone last opened or used askdnd or a D&D Beyond sheet.", 60, "minutes", 30, 5, 240),
    ("wait", "A waiting change gives up after", "Its D&D Beyond sheet not heard by the extension for this long (closed, or the extension stopped); then it's listed to make by hand.", 60, "minutes", 3, 1, 30),
)
_health = {"extension_at": 0.0, "sheets": [], "heard_at": 0.0, "read_check": None, "round_trip": None}  # a heartbeat, in memory


def _allowed():
    if not config.DDB_BRIDGE:  # (only where DDB_BRIDGE=1: app/config.py)
        raise HTTPException(404)


def plays(db: Session, character: Character | None) -> bool:
    """Whether the bridge's live state works here (the VTT piece "live_state": casting, resources, rests)."""
    from app import vtt
    from app.models import Campaign

    return on_for(db, character) and vtt.on(db.get(Campaign, character.campaign_id), "live_state")


def on_for(db: Session, character: Character | None) -> bool:
    """Whether the bridge works on this character: it may run here, its campaign has it switched on (the VTT piece
    "ddb_bridge": Sync with D&D Beyond, app/vtt.py), and it's a character of its own. Never a test copy: a copy shares a
    real character's D&D Beyond sheet, so a change to it would land on the real one."""
    from app import vtt
    from app.models import Campaign

    if not config.DDB_BRIDGE or character is None or character.copy_of_id is not None or not character.campaign_id:
        return False
    return vtt.on(db.get(Campaign, character.campaign_id), "ddb_bridge")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _lock(db: Session, character_id: int) -> None:
    """Hold this character's row until the transaction ends: one copy of the app at a time builds or settles its batch.
    FOR NO KEY UPDATE, never FOR UPDATE (Sentry ASKDND-V2-5, 2026-10-29): a request saving a bridge change holds the
    light hold its new row's character link takes; FOR UPDATE waited on it while that request waited on this one's own
    update of the row (sheet heard), and the two deadlocked. This still keeps out every other writer of the row."""
    with timing.step("waiting for the character's lock"):  # (a slow request says where its time went: app/timing.py)
        db.execute(select(Character.id).where(Character.id == character_id).with_for_update(key_share=True))


def _log(db: Session, character_id: int, text: str, state: str) -> None:
    db.add(BridgeLog(character_id=character_id, text=text[:400], state=state))


# ------------------------------------------------------------------ awake only while playing


def _wake_row(db: Session) -> tuple[ToolSetting, dict]:
    """The awake row (None until it's first marked) and what it holds. Only read: reading never adds it, as two
    requests on a fresh database each adding it made the second fail (Nov 13); `_mark_row` makes it."""
    row = db.get(ToolSetting, AWAKE_KEY)
    try:
        value = json.loads(row.value or "{}") if row else {}
    except ValueError:
        value = {}
    return row, value


def _mark_row(db: Session) -> None:
    """The awake row made if it isn't there yet, in a way two requests can't both make (Postgres keeps one and lets the
    other's do nothing; SQLite, in a script, as before)."""
    if db.get(ToolSetting, AWAKE_KEY) is not None:
        return
    if db.get_bind().dialect.name == "postgresql":
        db.execute(pg_insert(ToolSetting).values(key=AWAKE_KEY, value="{}").on_conflict_do_nothing(index_elements=["key"]))
    else:
        db.add(ToolSetting(key=AWAKE_KEY, value="{}"))
        db.flush()


def timers(db: Session) -> dict:
    """Each timer in seconds: an admin's setting where there is one, else askdnd's own."""
    row = db.get(ToolSetting, TIMERS_KEY)
    try:
        saved = json.loads(row.value) if row and row.value else {}
    except ValueError:
        saved = {}
    out = {}
    for key, _, _, unit, _, default, lo, hi in TIMERS:
        v = saved.get(key, default)
        out[key] = (v if isinstance(v, int | float) and lo <= v <= hi else default) * unit
    return out


def _fight_on(db: Session) -> bool:
    """A fight is running somewhere (app/fight.py), heard within its STALE time."""
    from app import fight

    return db.scalar(select(Campaign.id).where(Campaign.fight.is_not(None), Campaign.fight_at > datetime.now(UTC) - fight.STALE).limit(1)) is not None


def awake(db: Session) -> dict:
    """{"awake": bool, "until", "why"}: awake while someone used askdnd or a sheet in the last idle timer, while a fight
    runs, or while a change is still waiting (until its sheet has gone quiet for the wait timer; what an Undo gives
    back can wait far longer, for the next read of a closed sheet, so it keeps nothing awake)."""
    _, w = _wake_row(db)
    tm = timers(db)
    now, last = time.time(), w.get("last", 0)
    _give_up(db)
    _unheard(db)
    open_changes = any(not _follows_undone(db, it) for it in db.scalars(select(BridgeIntent).where(BridgeIntent.state.in_(("waiting", "sending")))))
    if now - last <= tm["idle"] or open_changes or _fight_on(db):
        return {"awake": True, "until": last + tm["idle"]}
    return {"awake": False, "why": f"Asleep: no fight, and no one has opened askdnd or a D&D Beyond sheet for {_span(tm['idle'])}."}


def _span(seconds: float) -> str:
    return f"{seconds / 3600:g} hours" if seconds >= 3600 else f"{seconds / 60:g} minutes"


def _fresh(at: datetime | None) -> bool:
    return bool(at) and time.time() - at.timestamp() <= live.REACH.total_seconds()  # (the bridge's one clock, time.time)


def own_sheet(character: Character) -> bool:
    """Its own D&D Beyond sheet is open: its player's extension heard it in the last live.REACH."""
    return _fresh(character.sheet_heard_at)


def backup_on(campaign: Campaign | None) -> bool:
    """The campaign has the bridge and the DM as a backup (the piece "dm_backup": Sync with D&D Beyond, app/vtt.py)."""
    from app import vtt

    return bool(config.DDB_BRIDGE and campaign is not None and vtt.on(campaign, "ddb_bridge") and vtt.on(campaign, "dm_backup"))


def dm_here(campaign: Campaign | None) -> bool:
    """A browser of this campaign's DM with a D&D Beyond page open was heard in the last live.REACH (`/bridge/carry`)."""
    return backup_on(campaign) and _fresh(campaign.backup_heard_at)


def _campaign_of(character: Character) -> Campaign | None:
    db = object_session(character)
    return db.get(Campaign, character.campaign_id) if db is not None and character.campaign_id else None


def in_its_game(campaign: Campaign, ddb_game: str | None) -> bool:
    """A character in this D&D Beyond game is in the campaign's own: the DM's rights on D&D Beyond reach only there, so
    a campaign that doesn't say which is its own carries no one (review, 2026-11-02)."""
    return bool(ddb_game) and campaign.ddb_campaign_id == ddb_game


def carried(character: Character, campaign: Campaign | None = None) -> bool:
    """The DM's browser can make this character's changes now: the DM is here (`dm_here`) and the character is in that
    campaign's D&D Beyond game (only its DM may change it there). Never a test copy, as with the bridge itself."""
    if character.copy_of_id is not None:
        return False
    campaign = campaign or _campaign_of(character)
    return dm_here(campaign) and in_its_game(campaign, character.ddb_campaign_id)


def how(character: Character) -> str | None:
    """How a change reaches its D&D Beyond sheet now: "sheet" (its own open sheet, always first), "dm" (the DM's
    browser, `carried`) or None (it can't)."""
    return "sheet" if own_sheet(character) else "dm" if carried(character) else None


def reachable(character: Character) -> bool:
    """Its D&D Beyond sheet can be reached now, through its own open sheet or the DM's browser. askdnd takes a change for
    D&D Beyond only then (decided 2026-10-28: a change with no way there isn't accepted)."""
    return how(character) is not None


def sheet_is_open(db: Session, character: Character) -> None:
    """The extension heard this sheet: it can be reached now. Open pages hear when that starts, so the pill and the roll
    window say so at once; hearing it every 30 seconds after that isn't news."""
    was = own_sheet(character)
    character.sheet_heard_at = character.sheet_seen_at = datetime.fromtimestamp(time.time(), UTC)
    if not was:
        realtime.announce(db, character.campaign_id, "character", id=character.id)


def reach(character: Character, what: str = "") -> None:
    """Refuse a change whose sheet can't be reached, saying how (app.js shows the message where it was pressed)."""
    if not reachable(character):
        raise HTTPException(409, what or f"{character.name}'s D&D Beyond sheet can't be reached: open it in Chrome with the askdnd "
                                         "bridge to change it from askdnd, or make the change on D&D Beyond (askdnd shows it within seconds).")


def _give_up(db: Session) -> None:
    """A change still waiting whose sheet hasn't been heard for the wait timer gives up (decided 2026-10-28): it's listed
    to make by hand, with its batch stopped, instead of waiting all evening at a busy table."""
    wait, now = timers(db)["wait"], time.time()
    quiet = {cid: name for cid, name, heard in db.execute(
        select(Character.id, Character.name, Character.sheet_heard_at).join(BridgeIntent, BridgeIntent.character_id == Character.id)
        .where(BridgeIntent.state.in_(("waiting", "sending"))).distinct()) if heard is None or now - heard.timestamp() > wait}
    quiet = {cid: name for cid, name in quiet.items() if not carried(db.get(Character, cid))}  # (the DM's browser makes it)
    if not quiet:
        return
    # (one another request has in hand is left to it: its answer may be coming in right now)
    mine = db.scalars(select(Character.id).where(Character.id.in_(quiet)).order_by(Character.id).with_for_update(key_share=True, skip_locked=True)).all()
    for cid in mine:
        n, unclear, there, tried = numbers(db.get(Character, cid)), set(), {}, now - wait
        for b in db.scalars(select(BridgeBatch).where(BridgeBatch.character_id == cid, BridgeBatch.state.in_(("sending", "ready")))
                            .execution_options(populate_existing=True)).all():
            its = _intents_of(db, b)
            tried = min(now, max(tried, (b.sent_at or 0) + SENDING_SECONDS))
            made, as_was = _apart(b, its, n, written_only=True)
            if found := _first_landed(its):
                made = made | found
            if len(made) == len(its):
                _there_already(db, b, its) if found else _settle(db, b)  # (it landed, by a read since: given up, it was worked out again on the new numbers and made twice)
                continue
            for it in its:
                if it.id in made:
                    _landed(db, b, it)
            unclear |= {it.id for it in its if n and it.id not in made | as_was}
            there |= _in_part(b, unclear, n)
            b.state, b.error = "stopped", "Its D&D Beyond sheet went quiet."
        its = list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == cid, BridgeIntent.state.in_(("waiting", "sending")))
                              .order_by(BridgeIntent.id).execution_options(populate_existing=True)))
        # (what an Undo gives back waits on with the change it undoes, which only the next read settles: given up by
        # itself, it was worked out as if that change never went, and never made or never let go: issue 494)
        its = [it for it in its if not _follows_undone(db, it)]
        # (sent again before the sheet was read, and not gone since: back as it stopped, what it may have left there with
        # it. Worked out again from askdnd's old copy, one that had landed was made twice)
        stood = {it.id for it in its if it.state == "waiting" and it.data.get("stood")}
        for it in its:
            it.state, it.error = "not_yet", CHANGED_SINCE if it.id in unclear else (
                f"{quiet[cid]}'s D&D Beyond sheet wasn't heard for {_span(wait)}; askdnd makes it as soon as the sheet is open again.")
            if it.id in stood:
                it.data = {k: v for k, v in it.data.items() if k != "stood"} | it.data["stood"] | {"quiet": True}
        its = [it for it in its if it.id not in stood]
        _note_stopped(n, its, quiet={it.id for it in its} - unclear, there=there)
        for it in its:
            it.data = {**it.data, "unread": tried}  # (the last moment one could still have landed)


def active(db: Session) -> None:
    """Someone opened or used an askdnd page or a D&D Beyond sheet (or made a change, or ran the check): awake now,
    and for the idle timer more. Never waited for (Sentry ASKDND-V2-4, 2026-10-29: ending a condition marked this
    first and its character second, while the extension's check-in did the reverse, and the two deadlocked): a request
    finding another one marking it right now skips it, as that one is saying the same thing, and one marked in the last
    15 seconds isn't marked again (the timers run in minutes)."""
    if time.time() - _wake_row(db)[1].get("last", 0) < 15:
        return
    _mark_row(db)
    row = db.scalars(select(ToolSetting).where(ToolSetting.key == AWAKE_KEY)
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True)).first()
    if row is None:
        return  # (being marked by another request now)
    w = _wake_row(db)[1]
    w["last"] = time.time()
    row.value = json.dumps(w)


def page_opened(db: Session, character: Character | None) -> None:
    """An askdnd page opened (a character's, when `character`): awake, and that character re-read from D&D Beyond when
    askdnd's copy is older than the party's refresh, so what the page shows is current."""
    active(db)
    if character is not None and character.ddb_id:
        snap = character.snapshot
        last = snap.attempted_at if snap else None
        if last is None or datetime.now(UTC) - last >= live.AUTO_MIN_AGE:
            heard(db, character, saved=False)
    db.commit()


# ------------------------------------------------------------------ the numbers askdnd follows


def numbers(character: Character) -> dict:
    """What D&D Beyond has for this character, from askdnd's last read of it (its saved copy, not askdnd's display
    summary, which shows a count of 0 as 1): every field the bridge follows (`fields`, app/ddb_fields.py), and hit
    points (as D&D Beyond keeps them: damage taken and temporary) and each item's count for working out changes."""
    return _numbers(character.snapshot.raw if character.snapshot else None, chars.character_summary(character))


def _numbers(raw: dict | None, summary: dict | None) -> dict:
    """`numbers` for one read of the sheet (its `raw` and `summary`), kept or not."""
    if not summary or not raw:
        return {}
    now = ddb_fields.tracked(raw)
    items = {int(f[5:]): v or 0 for f, v in now.items() if f.startswith("item:")}
    return {"max": ddb_fields.max_hp(summary), "removed": now["hp"]["removedHitPoints"], "temp": now["hp"]["temporaryHitPoints"],
            "items": items, "names": {i: ddb_fields.item_name(raw, i) for i in items}, "raw": raw, "fields": now}


def fields(n: dict) -> dict:
    """The values askdnd follows, keyed as a batch's ops are: "hp", "item:<id>", …"""
    return n.get("fields") or {}


def _value(n: dict, field: str):
    """A field's value on D&D Beyond, also one the log doesn't follow (how many of an item there are in all)."""
    return fields(n)[field] if field in fields(n) else ddb_fields.value(n["raw"], field)


def plan(intents: list[dict], n: dict, every: bool = False, start: dict | None = None) -> tuple[dict, list[str], list[tuple[dict, str]], dict]:
    """The end state of these intents built on what D&D Beyond has now (`n`): the final value of each field they touch,
    one line per field to show, any intent that can't happen any more (with why), and what an added item needs. A
    field D&D Beyond already holds at that value is left out, unless `every` (which fields an intent touches at all).
    What landed of a change that went through in part (its `landed`) isn't made again (issue 467).
    `start`: what a batch on its way leaves, which these are built on (`_planned`)."""
    vals, impossible, touched, extra = dict(start or {}), [], list(start or {}), {}

    def get(f):
        return vals[f] if f in vals else _value(n, f)

    def no(it, why):
        impossible.append((it, why))

    for it in intents:
        d, kind = it["data"], it["kind"]
        if kind == "drink":
            f, hp, landed = f"item:{d['item']}", get("hp"), d.get("landed") or ()
            if f not in landed:
                if (get(f) or 0) < 1:
                    no(it, f"No {d['name']} left on D&D Beyond.")
                    continue
                vals[f] = get(f) - 1
            if "hp" not in landed:
                vals["hp"] = {**hp, "removedHitPoints": max(0, hp["removedHitPoints"] - d["heal"])}
            touched += [x for x in ("hp", f) if x not in landed]
        elif kind == "hp":  # + heals, - damage; temporary hit points take damage first (2024 rules)
            hp = get("hp")
            removed, temp = hp["removedHitPoints"], hp["temporaryHitPoints"]
            if d.get("aid") and any(x["kind"] == "use" and _ending(x["data"]) == _ending(d)
                                    and (get("hpbonus") or 0) + x["data"]["delta"] < x["data"]["floor"] for x in intents):
                pass  # (Aid's end, going with a maximum that has nothing of Aid's to take off: nothing to keep, so nothing healed)
            elif d.get("fit"):  # (Aid undone: never more damage than the maximum it leaves)
                removed = min(_most(n, vals), removed)
            elif d["amount"] >= 0:
                removed = max(0, removed - d["amount"])
            else:
                soak = 0 if d.get("undo") else min(temp, -d["amount"])  # (taking back a heal: Hit Points only)
                temp, removed = temp - soak, min(_most(n, vals), removed + (-d["amount"] - soak))
            vals["hp"] = {"removedHitPoints": removed, "temporaryHitPoints": temp}
            touched.append("hp")
        elif kind == "creature_hp":  # one of the character's creatures (app/creatures.py), as "hp": + heals, - damage
            f = f"creature:{d['creature']}"
            hp = get(f)
            if hp is None:
                no(it, f"{d.get('name') or 'That creature'} isn't on D&D Beyond any more.")
                continue
            removed, temp = hp["removedHitPoints"], hp["temporaryHitPoints"]
            if d.get("temp") is not None:  # (its Temporary Hit Points set, as the hit points window does)
                temp = max(0, int(d["temp"]))
            elif "temps" in d:  # (what a hit or a gain of them did, undone, whatever they came to since: `_worked_out`)
                temp = max(0, temp + int(d["temps"]))
            elif d["amount"] >= 0:
                removed = max(0, removed - d["amount"])
            else:
                soak = 0 if d.get("undo") else min(temp, -d["amount"])
                temp, removed = temp - soak, removed + (-d["amount"] - soak)
                if d.get("max"):  # (no more damage than its Hit Points: it's at 0)
                    removed = min(int(d["max"]), removed)
            vals[f] = {"removedHitPoints": removed, "temporaryHitPoints": temp}
            touched.append(f)
        elif kind == "temp":  # Temporary Hit Points don't add up: the hit points window chose keep or take (app/hit_points.py)
            hp = get("hp")  # (`delta`: what a hit or a gain of them did, undone, whatever they came to since)
            vals["hp"] = {**hp, "temporaryHitPoints": max(0, hp["temporaryHitPoints"] + int(d["delta"]) if "delta" in d else int(d["value"]))}
            touched.append("hp")
        elif kind == "item":
            f = f"item:{d['item']}"
            if get(f) is None or get(f) + d["delta"] < 0:
                no(it, f"D&D Beyond doesn't have enough {d['name']}.")
                continue
            vals[f] = get(f) + d["delta"]
            touched.append(f)
        elif kind == "set":  # an absolute value: on or off, a level, where an item is, or back as it was
            f = d["field"]
            if get(f) is None and not f.startswith(("item:", "creature_max:", "creature_type:", "creature_name:")) and not (f.startswith("mastery:") and f[8:] in ddb_fields.masteries(n["raw"])):  # (none set yet; a mastery never chosen, while it's there)
                no(it, f"{ddb_fields.name(n['raw'], f)} isn't on D&D Beyond any more.")
                continue
            vals[f] = d["value"]
            if d.get("extra"):  # (what writing it needs besides its value: a custom item's description, app/gifts.py)
                extra[f] = d["extra"]
            touched.append(f)
        elif kind == "use":  # a count used or spent: a slot, a use, a charge, Hit Dice, coins
            f, cur = d["field"], get(d["field"])
            if cur is None:
                no(it, f"{ddb_fields.name(n['raw'], f)} isn't on D&D Beyond any more.")
                continue
            new = cur + d["delta"]
            if d.get("undo") and f != "hpbonus":  # (undone before the sheet was read, some of it back by hand: what fits, issue 502)
                new = max(0, new if d.get("max") is None else min(d["max"], new))
            if "floor" in d and new < d["floor"]:  # (Aid's end, its part lowered by hand meanwhile: off already, so nothing to do)
                new = cur
            if (new < 0 and f != "hpbonus") or (f == "hpbonus" and d["delta"] < 0 and new < d.get("floor", 0) and new != cur) or (d.get("max") is not None and new > d["max"]):
                no(it, f"D&D Beyond has {ddb_fields.show(n['raw'], f, cur)}: there's no room for that.")
                continue
            vals[f] = new
            touched.append(f)
        elif kind == "coins":  # coins spent, gained or moved (app/coins.py): every place's change or none of them
            deltas = {f: dlt for f, dlt in d["deltas"].items() if f not in (d.get("landed") or ())}
            news = {f: get(f) + dlt for f, dlt in deltas.items() if get(f) is not None}
            short = next((f for f, v in news.items() if v < 0), None)
            if len(news) < len(deltas) or short:
                no(it, f"D&D Beyond has {ddb_fields.show(n['raw'], short, get(short))}: not enough." if short else "That bag isn't on D&D Beyond any more.")
                continue
            vals.update(news)
            touched += list(news)
        elif kind == "death":  # a success or a failure (at most 3 of each), or back to none
            ds = get("death")
            if d.get("reset"):
                vals["death"] = {"failCount": 0, "successCount": 0}
            else:
                vals["death"] = {"failCount": max(0, min(3, ds["failCount"] + d.get("fail", 0))),  # (less than none: undone, `_other_way`)
                                 "successCount": max(0, min(3, ds["successCount"] + d.get("success", 0)))}
            touched.append("death")
        elif kind == "short_rest":  # D&D Beyond spends Hit Dice only as part of a Short Rest
            for cls, spend in d["spend"].items():
                if f"hitdice:{cls}" in (d.get("landed") or ()):
                    continue
                f, level = f"hitdice:{cls}", (ddb_fields.pick(n["raw"], ["classes", {"id": cls}]) or {}).get("level") or 0
                if get(f) is None or get(f) + spend > level:
                    no(it, f"D&D Beyond doesn't have {spend} Hit Dice left for that class.")
                    break
                vals[f] = get(f) + spend
                touched.append(f)
        elif kind == "remove_item":
            f = f"item:{d['item']}"
            if get(f) is None:
                no(it, f"{d['name']} isn't on D&D Beyond any more.")
                continue
            if d.get("used_up") and not every and _has_uses(n, d["item"], get):  # (as it's sent: a charge put back on D&D Beyond meanwhile)
                no(it, f"{d['name']} isn't used up any more, so it stays.")
                continue
            vals[f] = None
            touched.append(f)
        elif kind == "prepare":  # a spell prepared or not: what preparing it names comes with it (D&D Beyond's ids)
            f = f"prep:{d['cls']}:{d['entry']}"
            vals[f] = bool(d["value"])
            extra[f] = {"spellId": d["def"], "entityTypeId": d["etype"]}
            touched.append(f)
        elif kind == "learn":  # a spell learned or let go of: what learning it names comes with it (D&D Beyond's ids)
            f = f"learn:{d['cls']}:{d['entry']}"
            vals[f] = bool(d["value"])
            extra[f] = {"spellId": d["def"], "entityTypeId": d["etype"]}
            touched.append(f)
        elif kind == "add_item":
            f = f"add:{d['definition']}"
            vals[f] = (get(f) or 0) + d["quantity"]
            before = extra.get(f, {}).get("quantity", 0)
            extra[f] = {"entityTypeId": d["entityTypeId"], "quantity": before + d["quantity"], "container": d.get("container")}
            touched.append(f)
    target, lines = {}, []
    for f in dict.fromkeys(touched):
        if vals[f] == _value(n, f) and not every:
            continue  # (a change and its undo in one batch, or D&D Beyond has it already: nothing to write)
        target[f] = vals[f]
        lines.append(_line(n, f, vals[f]))
    return target, lines, impossible, extra


def _line(n: dict, f: str, v) -> str:
    """One number to make on D&D Beyond: "Hit points 34 (D&D Beyond has 37)"."""
    line = ddb_fields.show(n["raw"], f, v, n["max"])
    return f"{line[:1].upper()}{line[1:]} (D&D Beyond has {ddb_fields.text(n['raw'], f, _value(n, f), n['max'])})"


# ------------------------------------------------------------------ catching up (decided 2026-10-28)
# A change that stops short of D&D Beyond keeps what D&D Beyond held then (`was`) and its own end result (`want`), in the
# order the changes were made. On each read of that sheet afterwards (`_catch_up`): D&D Beyond holds the end result (it
# was made by hand) → ticked off; it gave up only because the sheet went quiet and D&D Beyond still holds `was` → made
# now, by itself; anything else → it stays, saying D&D Beyond changed since. So nothing waits for a button, and "Make
# these on D&D Beyond" shows the fixed end results, never asking for the same change twice.
STOPPED_KEYS = ("was", "want", "quiet", "last", "stop", "unread", "stood")
CHANGED_SINCE = "D&D Beyond changed since; check it there, then Try again or Undo in askdnd."


def _note_stopped(n: dict | None, intents: list[BridgeIntent], quiet: set[int] = frozenset(), there: dict[int, set[str]] | None = None,
                  last: int | None = None) -> None:
    """`quiet`: the ones (ids) that wait only for their sheet to be open again. `there`: numbers of a change that landed in
    part which D&D Beyond has already (a payment's gold, not its silver): the change remembers them (`landed`), so only the
    rest is listed, made by Try again, and what landed is given back by Undo (issue 467). Those noted together (`stop`)
    are one chain, each end result built on the one before (`_credited`). `last`: noted again, the newest batch at first."""
    if not n or not intents:
        return
    if last is None:
        last = object_session(intents[0]).scalar(select(func.max(BridgeBatch.id)).where(BridgeBatch.character_id == intents[0].character_id)) or 0
    done: list[dict] = []
    for it in intents:
        if got := set((there or {}).get(it.id, ())).intersection(_fields(_as_dict(it), n)):
            it.data = {**it.data, "landed": sorted(got.union(it.data.get("landed") or ()))}
        d = _as_dict(it)
        before = plan(done, n, every=True)[0] if done else {}
        after, _, impossible, _ = plan(done + [d], n, every=True)
        fields = [f for f in _fields(d, n) if f in after]
        if (impossible and impossible[-1][0] is d) or not fields:
            continue  # (one that can't happen any more has no end result: it stays until Try again or Undo)
        it.data = {**it.data, "was": {f: before.get(f, _value(n, f)) for f in fields}, "want": {f: after[f] for f in fields}, "quiet": it.id in quiet, "last": last, "stop": intents[0].id}
        done.append(d)


def _fields(d: dict, n: dict) -> list[str]:
    """The numbers a change touches: planned alone, and the ones it names (a slot given back, planned without its cast,
    comes to nothing: given up together, the cast went and its Undo never did; coins spent out of a gain just before
    them aren't there alone, and were marked made unwritten: issue 470). Not those that landed already."""
    data, kind = d["data"], d["kind"]
    own = [data["field"]] if data.get("field") else [f"item:{data['item']}"] if kind == "item" else list(data["deltas"]) if kind == "coins" \
        else [f"hitdice:{cls}" for cls in data["spend"]] if kind == "short_rest" else []
    return sorted({*plan([d], n, every=True)[0], *own}.difference(data.get("landed") or ()))


def _for_sheet(it: BridgeIntent) -> bool:
    """Stopped only because its sheet went quiet: it waits for the sheet, not for a person."""
    return it.state == "not_yet" and bool(it.data.get("quiet"))


def _clean(it: BridgeIntent) -> None:
    it.data = {k: v for k, v in it.data.items() if k not in STOPPED_KEYS}


def _to_send(it: BridgeIntent) -> None:
    """To be made, and known not to be there: as if it was never sent (`_maybe_there`), whatever its tries before; one
    that went in part was."""
    it.state, it.error = "waiting", ""
    _clean(it)
    it.data = {k: v for k, v in it.data.items() if k != "by" or it.data.get("landed")}


def _sets(d: dict) -> bool:
    """A change to a value, not by an amount (a condition on, a spell prepared): D&D Beyond holding it says it's there,
    whoever wrote it, where a count or Hit Points say only what every change came to."""
    data, kind = d["data"], d["kind"]
    return kind in ("set", "prepare", "learn", "remove_item") or (kind == "temp" and "delta" not in data) or bool(data.get("reset") or data.get("fit")) or data.get("temp") is not None


def _ways(listed: list[BridgeIntent]) -> list[SimpleNamespace]:
    """Each listed change as it stopped, and before that as it stopped each time it was sent again with the sheet not
    read in between (`stood`), the oldest first: any of those tries may be the one that landed, worked out beside others."""
    out = []
    for it in listed:
        tries, d = [], it.data if it.data.get("want") else it.data.get("stood")
        while d and d.get("want"):
            tries.append({**it.data, **{k: d.get(k) for k in ("was", "want", "last", "stop")}})
            d = d.get("stood")
        out += [SimpleNamespace(of=it.id, character_id=it.character_id, kind=it.kind, data=d) for d in reversed(tries)]
    for i, way in enumerate(out):
        way.id = i
    return out


def _credited(db: Session, listed: list[BridgeIntent], n: dict) -> tuple[dict[int, set[str]], dict[int, dict]]:
    """The numbers D&D Beyond has of each change still listed. Several to one number were judged one at a time, so one
    that never went was ticked off when those before it cancelled out, or when a later change had moved the number, and of
    two that both went the first was listed as not made (issue 485). So each number credits the changes that stopped
    together in the order they were made, up to the last whose end result it holds, and what's still listed always comes
    to exactly what's still to make. Not when it stands where it stood (nothing went), when a later change of askdnd's
    wrote it (`_written_since`), or when another stop's changes account for it. With them, how each stopped: of its tries
    (`_ways`), the one the numbers account for, else the newest (one noted anew after its second try was never found where
    its first had left it, and was made twice: issue 501)."""
    listed = _ways(listed)
    out: dict[int, set[str]] = {it.id: set() for it in listed}
    chains: dict[tuple, list[BridgeIntent]] = {}
    for it in listed:
        chains.setdefault((it.data.get("last"), it.data.get("stop")), []).append(it)
    taken: set[str] = set()
    for its in chains.values():
        written = {it.id: _written_since(db, it, n) for it in its}
        touched = {it.id: set(it.data["want"]) for it in its}
        on: dict[str, list[BridgeIntent]] = {}
        for it in its:
            for f in it.data["want"]:
                on.setdefault(f, []).append(it)
        start = {f: theirs[0].data["was"].get(f) for f, theirs in on.items()}

        def holds(f: str, it: BridgeIntent, elsewhere: frozenset, wrote=written) -> bool:
            return _value(n, f) == it.data["want"][f] and f not in elsewhere and (_sets(_as_dict(it)) or f not in wrote[it.id])
        credit: set[str] = set()
        for f, theirs in on.items():
            group = _spread(touched, {f})
            ends = all(holds(g, on[g][-1], taken) for g in group)
            moved = any(_value(n, g) != start[g] for g in group) or all(_sets(_as_dict(on[g][-1])) for g in group)
            upto = theirs if ends and moved else []  # (the whole of what stopped is there: made, whatever each came to)
            for i in range(len(theirs) - 1, -1, -1) if not upto else ():
                if holds(f, theirs[i], taken) and (_value(n, f) != start[f] or _sets(_as_dict(theirs[i]))):
                    upto = theirs[:i + 1]
                    break
            for it in upto:
                out[it.id].add(f)
            if upto:
                credit.add(f)
        for it in its:  # (one with nothing to do, such as a heal at full Hit Points; not Aid's end, while its raise may yet go)
            up = db.get(BridgeIntent, it.data["raise"]) if it.data.get("raise") else None
            if (up is None or up.state not in OPEN) and all(it.data["was"].get(f) == v and holds(f, it, taken) for f, v in it.data["want"].items()):
                out[it.id] |= set(it.data["want"])
        taken |= credit
    for it in listed:  # (Aid's end isn't made before its raise is: ticked off, the raise tried again later stayed on, issue 492)
        up = db.get(BridgeIntent, it.data["raise"]) if it.data.get("raise") and it.kind == "use" else None
        if out[it.id] and up is not None and up.state in OPEN and not any(out[x.id] for x in listed if x.of == up.id):
            out[it.id] = set()
    best: dict[int, SimpleNamespace] = {}
    for it in listed:
        if it.of not in best or len(out[it.id]) >= len(out[best[it.of].id]):
            best[it.of] = it
    return {i: out[it.id] for i, it in best.items()}, {i: {k: it.data[k] for k in ("was", "want", "last", "stop")} for i, it in best.items()}


def _own_since(snap: CharacterSnapshot | None, stopped: float) -> bool:
    return snap is not None and snap.sheet_at is not None and snap.sheet_at.timestamp() >= stopped


def _read_since(character: Character, stopped: float | None) -> bool:
    """Whether askdnd's copy of the sheet can say if a change that `stopped` then landed: read since, by anyone."""
    snap = character.snapshot
    return not stopped or _own_since(snap, stopped) or bool(snap and snap.fetched_at and snap.fetched_at.timestamp() >= stopped)


def _may_trail(character: Character, stopped: float | None) -> bool:
    """That copy is D&D Beyond's public one, which can trail a write by a minute or two (`chars.PUBLIC_TRAILS`): it can
    show that the change landed, but not yet that it didn't."""
    snap = character.snapshot
    return bool(stopped and snap and snap.fetched_at and not _own_since(snap, stopped)
                and snap.fetched_at.timestamp() < stopped + chars.PUBLIC_TRAILS.total_seconds())


def _held_lately(db: Session, it: BridgeIntent, want: dict) -> bool:
    """A number stood at what this change wanted a moment before it, as askdnd's own writes tell (a use given back, then
    used again): a copy that may trail shows that moment as well as it would this change."""
    since = datetime.now(UTC) - 2 * chars.PUBLIC_TRAILS
    return any(want[f] in (b.before.get(f), v) for b in db.scalars(select(BridgeBatch).where(
        BridgeBatch.character_id == it.character_id, BridgeBatch.state == "done", BridgeBatch.updated_at > since)) for f, v in b.target.items() if f in want)


def _catch_up(db: Session, character: Character, n: dict, touched: set[str] | None = None) -> None:
    """What stopped, weighed on askdnd's copy of the sheet as it is now (`_weigh`); one sent again before the sheet was
    read (`stood`) too, so one that had landed isn't made twice. `touched`: the numbers a batch is about to be built on
    from this copy, so whatever it shows of a stopped change counts, even one that may trail (`_weighed`)."""
    again = [it for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state == "waiting")
                                     .order_by(BridgeIntent.id).execution_options(populate_existing=True))
             if it.data.get("stood") and _read_since(character, it.data["stood"].get("unread"))]
    _weigh(db, character, n, again, touched=touched)


def _unread(db: Session, character: Character) -> list[dict]:
    """The changes (as they stopped) that wait to be weighed though a read's come since: a page's tick, which only stores it."""
    return [d for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state.in_(("waiting", "not_yet"))))
            if (d := it.data.get("stood") or it.data).get("unread") and _read_since(character, d["unread"])]


def _as_it_stood(it: BridgeIntent) -> None:
    """A change sent again before its sheet was read, back as it stopped."""
    it.state, it.data = "not_yet", {k: v for k, v in it.data.items() if k != "stood"} | it.data["stood"]


def _weigh(db: Session, character: Character, n: dict, again: list[BridgeIntent], seen: bool = False,
           touched: set[str] | None = None) -> None:
    """`again`: sent again since, so what isn't there goes on its way as it was. `seen`: the extension just compared the
    numbers on the sheet itself, so every change can be weighed on them. `touched`: `_catch_up`."""
    asked = {it.id: (it.state, it.data) for it in again}
    states = {i: state for i, (state, _data) in asked.items()}
    for it in again:
        _as_it_stood(it)
        it.data = {k: v for k, v in it.data.items() if not seen or k != "unread"} | {"quiet": True}
    db.flush()
    _weighed(db, character, n, seen, touched)
    for it in again:
        if it.state == "not_yet" and it.data.get("unread"):  # (this copy can't say: it's weighed on a later one)
            it.state, it.data = asked[it.id]
        elif it.state in ("not_yet", "waiting"):
            was = it.data
            _to_send(it)
            it.state = states[it.id]
            _left(db, it, was)
    its = _waiting(db, character)
    if any("back" in it.data for it in its):  # (an Undo held for this read is worked out: pages show it)
        _due(db, its)


def _waiting(db: Session, character: Character) -> list[BridgeIntent]:
    return list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state == "waiting").order_by(BridgeIntent.id)))


def _weighed(db: Session, character: Character, n: dict, seen: bool, touched: set[str] | None) -> None:
    pending: set[str] = set()  # fields an earlier change is now being made on: later ones follow it
    listed = db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state == "not_yet")
                        .order_by(BridgeIntent.id).execution_options(populate_existing=True)).all()
    later = [it for it in listed if not seen and not _read_since(character, it.data.get("unread"))]  # (no read since)
    if later:  # (nor one that shares a number with it: the number may have moved for either)
        near = _spread({it.id: set(it.data.get("want") or ()) for it in listed}, {f for it in later for f in it.data.get("want") or ()})
        listed = [it for it in listed if it not in later and not near & set(it.data.get("want") or ())]
    nowhere = [it for it in listed if not it.data.get("want")]  # (one that can't be worked out: it never went)
    for it in nowhere:
        it.data = {k: v for k, v in it.data.items() if k not in ("unread", "stood")}
    listed = [it for it in listed if it.data.get("want")]
    # (one on its way again counts too: what its first try left is why the others' numbers stand where they do)
    going = [it for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state == "sending")
                                     .order_by(BridgeIntent.id)) if it.data.get("stood") and (seen or _read_since(character, it.data["stood"].get("unread")))]
    (there, stopped), credited = _credited(db, sorted([*listed, *going], key=lambda it: it.id), n), set()  # (credited: the numbers whose changes count from here, `_recount`)
    for it in going:
        late = not seen and _may_trail(character, it.data["stood"].get("unread"))  # (a copy from before a use given back shows the same number)
        if (was_made := stopped.get(it.id)) and there[it.id] == set(was_made["want"]) and not (late and _held_lately(db, it, was_made["want"])):
            it.data = {**it.data, "stood": {**it.data["stood"], "made": True}}  # (its first try landed: `_part`)
    if not seen and (trails := {it.id for it in listed if _may_trail(character, it.data.get("unread"))}):
        # A batch built on this copy starts from what it shows, so a part that shows counts from there: left open, it was
        # taken for never made once the batch had moved the number on, and went twice. One that doesn't show stays open:
        # the batch starts from before it, and the extension finds the number moved if it landed.
        # (With the ones given up while the sheet was closed, which go in that batch too.)
        base = set() if touched is None else _spread({it.id: set(it.data["want"]) for it in listed},
                                                     touched | {f for it in listed if it.data.get("quiet") for f in it.data["want"]})
        listed = [it for it in listed if it.id not in trails or (there[it.id] and base & set(it.data["want"]))
                  or (there[it.id] == set(it.data["want"]) and not _held_lately(db, it, it.data["want"]))]
    start: dict = {}
    for it in listed:
        it.data = {k: v for k, v in it.data.items() if k != "stood"} | stopped[it.id]
    for it in reversed(listed):
        start |= it.data["was"]
    for it in listed:
        if it.state != "not_yet":
            continue  # (dropped by one before it just now: an Undo's part, `gifts.found_off`)
        want, was, quiet, got = it.data["want"], it.data["was"], it.data.get("quiet"), there[it.id]
        credited |= got
        if unread := it.data.get("unread"):  # (this read is the one it waited for)
            it.data = {k: v for k, v in it.data.items() if k != "unread"}
        if got and len(got) < len(want):
            it.data = {**it.data, "landed": sorted(got.union(it.data.get("landed") or ()))}
        if set(want) & pending and got != set(want):
            if quiet:
                _to_send(it)
                pending |= set(want)
            continue
        if got and len(got) < len(want):  # some of it is there (it stopped before a read showed that): only the rest is left (issue 467)
            want, was = ({f: v for f, v in d.items() if f not in got} for d in (want, was))
            it.data = {**it.data, "want": want, "was": was}
        elif got:  # D&D Beyond has it: made there by hand
            if it.kind == "use" and it.data.get("aid") and was == want:
                it.data = {**it.data, "nothing": True}  # (Aid's end, given up with nothing of Aid's left to take off)
            _went(db, it)
            _clean(it)
            it.data = {**it.data, "found": sorted(want), "moved": {"was": was, "want": want}}  # (for an Undo's own number: `_worked_out`)
            _log(db, character.id, f"{it.label} (made on D&D Beyond)", "seen")
            continue
        if quiet and (all(_value(n, f) == v for f, v in was.items()) or _raise_landed(db, it)):  # its sheet is back and nothing changed: make it now
            _to_send(it)
            pending |= set(want)
        elif quiet:  # it needs a person now: listed to make by hand like any other
            it.error = CHANGED_SINCE
            it.data = {**it.data, "quiet": False}
        if unread:
            credited |= {f for f in it.data.get("want") or {} if _value(n, f) == start.get(f)}
    dropped = [it for it in listed + nowhere if it.data.get("refunded") and it.state in ("not_yet", "waiting")]
    for it in dropped:  # (undone, and not there: nothing to make, nor to give back but what landed of it)
        it.state, it.data = "not_yet", {**it.data, "quiet": False}
        dismiss(db, it.id)
    if dropped:
        _due(db, [it for it in _waiting(db, character) if "back" not in it.data])
    _recount(db, character, n, credited)


def _recount(db: Session, character: Character, n: dict | None, fields: set[str], gone: SimpleNamespace | None = None,
             before: dict | None = None) -> None:
    """The changes still listed on these numbers (and all they share a number with) count from what D&D Beyond has now,
    one after the other: another one landed, was found there, or was undone or sent again (`gone`, as it was). Left as
    they were, one made by hand just as the panel said was never ticked off, or the panel's number counted a change
    undone since (the independent review of issue 485). One the sheet hasn't been read for since it stopped (`unread`)
    may have landed, so it counts from where it did, less the one that's gone; unless a batch just written says it hadn't:
    the extension compares each number first, so the sheet held `before` until then."""
    if not n or not fields:
        return
    listed = [it for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state == "not_yet")
                                      .order_by(BridgeIntent.id)).all() if it.data.get("want")]
    near = _spread({it.id: set(it.data["want"]) for it in listed}, set(fields))
    chains: dict[tuple | None, list[BridgeIntent]] = {}
    for it in listed:
        if near & set(it.data["want"]):
            unread = it.data.get("unread") or it.data.get("quiet")
            chains.setdefault((it.data.get("last"), it.data.get("stop")) if unread else None, []).append(it)
    counted, newest = chains.pop(None, []), _newest_done(db, character.id)
    for key, its in chains.items():
        left = gone is not None and (gone.data.get("last"), gone.data.get("stop")) == key
        start: dict = {}
        for x in sorted([*its, *([gone] if left else [])], key=lambda x: x.id, reverse=True):
            start |= x.data["was"]
        quiet = {x.id for x in its if x.data.get("quiet")}
        if before is not None and all(before.get(f, f) == v for f, v in start.items()):  # (none of them had landed)
            for x in its:
                x.data = {k: v for k, v in x.data.items() if k != "stood" and (k != "unread" or x.id in quiet)}
                if x.id not in quiet:
                    counted.append(x)
            _note_stopped(n, [x for x in its if x.id in quiet], quiet=quiet, last=newest)
        elif left and all(_value(n, f) == v for f, v in start.items()):
            _note_stopped(n, its, quiet=quiet, last=its[0].data.get("last"))
    _note_stopped(n, sorted(counted, key=lambda x: x.id), last=newest)


def _newest_done(db: Session, character_id: int) -> int:
    """The newest batch D&D Beyond's numbers can be counted from: none on its way, whose numbers may still come."""
    going = db.scalar(select(func.min(BridgeBatch.id)).where(BridgeBatch.character_id == character_id, BridgeBatch.state.in_(("ready", "sending"))))
    return going - 1 if going else db.scalar(select(func.max(BridgeBatch.id)).where(BridgeBatch.character_id == character_id)) or 0


def _written_since(db: Session, it: BridgeIntent, n: dict) -> set[str]:
    """The numbers askdnd's later changes were sent to write after this one stopped (`last`, the newest batch then): where
    one stands now may be their doing, so it says nothing of whether this one's part went (10 gp spent after a move of
    10 gp failed: issue 472). Whatever became of them: a read often comes before the browser says it's done. Not one the
    browser said it wrote nothing of (its `ops` let go, `delivered`), nor one that never finished while the number isn't
    what it was to write: what moved the number was something else."""
    if it.data.get("last") is None:
        return set()
    return {f for state, target in db.execute(select(BridgeBatch.state, BridgeBatch.target).where(
        BridgeBatch.character_id == it.character_id, BridgeBatch.id > it.data["last"], func.jsonb_array_length(BridgeBatch.ops) > 0))
        for f, v in target.items() if state == "done" or _value(n, f) == v}


def _raise_landed(db: Session, it: BridgeIntent) -> bool:
    """Aid's end, given up while its sheet was closed, whose raise turns out to have landed unheard: what changed since
    is that raise, so the end is made, not left for Try again (issue 452). Its `floor` still keeps it off anything else."""
    up = db.get(BridgeIntent, it.data["raise"]) if it.data.get("raise") else None
    return up is not None and up.state == "live"


def _has_uses(n: dict, item_id: int, get) -> bool:
    """Whether D&D Beyond's copy of an item still has a use in it (as conditions.item_left counts): a stack less any
    marked used, or a charge left."""
    use = (ddb_fields.pick(n["raw"], ["inventory", {"id": item_id}]) or {}).get("limitedUse") or {}
    many, most, used = get(f"item:{item_id}") or 0, use.get("maxUses") or 0, get(f"charges:{item_id}") or 0
    return most > used if most > 1 else many > (used if most else 0)


def _most(n: dict, vals: dict) -> int:
    """The Hit Point maximum once the changes planned so far are made: Aid's raise or end counts, except on a sheet whose
    maximum is set by hand (D&D Beyond's bonus doesn't move that one)."""
    if "hpbonus" not in vals or n["raw"].get("overrideHitPoints"):
        return n["max"]
    return n["max"] + vals["hpbonus"] - (_value(n, "hpbonus") or 0)


def describe(kind: str, d: dict, n: dict) -> str:
    """A change in words, for the log and the list of what's waiting: "Heroic Inspiration on", "1st-level slots: 1 more
    used", "a Death Saving Throw failure"."""
    raw = n.get("raw")
    if kind == "set":
        return ddb_fields.show(raw, d["field"], d["value"], n.get("max", 0))
    if kind == "use":
        what, many = ddb_fields.name(raw, d["field"]), abs(d["delta"])
        if d["field"].startswith("coin:"):
            return f"{many} {what} {'gained' if d['delta'] > 0 else 'spent'}"
        if d["field"] == "hpbonus":  # (Aid: the maximum's bonus raised or taken off, app/gifts.py)
            return f"{what}: {'+' if d['delta'] > 0 else '−'}{many}"
        return f"{what}: {many} more used" if d["delta"] > 0 else f"{what}: {many} back"
    if kind == "coins":
        return d.get("said") or "coins changed"
    if kind == "death":
        return "Death Saving Throws back to none" if d.get("reset") else \
            f"a Death Saving Throw {'failure' if d.get('fail') else 'success'}" + (" (×2)" if max(d.get("fail", 0), d.get("success", 0)) > 1 else "")
    if kind == "short_rest":
        spent = sum(d["spend"].values())
        return f"a Short Rest, spending {spent} Hit {'Die' if spent == 1 else 'Dice'}"
    if kind == "remove_item":
        return f"{d['name']} removed"
    if kind == "add_item":
        return f"{d['name']} ×{d['quantity']} added"
    if kind == "prepare":
        return f"{d['name']} {'prepared' if d['value'] else 'unprepared'}"
    if kind == "learn":
        return f"{d['name']} {'learned' if d['value'] else 'let go'}"
    return kind


def _ops(character: Character, target: dict, n: dict, extra: dict | None = None) -> list[dict]:
    """Each field's request, with where to read it (`read`) and the value it should go from and to: the extension reads
    the sheet just before writing and compares (app/ddb_fields.py). A Short Rest goes first: it restores what a Short
    Rest restores, and the rest is built on top of it."""
    did = int(character.ddb_id)
    order = sorted(target, key=lambda f: not f.startswith("hitdice:"))
    out = []
    for f in order:
        read, frm, to = ddb_fields.wire(f, n["raw"], _value(n, f), target[f])
        out.append({"field": f, **ddb_fields.write(did, f, target[f], n["raw"], (extra or {}).get(f), n["max"]), "read": read, "from": frm, "to": to})
    return out


def _comparable(character: Character, field: str, v, n: dict, extra: dict) -> bool:
    """Whether a number that's already `v` can go along only to be compared: a few have no request for what's there (a
    form let go of that the sheet doesn't have, which the copy is then taken at its word for)."""
    try:
        _ops(character, {field: v}, n, extra)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    return True


# ------------------------------------------------------------------ the outbox


def add(db: Session, character: Character, kind: str, data: dict, label: str) -> int:
    active(db)  # making a change is using it
    _not_used_up(db, character, kind, data)
    it = BridgeIntent(character_id=character.id, kind=kind, data=data, label=label[:300])
    db.add(it)
    db.flush()
    return it.id


def coming(db: Session, character: Character) -> tuple[dict, dict]:
    """What D&D Beyond has for the character (`numbers`), and the values its changes on their way will leave ({} with
    none): planned, not sent. Read together (`_open_changes`)."""
    rows = _not_undone(open_changes(db, character))
    n = numbers(character)
    return n, _planned(n, rows, _batches(db, {character.id: rows})) if n else {}


def _touched(b: BridgeBatch, its: list[BridgeIntent]) -> dict[int, set[str]]:
    """The numbers each change of a batch touches, those the batch had no need to write among them."""
    return {it.id: set(it.data.get("fields", b.target)) for it in its}


def _spread(touched: dict[int, set[str]], fields: set[str]) -> set[str]:
    """These numbers, and every one a change that touches them touches too, and so on: what has to be judged together."""
    while more := {f for fs in touched.values() if fs & fields for f in fs} - fields:
        fields = fields | more
    return fields


def _apart(b: BridgeBatch, its: list[BridgeIntent], n: dict | None, written_only: bool = False) -> tuple[set[int], set[int]]:
    """Which of a batch's changes (ids) D&D Beyond has, and which it has nothing of, each judged by its own numbers: a
    batch can land in part, and one judged whole was made twice, or listed as not made with its end result counted again.
    Any left over touch a number that's neither what it was nor what askdnd wrote. `written_only`: a number that was
    there before too (`outbox` only compares it) says nothing of whether the change was made. One the batch had nothing to
    write for (a slot used and given back) goes by the changes it shares its numbers with; with none, it's made."""
    if not n:
        return set(), set()
    touched = _touched(b, its)
    there = {f for f, v in b.target.items() if _value(n, f) == v and not (written_only and v == b.before.get(f))}
    made = {i for i, fs in touched.items() if ((fs if fs & set(b.target) else _spread(touched, fs)) & set(b.target)) <= there}
    moved = _spread(touched, {f for f in b.target if _value(n, f) != b.before.get(f)})
    return made, {i for i, fs in touched.items() if i not in made and not fs & moved}


def _in_part(b: BridgeBatch, ids: set[int], n: dict | None) -> dict[int, set[str]]:
    """The numbers of these changes of a batch that landed (`_note_stopped`'s `there`)."""
    got = {f for f, v in b.target.items() if n and v != b.before.get(f) and _value(n, f) == v}
    return dict.fromkeys(ids, got)


def _planned(n: dict, rows: list[BridgeIntent], batches: list[BridgeBatch]) -> dict:
    """The values a character's changes on their way will leave (`plan`'s end state). Those in a batch count as the
    totals that batch writes, never added again: a read can bring D&D Beyond's new number before the read-back settles
    the batch, and 5 damage showed as 10 until then (issue 447). A number D&D Beyond holds at neither what it was nor
    what askdnd wrote was changed there meanwhile, so the changes that touch it are planned on it, with whatever else
    they touch; the batch's other changes still count as its totals."""
    going = [it for it in rows if it.state != "not_yet"]
    start, counted = {}, set()
    for b in batches:
        its = _touched(b, [it for it in going if it.id in b.intents])
        moved = _spread(its, {f for f, v in b.target.items() if _value(n, f) not in (v, b.before.get(f))})
        if its:
            start |= {f: v for f, v in b.target.items() if f not in moved}
            counted |= {i for i, fs in its.items() if not fs & moved}
    return plan([_as_dict(it) for it in going if it.id not in counted], n, start=start)[0]


def _not_used_up(db: Session, character: Character, kind: str, data: dict) -> None:
    """A used-up item being removed (`used_up`, app/inventory.py) whose uses or count change after all (a drink's Undo, a
    charge put back): the removal hasn't gone yet (or didn't go through), so it's dropped, never a potion deleted with a use left in it.
    One already with the browser can't be called back, so the change is refused, saying so (issue 453: "put back", and
    the item was deleted anyway). Every change of an item's uses or count looks under the character's lock, as Remove is
    made and `outbox` hands it out under it: a removal another page is saving is waited for, never missed."""
    if kind != "item" and not str(data.get("field") or "").startswith(("charges:", "item:")):
        return
    _lock(db, character.id)
    for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.kind == "remove_item",
                                                    BridgeIntent.state.in_(OPEN)).execution_options(populate_existing=True)).all():
        if not it.data.get("used_up") or not _counts(kind, data, it.data["item"]):
            continue
        if it.state == "sending":
            raise HTTPException(409, f"{it.data['name']} is being removed from D&D Beyond right now, so its uses can't change any more.")
        it.state, it.error = "dismissed", "It isn't used up after all, so it stays."
        _log(db, character.id, f"{it.label}: undone, since it isn't used up after all", "live")


def _counts(kind: str, data: dict, item_id: int) -> bool:
    """Whether a change is to this item's uses or its count, read from the change itself (planned alone, a drink's Undo
    can come to nothing)."""
    return data.get("field") in (f"charges:{item_id}", f"item:{item_id}") or (kind == "item" and data.get("item") == item_id)


def on_its_way(db: Session, character: Character, item_id: int) -> int | None:
    """The change of this item's uses or count D&D Beyond will have last: what its removal names as its `after` (`_due`).
    The newest, unless one given to someone still waits for their sheet: that goes after any of its own (issue 445)."""
    rows = [it for it in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state.in_(("waiting", "sending"))))
            if _counts(it.kind, it.data, item_id)]
    return max(rows, key=lambda it: (it.state == "waiting" and bool(it.data.get("after")), it.id)).id if rows else None


def _counts_before(db: Session, it: BridgeIntent) -> bool:
    """Whether a used-up item's removal has an earlier change of its uses or count still to be made (one given to someone
    whose sheet is closed, say): D&D Beyond still counts that one, so the item doesn't look used up there yet, and the
    removal was refused (issue 445)."""
    return it.kind == "remove_item" and bool(it.data.get("used_up")) and any(
        (x.state != "not_yet" or _for_sheet(x)) and _counts(x.kind, x.data, it.data["item"]) for x in db.scalars(
            select(BridgeIntent).where(BridgeIntent.character_id == it.character_id, BridgeIntent.id < it.id, BridgeIntent.state.in_(OPEN))))


def leaving(db: Session, character: Character, item_id: int) -> bool:
    """This item's removal is already on its way (removed, or the last of it given): until D&D Beyond has it, askdnd
    still shows its row, marked."""
    return any(it.data.get("item") == item_id for it in db.scalars(select(BridgeIntent).where(
        BridgeIntent.character_id == character.id, BridgeIntent.kind == "remove_item", BridgeIntent.state.in_(OPEN))))


def _as_dict(it: BridgeIntent) -> dict:
    return {"kind": it.kind, "data": it.data}


# ------------------------------------------------------------------ what's on its way, as the page shows it


def _mark(field: str) -> str:
    """Which mark on a page shows this field (the `mark` macro's kind: "hp", "cond:Poisoned"), else the field itself."""
    kind, _, arg = field.partition(":")
    if kind == "hp":
        return "hp"
    if kind == "condition":
        return "cond:" + ddb_fields.CONDITIONS.get(int(arg), "")
    if kind == "bagcoin":  # (the purse counts a bag's coins in with the carried ones: the coin's own mark)
        return "coin:" + arg.rpartition(":")[2]
    return "cond:Exhaustion" if kind == "exhaustion" else field


def _saved(b: BridgeBatch) -> bool:
    """D&D Beyond answered this batch's writes as saved (extension 0.15.0, /bridge/written), and the read-back hasn't
    decided it yet. The one rule for showing such a change as made (Brett, Nov 25, kept Dec 8: its mark clears in about a
    second, not the 3 to 10 the read-back takes): its ↻ goes, on every page and the corner card following it; a
    read-back that then finds it missing marks it again, ↻ trying again (`_again`) or ! didn't go through (`_stop`). With
    no read-back in SENDING_SECONDS (the tab closed first: issue 362) it isn't known, so its mark is back."""
    return b.state == "sending" and b.written_at is not None and time.time() - b.sent_at < SENDING_SECONDS


def _unwrite(db: Session, b: BridgeBatch) -> None:
    """The batch goes again (`_again`, or re-offered by `outbox`): a try D&D Beyond had answered as saved isn't any more,
    so its marks come back, and every open page is told (nothing else about it changes that a page watches)."""
    if b.written_at is None:
        return
    b.written_at = None
    character = db.get(Character, b.character_id)
    if character is not None:
        realtime.announce(db, character.campaign_id, "character", id=character.id)


def _unheard(db: Session) -> None:
    """Changes D&D Beyond answered as saved whose sheet closed before the read-back: past SENDING_SECONDS their marks are
    back (`_saved`), and open pages are told, which showed them as made until something else redrew them (issue 458).
    Looked for with `_give_up`, every 30 seconds while askdnd is awake (app/unwatched.py); one another request has in
    hand is left to it."""
    for b in db.scalars(select(BridgeBatch).where(BridgeBatch.state == "sending", BridgeBatch.written_at.is_not(None),
                                                  BridgeBatch.sent_at < time.time() - SENDING_SECONDS)
                        .order_by(BridgeBatch.id).with_for_update(skip_locked=True).execution_options(populate_existing=True)).all():
        _unwrite(db, b)


def _batches(db: Session, rows: dict[int, list[BridgeIntent]]) -> list[BridgeBatch]:
    """The batches these characters' changes on their way are in, or that were settled as made just now: this is read
    after the changes themselves, and one still on its way then, settled in between, had its ↻ back for a moment (Dec 24,
    a browser test caught it)."""
    ids = [cid for cid, its in rows.items() if any(it.state == "sending" for it in its)]
    return list(db.scalars(select(BridgeBatch).where(
        BridgeBatch.character_id.in_(ids), or_(BridgeBatch.state.in_(("sending", "ready")),
                                               and_(BridgeBatch.state == "done", BridgeBatch.updated_at > func.now() - timedelta(minutes=1))),
    ).order_by(BridgeBatch.id).execution_options(populate_existing=True))) if ids else []


def written(batches: list[BridgeBatch]) -> set[int]:
    """The ids of the changes in these batches (`_batches`) that D&D Beyond answered as saved (`_saved`) or has."""
    return {i for b in batches if b.state == "done" or _saved(b) for i in b.intents}


def _open_changes(db: Session, characters: list[Character]) -> tuple[dict[int, list[BridgeIntent]], set[int]]:
    """Each character's open changes, oldest first, with the copy of the sheet they belong to: read in one statement with
    which copy askdnd holds now, and where that isn't the one this request read, the copy is read again first (`newer`,
    their ids). A read-back keeps D&D Beyond's new copy and closes the change together; read apart, a request in between
    had the old copy and no change on its way, so the change looked never made (Dec 24, the live test's nightly miss:
    Heroic Inspiration spent, "Give it" offered, then refused half a second later as "already has it")."""
    by_id, newer = {c.id: c for c in characters}, set()
    for _ in range(4):
        rows, stale, unread = {i: [] for i in by_id}, [], []
        for cid, at, it in db.execute(
                select(CharacterSnapshot.character_id, CharacterSnapshot.fetched_at, BridgeIntent)
                .outerjoin(BridgeIntent, and_(BridgeIntent.character_id == CharacterSnapshot.character_id, BridgeIntent.state.in_(OPEN)))
                .where(CharacterSnapshot.character_id.in_(by_id)).order_by(BridgeIntent.id)
                .execution_options(populate_existing=True)):  # (on the second look, each change as it is by then)
            snap = by_id[cid].snapshot
            if it is not None:
                rows[cid].append(it)
            if snap is not None and snap.fetched_at != at and snap not in stale:
                stale.append(snap)
            elif snap is not None and it is not None and "raw" in inspect(snap).unloaded and snap not in unread:
                unread.append(snap)
        for snap in stale:
            db.refresh(snap)
            newer.add(snap.character_id)
        for snap in unread:  # (the changes are worked out on the whole sheet: read it, then look once more that it's still the one)
            _ = snap.raw
        if not stale and not unread:
            break
    return rows, newer


def open_changes(db: Session, character: Character) -> list[BridgeIntent]:
    """A character's changes on their way or given up, oldest first; its copy of the sheet is then the one they belong to."""
    return _open_changes(db, [character])[0][character.id]


def as_shown(db: Session, character: Character, summary: dict | None) -> dict | None:
    """The character's sheet as askdnd shows it (Brett, 2026-10-29: the page shows a change at once, marked until D&D
    Beyond has it): D&D Beyond's, with the changes on their way already made, and "sync" saying which marks are on
    their way ("on") or were given up to make by hand ("failed"); "ending" names conditions on their way off. A change
    D&D Beyond answered as saved (`_saved`) shows as made, unmarked. Without any, `summary` as it is."""
    if not summary or not character.id:
        return summary
    on_way, newer = _open_changes(db, [character])
    rows = on_way[character.id]
    summary = chars.character_summary(character) if character.id in newer else summary
    return _shown(character, summary, rows, _batches(db, on_way))


def as_shown_all(db: Session, characters: list[Character], summaries: list[dict | None]) -> list[dict | None]:
    """`as_shown` for several characters at once (Party, askdnd's table): their changes on the way read in one go, not
    one read a character (issue 77: Party was the slowest page on askdnd.ai)."""
    rows, newer = _open_changes(db, [ch for ch, s in zip(characters, summaries, strict=True) if s and ch.id])
    summaries = [chars.character_summary(ch) if ch.id in newer else s for ch, s in zip(characters, summaries, strict=True)]
    batches = _batches(db, rows)
    return [_shown(ch, s, rows.get(ch.id, []), [b for b in batches if b.character_id == ch.id]) if s and ch.id else s
            for ch, s in zip(characters, summaries, strict=True)]


def _not_undone(rows: list[BridgeIntent]) -> list[BridgeIntent]:
    """Open changes less those that failed and were undone since, each with what gives it back: they come to nothing, or
    to as much, on the next read (`_unsure`), so no page counts either. Nor an Undo whose number isn't worked out yet
    (`_worked_out`): it's held for a later value, and a page showed the old one over the newer. One that needs a person
    (the number was changed on D&D Beyond while its sheet was closed) is listed."""
    undone_ = {it.id for it in rows if it.state == "not_yet" and it.data.get("refunded")}
    return [it for it in rows if it.id not in undone_ and it.data.get("after") not in undone_
            and ("back" not in it.data or it.data.get("settled") or (it.state == "not_yet" and not it.data.get("quiet")))]


def _shown(character: Character, summary: dict, rows: list, batches: list[BridgeBatch] = ()) -> dict:
    """The sheet as shown, from its open changes (`rows`, oldest first) and the batches they went in. Those D&D Beyond
    answered as saved (`written`) are made like the rest, their fields marked only where a change not yet saved touches
    them too."""
    rows = _not_undone(rows)
    n = numbers(character) if rows else {}
    if not n:
        return summary
    vals, saved = _planned(n, rows, batches), written(batches)
    sync = {_mark(f): "failed" for it in rows if it.state == "not_yet" for f in plan([_as_dict(it)], n, every=True)[0]}
    if any(it.id in saved for it in rows if it.state != "not_yet"):
        unsaved = [_as_dict(it) for it in rows if it.state != "not_yet" and it.id not in saved]
        on = {f for d in unsaved for f in plan([d], n, every=True)[0] if f in vals}
    else:
        on = set(vals)
    sync |= {_mark(f): "on" for f in on}
    if not sync and not vals:
        return summary
    shown = summary
    if vals:
        raw = copy.deepcopy(n["raw"])
        for f, v in vals.items():
            ddb_fields.put(raw, f, v)
        try:
            shown = ddb.parse_character(raw)
        except ddb.DdbError:
            shown = summary
    # Conditions keep their places: one on its way off stays where it is (marked ending) until D&D Beyond has it gone
    # (or has answered that it saved that: then it's gone here too)
    real, planned = summary.get("conditions") or [], {c["name"]: c for c in shown.get("conditions") or []}
    had = {c["name"] for c in real}
    ending = [c["name"] for c in real if c["name"] not in planned and sync.get("cond:" + c["name"]) == "on"]
    conditions = [planned.get(c["name"], c) for c in real if c["name"] in planned or c["name"] in ending] + [
        c for n, c in planned.items() if n not in had]
    return {**shown, "conditions": conditions, "sync": sync, "ending": ending}


def _cond_field(f: str) -> bool:
    return f.startswith("condition:") or f == "exhaustion"


def outbox(db: Session, character: Character, by: str = "sheet", got: chars.Read | None = None) -> dict | None:
    """The batch the extension should make on this character's sheet now, or None. A new batch is built on askdnd's
    copy of the sheet when it's recent (COPY_SECONDS), else on a fresh read; either way the extension checks each total
    against what D&D Beyond has the moment before writing it. `by` "dm": the DM's browser makes it (`carried`), and
    its log line says so. The batch names its sheet (`ddb`): the page making it checks every request is for that one.
    A fresh read is made with the database let go (`chars.read_released`, which ends this lock), then everything here
    is looked at again under the lock with it (`got`), since another copy of the app may have moved on meanwhile (each
    change read again too: an Undo's note on one was saved over by the copy from before the read, issue 454).
    **What askdnd's copy alone would skip or delete, the extension checks first**: a read not kept (below) leaves a
    change that looks made already to the copy's word, so its number goes along to be compared (from and to the same:
    nothing is written, and a different one works the batch out again; issues 407 and 437), and a used-up item's
    removal goes with its uses to compare (issue 453: one put back on another device)."""
    _lock(db, character.id)
    if not awake(db)["awake"]:
        return None
    now = time.time()
    live = db.scalars(select(BridgeBatch).where(BridgeBatch.character_id == character.id,
                                                BridgeBatch.state.in_(("ready", "sending"))).order_by(BridgeBatch.id)).first()
    if live:
        if (live.state == "sending" and now - live.sent_at < SENDING_SECONDS) or now < live.next_at:
            return None  # the extension is on it, or it waits before trying again
        if live.state == "sending":  # taken but never answered for: that was a try too
            if live.attempts >= MAX_ATTEMPTS:
                _stop(db, live, f"The sheet didn't answer ({MAX_ATTEMPTS} tries).")
                return None
            live.attempts += 1
        live.state, live.sent_at = "sending", now
        _unwrite(db, live)  # (this try isn't written yet)
        for i in _intents_of(db, live):
            i.data = {**i.data, "by": by}
        return {"id": live.id, "ops": live.ops, "ddb": character.ddb_id, "attempt": live.attempts}
    snap = character.snapshot
    recent = bool(snap and snap.status != "error" and snap.fetched_at and now - snap.fetched_at.timestamp() < COPY_SECONDS)
    due = lambda: _due(db, list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state == "waiting")
                                           .order_by(BridgeIntent.id).execution_options(populate_existing=True))))
    waiting = due()
    touched = lambda n: {f for i in waiting for f in _fields(_as_dict(i), n)} if n else set()
    if got is None and (unread := _unread(db, character)) and (
            not recent or touched(numbers(character)) & {f for d in unread for f in d.get("want") or ()}):
        # weighed on the very read a batch is built on, never on the copy kept: put back on its way on one, then planned
        # on a newer read, a change its player had made by hand since went twice
        return outbox(db, character, by, chars.read_released(db, character))
    if not waiting and got is None:
        return None
    kept = True  # (whether the read asked for is askdnd's copy now)
    if got is not None:
        # D&D Beyond's public copy can be from before the write just confirmed (issue 366, Dec 16: an End planned on it
        # looked made already and was never sent; nothing reaches the extension to check then). Such a read isn't kept:
        # within JUST_WRITTEN of the write, nor within PUBLIC_TRAILS of a read from the sheet itself (`chars.store`), and
        # the batch is planned on askdnd's copy, whose totals the extension checks before writing.
        if _taken_before_a_write(db, character, got):
            character.snapshot.attempted_at, kept = got.at, False  # (asked: the refresh and the unwatched reader count it)
        else:
            kept = chars.store(db, character, got).fetched_at == got.at
    elif not recent:
        return outbox(db, character, by, chars.read_released(db, character))
    n = numbers(character)
    if not n:
        return None
    if got is not None:  # (what stopped is weighed on what the batch is built on: this read, or the copy when it isn't kept)
        _catch_up(db, character, n, touched(n))
        db.flush()
        waiting = due()
    if not waiting:
        return None
    dicts = [_as_dict(i) for i in waiting]
    if nothing := _nothing_to_end(dicts, n):  # (that end undone meanwhile: it waits for the end, `gifts.found_off`)
        waiting = [i for i in waiting if i.data.get("again") not in {aid for aid, _ in nothing}]
        dicts = [_as_dict(i) for i in waiting]
    target, _lines, impossible, extra = plan(dicts, n)
    left_out = set(plan(dicts, n, every=True)[0]) - set(target)  # the copy has these already, so nothing checks them
    if got is None and (impossible or left_out or (target.get("hp") or {}).get("removedHitPoints", 0) >= n["max"]):
        # what the extension's check doesn't cover: read fresh and work it out again (Nov 2: a copy a moment behind
        # D&D Beyond had no death save mark yet, so clearing the marks looked made already and was never sent)
        return outbox(db, character, by, chars.read_released(db, character))
    for d, why in impossible:  # (by identity: two drinks of the same potion are equal dicts)
        it = waiting[next(k for k, x in enumerate(dicts) if x is d)]
        it.state, it.error = "not_yet", why
    keep = [i for i in waiting if i.state == "waiting"]
    for i in keep:
        if i.kind == "use" and i.data.get("aid"):
            i.data = {**i.data, "nothing": _ending(i.data) in nothing}
    if keep and not kept:
        whole = plan([_as_dict(i) for i in keep], n, every=True)[0]
        target |= {f: whole[f] for f in sorted(left_out & set(whole)) if _comparable(character, f, whole[f], n, extra)}
    if keep and not target:  # D&D Beyond has the end state already (a change and its undo): nothing to write
        for i in keep:
            _went(db, i)
            _log(db, character.id, i.label, "live")
        return None
    if not keep:
        return None
    uses = {f: v for f in (f"charges:{i.data['item']}" for i in keep if i.kind == "remove_item" and i.data.get("used_up"))
            if f not in target and (v := _value(n, f)) is not None}  # (only compared: it goes with the item, so it's no total)
    snap = character.snapshot
    age = None if got is not None or not (snap and snap.fetched_at) else round(max(0.0, now - snap.fetched_at.timestamp()), 1)
    batch = BridgeBatch(character_id=character.id, intents=[i.id for i in keep], ops=_ops(character, uses | target, n, extra), copy_age=age,
                        before={f: _value(n, f) for f in target}, target=target, state="sending", attempts=1, sent_at=now,
                        next_at=0, check=keep[0].data.get("check", ""), names={f: ddb_fields.name(n["raw"], f) for f in uses | target})
    db.add(batch)
    for i in keep:  # (each intent's own fields: a batch stopped part way settles the ones D&D Beyond has)
        idle = i.kind == "hp" and _ending(i.data) in nothing  # (the heal of an Aid's end with nothing to take off: it goes with that end)
        i.state, i.data = "sending", {**i.data, "fields": [] if idle else _fields(_as_dict(i), n), "by": by}
    db.flush()
    return {"id": batch.id, "ops": batch.ops, "ddb": character.ddb_id, "attempt": batch.attempts}


def _ending(d: dict) -> tuple:
    """Which end of which Aid a change belongs to (a gift, and its first end, second…): ended, undone and ended again, one
    end's healing was taken for the other's, and dropped with it (issue 487)."""
    return d.get("aid"), d.get("end")


def _nothing_to_end(dicts: list[dict], n: dict) -> set[tuple]:
    """The ends of an Aid (`_ending`) that change nothing as they're sent: its part is off D&D Beyond already (`plan`'s floor)."""
    off = set()
    for k, d in enumerate(dicts):
        x = d["data"]
        if d["kind"] == "use" and x.get("aid") and "floor" in x:
            now = plan(dicts[:k], n)[0].get(x["field"], _value(n, x["field"])) or 0
            if now + x["delta"] < x["floor"]:
                off.add(_ending(x))
    return off


def _went(db: Session, it: BridgeIntent) -> None:
    """D&D Beyond has this change."""
    it.state = "live"
    if it.data.get("nothing"):  # (Aid's end, found off already: its Undo mustn't give back what it never took, issue 444)
        from app import gifts  # (it builds on this module)

        gifts.found_off(db, *_ending(it.data))


def _due(db: Session, waiting: list[BridgeIntent]) -> list[BridgeIntent]:
    """The waiting changes that may go now. One made `after` another (giving: the giver's copy goes only once D&D Beyond
    has the receiver's, Nov 3: a Rope left one sheet and didn't reach the other for 3 minutes) waits until that one is
    made; if that one is undone, so is this, and the item stays where it was."""
    _unsettle(waiting)
    out, held = [], False
    for it in sorted(waiting, key=lambda it: it.id):
        up = db.get(BridgeIntent, it.data["raise"], populate_existing=True) if it.data.get("raise") else None
        if up is not None and (up.state == "dismissed" or (up.state == "not_yet" and not _unsure(up))):
            up.state = it.state = "dismissed"  # (Aid ended before D&D Beyond refused its raise: nothing to take off, nor to try again)
            if it.kind == "hp":
                from app import gifts  # (it builds on this module)

                gifts.not_healed(db, *_ending(it.data))
            continue
        if it.state == "dismissed":
            continue
        held = held or (up is not None and _unsure(up))
        if held and (it.data.get("field") == "hpbonus" or {"again", "aid", "fit"} & set(it.data)):
            continue  # (Aid put on again waits behind the end before it: gone first, it was taken for that one's raise, issue
            # 492; and so does what that Aid's own end does to Hit Points, which goes with its end or not at all)
        if (up is not None and _unsure(up)) or _counts_before(db, it):
            continue  # (its raise waits for the next read of the sheet: gone first, the end took nothing off and Aid stayed on, issue 443)
        first = db.get(BridgeIntent, it.data["after"], populate_existing=True) if it.data.get("after") else None
        if first is not None and first.state == "dismissed":
            here = first.character_id == it.character_id  # (on the same sheet: Remove after the item's last use, a copy's refund)
            it.state, it.error = "dismissed", "Undone: the change before it was undone." if here else "Undone: the other sheet never got it, so it stays here."
            _log(db, it.character_id, f"{it.label}: undone, since " + ("the change before it was" if here else "the other sheet never got it"), "live")
        elif first is not None and first.data.get("refunded") and first.state == "not_yet" and not _unsure(first):
            it.state = "dismissed"  # (undone, and D&D Beyond then refused the payment: only coins of it that did go come back)
            dismiss(db, first.id)
        elif (first is None or first.state == "live") and _worked_out(db, it, first):
            out.append(it)
    return out


def _unsettle(waiting: list[BridgeIntent]) -> None:
    """What an Undo gives back is worked out afresh, all of them together, until it goes (`_worked_out`): kept from an
    earlier look, it overwrote a later value sent again since (the independent review of #686)."""
    for it in waiting:
        if it.data.get("settled") and not {"by", "stood"} & set(it.data):
            it.data = {k: v for k, v in it.data.items() if k != "settled"}


def _on(it: BridgeIntent, number: str) -> bool:
    """Whether a change is one to this number: a value set, a creature's Temporary Hit Points, or the character's own ("hp")."""
    return it.data.get("field") == number if it.kind == "set" else f"creature:{it.data.get('creature')}" == number if it.kind == "creature_hp" \
        else number == "hp" and it.kind in ("hp", "drink", "temp")


def _worked_out(db: Session, it: BridgeIntent, first: BridgeIntent | None) -> bool:
    """An Undo that gives a number back (`back`, `_other_way`), as it's about to go: its number is the changes D&D Beyond
    got, played again without the ones undone, whatever order they were undone in (issue 504). A value set stands over
    whatever was before it; a hit takes what it took. Temporary Hit Points move by the difference, so a hit since keeps its
    part. False while a value set, or one undone too, isn't known to be there or not; and when there's nothing to give back:
    a later value stands."""
    if "back" not in it.data or it.data.get("settled") or first is None:
        return True
    number, part = it.data["number"], None if it.kind == "set" else "temporaryHitPoints"
    rows = [x for x in db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == it.character_id, BridgeIntent.kind.in_(
        ("hp", "drink", "temp") if number == "hp" else (it.kind,))).order_by(BridgeIntent.id).execution_options(populate_existing=True)) if _on(x, number)]
    ways = {x.data["back"]: x for x in rows if "back" in x.data}
    # (`fit`, an Aid's Undo at 0 Hit Points, moves neither: left out, or it held an Undo up)
    rows = [x for x in rows if "back" not in x.data and x.state != "dismissed" and not x.data.get("fit")]

    def value(x: BridgeIntent):
        """What it sets the number to; None for a change by an amount."""
        return x.data.get("temp" if x.kind == "creature_hp" else "value")
    if any(_unsure(x) or (x.state in ("waiting", "sending") and (value(x) is not None or x.data.get("refunded"))) for x in rows):
        return False
    # (a value set again to what D&D Beyond holds is there too, though not ticked off till the next read)
    rows = [x for x in rows if x.state == "live" or (value(x) is not None and x.data.get("want") and x.data["want"] == x.data.get("was"))]

    def moved(x: BridgeIntent, end: str):
        v = (x.data.get("moved") or {}).get(end, {}).get(number)
        return v[part] or 0 if part and v else v
    if moved(first, "was") is None:
        return True  # (settled some other way: as it was when Undo was pressed)
    start, base = rows.index(first), moved(first, "was")
    # (the ones it was built on: not one undone, and given back, before this was made; the number was the same again by chance)
    before = lambda x: (way := ways.get(x.id)) is not None and way.state == "live" and way.id < first.id
    while start and not before(rows[start - 1]) and moved(rows[start - 1], "was") is not None and moved(rows[start - 1], "want") == base:
        start, base = start - 1, moved(rows[start - 1], "was")

    def left(without: set[int]):
        v = base
        for x in rows[start:]:
            if x.id in without:
                continue
            if value(x) is not None:
                v = value(x) if x.kind == "set" else int(value(x))
            else:
                v += int(x.data["delta"]) if x.kind == "temp" else (moved(x, "want") or 0) - (moved(x, "was") or 0)
        return max(0, v) if part else v
    card = {x.data.get("after") for x in rows} - set(ways)  # (undone by its card: what gave it back is one of these, and counts
    # by itself; not a hit undone from its row, whose Hit Points back comes after it too, issue 509)
    given = {x.id for x in rows if x.data.get("refunded") and x.id not in card and ((way := ways.get(x.id)) is None or way.data.get("settled") == "none"
                                                               or (way.data.get("settled") and way.state not in ("dismissed", "not_yet")))}
    # (a value undone by its card counts for nothing, nor does what gave it back: a value too, it stood over an earlier one's Undo)
    ids = {x.id for x in rows}
    given |= {i for x in rows if x.kind == "set" and x.data.get("after") in ids for i in (x.id, x.data["after"])}
    now, then = left(given), left(given | {first.id})
    if now == then:
        it.state, it.data = "dismissed", {**it.data, "settled": "none"}
        return False
    it.data = {**it.data, "settled": "sent", **({"value": then} if it.kind == "set" else {"temps" if it.kind == "creature_hp" else "delta": then - now})}
    return True


@event.listens_for(Session, "before_flush")
def _release(db: Session, flush_context, instances) -> None:
    """A change that went live releases the ones waiting for it (Give: the giver's copy once the receiver's sheet has it,
    `_due`): every page in the giver's campaign is told ("deliver", its D&D Beyond id), and the browser with that sheet
    open makes it at once, not at its next check every 30 seconds (review, Nov 4: the giver's card was the only nudge)."""
    went = [str(o.id) for o in db.dirty if isinstance(o, BridgeIntent) and o.id and o.state == "live"
            and inspect(o).attrs.state.history.has_changes()]
    if not went:
        return
    with db.no_autoflush:
        whose = db.scalars(select(Character).join(BridgeIntent, BridgeIntent.character_id == Character.id)
                           .where(BridgeIntent.state == "waiting", BridgeIntent.data["after"].astext.in_(went))).unique().all()
        for ch in whose:
            if ch.ddb_id:
                realtime.announce(db, ch.campaign_id, "deliver", ddb=str(ch.ddb_id))


def _intents_of(db: Session, b: BridgeBatch) -> list[BridgeIntent]:
    return list(db.scalars(select(BridgeIntent).where(BridgeIntent.id.in_(b.intents)).order_by(BridgeIntent.id)
                           .execution_options(populate_existing=True)))  # (as they are now: an Undo's note isn't saved over, issue 454)


THROUGH_DM = " (made through the DM)"  # a log line's end, when the DM's browser made it (D&D Beyond doesn't say who)


def _log_line(it: BridgeIntent) -> str:
    return it.label + (THROUGH_DM if it.data.get("by") == "dm" else "")


def made_through(db: Session, campaign: Campaign, hours: int = 6, limit: int = 5) -> list[dict]:
    """The newest changes the DM's browser made for this campaign's characters (the Live window's "Made through you")."""
    from app.models import CampaignCharacter

    since = datetime.now(UTC) - timedelta(hours=hours)
    rows = db.execute(select(Character.name, BridgeLog.text, BridgeLog.at).join(Character, Character.id == BridgeLog.character_id)
                      .join(CampaignCharacter, CampaignCharacter.character_id == Character.id)
                      .where(CampaignCharacter.campaign_id == campaign.id, CampaignCharacter.left_on.is_(None),
                             BridgeLog.at >= since, BridgeLog.text.endswith(THROUGH_DM))
                      .order_by(BridgeLog.id.desc()).limit(limit))
    return [{"name": name, "text": text.removesuffix(THROUGH_DM), "at": at} for name, text, at in rows]


def _settle(db: Session, b: BridgeBatch) -> None:
    b.state = "done"
    for it in _intents_of(db, b):
        _landed(db, b, it)
    character = db.get(Character, b.character_id)
    _recount(db, character, numbers(character), {f for f, v in b.target.items() if v != b.before.get(f)}, before=b.before)
    _check_step(db, b, True)


def _landed(db: Session, b: BridgeBatch, it: BridgeIntent) -> None:
    _went(db, it)
    _log(db, b.character_id, _log_line(it), "live")


# What an extension says of a request it doesn't know (ddb-page.js `WRITES`): one older than the change, e.g. preparing
# spells before 0.9.8 (Nov 3: Brett's own Chrome hadn't updated, and askdnd tried 3 times and said to make it by hand)
TOO_OLD = "That isn't a change askdnd may make"
OUT_OF_DATE = ("The askdnd extension in the browser making it is older than this change needs. Update it (chrome://extensions › "
               "Developer mode › Update; Chrome also does it within a few hours), then Try again.")


def delivered(db: Session, batch_id: int, ok: bool, error: str = "", conflicts: list[str] | None = None,
              fresh: chars.Read | None = None) -> None:
    """The extension's answer for a batch, then the read-back that decides it, field by field: the extension's own
    signed-in read right after writing (`fresh`) when it sends one, else D&D Beyond's public copy, a few times."""
    b = db.get(BridgeBatch, batch_id)
    if not b:
        return
    _lock(db, b.character_id)
    db.refresh(b)
    if b.state != "sending":
        return  # settled already (a pull got there first), or offered again
    character = db.get(Character, b.character_id)
    if conflicts:  # D&D Beyond changed in the moment since askdnd read it, and the extension wrote nothing
        # (read now: the next batch mustn't build on the copy that was out of date)
        stopped = list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == b.character_id, BridgeIntent.state == "not_yet")))
        if not _reread(db, b, character, fresh, wrote=b.attempts > 1):
            return
        n = _numbers(fresh.raw, fresh.summary) if fresh is not None and fresh.raw is not None else numbers(character)
        its = _intents_of(db, b)
        if n and b.attempts == 1:
            sent_again = [it for it in its if it.data.get("stood") and it.id not in _first_landed(its)]
            _weigh(db, character, n, sent_again, seen=True)
            stopped += sent_again
            its = [it for it in its if it.state == "sending"]
            b.intents = [it.id for it in its]
            db.flush()
            if not its:  # (all of it was there already)
                b.state = "replanned"
                return
        made, as_was = _apart(b, its, n)  # (an item gone already, or what a try before this one wrote: made)
        if b.attempts == 1:  # (what moved a number was one that had stopped, landed after all: this one is still to make, issue 485)
            theirs = {f for it in stopped if it.state == "live" for f in it.data.get("found") or ()}
            made -= {i for i, fs in _touched(b, its).items() if fs & theirs}
        # On the first try nothing was written by askdnd: the rest is worked out again from the new numbers. Later, what
        # D&D Beyond seems to have nothing of keeps its totals and is tried again: this read can be from before a write
        # that landed, and worked out again on it the damage went twice. A removal whose item's uses changed is new work.
        uses = {it.id for it in its if it.kind == "remove_item" and f"charges:{it.data['item']}" in conflicts}
        again, keep = ({it.id for it in its} - made, set()) if b.attempts == 1 else (as_was & uses, as_was - uses)
        if max((it.data.get("replans", 0) for it in its), default=0) >= MAX_ATTEMPTS:
            again = set()
        _part(db, b, f"D&D Beyond's {_say(conflicts, b)} changed while askdnd was writing it.", made, again, keep)
        return
    if not ok and error.startswith(TOO_OLD):  # an older extension refuses a change it doesn't know: trying again can't help
        _stop(db, b, OUT_OF_DATE)
        return
    if not ok:  # couldn't reach the sheet or D&D Beyond: try again later, on its own
        _again(db, b, error or "The change couldn't be made.")
        return
    now = {}
    # The extension's own read right after writing first, then D&D Beyond again a few times, a second apart: its servers
    # answer from copies that can disagree for a few seconds, the signed-in read too (Nov 3, the live runs: a read just
    # after attuning still said not attuned, and its last-changed stamp went back and forth)
    for attempt in range(4):
        if attempt:
            time.sleep(1)
        if not _reread(db, b, character, fresh if attempt == 0 else None):
            return
        # (the extension's own read-back decides by itself: askdnd's copy can be a newer read, of a change made since)
        n = _numbers(fresh.raw, fresh.summary) if attempt == 0 and fresh is not None and fresh.raw is not None else numbers(character)
        now = {f: _value(n, f) for f in b.target} if n else {}
        missing = [f for f, v in b.target.items() if now.get(f) != v]
        if not missing:
            break
    if not missing:
        _settle(db, b)
    elif any(now.get(f) != b.before.get(f) for f in missing):
        _stop(db, b, f"D&D Beyond's {_say(missing, b)} isn't what askdnd wrote or what it had before.", missing)
    else:
        # The first time, at once, while the extension is here to take it: D&D Beyond is often just slow to show it, and the
        # extension then finds it there and writes nothing (Oct 30: a Short Rest's Hit Point Die waited 5 seconds, then the
        # extension's next check, over 30 in all)
        _again(db, b, "D&D Beyond didn't keep it.", at_once=b.attempts == 1)


def _classes(data: dict) -> list[tuple]:
    """A sheet's classes, subclasses and levels: what its spell lists depend on."""
    return sorted((str((c.get("definition") or {}).get("id")), str((c.get("subclassDefinition") or {}).get("id")), c.get("level"))
                  for c in data.get("classes") or [] if isinstance(c, dict))


def fresh_read(db: Session, user: dict, character: Character, data, age=None, arrived: datetime | None = None) -> chars.Read | None:
    """The sheet as the extension just read it, signed in as the sheet itself reads it: never D&D Beyond's public copy,
    which can trail a save by minutes (Nov 3: a Soul Coin's use given back on D&D Beyond stayed spent in askdnd, and the
    bridge took it for its own write lost). It keeps the class spell lists askdnd's last read added (the sheet itself has
    none); a new class or level waits for a public read, which fetches them. Only this character's, only from its player or the DM (whose browser makes
    a closed sheet's changes), and only a sheet that parses; anything else is None and askdnd reads the public copy.
    `age`: how many milliseconds ago the sheet was read (extension 0.15.1), so the read is dated when it was taken, not
    when it arrived (issue 366, Dec 17: a read made as askdnd's write began waited behind another, arrived after the
    write's read-back, and replaced it, so an End looked made already), counted back from when its request arrived
    (`arrived`, before the route's own database work); one older than MAX_READ_AGE_MS is dated that far back. Older
    extensions send none: dated on arrival, as before."""
    if not isinstance(data, dict) or str(data.get("id")) != str(character.ddb_id) or not data.get("name"):
        return None
    if not (picks.can_edit(db, user, character) or is_dm(user) or is_admin(user)):
        return None
    if "askdnd" not in data:  # (what askdnd adds to a public read: each class's spell lists, for Prepare spells)
        kept = (character.snapshot.raw or {}) if character.snapshot else {}
        if "askdnd" not in kept or _classes(kept) != _classes(data):
            return None  # (a new class or level: the public read fetches its lists; Nov 3, Prepare spells lost them)
        data = {**data, "askdnd": kept["askdnd"]}
    try:
        got = chars.read(character.ddb_id, fetch=lambda _id: data)
    except Exception:  # (a sheet D&D Beyond never sent: nothing of it is kept)
        return None
    got.sheet = True  # (a public read for a while after it can be behind it: characters.PUBLIC_TRAILS)
    if isinstance(age, int | float) and not isinstance(age, bool) and age > 0 and math.isfinite(age):
        got.at = (arrived or got.at) - timedelta(milliseconds=min(age, MAX_READ_AGE_MS))  # (`characters.store` keeps no read older than its copy)
    return got if got.raw is not None else None


# The furthest back a read the extension sends is dated (`fresh_read`): a sheet's reads wait at most 10 seconds for a
# save or askdnd's own write to finish, then for the one before them to be sent; an older one is dated this far back
MAX_READ_AGE_MS = 60_000


def _reread(db: Session, b: BridgeBatch, character: Character, fresh: chars.Read | None = None, wrote: bool = True) -> bool:
    """Read the sheet with the database let go (or take the extension's `fresh` read), then hold the character again and
    keep the read. False when the batch was settled meanwhile (a pull or another copy of the app got there first). One
    that `wrote` nothing lets its requests go, so the read is weighed without it (`_written_since`)."""
    got = fresh or chars.read_released(db, character)
    _lock(db, b.character_id)
    db.refresh(b)
    if b.state != "sending":
        return False
    if not wrote:
        b.ops = []
        db.flush()
    chars.store(db, character, got, over_sheet=True)  # (looking for its own write: PUBLIC_TRAILS is for routine reads)
    return True


def _say(fs: list[str], b: BridgeBatch) -> str:
    return " and ".join(dict.fromkeys(b.names.get(f, "numbers") for f in fs))


def _again(db: Session, b: BridgeBatch, why: str, at_once: bool = False) -> None:
    if b.attempts >= MAX_ATTEMPTS:
        _stop(db, b, f"{why[:-1] if why.endswith('.') else why} ({MAX_ATTEMPTS} tries).")
        return
    b.state, b.error = "ready", why[:400]
    _unwrite(db, b)  # (its marks come back: ↻ trying again)
    b.next_at = 0 if at_once else time.time() + RETRY_SECONDS[min(b.attempts, len(RETRY_SECONDS) - 1)]
    b.attempts += 1


def _stop(db: Session, b: BridgeBatch, why: str, missing: list[str] | None = None) -> None:
    """The batch stops. What landed is made (never listed to make again): by the read-back's `missing` (the fields D&D
    Beyond doesn't hold as written), or without one by askdnd's copy (`_apart`). The others wait to be made by hand."""
    its = _intents_of(db, b)
    if missing is None:
        made = _apart(b, its, numbers(db.get(Character, b.character_id)), written_only=True)[0]
    else:
        # (a number only compared, 10 gp paid and 10 gp gained, says nothing itself: it goes by all it's shared with, issue 485)
        touched, wrote = _touched(b, its), {f for f, v in b.target.items() if v != b.before.get(f)}
        made = {i for i, fs in touched.items() if not (fs | _spread(touched, fs - wrote)) & set(missing)}
    _part(db, b, why, made, unread=missing is None)


def _first_landed(its: list[BridgeIntent]) -> set[int]:
    """The ones whose try before this batch turned out to be on the sheet while the batch was on its way (`_weighed`)."""
    return {it.id for it in its if (it.data.get("stood") or {}).get("made")}


def _there_already(db: Session, b: BridgeBatch, its: list[BridgeIntent]) -> None:
    """All of a batch was there before it went: made, though not by the batch, whose numbers say nothing then."""
    b.state = "replanned"
    for it in its:
        _landed(db, b, it)


def _part(db: Session, b: BridgeBatch, why: str, made: set[int], again: set[int] = frozenset(), keep: set[int] = frozenset(),
          unread: bool = False) -> None:
    """A batch taken apart, change by change (ids): the `made` ones are; the ones to try `again` wait to be worked out from
    D&D Beyond's numbers as they are now; the ones to `keep` stay in it, with the totals they had, for its next try; and
    the rest stop, listed to make by hand with why. `unread`: the sheet hasn't been read since, so nobody knows yet what
    of them is there."""
    its = _intents_of(db, b)
    found = _first_landed(its)
    made, again, keep = made | found, again - found, keep - found
    if len(made) == len(its):
        _there_already(db, b, its) if found else _settle(db, b)
        return
    left, n = [], numbers(db.get(Character, b.character_id))
    there = _in_part(b, {it.id for it in its} - made - again - keep, n)
    said = why + ("" if unread or made or any(there.values()) else " Nothing on the sheet changed.")
    for it in its:
        if it.id in made:
            _landed(db, b, it)
        elif it.id in again:
            if b.attempts == 1:  # (a later try: an earlier one may have been written, this read being from before it)
                _to_send(it)
            it.state = "waiting"
            it.data = {**it.data, "replans": it.data.get("replans", 0) + 1}
        elif it.id not in keep:
            it.state, it.error = "not_yet", said[:400]
            left.append(it)
    if left:
        for it in () if unread else left:
            it.data = {k: v for k, v in it.data.items() if k != "stood"}
        _note_stopped(n, left, there=there)
        for it in left if unread else ():
            it.data = {**it.data, "unread": time.time()}
        bad = {f for it in left for f in it.data.get("fields", b.target)}
        _check_step(db, b, False, why, [f for f in b.target if f not in bad])
    if made:
        db.flush()
        n = numbers(db.get(Character, b.character_id))
        _recount(db, db.get(Character, b.character_id), n, {f for f, v in b.target.items() if v != b.before.get(f) and n and _value(n, f) == v}, before=b.before)
    if keep:
        theirs = {f for fs in _touched(b, [it for it in its if it.id in keep]).values() for f in fs}
        theirs |= {f"charges:{it.data['item']}" for it in its if it.id in keep and it.kind == "remove_item"}  # (only compared)
        b.intents = [it.id for it in its if it.id in keep]
        b.ops = [op for op in b.ops if op["field"] in theirs]
        b.target, b.before = ({f: v for f, v in was.items() if f in theirs} for was in (b.target, b.before))
        _again(db, b, why)
        return
    b.state = "stopped" if left else "replanned"
    b.error = why[:400] if left else b.error


def heard(db: Session, character: Character, saved: bool = True, fresh: chars.Read | None = None) -> None:
    """A read of the sheet, after the extension heard it save (`saved`) or on its every-30-seconds pull: it settles any
    batch D&D Beyond now holds the totals of (so a lost "done" from the extension still gets confirmed). What D&D
    Beyond changed itself is logged by the read (`seen`)."""
    if saved:  # a person saved something on D&D Beyond: always read and recorded, and it counts as using it
        _health["heard_at"] = time.time()
        active(db)
    elif not fresh and not awake(db)["awake"]:
        return  # asleep: the background pull reads nothing from D&D Beyond (the extension's own read costs it nothing)
    got = fresh or chars.read_released(db, character)  # (with the database let go: D&D Beyond can take 15 seconds)
    _lock(db, character.id)
    if not saved and _taken_before_a_write(db, character, got):
        character.snapshot.attempted_at = got.at  # (asked: the refresh and the unwatched reader count it, as `store` does)
        return
    chars.store(db, character, got)
    n = numbers(character)
    if not n:
        return
    _catch_up(db, character, n)
    open_batches = list(db.scalars(select(BridgeBatch).where(BridgeBatch.character_id == character.id, BridgeBatch.state.in_(("sending", "ready")))))
    for b in open_batches:
        # (one that only compares is always as the copy has it: just the sheet's own read says it's there)
        if (fresh or b.target != b.before) and all(_value(n, f) == v for f, v in b.target.items()):
            _settle(db, b)


# How long after askdnd confirms a write a pull of the sheet that still shows the field as it was is taken for one
# made before the write landed (`_taken_before_a_write`)
JUST_WRITTEN = timedelta(seconds=20)


def _taken_before_a_write(db: Session, character: Character, got: chars.Read) -> bool:
    """The regular pull's read of the sheet, made just before askdnd's own write landed, can reach askdnd after the
    write's read-back confirmed it (issue 366, Dec 15: a condition's End sent nothing, as askdnd's copy no longer had
    the condition, and the next read put it back on Battle; the other way round it showed again for 2 seconds). A read
    is dated when it arrives, so it would replace the newer copy. A pull that shows a field a write confirmed in the last
    `JUST_WRITTEN` back at what it was before that write, while askdnd's copy has the write, is that older read: it
    isn't kept. Only pulls: a read after a person saved on the sheet is always kept at once (Brett, Nov 3: a use he
    gave back seconds after askdnd spent it is his; askdnd's own writes are never heard as saves)."""
    if got.raw is None:
        return False
    done = db.scalars(select(BridgeBatch).where(BridgeBatch.character_id == character.id, BridgeBatch.state == "done",
                                                BridgeBatch.updated_at > func.now() - JUST_WRITTEN)).all()  # (the database's clock, as updated_at)
    if not done:
        return False
    if character.snapshot is not None and not db.is_modified(character.snapshot):
        db.refresh(character.snapshot)  # (as it is now, under the lock: a read-back may have kept a newer copy meanwhile)
    kept, read = numbers(character), _numbers(got.raw, got.summary)
    if not kept or not read:
        return False
    return any(f in b.before and b.before[f] != v and _value(kept, f) == v and _value(read, f) == b.before[f]
               for b in done for f, v in b.target.items())


def seen(db: Session, character: Character, before: dict | None, after: dict, summary: dict | None) -> None:
    """Every read of a character from D&D Beyond (the bridge's, the party's refresh, a page opening) passes through
    here with askdnd's last copy (`before`) and the new one: whatever D&D Beyond changed itself goes in the log as
    "On D&D Beyond", whichever read saw it first. What askdnd is writing (or just wrote) isn't D&D Beyond's change."""
    _drop_ended(db, character, summary)
    if not before:
        return
    was, now = ddb_fields.tracked(before), ddb_fields.tracked(after)
    recent = db.scalars(select(BridgeBatch).where(BridgeBatch.character_id == character.id, BridgeBatch.sent_at > time.time() - 60)).all()
    wrote = {f: v for b in recent for f, v in b.target.items()}  # what askdnd wrote to each field this last minute
    rested = any(f.startswith("hitdice:") for f in wrote)  # askdnd's Short Rest restored what a Short Rest restores
    ours = {f for f in now if rested and f.split(":")[0] in ("uses", "spelluse", "pact", "slot", "charges")}
    # (a field askdnd just wrote, now at anything else, was changed on D&D Beyond after it: the player's, Nov 3)
    ours |= {f for f, v in wrote.items() if now.get(f) == v}
    hp_max = ddb_fields.max_hp(summary)
    lines = [ddb_fields.changed(after, f, was[f], v, hp_max) for f, v in now.items()
             if f in was and was[f] is not None and v != was[f] and f not in ours]
    for i in after.get("inventory") or []:  # a new row: added on D&D Beyond, unless askdnd just added one of these
        if isinstance(i, dict) and f"item:{i.get('id')}" not in was and f"add:{(i.get('definition') or {}).get('id')}" not in ours:
            lines.append(f"{ddb_fields.item_name(after, i.get('id'))} added (×{i.get('quantity')})")
    lines += [f"{ddb_fields.item_name(before, f[5:])} removed" for f in was if f.startswith("item:") and f not in now and f not in ours]
    if lines:
        _log(db, character.id, f"{character.name} (on D&D Beyond): " + ", ".join(lines), "seen")


def _drop_ended(db: Session, character: Character, summary: dict | None) -> None:
    """askdnd's own entry for a condition D&D Beyond holds (where it came from, how long it lasts) goes once D&D Beyond
    doesn't have it and no change askdnd is sending (or gave up to make by hand) is about it (review, 2026-10-29: one
    ended on D&D Beyond kept its reminders coming)."""
    if not character.conditions or summary is None:
        return
    there = {c["name"] for c in summary.get("conditions") or []}
    there |= {cond.from_field((it.data or {}).get("field", "")) for it in db.scalars(
        select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state.in_(OPEN), BridgeIntent.kind == "set"))}
    keep = [c for c in character.conditions if c.get("name") not in cond.ON_DDB or c.get("name") in there]
    if len(keep) != len(character.conditions):
        character.conditions = keep or None


def check(character: Character) -> list[dict]:
    """What askdnd just read from D&D Beyond, field by field, for the extension to compare with each open copy of the
    sheet: a copy holding anything else shows D&D Beyond's numbers (extension/askdnd-bridge/ddb-page.js `check`)."""
    return [{"read": ddb_fields.steps(f), "value": v} for f, v in fields(numbers(character)).items()]


def _held(db: Session, intent_id: int) -> BridgeIntent | None:
    """A change as it is now, its character held: of two presses at once (Undo and Undo, or Try again), the second finds
    what the first did, so what went is given back once."""
    if it := db.get(BridgeIntent, intent_id):
        _lock(db, it.character_id)
        db.refresh(it, ["state", "data"])
    return it


def _unsure(it: BridgeIntent) -> bool:
    """Whether a change that stopped may be on D&D Beyond all the same: its sheet hasn't been read since."""
    return it.state == "not_yet" and bool(it.data.get("unread") or it.data.get("quiet"))


def _maybe_there(it: BridgeIntent) -> bool:
    """Whether what an Undo gives back has to wait for the next read: it may be there (`_unsure`), and it was sent. One
    given up before it ever went (its sheet closed) isn't: the same change made by hand there meanwhile is theirs."""
    return _unsure(it) and "by" in it.data  # (`outbox` says who carries it as it goes)


def _left(db: Session, it: BridgeIntent, was: dict) -> None:
    """A listed change was undone or sent again: the ones listed beside it count without it (`_recount`)."""
    if was.get("want"):
        character = db.get(Character, it.character_id)
        db.flush()
        _recount(db, character, numbers(character), set(was["want"]), SimpleNamespace(id=it.id, data=was))


def retry(db: Session, intent_id: int) -> None:
    it = _held(db, intent_id)
    if it and it.state == "not_yet" and not it.data.get("refunded"):  # (undone since: Try again was pressed on a page from before)
        was, unsure = it.data, _unsure(it)
        by = it.data.get("by")
        _to_send(it)
        if unsure:  # (pressed before the sheet was read: it may be there already, so `delivered` weighs it as it stood)
            it.data = {**it.data, "stood": {k: was[k] for k in STOPPED_KEYS if k in was}, **({"by": by} if by else {})}
        else:
            _left(db, it, was)
        _unsettle([x for x in _waiting(db, db.get(Character, it.character_id)) if x is not it and "back" in x.data and _on(it, x.data["number"])])  # (an
        # earlier one's Undo waits for this again; not every Undo, or pages showed the undone values till the next send)


def dismiss(db: Session, intent_id: int) -> bool:
    """Undo a change that hasn't gone. Whether it's undone: not if it had just gone to the browser, or was made."""
    it = _held(db, intent_id)
    if it and it.data.get("refunded") and _maybe_there(it):
        return True  # (undone already: what's given back waits for the next read to say whether it went)
    if it and it.state in ("waiting", "not_yet"):
        it.state = "dismissed"
        _left(db, it, it.data)
        if back := {f: -d for f, d in (it.data.get("deltas") or {}).items() if f in (it.data.get("landed") or ())}:
            # (coins that went before the rest didn't: undone, they come back, or the gold was gone for nothing)
            add(db, db.get(Character, it.character_id), "coins", {"deltas": back, "said": "coins back"}, f"{it.label}: undone, what went comes back")
    return it is not None and it.state == "dismissed"


def undone(db: Session, ch: Character, change: int, drop: bool = False) -> int | None:
    """Whether an Undo gives back what this change took: once, and only what was taken (payments, issue 435; a potion, a
    spell's slot, a feature's points and their healing, issue 486: undone on its way, one that then failed gave back what
    never went). The change remembers it was undone; one D&D Beyond never got is dropped, with nothing to give back
    (None; what landed of one that went in part, `dismiss` gives back). One still on its way, or that failed with the
    sheet not read since (`_unsure`: it may be there all the same), is named (its id), so what's given back follows it, and
    goes only if it does (`_due`); with `drop`, one not sent yet is dropped too."""
    if not change:
        return 0  # (an Undo from before it said which change was its own)
    _lock(db, ch.id)  # (two presses at once: the second waits, then is told)
    it = db.get(BridgeIntent, change, populate_existing=True)
    if it is not None and it.character_id == ch.id and it.data.get("by_row"):  # (undone on its own row, `let_go`: this piece
        it.data = {k: v for k, v in it.data.items() if k != "by_row"}  # has its way back; the card's Undo goes on with the rest)
        return None
    if it is None or it.character_id != ch.id or it.data.get("refunded"):
        raise HTTPException(409, "That was undone already.")
    if it.state == "waiting" and it.data.get("stood"):  # (sent again before the sheet was read: it may be there already)
        _as_it_stood(it)
    it.data = {**it.data, "refunded": True}
    if not _maybe_there(it) and (it.state == "not_yet" or (drop and it.state == "waiting")):
        dismiss(db, it.id)
    if it.state == "dismissed":
        return None
    return it.id if it.state in ("waiting", "sending") or _maybe_there(it) else 0


def _follows_undone(db: Session, it: BridgeIntent) -> bool:
    """What an Undo gives back, while the change it undoes isn't settled yet: it goes, or is let go, with that one (`_due`)."""
    first = db.get(BridgeIntent, it.data["after"]) if it.data.get("after") else None
    return first is not None and bool(first.data.get("refunded")) and first.state in OPEN


def open_change(db: Session, ch: Character, change: int) -> bool:
    """Whether this change of theirs isn't settled yet: its Undo goes by what becomes of it, not by the number shown."""
    it = db.get(BridgeIntent, change, populate_existing=True)
    return it is not None and it.character_id == ch.id and it.state in OPEN


def give_back(db: Session, ch: Character, change: int, kind: str, data: dict, label: str) -> None:
    """An Undo's change the other way (`data`), for the one it reverses (`undone`): with it, after it, or not at all. A
    count goes back by what fits when it's sent (`undo`: some of it may be back by hand by then, issue 502)."""
    after = undone(db, ch, change, drop=True)
    data = {**data, "undo": True} if kind == "use" else data
    if after is None:
        _not_used_up(db, ch, kind, data)  # (never gone, or never made: the item has its use, so a Remove waiting on it stops too)
    else:
        add(db, ch, kind, {**data, **({"after": after} if after else {})}, label)


def _other_way(db: Session, it: BridgeIntent) -> list[tuple[str, dict]]:
    """What gives a stopped change back, from what it was to leave on the sheet: a count, an item, coins, Hit Points (a
    creature's too) or death saves, by as much as it moved them, so what's been changed since stays; or a value set, or
    Temporary Hit Points, whose number is worked out once every change to it is known to be there or not (`back`,
    `_worked_out`). None for the rest, let go as they are: a rest, a spell prepared, an item added or given to someone, a
    homebrew item taken back (its words aren't here), Aid's end, which its card undoes."""
    d, was, want = it.data, it.data.get("was") or {}, it.data.get("want") or {}
    if {"aid", "again", "raise", "fit", "extra", "after"} & set(d) or not want:
        return []
    out: list[tuple[str, dict]] = []
    if it.kind == "use":
        out.append(("use", {"field": d["field"], "delta": -d["delta"], "undo": True, **({"max": d["max"]} if "max" in d else {}),
                            **({"floor": was.get("hpbonus") or 0} if d["field"] == "hpbonus" else {})}))  # (Aid's raise: never into a bonus of their own)
    elif it.kind in ("item", "drink"):
        out.append(("item", {"item": d["item"], "delta": -d["delta"] if it.kind == "item" else 1, "name": d["name"]}))
    elif it.kind == "coins":
        out.append(("coins", {"deltas": {f: -n for f, n in d["deltas"].items()}, "said": "coins back"}))
    elif it.kind == "set" and was.get(d["field"]) is not None and not d["field"].startswith("customitem:"):
        out.append(("set", {"field": d["field"], "value": was[d["field"]], "back": it.id, "number": d["field"]}))
    elif it.kind == "death" and "death" in was and "death" in want:
        fail, success = (was["death"][k] - want["death"][k] for k in ("failCount", "successCount"))
        out.append(("death", {"fail": fail, "success": success}))
    elif it.kind == "creature_hp" and (f := f"creature:{d['creature']}") in was and f in want:
        about = {k: d[k] for k in ("creature", "name", "max") if k in d}
        if hurt := want[f]["removedHitPoints"] - was[f]["removedHitPoints"]:
            out.append(("creature_hp", {**about, "amount": hurt, "undo": True}))
        if gone := was[f]["temporaryHitPoints"] - want[f]["temporaryHitPoints"]:
            out.append(("creature_hp", {**about, "amount": 0, "temps": gone, "back": it.id, "number": f}))
    if it.kind in ("hp", "drink", "temp") and "hp" in was and "hp" in want:
        if hurt := want["hp"]["removedHitPoints"] - was["hp"]["removedHitPoints"]:
            out.append(("hp", {"amount": hurt, "undo": True}))
        if gone := was["hp"]["temporaryHitPoints"] - want["hp"]["temporaryHitPoints"]:
            out.append(("temp", {"delta": gone, "back": it.id, "number": "hp"}))
    return out


def let_go(db: Session, intent_id: int) -> bool:
    """Undo pressed on a change's own row (the Live window, the bridge page, Sync's Cancel). As `dismiss`, but one that
    stopped with its sheet not read since may be on D&D Beyond all the same: what gives it back follows it, as the corner
    card's Undo does, and goes only if it's there (issue 491: the slot stayed spent)."""
    it = _held(db, intent_id)
    if it and not it.data.get("refunded") and (_unsure(it) or (it.state == "waiting" and it.data.get("stood"))):
        if it.state == "waiting":
            _as_it_stood(it)
        if back := _other_way(db, it) if _maybe_there(it) else []:
            ch = db.get(Character, it.character_id)
            after = undone(db, ch, it.id)
            it.data = {**it.data, "by_row": True}
            for kind, data in back:
                add(db, ch, kind, {**data, "after": after}, f"{it.label}: undone")
            return True
    return dismiss(db, intent_id)


# ------------------------------------------------------------------ health


def round_trip(db: Session, character: Character, full: bool = False) -> None:
    """The pre-game check on the test character: 1 hit point and one Candle out, then back, each confirmed by
    read-back. `full` (Manage › askdnd › D&D Beyond bridge, after D&D Beyond changes its sheet): every kind of change
    the bridge makes that the test character can take, out and back. Queued like any change; the extension delivers it
    from the test character's open sheet. Putting it back depends only on the batch (its `check` and `before`), so a
    restart mid-check still puts Vi back as she was."""
    n = numbers(character) or {}
    item = next((i for i, name in (n.get("names") or {}).items() if name == TEST_ITEM and n["items"][i] > 0), None)
    _health["round_trip"] = {"state": "running", "at": _now(), "error": "", "full": full}
    add(db, character, "hp", {"amount": -1, "check": "out"}, "Check: 1 hit point taken")
    if item:
        add(db, character, "item", {"item": item, "delta": -1, "name": TEST_ITEM, "check": "out"}, f"Check: one {TEST_ITEM} taken")
    for kind, data in _every_change(n) if full and n else []:
        add(db, character, kind, {**data, "check": "out"}, "Check: " + describe(kind, data, n))


def _every_change(n: dict) -> list[tuple[str, dict]]:
    """One of each kind of change, on whatever the test character has (each goes back after)."""
    raw, now = n["raw"], fields(n)
    out = [("death", {"fail": 1}), ("set", {"field": "inspiration", "value": not now["inspiration"]}),
           ("set", {"field": "condition:1", "value": not now["condition:1"]}),
           ("set", {"field": "exhaustion", "value": 0 if now["exhaustion"] else 1}), ("use", {"field": "coin:gp", "delta": 1})]
    cls = next((c for c in raw.get("classes") or [] if (c.get("hitDiceUsed") or 0) < (c.get("level") or 0)), None)
    out += [("short_rest", {"spend": {str(cls["id"]): 1}})] if cls else []

    def first(prefix, ok=lambda f, v: True):
        return next((f for f, v in now.items() if f.startswith(prefix) and v is not None and ok(f, v)), None)
    for f in (first("slot:"), first("pact:", lambda f, v: (ddb_fields.pick(raw, ["pactMagic", {"level": f[5:]}]) or {}).get("available")),
              first("uses:", lambda f, v: ((ddb_fields.pick(raw, ["actions", "*", {"id": f[5:]}]) or {}).get("limitedUse") or {}).get("maxUses")),
              first("spelluse:"),
              first("charges:", lambda f, v: ((ddb_fields.pick(raw, ["inventory", {"id": f[8:]}]) or {}).get("limitedUse") or {}).get("maxUses", 0) > 1)):
        if f:
            out.append(("use", {"field": f, "delta": -1 if now[f] else 1}))
    canequip = lambda f, v: ((ddb_fields.pick(raw, ["inventory", {"id": f[9:]}]) or {}).get("definition") or {}).get("canEquip")
    for f in (first("equipped:", canequip), first("attuned:")):
        if f:
            out.append(("set", {"field": f, "value": not now[f]}))
    box = next((i for i in raw.get("inventory") or [] if (i.get("definition") or {}).get("isContainer")), None)
    thing = first("container:", lambda f, v: str(v) == str(raw.get("id")) and box and f[10:] != str(box["id"]))
    if box and thing:
        out.append(("set", {"field": thing, "value": box["id"]}))
    spare = next((c for c in ("cp", "sp", "ep", "pp") if (now.get(f"coin:{c}") or 0) >= 1), None)  # (not gold: it's gained above)
    if box and spare:  # a coin moved into a bag (app/coins.py)
        out.append(("coins", {"deltas": {f"coin:{spare}": -1, f"bagcoin:{box['id']}:{spare}": 1}, "said": f"1 {spare} moved into a bag"}))
    return out


def _check_step(db: Session, b: BridgeBatch, ok: bool, why: str = "", landed: list[str] = ()) -> None:
    if not b.check:
        return
    rt = _health.get("round_trip") or {"state": "running", "at": _now(), "error": ""}
    _health["round_trip"] = rt
    if not ok:
        rt.update(state="failed", error=why, done_at=_now())
        if b.check == "out":  # what the check did change goes back (the stopped field waits to be made by hand)
            character = db.get(Character, b.character_id)
            for f in landed:
                add(db, character, "set", {"field": f, "value": b.before[f]}, f"Check: {b.names.get(f, f)} back")
        b.check = ""
        return
    if b.check == "out":  # each field back as D&D Beyond had it before the check
        character = db.get(Character, b.character_id)
        for f, was in b.before.items():
            add(db, character, "set", {"field": f, "value": was, "check": "back"}, f"Check: {b.names.get(f, f)} back")
    elif b.check == "back":
        rt.update(state="passed", done_at=_now())


def read_check() -> dict:
    """Server-side, no sign-in: D&D Beyond still serves the test character with every field the bridge relies on."""
    try:
        d = ddb.fetch_character_json(TEST_DDB_ID)
        missing = [k for k in ("removedHitPoints", "temporaryHitPoints", "inventory") if k not in d]
        if "inventory" in d and not all({"id", "quantity"} <= set(i) for i in d["inventory"]):
            missing.append("each item's id and quantity")
        result = {"ok": not missing, "error": ("missing " + ", ".join(missing)) if missing else "", "at": _now(), "t": time.time()}
    except ddb.DdbError as e:  # (which sheet it tried, so it's clear what to fix: issue 127)
        result = {"ok": False, "error": f"{config.BRIDGE_TEST_NAME}'s sheet ({TEST_DDB_ID}) can't be read: {e}", "at": _now(), "t": time.time()}
    _health["read_check"] = result
    return result


def health(db: Session) -> dict:
    """One status for every page."""
    a = awake(db)
    rc = _health["read_check"]
    if a["awake"] and (not rc or time.time() - rc["t"] > READ_CHECK_SECONDS):
        rc = read_check()  # hourly, and only while awake
    rc = rc or {"ok": True, "error": "", "at": None, "t": 0}
    rt = _health["round_trip"]
    extension = time.time() - _health["extension_at"] < EXTENSION_FRESH_SECONDS
    rows = [(it.state, it.data) for it in _not_undone(db.scalars(select(BridgeIntent).where(BridgeIntent.state.in_(OPEN))).all())]
    stuck = sum(1 for s, d in rows if s == "not_yet" and not d.get("quiet"))
    waiting = sum(1 for s, d in rows if (s != "not_yet" or d.get("quiet")) and not d.get("check"))  # (waiting for its sheet counts as waiting)
    # Its state and its words without the name: the bridge's own page says them under its own name, other places with
    # it (`text`). Made apart, never cut from the sentence (issue 146).
    if not a["awake"]:
        state, said = "asleep", "asleep"
    elif not rc["ok"]:
        state, said = "off", rc["error"]
    elif rt and rt["state"] == "failed":
        state, said = "off", "check failed"
    elif stuck:
        state, said = "off", f"{stuck} didn't go through"
    elif rt and rt["state"] == "running":
        state, said = "wait", "checking…"
    elif waiting:
        state, said = "wait", f"{waiting} on the way"
    elif not extension:
        state, said = "wait", "extension not connected"
    elif rt and rt["state"] == "passed":
        state, said = "live", "working"  # (and when it was checked: checked_at, in the reader's own time)
    else:
        state, said = "live", "connected, not checked yet"
    text = ("D&D Beyond bridge · " if state == "asleep" else "D&D Beyond · ") + said
    working = state == "live" and bool(rt) and rt["state"] == "passed"
    todo = {"asleep": "It wakes as soon as someone opens askdnd or a sheet.",
            "off": ("Open that sheet on D&D Beyond: if it's gone or moved, set BRIDGE_TEST_DDB_ID on Railway to the test character's sheet; if it's there, make it Public. Then run the check."
                    if not rc["ok"] else f"Open {'those sheets' if stuck > 1 else 'that sheet'} in Chrome with the extension, or make the change by hand on D&D Beyond."
                    if stuck and not (rt and rt["state"] == "failed") else "Open the test character's sheet in Chrome with the extension, then run the check again."),
            "wait": "Open any D&D Beyond page in Chrome with the extension on." if not extension and not waiting and not (rt and rt["state"] == "running") else "",
            "live": "" if rt and rt["state"] == "passed" else "Run the check to be sure."}[state]  # (what to do, on Right now: Brett's pick BR1, Nov 25)
    word, tone = states.said(f"bridge:{state}")  # (the needs-you line's, as the page draws it: app.js keeps it current with these)
    return {"state": state, "word": word, "tone": tone, "text": text, "said": said, "todo": todo, "checked_at": rt["done_at"] if working else None, "awake": a, "read_check": {k: rc[k] for k in ("ok", "error", "at")}, "round_trip": rt,
            "extension": extension, "sheets": _health["sheets"] if extension else [], "test_ddb_id": TEST_DDB_ID,
            "heard_at": datetime.fromtimestamp(_health["heard_at"], UTC).isoformat() if _health["heard_at"] else None}


# ------------------------------------------------------------------ what pages show


TRYING = "trying"  # (a change's progress, `progress`: on, trying, behind, sheet, failed, written)


def progress(db: Session, character: Character, intents: list[BridgeIntent]) -> dict[int, dict]:
    """How each open change stands, in the words every place uses (Bridge Review, Nov 3): on its way, trying again (2 of
    3), behind the change before it (one batch at a time per character), waiting for another sheet's (Give), waiting
    for the sheet to open, or didn't go through. {intent id: {"state", "try", "of"}}."""
    batches = list(db.scalars(select(BridgeBatch).where(BridgeBatch.character_id == character.id, BridgeBatch.state.in_(("sending", "ready")))))
    out = {}
    for it in intents:
        if it.state == "not_yet":
            out[it.id] = {"state": "sheet" if _for_sheet(it) else "failed"}
            continue
        b = next((b for b in batches if it.id in b.intents), None)
        first = db.get(BridgeIntent, it.data["after"]) if not b and (it.data or {}).get("after") else None
        if b and _saved(b):  # (D&D Beyond answered it saved: shown as made while the read-back decides it)
            out[it.id] = {"state": "written"}
        elif first is not None and first.state != "live" and first.character_id == it.character_id:  # (Remove: after the item's last use, the same sheet's)
            out[it.id] = {"state": "behind"}
        elif first is not None and first.state == "not_yet":  # (the receiver's didn't go through: the Live window has it)
            out[it.id] = {"state": "other_failed"}
        elif first is not None and first.state != "live":  # (Give: the giver's copy goes once the receiver's sheet has it)
            out[it.id] = {"state": "other"}
        elif not b and _counts_before(db, it):
            out[it.id] = {"state": "behind"}
        elif b and b.attempts > 1:
            out[it.id] = {"state": TRYING, "try": b.attempts, "of": MAX_ATTEMPTS}
        else:
            out[it.id] = {"state": "behind" if not b and batches else "on"}
    return out


SAYS = {"on": "On its way", TRYING: "Trying again", "behind": "Waits for the change before it", "other": "Waits for the other sheet",
        "other_failed": "The other sheet's change didn't go through (the Live window has it)", "sheet": "Made once the sheet is open",
        "failed": "Didn't go through", "written": "On D&D Beyond"}


def says(p: dict) -> str:
    return f"{SAYS[p['state']]} ({p['try']} of {p['of']})" if p["state"] == TRYING else SAYS[p["state"]]


def follow(db: Session, character: Character, upto: int) -> dict:
    """How a change made from a page stands (the corner card follows it, app.js "following a change"): everything for
    this character up to it. Done once none is open; else the furthest behind of them."""
    its = list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.id <= upto,
                                                     BridgeIntent.state.in_(OPEN)).order_by(BridgeIntent.id)))
    its = _not_undone(its)
    if not its:
        return {"state": "done", "says": "On D&D Beyond"}
    ps = progress(db, character, its)
    failed = [it for it in its if ps[it.id]["state"] == "failed"]
    if not failed and any(p["state"] == "other_failed" for p in ps.values()):  # (its Try again and Undo are the other sheet's)
        return {"state": "failed", "says": SAYS["other_failed"], "error": "", "failed": []}
    if failed:
        return {"state": "failed", "says": "Didn't go through", "error": failed[-1].error,
                "failed": [{"id": it.id, "label": it.label} for it in failed]}
    order = ("sheet", TRYING, "other", "behind", "on", "written")
    p = min(ps.values(), key=lambda p: order.index(p["state"]))
    return {**p, "says": says(p)}  # ("written", every one D&D Beyond answered as saved: the card's ✓, still following)


def state(db: Session, character: Character, user: dict | None) -> dict:
    asleep = not awake(db)["awake"]  # (time to sleep settles what's waiting first, so the page shows it)
    summary = chars.character_summary(character)
    n = numbers(character)
    mine = open_ = list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == character.id, BridgeIntent.state.in_(OPEN))
                                   .order_by(BridgeIntent.id.desc())))
    # A change that only waits for its sheet to be open again shows as waiting: it's made by itself then (_catch_up), so
    # it isn't one to make by hand (that would make it twice)
    ps = progress(db, character, mine)
    mine = [i for i in _not_undone(mine) if ps[i.id]["state"] != "written"]  # (D&D Beyond answered it saved: as made, `_saved`)
    changes = [{"id": i.id, "label": i.label, "state": "waiting" if _for_sheet(i) else i.state, "error": i.error,
                "progress": ps[i.id]["state"], "says": says(ps[i.id])} for i in mine]
    undone_too = any(i.state == "not_yet" and i.data.get("refunded") for i in open_)
    stuck = [i for i in reversed(mine) if i.state == "not_yet" and not _for_sheet(i)]
    to_make = []
    if stuck and n and undone_too:  # (one of them undone, until the next read says whether it went: the others as they are without it)
        to_make = plan([_as_dict(i) for i in stuck], n)[1]
    elif stuck and n:  # the end state only, one line per number
        final = {}
        for i in stuck:
            final.update(i.data.get("want") or {})
        to_make = [_line(n, f, v) for f, v in final.items() if _value(n, f) != v]
        older = [_as_dict(i) for i in stuck if not i.data.get("want")]  # (from before the end results were kept)
        to_make += plan(older, n)[1] if older else []
    log = [{"text": r.text, "state": r.state, "at": r.at.isoformat() if r.at else _now()}
           for r in db.scalars(select(BridgeLog).where(BridgeLog.character_id == character.id).order_by(BridgeLog.id.desc()).limit(30))]
    hp = (summary or {}).get("hit_points") or {}
    items = [{"id": i, "name": name, "quantity": n["items"][i], "heals": HEALING[name]}
             for i, name in (n.get("names") or {}).items() if name in HEALING]  # exact counts (0 is 0)
    snap = character.snapshot
    return {"character": {"id": character.id, "name": character.name, "ddb_id": character.ddb_id, "test": character.ddb_id == TEST_DDB_ID},
            "can_act": picks.can_edit(db, user, character),
            "hp": {"current": hp.get("current"), "max": hp.get("max"), "temp": hp.get("temp")},
            "items": items, "changes": changes, "to_make": to_make, "log": log, "asleep": asleep,
            "read_at": snap.fetched_at.isoformat() if snap and snap.fetched_at else None}


# ------------------------------------------------------------------ routes


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _who(request: Request, db: Session) -> dict | None:
    """askdnd's own pages by their cookie, the extension by its key (checked again each time)."""
    user = current_user(request)
    if user:
        return user
    key = request.headers.get("x-askdnd-bridge", "")
    row = db.get(BridgeKey, _hash(key)) if key else None
    return {"email": row.email, "name": ""} if row and access.level(row.email) else None


def _signed_in(request: Request, db: Session) -> dict:
    _allowed()
    user = _who(request, db)
    if not user:
        raise HTTPException(401, "Open askdnd once in this browser, signed in, to connect the extension.")
    return user


def _mine(db: Session, request: Request, character_id: int) -> tuple[Character, dict]:
    user = _signed_in(request, db)
    character = db.get(Character, character_id)
    if not character or not picks.can_view(db, user, character) or not on_for(db, character):
        raise HTTPException(404)
    return character, user


def _by_ddb(db: Session, request: Request, ddb_id: str) -> tuple[Character, dict]:
    user = _signed_in(request, db)
    character = db.scalar(select(Character).where(Character.ddb_id == ddb_id, Character.copy_of_id.is_(None)).order_by(Character.id))
    if not character or not picks.can_view(db, user, character):
        raise HTTPException(404, "askdnd doesn't know this character.")
    if not on_for(db, character):
        raise HTTPException(404, "The D&D Beyond bridge isn't switched on for this character's campaign.")
    return character, user


def _json(body: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/bridge/connect")
def bridge_connect(request: Request, db: Session = Depends(get_db)):
    """An askdnd page you're signed in to hands the extension a key (askdnd.js); only its hash is stored."""
    _allowed()
    user = current_user(request)
    if not user:
        return _json({"error": "Sign in to askdnd first."}, 401)
    key, email = secrets.token_urlsafe(32), user["email"].lower()
    db.add(BridgeKey(key_hash=_hash(key), email=email))
    db.flush()
    for old in db.scalars(select(BridgeKey).where(BridgeKey.email == email).order_by(BridgeKey.created_at.desc()).offset(5)):
        db.delete(old)  # each browser's newest few; an older key stops working
    db.commit()
    return _json({"key": key})


def _newest_extension() -> str:
    """The extension's version in this copy of askdnd (extension/askdnd-bridge/manifest.json): the popup says when the
    one in the browser is older."""
    try:
        from pathlib import Path

        return json.loads((Path(__file__).resolve().parent.parent / "extension" / "askdnd-bridge" / "manifest.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return ""


EXTENSION_VERSION = _newest_extension()


@router.get("/bridge/links")
def bridge_links(request: Request, db: Session = Depends(get_db)):
    """What the bridge's icon in Chrome opens (Bridge Review, Nov 3: a status card): each of your characters, whether its
    sheet is open (or reached through the DM), its changes on their way and those that didn't go through, with its sheet
    and its page; the table; the newest extension."""
    user = _signed_in(request, db)
    me = picks.user_row(db, user)
    mine = list(db.scalars(select(Character).where(Character.owner_id == me.id, Character.ddb_id.is_not(None), Character.copy_of_id.is_(None)))) if me else []
    game = next((c.ddb_campaign_id for c in mine if c.ddb_campaign_id), None)
    out = []
    for c in mine:
        its = _not_undone(list(db.scalars(select(BridgeIntent).where(BridgeIntent.character_id == c.id, BridgeIntent.state.in_(OPEN)))))
        marks = [p["state"] for p in progress(db, c, its).values()]
        failed = marks.count("failed")  # (and one D&D Beyond answered as saved is as made: `_saved`)
        out.append({"name": c.name, "sheet": f"https://www.dndbeyond.com/characters/{c.ddb_id}", "page": f"/characters/{c.id}/battle",
                    "how": how(c) if on_for(db, c) else None, "on_way": len(marks) - failed - marks.count("written"), "failed": failed})
    return _json({"characters": out, "table": f"https://www.dndbeyond.com/games/{game}" if game else "", "version": EXTENSION_VERSION})


@router.post("/bridge/hello")
def bridge_hello(request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """The extension's report every 30 seconds: it's on, and which D&D Beyond sheets are open."""
    _signed_in(request, db)
    body = body if isinstance(body, dict) else {}
    _health["extension_at"], _health["sheets"] = time.time(), [str(s) for s in body.get("sheets", [])][:20]
    h = health(db)  # (its hourly read reaches D&D Beyond, and only while awake)
    db.commit()
    return _json(h)


@router.get("/bridge/health")
def bridge_health(request: Request, db: Session = Depends(get_db)):
    _signed_in(request, db)
    body = health(db)
    db.commit()  # (putting it to sleep when its time is up)
    return _json(body)


@router.post("/bridge/active")
def bridge_active(request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """Someone opened or used an askdnd page (app.js) or a D&D Beyond sheet (the extension, with `sheet`: an opened
    sheet is read when askdnd's copy is older than the party's refresh)."""
    _signed_in(request, db)
    sheet = str((body if isinstance(body, dict) else {}).get("sheet") or "")
    character = _by_ddb(db, request, sheet)[0] if sheet else None
    page_opened(db, character)
    return _json(health(db))


@router.post("/bridge/check")
def bridge_check(request: Request, db: Session = Depends(get_db)):
    """Run the pre-game round trip on the test character (the extension delivers it from its open sheet)."""
    character, user = _by_ddb(db, request, TEST_DDB_ID)
    if not picks.can_edit(db, user, character):
        raise HTTPException(403, "Only the test character's player runs the check.")
    reach(character, "Open the test character's D&D Beyond sheet in Chrome with the askdnd bridge to run the check.")
    full = bool(request.query_params.get("full"))
    if full and not is_admin(user):
        raise HTTPException(403, "Checking everything is for admins.")
    round_trip(db, character, full)
    db.commit()
    return _json(health(db))


@router.get("/bridge/state/{character_id:int}")
def bridge_state(character_id: int, request: Request, db: Session = Depends(get_db)):
    character, user = _mine(db, request, character_id)
    body = state(db, character, user)
    db.commit()
    return _json(body)


@router.get("/bridge/by-ddb/{ddb_id}")
def bridge_by_ddb(ddb_id: str, request: Request, db: Session = Depends(get_db)):
    try:
        character, user = _by_ddb(db, request, ddb_id)
    except HTTPException as e:
        return _json({"error": e.detail}, e.status_code)
    return _json(state(db, character, user))


@router.post("/bridge/outbox/{ddb_id}")
def bridge_outbox(ddb_id: str, request: Request, db: Session = Depends(get_db)):
    """The extension, with this character's sheet open, collects what to make there now (or nothing)."""
    character, user = _by_ddb(db, request, ddb_id)
    if picks.can_edit(db, user, character):  # the character's own player's browser, from its open sheet
        sheet_is_open(db, character)  # (asking for work: its sheet is open)
        batch = outbox(db, character)
    elif not own_sheet(character) and carried(character) and is_dm(user, character.campaign_id):
        batch = outbox(db, character, by="dm")  # its sheet is closed: its DM's browser, from any D&D Beyond page
    else:
        return _json({"batch": None})
    db.commit()
    return _json({"batch": batch})


CARRY_EVERY = 5  # seconds between a carrying browser's checks (/bridge/carry)
CARRY_MARK = timedelta(seconds=20)  # the DM's browser is marked as here at most this often (it counts for live.REACH)
CARRY_GRACE = timedelta(seconds=10)  # after a browser's last D&D Beyond page closes: another of the DM's browsers
                                     # still carrying marks it again first (CARRY_EVERY), so pills don't flick to red
CARRY_READ = 60  # seconds: a closed sheet the DM carries is read from D&D Beyond at most this often from /bridge/carry
_carry_read: dict[int, float] = {}


def _carries_for(db: Session, user: dict) -> list[Campaign]:
    """The campaigns this person is the DM of, with the DM as a backup on (the roles askdnd keeps in memory pick them, so
    the many ticks from players' browsers read no campaign at all)."""
    ids = [c["id"] for c in access.campaigns_for(user.get("email")) if is_dm(user, c["id"])]
    return [c for c in db.scalars(select(Campaign).where(Campaign.id.in_(ids)).order_by(Campaign.id)) if backup_on(c)] if ids else []


def _party(db: Session, campaign: Campaign) -> list[Character]:
    from app.models import CampaignCharacter

    return list(db.scalars(select(Character).join(CampaignCharacter, CampaignCharacter.character_id == Character.id)
                           .where(CampaignCharacter.campaign_id == campaign.id, CampaignCharacter.left_on.is_(None),
                                  Character.ddb_id.is_not(None), Character.copy_of_id.is_(None)).order_by(Character.id)))


@router.post("/bridge/carry")
def bridge_carry(request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """The extension, from a browser with `pages` D&D Beyond pages open (0: the last one closed). For each campaign this
    person is the DM of with the backup on, it's here while it has a page open, and makes the changes of a character
    whose own sheet is closed (`carried`). Answers which of those sheets have a change waiting now, and how soon to ask
    again (0: it carries for no campaign; it asks again within the minute, in case that changes). When the last page
    closes, the mark runs out within CARRY_GRACE rather than at once: another of the DM's browsers may still carry."""
    user = _signed_in(request, db)
    pages = body.get("pages") if isinstance(body, dict) else 0
    pages = pages if isinstance(pages, int) and pages > 0 else 0
    sheets: list[str] = []
    campaigns = _carries_for(db, user)
    now = datetime.now(UTC)
    for campaign in campaigns:
        was = dm_here(campaign)
        if not pages:
            if was:
                campaign.backup_heard_at = min(campaign.backup_heard_at, now - live.REACH + CARRY_GRACE)
        elif not was or now - campaign.backup_heard_at >= CARRY_MARK:
            campaign.backup_heard_at = now
        party = _party(db, campaign)
        if was != dm_here(campaign):  # the party's pills change colour: yellow for each closed sheet, or back
            for ch in party:
                if not own_sheet(ch):
                    realtime.announce(db, campaign.id, "character", id=ch.id)
        if not pages:
            continue
        for ch in party:
            if own_sheet(ch) or not carried(ch, campaign):
                continue
            if db.scalar(select(BridgeIntent.id).where(BridgeIntent.character_id == ch.id, BridgeIntent.state == "not_yet",
                                                       or_(BridgeIntent.data["quiet"].astext == "true", BridgeIntent.data["unread"].astext.is_not(None))).limit(1)) \
                    and time.time() - _carry_read.get(ch.id, 0) >= CARRY_READ:
                _carry_read[ch.id] = time.time()
                heard(db, ch, saved=False)  # (one that gave up while no one could reach the sheet is made now, and one that failed is weighed: _catch_up)
            if db.scalar(select(BridgeIntent.id).where(BridgeIntent.character_id == ch.id,
                                                       BridgeIntent.state.in_(("waiting", "sending"))).limit(1)):
                sheets.append(ch.ddb_id)
    db.commit()
    return _json({"sheets": sheets, "every": CARRY_EVERY if pages and campaigns else 0})


@router.post("/bridge/delivered/{batch_id:int}")
def bridge_delivered(batch_id: int, request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """The extension made a batch (or couldn't): settled with its read-back (a plain route: that waits on D&D Beyond)."""
    arrived = datetime.now(UTC)  # (a read it carries is dated back from here: `fresh_read`)
    user = _signed_in(request, db)
    body = body if isinstance(body, dict) else {}
    b = db.get(BridgeBatch, batch_id)
    character = db.get(Character, b.character_id) if b else None
    # only a browser the outbox could have given it to settles it (the outside review's C3, Nov 10): its own player's,
    # or its DM's carrying it; anyone else signed in can't mark another's change made or failed
    if not character or not (picks.can_edit(db, user, character) or is_dm(user, character.campaign_id)):
        raise HTTPException(404, "askdnd doesn't know this change.")
    fresh = fresh_read(db, user, character, body.get("data"), body.get("age"), arrived) if character else None
    delivered(db, batch_id, bool(body.get("ok")), str(body.get("error") or "")[:200], [str(c) for c in body.get("conflicts") or []], fresh)
    db.commit()
    return _json({"ok": True})


def wrote(db: Session, b: BridgeBatch, character: Character, attempt) -> None:
    """D&D Beyond answered the batch's writes as saved (extension 0.15.0 says so before its read-back): its marks clear
    now (`_saved`), and open pages redraw. Only a batch on its way, for the try on its way now (`attempt`, as `outbox`
    handed it out: a late word from an earlier try says nothing of this one), once; anything else is left as it is."""
    _lock(db, b.character_id)
    db.refresh(b)
    if b.state != "sending" or b.written_at is not None or attempt != b.attempts:
        return
    b.written_at = time.time()
    realtime.announce(db, character.campaign_id, "character", id=character.id)


@router.post("/bridge/written/{batch_id:int}")
def bridge_written(batch_id: int, request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """The extension's word that D&D Beyond took a batch's writes, ahead of its read-back (/bridge/delivered decides it)."""
    user = _signed_in(request, db)
    b = db.get(BridgeBatch, batch_id)
    character = db.get(Character, b.character_id) if b else None
    # (who may: as /bridge/delivered, the browsers the outbox could have given it to)
    if not character or not (picks.can_edit(db, user, character) or is_dm(user, character.campaign_id)):
        raise HTTPException(404, "askdnd doesn't know this change.")
    attempt = body.get("attempt") if isinstance(body, dict) else None
    wrote(db, b, character, attempt if isinstance(attempt, int) and not isinstance(attempt, bool) else None)
    db.commit()
    return _json({"ok": True})


@router.post("/bridge/heard/{ddb_id}")
def bridge_heard(ddb_id: str, request: Request, pull: int = 0, body=web.JsonBody, db: Session = Depends(get_db)):
    """The sheet saved a change (the extension heard it), or the extension's regular pull (`?pull=1`). A newer extension
    sends the sheet as it just read it, signed in (`data`), and how long ago (`age`, ms): askdnd keeps that instead of
    reading D&D Beyond's public copy."""
    arrived = datetime.now(UTC)  # (a read it carries is dated back from here: `fresh_read`)
    character, user = _by_ddb(db, request, ddb_id)
    if picks.can_edit(db, user, character):  # (a copy open in the DM's browser isn't its own sheet: the DM carries it)
        sheet_is_open(db, character)
    body = body if isinstance(body, dict) else {}
    heard(db, character, saved=not pull, fresh=fresh_read(db, user, character, body.get("data"), body.get("age"), arrived))
    db.commit()
    return _json({**state(db, character, user), "check": check(character)})


@router.post("/bridge/fight/{game_id}")
def bridge_fight(game_id: str, request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """The extension, on an open D&D Beyond VTT page, says what the fight is now (app/fight.py; it only listens).
    Taken from anyone at that campaign's table, where the campaign has the bridge."""
    from app import fight, timing

    user = _signed_in(request, db)
    arrived = request.scope.get(timing.CAME)
    if not isinstance(body, dict):
        return _json({"ok": False, "changed": False})  # (not a report: a fight only ends when it's said to)
    told = body.get("fight")
    changed = False
    for campaign in fight.campaigns_for(db, game_id[:40]):
        if not _follows(user, campaign):
            continue
        # The last VTT tab for this game closed in that browser. Only the DM's ends the fight here: a player closing
        # theirs mid-fight leaves it on (review, 2026-10-29), and a fight nobody hears any more goes after fight.STALE
        if body.get("closed"):
            if is_dm(user, campaign.id) or is_admin(user):
                changed = fight.heard(db, campaign, None, arrived=arrived) or changed
            continue
        changed = fight.heard(db, campaign, told if isinstance(told, dict) else None, arrived=arrived,
                              page=str(body.get("page") or "")[:20], n=body.get("n") if type(body.get("n")) is int else None) or changed
    db.commit()
    return _json({"ok": True, "changed": changed})


@router.post("/bridge/vtt/{game_id}")
def bridge_vtt(game_id: str, request: Request, db: Session = Depends(get_db)):
    """The extension, on an open D&D Beyond VTT page, asks every few seconds (0.12.0): the initiative numbers askdnd
    wants in that game's combat sidebar (app/initiative.py), which the page sets with D&D Beyond's own message. Only the
    DM's page (or an admin's) is given any, as only the DM changes the order there; anyone else's asks once a minute."""
    from app import fight, initiative

    user = _signed_in(request, db)
    sets: list[dict] = []
    every = initiative.IDLE
    for campaign in fight.campaigns_for(db, game_id[:40]):
        if not _follows(user, campaign) or not initiative.on(campaign) or not (is_dm(user, campaign.id) or is_admin(user)):
            continue
        every = initiative.TICK
        now = datetime.now(UTC)
        if not campaign.vtt_heard_at or now - campaign.vtt_heard_at >= timedelta(seconds=10):
            campaign.vtt_heard_at = now
        sets += initiative.due(campaign.fight)
    db.commit()
    return _json({"sets": sets, "every": every})


def _follows(user: dict, campaign) -> bool:
    from app import vtt

    return vtt.on(campaign, "ddb_bridge") and (is_admin(user) or bool(access.role(user["email"], campaign.id)))


@router.get("/bridge/games")
def bridge_games(request: Request, db: Session = Depends(get_db)):
    """The D&D Beyond games the extension may tell askdnd about: those of this person's campaigns with the bridge."""
    from app import fight

    user = _signed_in(request, db)
    return _json({"games": fight.games_for(db, user, lambda c: _follows(user, c))})


@router.post("/bridge/closed/{ddb_id}")
def bridge_closed(ddb_id: str, request: Request, db: Session = Depends(get_db)):
    """The last open copy of this character's sheet in the extension's browser closed: not in step through it now
    (the Live pill says so at once, not after live.REACH)."""
    character, user = _by_ddb(db, request, ddb_id)
    if not picks.can_edit(db, user, character):  # the DM closing their copy: its own sheet may well be open still
        return _json({"ok": True})
    character.sheet_heard_at = None
    realtime.announce(db, character.campaign_id, "character", id=character.id)  # (open pages' pills and roll windows)
    db.commit()
    return _json({"ok": True})


@router.post("/bridge/hp/{character_id:int}")
def bridge_hp(character_id: int, request: Request, amount: int = Form(0), db: Session = Depends(get_db)):
    """Take damage or heal (+ heals, - damage), for trying the bridge on any character."""
    character, user = _mine(db, request, character_id)
    if not picks.can_edit(db, user, character):
        raise HTTPException(403)
    reach(character)
    if amount:
        dying = _at_0(db, character)
        add(db, character, "hp", {"amount": amount}, f"{character.name} {'healed' if amount > 0 else 'took'} {abs(amount)}")
        _back_up(db, character, dying, amount)
        db.commit()
    return _made(db, character, user)


def _at_0(db: Session, character: Character) -> bool:
    from app import death_saves

    return death_saves.state(as_shown(db, character, chars.character_summary(character))) is not None


def _back_up(db: Session, character: Character, was_at_0: bool, healed: int) -> None:
    """Healing from 0 Hit Points here too, not only in the hit points window (review, 2026-10-29): Unconscious ends and
    the death save marks clear (app/death_saves.py up)."""
    from app import death_saves

    if was_at_0 and healed > 0:
        death_saves.up(db, character, 0, f"{character.name}: back up from 0")


def _made(db: Session, character: Character, user: dict, **more) -> JSONResponse:
    """A change made through the bridge's own routes (the panel beside the sheet, a corner card's Try again or Undo): its
    state, the page and its panels told (web.changed), and the extension told to make it now (app.js "bridgeDeliver")."""
    out = _json({**state(db, character, user), **more})
    out.headers["HX-Trigger"] = web.changed(character, deliver=True)
    return out


# ------------------------------------------------------------------ rolls made on D&D Beyond


ROLL_KINDS = {"check": "check", "save": "save", "to hit": "attack", "damage": "damage", "heal": "heal"}


def _dice(roll: dict) -> dict | None:
    """A roll from D&D Beyond's game log as a Table rolls row's numbers, or None if it isn't one."""
    r = (roll.get("rolls") or [None])[0]
    if not isinstance(r, dict):
        return None
    try:
        sets = r["diceNotation"]["set"]
        dice = [int(d["dieValue"]) for s in sets for d in s["dice"]]
        constant, total = int(r["diceNotation"].get("constant") or 0), int(r["result"]["total"])
        formula = "+".join(f"{s['count']}{s['dieType']}" for s in sets) + (f"{constant:+d}" if constant else "")
    except (KeyError, TypeError, ValueError):
        return None
    kind = ROLL_KINDS.get(str(r.get("rollType") or "").lower(), "dice")
    how = str(r.get("rollKind") or "").lower()
    mode = "adv" if "advantage" in how and "dis" not in how else "dis" if "disadvantage" in how else "normal"
    kept = None
    if kind in table_rolls.D20_KINDS and dice:
        kept = max(dice) if mode == "adv" else min(dice) if mode == "dis" else dice[0]
    return {"label": " ".join(str(roll.get("action") or "Roll").split())[:120], "kind": kind, "formula": formula[:40], "dice": dice,
            "kept": kept, "modifier": constant, "total": total, "mode": mode, "crit": "critical" in how}


JOIN_SECONDS = 120  # a D&D Beyond damage roll joins its attack when it comes this soon after


def _attack_for(db: Session, campaign_id: int, row: dict) -> int | None:
    """The attack a damage roll from D&D Beyond belongs to, or None. D&D Beyond rolls them separately and doesn't link
    them (Brett, 2026-10-29: show them as one where that takes no guessing): the damage joins the attack only when it's
    the same roller's very next roll (the same character, or the same monster), for the same attack by name, to the
    same people, within two minutes, and the attack has no damage yet. Anything else stays a roll of its own."""
    if row.get("kind") != "damage":
        return None
    who = (TableRoll.character_id == row["character_id"]) if row.get("character_id") else \
        (TableRoll.character_id.is_(None) & (TableRoll.who == row.get("who", "")))
    last = db.scalar(select(TableRoll).where(TableRoll.campaign_id == campaign_id, TableRoll.parent_id.is_(None), who)
                     .order_by(TableRoll.id.desc()).limit(1))
    if not last or last.kind != "attack" or not last.ddb_roll_id or last.label != row.get("label") or last.visibility != row.get("visibility"):
        return None
    if not last.created_at or (datetime.now(UTC) - last.created_at).total_seconds() > JOIN_SECONDS:
        return None
    if db.scalar(select(TableRoll.id).where(TableRoll.parent_id == last.id, TableRoll.kind == "damage")):
        return None
    return last.id


def _record(db: Session, campaign_id: int | None, rid: str, row: dict) -> TableRoll | None:
    """Into Table rolls once: a roll heard on two sheets (or twice on one) is the same roll (its id on D&D Beyond). A
    damage roll right after its attack joins it, as askdnd's own attack and damage show together (_attack_for)."""
    if not rid or not campaign_id or db.scalar(select(TableRoll.id).where(TableRoll.ddb_roll_id == rid)):
        return None
    t = TableRoll(campaign_id=campaign_id, ddb_roll_id=rid, parent_id=_attack_for(db, campaign_id, row), **row)
    try:
        with db.begin_nested():
            db.add(t)
    except IntegrityError:  # (another sheet's copy got there first)
        return None
    realtime.announce(db, campaign_id, "rolls")
    return t


def heard_roll(db: Session, character: Character, user_id: int | None, roll: dict) -> TableRoll | None:
    """A roll made on the character's own D&D Beyond sheet (Brett, 2026-10-27: heard on the sheet, the way Beyond20 does)
    goes into Table rolls, marked "on D&D Beyond", so a roll made there by habit still reaches the table (askdnd's own
    rolls go the other way, app/gamelog.py, and aren't heard back). Each is recorded once (its id there); who sees it
    follows who it was rolled to on D&D Beyond (everyone, the DM, or just the roller)."""
    row = _dice(roll)
    if not row:
        return None
    # Rolled to one person on D&D Beyond: to self (the target is the roller) or to the DM (anyone else)
    to = "table" if roll.get("scope") != "userId" else "self" if str(roll.get("target") or "") in ("", str(roll.get("user") or "")) else "dm"
    return _record(db, character.campaign_id, str(roll.get("id") or "")[:60],
                   {**row, "character_id": character.id, "user_id": user_id, "visibility": to})


def heard_in_game(db: Session, hearer: Character, message: dict) -> TableRoll | None:
    """A roll someone else made in the game, heard on a player's open sheet (step 5.4, Brett 2026-10-28): D&D Beyond's game
    log brings every sheet in the game the rolls made there. The DM's for a monster go into Table rolls as that
    monster's ("Ogre"), with the damage type its attack in the campaign's rules data names (D&D Beyond's roll doesn't
    carry one), so a player can apply the hit; a roll for a character at the table made elsewhere (the encounter's
    page) goes in as that character's. Others' plain dice stay out (whose they are isn't known), and so do askdnd's own
    rolls sent to the Game Log (app/gamelog.py): Table rolls has them already."""
    if message.get("source") == "askdnd":
        return None
    d, ctx = message.get("data") or {}, (message.get("data") or {}).get("context") or {}
    roll = {"id": d.get("rollId"), "action": d.get("action"), "rolls": d.get("rolls")}
    rid, what, campaign = str(d.get("rollId") or "")[:60], str(message.get("entityType") or ""), hearer.campaign_id
    if what == "character":
        ch = db.scalar(select(Character).where(Character.ddb_id == str(message.get("entityId")), Character.copy_of_id.is_(None)))
        if not ch or ch.campaign_id != campaign or message.get("messageScope") != "gameId":
            return None
        return heard_roll(db, ch, ch.owner_id, {**roll, "scope": "gameId"})
    if what != "monster":
        return None
    row = _dice(roll)
    if not row:
        return None
    name = " ".join(str(ctx.get("name") or "A monster").split())[:80]
    if row["kind"] == "damage":
        from app import hit_points
        kind, kind_from = hit_points.attack_type(db, campaign, name, row["label"])
        row["parts"] = [{"label": row["label"], "kind": kind, "kind_from": kind_from, "formula": row["formula"], "dice": row["dice"],
                         "total": row["total"]}]
    return _record(db, campaign, rid, {**row, "who": name, "visibility": "table" if message.get("messageScope") == "gameId" else "dm"})


@router.post("/bridge/roll/{ddb_id}")
def bridge_roll(ddb_id: str, request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """The extension heard a roll on this character's D&D Beyond sheet. Only the character's own player's browser
    records it (like the outbox)."""
    character, user = _by_ddb(db, request, ddb_id)
    if not picks.can_edit(db, user, character):
        return _json({"ok": False})
    me = picks.user_row(db, user)
    row = heard_roll(db, character, me.id if me else None, body) if isinstance(body, dict) else None
    db.commit()
    return _json({"ok": row is not None})


@router.post("/bridge/others-roll/{ddb_id}")
def bridge_others_roll(ddb_id: str, request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """The extension heard someone else's roll in the game on this character's sheet (heard_in_game). Only the
    character's own player's browser passes them on."""
    character, user = _by_ddb(db, request, ddb_id)
    if not picks.can_edit(db, user, character):
        return _json({"ok": False})
    row = heard_in_game(db, character, body) if isinstance(body, dict) else None
    db.commit()
    return _json({"ok": row is not None})


# ------------------------------------------------------------------ changes from askdnd's pages


SETS = {"inspiration": bool, "condition": bool, "exhaustion": int, "equipped": bool, "attuned": bool, "container": int}
USES = ("slot", "pact", "uses", "spelluse", "charges", "coin", "hitdice")


def _change(n: dict, body: dict) -> tuple[str, dict] | None:
    """A change asked for by a page, checked: the intent it makes, or None. Only what the bridge can write."""
    kind, raw = body.get("kind"), n["raw"]
    field = str(body.get("field") or "")
    fk, _, arg = field.partition(":")
    if kind in ("set", "use") and field not in fields(n):
        return None  # only a field the bridge follows on this character (no item it hasn't got)
    try:
        if kind == "set" and fk in SETS:
            v = body.get("value")
            if not isinstance(v, SETS[fk]) or (fk == "condition" and int(arg) not in ddb_fields.CONDITIONS) or (fk == "exhaustion" and not 0 <= v <= 6) \
                    or (fk == "container" and str(v) != str(raw.get("id")) and not (ddb_fields.pick(raw, ["inventory", {"id": v}]) or {}).get("definition", {}).get("isContainer")):
                return None
            return "set", {"field": field, "value": v}
        if kind == "use" and fk in USES[:-1] and isinstance(body.get("delta"), int) and 0 < abs(body["delta"]) <= 100000:
            most = None if fk == "coin" else ddb_sheet.most(raw, fk, arg)  # (worked out from the sheet, never the page's)
            if fk != "coin" and most is None:
                return None
            return "use", {"field": field, "delta": body["delta"], **({"max": most} if most is not None else {})}
        if kind == "death" and (body.get("reset") is True or body.get("fail") in (1, 2) or body.get("success") in (1, 2)):
            return "death", {k: body[k] for k in ("fail", "success", "reset") if k in body}
        if kind == "short_rest" and isinstance(body.get("spend"), dict) and body["spend"] and \
                all(isinstance(v, int) and 0 < v <= 20 and ddb_fields.pick(raw, ["classes", {"id": k}]) for k, v in body["spend"].items()):
            return "short_rest", {"spend": {str(k): v for k, v in body["spend"].items()}}
        row = ddb_fields.pick(raw, ["inventory", {"id": body.get("item")}]) if body.get("item") is not None else None
        if kind == "remove_item" and row:
            return "remove_item", {"item": row["id"], "name": ddb_fields.item_name(raw, row["id"])}
        if kind == "add_item" and row and isinstance(body.get("quantity", 1), int) and 0 < body.get("quantity", 1) <= 100:
            d = row.get("definition") or {}  # another of an item the character has (D&D Beyond's own definition of it)
            return "add_item", {"definition": d["id"], "entityTypeId": d["entityTypeId"], "quantity": body.get("quantity", 1), "name": d.get("name") or "an item"}
    except (TypeError, ValueError, KeyError):
        return None
    return None


@router.post("/bridge/change/{character_id:int}")
def bridge_change(character_id: int, request: Request, body=web.JsonBody, db: Session = Depends(get_db)):
    """Any change a player makes in play, as an intent (`kind`: set, use, death, short_rest, remove_item, add_item), for
    the bridge to make on D&D Beyond. What the page shows comes from D&D Beyond once it has it."""
    character, user = _mine(db, request, character_id)
    if not picks.can_edit(db, user, character):
        raise HTTPException(403, "Only the character's player changes their sheet.")
    reach(character)
    n = numbers(character)
    made = _change(n, body) if n and isinstance(body, dict) else None
    if not made:
        raise HTTPException(400, "That isn't a change askdnd can make on D&D Beyond.")
    kind, data = made
    add(db, character, kind, data, f"{character.name}: {describe(kind, data, n)}")
    db.commit()
    return _json(state(db, character, user))


def _intent_of(db: Session, request: Request, intent_id: int) -> tuple[BridgeIntent, Character, dict]:
    """A change, for its character's player or the DM (hit_points.can_apply: who may make changes for them)."""
    from app.hit_points import can_apply

    user = _signed_in(request, db)
    it = db.get(BridgeIntent, intent_id)
    character = db.get(Character, it.character_id) if it else None
    if character is None or not can_apply(db, user, character):
        raise HTTPException(404)
    return it, character, user


@router.post("/bridge/retry/{intent_id:int}")
def bridge_retry(intent_id: int, request: Request, live: int = 0, db: Session = Depends(get_db)):
    """Try again a change that stopped (Live window, the bridge page)."""
    it, character, user = _intent_of(db, request, intent_id)
    reach(character)
    retry(db, intent_id)
    db.commit()
    return _answer(request, db, character, user, live, f"{it.label}: trying again")


@router.post("/bridge/dismiss/{intent_id:int}")
def bridge_dismiss(intent_id: int, request: Request, live: int = 0, db: Session = Depends(get_db)):
    """Undo a change that hasn't reached D&D Beyond: askdnd stops showing it as made."""
    it, character, user = _intent_of(db, request, intent_id)
    undone = let_go(db, intent_id)
    db.commit()
    said = f"{it.label}: undone in askdnd" if undone else f"{it.label}: not undone, it had already gone to D&D Beyond"
    return _answer(request, db, character, user, live, said, undone=undone)


def _answer(request: Request, db: Session, character: Character, user: dict, live: int, said: str, **more):
    """The bridge page's state, or the Live window again (`live`), with the page told and the extension told to make it."""
    if not live:
        return _made(db, character, user, **more)
    from app import live as live_window

    resp = live_window.panel(request, db, user, character.id)
    resp.headers["HX-Trigger"] = web.changed(character, toast=said, deliver=True)
    return resp


@router.get("/bridge/follow/{character_id:int}")
def bridge_follow(character_id: int, request: Request, upto: int = 0, db: Session = Depends(get_db)):
    """How a change made from a page stands, for its corner card (`follow`)."""
    character, _ = _mine(db, request, character_id)
    return _json(follow(db, character, upto))


@router.get("/characters/{character_id:int}/bridge")
def bridge_page(character_id: int, request: Request, db: Session = Depends(get_db)):
    """The first proof's page, retired (Bridge Review, Nov 3): an older extension's Open in askdnd lands on the
    character's Battle with the Live window open, where each change's Try again and Undo are."""
    character, _ = _mine(db, request, character_id)
    return RedirectResponse(f"/characters/{character.id}/battle?live=1", status_code=303)


# ------------------------------------------------------------------ Manage › askdnd › D&D Beyond bridge (admins)
# What each way of reaching a sheet can change (Brett, 2026-11-04: to cover players' browser mistakes by putting it in the
# DM's hands), for the page's matrix: (what, the ddb_fields kinds it covers, the live test runs that try it, through the
# DM: "yes" or "no"). Both ways send the same requests (ddb_fields.WRITES, made in the page by ddb-page.js), and D&D
# Beyond lets a campaign's DM change its players' sheets; the Mac Mini's live test tries every row both ways every night
# (scripts/real_table.py, then again with --via-dm). Each ddb_fields kind is in one row (tests/test_ddb_bridge.py).
CONNECTIONS = [
    ("Hit Points and Temporary Hit Points", ("hp",), ("hit-points", "temp-hp"), "yes"),
    ("Death Saving Throws", ("death",), ("death-saves",), "yes"),
    ("Heroic Inspiration", ("inspiration",), ("inspiration",), "yes"),
    ("Conditions and Exhaustion", ("condition", "exhaustion"), ("condition", "exhaustion"), "yes"),
    ("Spell and Pact Magic slots (Cast)", ("slot", "pact"), ("cast", "pact-cast", "cross-cast"), "yes"),
    ("Limited uses (Resources, Wild Shape)", ("uses",), ("resource", "wild-shape"), "yes"),
    ("A spell's free use (a species' or feat's spell, Paladin's Smite)", ("spelluse",), ("free-cast",), "yes"),
    ("A Short Rest's Hit Point Dice", ("hitdice",), ("rests", "short-rest"), "yes"),
    ("Items: count, equipped, attuned, charges, moved", ("item", "equipped", "attuned", "charges", "container"), ("inventory", "give"), "yes"),
    ("Coins: carried and in bags, moved between them", ("coin", "bagcoin"), ("coins", "add-item"), "yes"),
    ("Adding an item (Add item, Give, Give loot)", ("add",), ("add-item", "give", "loot"), "yes"),
    ("Preparing spells", ("prep",), ("prepare",), "yes"),
    ("A creature's Hit Points and maximum", ("creature", "creature_max"), ("creature-hp",), "yes"),
    ("A familiar: here or not, what it is, its name, a new form", ("creature_active", "creature_type", "creature_name", "familiar_add"), ("familiar",), "yes"),
    ("Wild Shape's known forms: one learned, one let go", ("wildshape",), ("wild-shape-forms",), "yes"),
    ("Spells learned: a cantrip swapped, a spell learned or copied into a spellbook", ("learn",), ("learn-spells",), "yes"),
    # (extension 0.14.0, Roadmap item 19: each gets its live run with the piece that uses it)
    ("The Hit Point maximum's bonus (Aid)", ("hpbonus",), (), "yes"),
    ("Weapon masteries changed after a Long Rest", ("mastery",), (), "yes"),
    ("A homebrew item given from DM Tools (a custom item)", ("customitem",), (), "yes"),
]


@router.get("/manage/bridge")
def manage_page(request: Request, db: Session = Depends(get_db)):
    """Whether the bridge is awake and why, and its timers."""
    _allowed()
    _, stop = web.require(request, is_admin, "The D&D Beyond bridge's settings are for admins.")
    if stop:
        return stop
    active(db)  # (opening this page is using askdnd, as on every page)
    h = health(db)
    db.commit()
    tm = timers(db)
    return templates.TemplateResponse(request, "manage_bridge.html", {
        "health": h, "a": h["awake"], "last": _wake_row(db)[1].get("last"), "timers": TIMERS, "connections": CONNECTIONS,
        "now": {key: round(tm[key] / unit) for key, _, _, unit, *_ in TIMERS},
        "toast": request.session.pop("toast", None)})


@router.get("/manage/bridge/log/{character_id:int}")
def manage_log(character_id: int, request: Request, limit: int = 200, db: Session = Depends(get_db)):
    """A character's bridge log further back than its pages show (30), with the batches that made each change: when,
    how it ended, how many tries, how old askdnd's copy was (null: read fresh), what D&D Beyond held and what it should
    hold (Brett, 2026-11-02: for the live test's analysis). Admins; JSON."""
    _allowed()
    _, stop = web.require(request, is_admin, "The D&D Beyond bridge's log is for admins.")
    if stop:
        return stop
    character = db.get(Character, character_id)
    if character is None:
        return _json({"error": "No such character."}, 404)
    limit = max(1, min(limit, 500))
    log = [{"at": r.at.isoformat(), "state": r.state, "text": r.text}
           for r in db.scalars(select(BridgeLog).where(BridgeLog.character_id == character.id).order_by(BridgeLog.id.desc()).limit(limit))]
    batches = [{"id": b.id, "at": b.created_at.isoformat(), "state": b.state, "attempts": b.attempts, "copy_age": b.copy_age,
                "intents": [i.label for i in _intents_of(db, b)], "before": b.before, "target": b.target, "error": b.error}
               for b in db.scalars(select(BridgeBatch).where(BridgeBatch.character_id == character.id).order_by(BridgeBatch.id.desc()).limit(limit))]
    return _json({"character": {"id": character.id, "name": character.name}, "log": log, "batches": batches})


@router.post("/manage/bridge")
def save_timers(request: Request, form=web.FormBody, db: Session = Depends(get_db)):
    _allowed()
    _, stop = web.require(request, is_admin, "The D&D Beyond bridge's settings are for admins.")
    if stop:
        return stop
    row = db.get(ToolSetting, TIMERS_KEY) or ToolSetting(key=TIMERS_KEY)
    if form.get("reset"):
        row.value = ""
        request.session["toast"] = "The bridge's timers are back to askdnd's own."
    else:
        saved = {}
        for key, *_, lo, hi in TIMERS:
            try:
                saved[key] = min(max(int(form.get(key, "")), lo), hi)
            except ValueError:
                pass
        row.value = json.dumps(saved)
        request.session["toast"] = "Saved. The bridge follows the new timers now."
    db.add(row)
    db.commit()
    return RedirectResponse("/manage/bridge", status_code=303)
