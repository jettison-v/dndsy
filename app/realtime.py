"""The live table connection (VTT 0.3, docs/plans/2026-10-22-vtt-roadmap.md): every open page keeps a WebSocket to
askdnd, and when something changes at its campaign's table, askdnd tells every page there within a second.

A message says only *what* changed, never the change itself: {"type": "rolls"} (a table roll, its damage, reroll or
added die) or {"type": "character", "id": 7} (a character's D&D Beyond copy changed). The page then asks for it at the
usual addresses, which decide who may see what, so a DM-only roll's number never travels on the connection. Pages
still poll now and then (app.js "live connection"), so a dropped connection costs speed, never a roll.

How a change travels:
1. `announce(db, …)` during the change; it goes out only after the database commit (a rollback drops it), so a page
   never asks before the change is there.
2. `publish()` sends it on Postgres's NOTIFY channel (`CHANNEL`). Every copy of the app LISTENs there (`listen()`,
   started with the app), so it reaches pages connected to any copy: several workers, several Railway replicas, or the
   old and new copies overlapping during a deploy. If the listener is down, a copy delivers to its own pages directly.
3. Each copy hands it to its pages for that campaign (`deliver()`). A page's outbox keeps each distinct message once,
   so a slow page holds at most one of each, never a growing backlog.

A page is checked when it connects (signed in, its own campaign, from askdnd's own pages) and again every
`RECHECK_SECONDS`, so someone removed from a campaign is cut off.
"""

import asyncio
import json
import logging
import threading
import time
from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app import access, config
from app.auth import current_user

router = APIRouter()
log = logging.getLogger(__name__)

CHANNEL = "askdnd_table"
RECHECK_SECONDS = 60  # how often an open connection checks its person may still see the campaign
REFUSED = 4403  # closing code app.js takes as "don't reconnect"


# ------------------------------------------------------------------ pages connected to this copy
class _Page:
    """One open page: its event loop and the distinct messages waiting for it."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.waiting: dict[str, None] = {}  # in order, each message once
        self.wake = asyncio.Event()

    def offer(self, msg: str) -> None:  # on the page's own loop
        self.waiting[msg] = None
        self.wake.set()

    def take(self) -> list[str]:
        out, self.waiting = list(self.waiting), {}
        self.wake.clear()
        return out


_lock = threading.Lock()
_pages: dict[int, set[_Page]] = {}  # campaign id → its pages connected here


EVERYONE = 0  # a campaign id no campaign has: every page on every campaign (Found, Fixed, Tried's changes: app/fft/live.py)
ADMINS = -1  # nor this: every admin's page, whichever campaign it's in (Backstage › Sync's "sync": issue 261, every job's
# every step went to every page of every campaign)


def deliver(campaign_id: int, msg: str) -> None:
    """Hand a message to this copy's pages in the campaign (every page, for EVERYONE; every admin's, for ADMINS). Safe
    from any thread."""
    with _lock:  # (an admin's page is in its campaign and in ADMINS: EVERYONE reaches it once)
        pages = list({p for ps in _pages.values() for p in ps}) if campaign_id == EVERYONE else list(_pages.get(campaign_id, ()))
    for page in pages:
        try:
            page.loop.call_soon_threadsafe(page.offer, msg)
        except RuntimeError:
            pass  # that page's connection has just closed


class _Ear:
    """A listener that isn't a page, waiting on a worker thread (Claude's inbox held open: app/fft/api.py `inbox_wait`):
    it hears what a page in the campaign would, through the same `deliver`."""

    def __init__(self, kinds: tuple[str, ...] = ()) -> None:
        self.loop = self  # (deliver hands a page's message to its loop: here, straight to this ear)
        self.said = threading.Event()
        self.kinds = kinds

    def call_soon_threadsafe(self, fn, msg) -> None:
        fn(msg)

    def offer(self, msg: str) -> None:
        if self.kinds:
            try:
                if json.loads(msg).get("type") not in self.kinds:
                    return
            except (ValueError, AttributeError):
                return
        self.said.set()


def heard(campaign_id: int, seconds: float, kinds: tuple[str, ...] = ()) -> bool:
    """Wait (on a worker thread, never the event loop) until something is said to this campaign's pages (EVERYONE:
    any), or `seconds` pass; True if it was. `kinds`: only these words wake it (Claude's inbox hears "fft", never Sync's
    every job moving: the review of #586)."""
    ear = _Ear(kinds)
    with _lock:
        _pages.setdefault(campaign_id, set()).add(ear)
    try:
        return ear.said.wait(timeout=seconds)
    finally:
        with _lock:
            _pages.get(campaign_id, set()).discard(ear)


def connected(campaign_id: int) -> int:
    with _lock:
        return len(_pages.get(campaign_id, ()))


# ------------------------------------------------------------------ announcing a change
_bus = {"up": False}  # this copy's listener is on the channel
NOTIFY_ALWAYS = False  # (the worker, which has no listener: its announcements go through Postgres; app/worker.py)


def publish(campaign_id: int | None, kind: str, **data) -> None:
    """Tell every page open in this campaign, on any copy of the app, that `kind` changed."""
    if campaign_id is None:
        return
    msg = json.dumps({"type": kind, **data})
    if _bus["up"] or NOTIFY_ALWAYS:
        try:
            from app.db import engine

            with engine.connect() as conn:
                conn.execute(text("SELECT pg_notify(:channel, :payload)"),
                             {"channel": CHANNEL, "payload": json.dumps({"c": campaign_id, "m": msg})})
                conn.commit()
            return
        except Exception:
            log.warning("Couldn't send a live update through Postgres; delivering it on this copy only", exc_info=True)
    deliver(campaign_id, msg)


def announce(db: Session, campaign_id: int | None, kind: str, **data) -> None:
    """publish() once `db` commits (nothing if it rolls back)."""
    db.info.setdefault("announce", []).append((campaign_id, kind, data))


# What the table sees of a character: a change to any of these, however it's made (a read of D&D Beyond, a condition,
# Concentration, Wild Shape, a rename, a change waiting for D&D Beyond or its log), tells every page in its campaign on
# save, and the pages showing it swap in their new copy (app.js showInPlace). Players' own pins, notes and reminders
# aren't here: they're theirs (the DM never sees them), and the page they were made on shows them at once.
TABLE_SEES = {"Character": ("name", "owner_id", "wild_shape", "concentration", "conditions", "level_up", "companions"), "CharacterSnapshot": ("summary",),
              "CampaignCharacter": ("item_choices",),
              "BridgeIntent": ("state", "error"), "BridgeLog": ("text",)}
# And of the campaign itself: the fight heard from D&D Beyond's VTT (app/fight.py), announced as "game"
CAMPAIGN_SEES = {"Campaign": ("fight",)}
# askdnd's table (app/places.py, app/tokens.py, app/scene_notes.py): any change to these rows tells the table's pages
# ("table"); each page fetches what it may see (a hidden token or a scene never reaches a player)
TABLE_ROWS = ("Place", "Token")  # (a scene pin is the DM's alone: her own page shows her change)


def _stored(value) -> str:
    """A value as the database gives it back (tuples become lists, number keys text), to compare two."""
    return json.dumps(json.loads(json.dumps(value, default=str)), sort_keys=True)


@event.listens_for(Session, "before_flush")
def _character_changes(db: Session, flush_context, instances) -> None:
    from sqlalchemy import inspect

    from app.models import Character

    def changed(obj, fields) -> bool:
        state = inspect(obj)
        return any(state.attrs[f].history.has_changes()
                   and _stored((state.attrs[f].history.deleted or [None])[0]) != _stored((state.attrs[f].history.added or [None])[0])
                   for f in fields)

    for obj in list(db.new) + list(db.dirty) + list(db.deleted):  # askdnd's table: a place, a token, a scene pin
        if type(obj).__name__ in TABLE_ROWS and obj.campaign_id:
            announce(db, obj.campaign_id, "table")
    for obj in list(db.dirty):
        if type(obj).__name__ == "Campaign" and changed(obj, ("shown_place_id", "table_settings")):
            announce(db, obj.id, "table")
        fields = CAMPAIGN_SEES.get(type(obj).__name__)
        if fields and changed(obj, fields):
            announce(db, obj.id, "game")
    for obj in list(db.new) + list(db.dirty):  # a change for D&D Beyond asked for or moving on: Backstage › Sync (issue 195)
        name = type(obj).__name__  # (a change asked for, its state or error, or its batch's tries: Sync's Tries column)
        if (name == "BridgeIntent" and (obj in db.new or changed(obj, ("state", "error")))) or (
                name == "BridgeBatch" and obj in db.dirty and changed(obj, ("attempts",))):
            announce(db, ADMINS, "sync")  # (admins' pages only: issue 261)
    for obj in list(db.new) + list(db.dirty):
        fields = TABLE_SEES.get(type(obj).__name__)
        if not fields or not changed(obj, fields):
            continue
        with db.no_autoflush:  # (a new copy knows its character before its character_id is filled in)
            character = obj if isinstance(obj, Character) else getattr(obj, "character", None) or (
                db.get(Character, obj.character_id) if obj.character_id else None)
        if character is not None and character.id is not None:
            announce(db, character.campaign_id, "character", id=character.id)


@event.listens_for(Session, "after_commit")
def _after_commit(db: Session) -> None:
    sent = set()
    for campaign_id, kind, data in db.info.pop("announce", []):
        key = (campaign_id, kind, json.dumps(data, sort_keys=True))
        if key not in sent:  # one message per change, however many rows it took
            sent.add(key)
            publish(campaign_id, kind, **data)


@event.listens_for(Session, "after_soft_rollback")
def _after_rollback(db: Session, previous_transaction) -> None:
    db.info.pop("announce", None)


# ------------------------------------------------------------------ the listener (one per copy, started with the app)
async def listen(url: str | None = None) -> None:
    """LISTEN on CHANNEL and deliver what arrives to this copy's pages; reconnect with growing waits if the
    connection drops, and check it's alive whenever it's been quiet (a dead connection can look idle)."""
    import psycopg

    url = url or config.DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)
    wait = 1
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await conn.execute(f"LISTEN {CHANNEL}")
                _bus["up"], wait = True, 1
                while True:
                    async for note in conn.notifies(timeout=30):
                        try:
                            got = json.loads(note.payload)
                            deliver(int(got["c"]), got["m"])
                        except (ValueError, KeyError, TypeError):
                            log.warning("Ignored a malformed live update: %r", note.payload[:200])
                    await conn.execute("SELECT 1")  # quiet for 30 s: make sure the connection is still there
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("The live update listener lost Postgres; reconnecting in %s s", wait, exc_info=True)
        finally:
            _bus["up"] = False
        await asyncio.sleep(wait)
        wait = min(wait * 2, 30)


# ------------------------------------------------------------------ a page's connection
def _allowed(email: str, campaign_id: int) -> bool:
    return any(x["id"] == campaign_id for x in access.campaigns_for(email))


def _rooms(user: dict | None, email: str, campaign_id: int) -> tuple[int, ...]:
    """Where a page hears what's said: its campaign, and ADMINS too when its person is an admin; none when it may not
    connect. On a worker thread (it reads the database)."""
    from app.auth import is_admin

    if not _allowed(email, campaign_id):
        return ()
    return (campaign_id, ADMINS) if is_admin(user) else (campaign_id,)


def _same_site(ws: WebSocket) -> bool:
    """Only askdnd's own pages connect (browsers send the page's Origin; another site's page can't pose as ours)."""
    origin = ws.headers.get("origin")
    return not origin or urlparse(origin).netloc == ws.headers.get("host", "")


@router.websocket("/live/connect")
async def connect(ws: WebSocket, c: int = 0):
    """A page's connection to its campaign's table. The page sends a keep-alive now and then (proxies close quiet
    connections); nothing else comes in."""
    user = current_user(ws)
    email = (user or {}).get("email", "")
    rooms = await asyncio.to_thread(_rooms, user, email, c) if user and _same_site(ws) and c not in (EVERYONE, ADMINS) else ()
    ok = bool(rooms)
    page = _Page()
    if ok:  # listed before the page hears it's connected, so nothing announced after that can miss it
        with _lock:
            for room in rooms:
                _pages.setdefault(room, set()).add(page)
    await ws.accept()  # refused too: closed before accepting, browsers only see 1006 and retry
    if not ok:
        await ws.close(code=REFUSED)
        return

    async def send():
        while True:
            await page.wake.wait()
            for msg in page.take():
                await ws.send_text(msg)

    sender = asyncio.create_task(send())
    checked = time.monotonic()
    try:
        while True:
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=RECHECK_SECONDS)
            except TimeoutError:
                pass
            if time.monotonic() - checked >= RECHECK_SECONDS:
                now = await asyncio.to_thread(_rooms, user, email, c)
                if not now:
                    await ws.close(code=REFUSED)
                    return
                with _lock:  # (no longer an admin: it stops hearing what only admins hear; made one, it starts)
                    for room in set(rooms) - set(now):
                        _pages.get(room, set()).discard(page)
                    for room in set(now) - set(rooms):
                        _pages.setdefault(room, set()).add(page)
                rooms, checked = now, time.monotonic()
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        with _lock:
            for room in (c, ADMINS):
                _pages.get(room, set()).discard(page)
