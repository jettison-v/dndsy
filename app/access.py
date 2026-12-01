"""Who can sign in, and what they can do.

Two kinds of role (data organization step 2, docs/plans/2026-10-21-data-organization.md):
- **Tool roles**, about askdnd as a whole (users.access): owner, admin or member.
  Admins set up people, characters, spending and imports. Owners are ADMIN_EMAILS
  on Railway and are always admins, so nobody can lock them out.
- **Campaign roles**, about one table (campaign_members.role): DM, reviewer or player.
  Reviewers draft, edit and publish recaps and the campaign record. The DM does
  everything a reviewer does in their campaign and never sees the notes of the
  characters in it (CLAUDE.md).

Admins set tool roles on Manage › Accounts and campaign roles on each campaign's Manage › Table.
The Railway variables still act as a floor:
ALLOWED_EMAILS can sign in, REVIEWER_EMAILS are at least reviewers in every campaign.

`allows()` below is the one list of these rules: app/auth.py's checks use it, and
the chart on Manage › Table is drawn from it.

Access is checked on every request, so the rows are cached in memory for a few
seconds and reloaded after any change made on Accounts or Table.
"""

import asyncio
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app import config

# Tool roles (users.access). "removed" can't sign in; None = not set here (imported, never invited).
MEMBER, ADMIN, REMOVED = "member", "admin", "removed"
TOOL_ROLES = [MEMBER, ADMIN]
TOOL_LABELS = {MEMBER: "Member", ADMIN: "Admin"}
# Campaign roles (campaign_members.role)
PLAYER, REVIEWER, DM = "player", "reviewer", "dm"
ROLES = [DM, REVIEWER, PLAYER]
ROLE_LABELS = {DM: "DM", REVIEWER: "Reviewer", PLAYER: "Player"}
CACHE_SECONDS = 10


def _on_loop() -> bool:
    """Running on the server's event loop (middleware, an async route, a page's live connection), not a worker thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _load_from_db() -> dict[str, dict]:
    from app.db import LoopSession, SessionLocal, engine

    if engine is None:
        return {}
    with (LoopSession() if _on_loop() else SessionLocal()) as db:  # (the loop never waits on the pool: app/db.py)
        return rows_from(db)


def rows_from(db) -> dict[str, dict]:
    """{email: {"access": tool role, "roles": {campaign id: role}, "current": the campaign they last opened, "dice": their
    dice (app/dice.py), "feedback", "emails": what they get by email (app/digest.py)}}, plus
    CAMPAIGNS: [{"id", "slug", "name", "is_test", "vtt_pieces", "ddb_campaign_id"}] (every campaign, oldest first), and TUNING: the dice
    tuning (app/dice.py)."""
    from app.models import Campaign, CampaignMember, User

    roles: dict[int, dict[int, str]] = {}
    for m in db.scalars(select(CampaignMember).where(CampaignMember.left_on.is_(None))):
        roles.setdefault(m.user_id, {})[m.campaign_id] = m.role.value
    from app.dice import prefs

    out: dict = {u.email.lower(): {"id": u.id, "access": u.access, "roles": roles.get(u.id, {}), "current": u.current_campaign_id,
                                   "dice": prefs(u), "feedback": u.feedback, "emails": u.emails or {}, "name": u.name or ""} for u in db.scalars(select(User))}
    from app.dice import tuning_from

    out[TUNING] = tuning_from(db)
    out[CAMPAIGNS] = [{"id": c.id, "slug": c.slug, "name": c.name, "is_test": c.is_test, "vtt_pieces": list(c.vtt_pieces or []), "ddb_campaign_id": c.ddb_campaign_id} for c in db.scalars(select(Campaign).order_by(Campaign.id))]
    return out


CAMPAIGNS = "@campaigns"  # not an email, so it never matches a person
TUNING = "@dice_tuning"
loader: Callable[[], dict[str, dict]] = _load_from_db
_cache: dict = {"rows": {}, "at": 0.0, "gen": 0}
_refreshing = threading.Lock()


def invalidate(db: Session | None = None) -> None:
    """Something here changed: the next look loads it, wherever it's asked from. Given the session the change is in
    (flushed, not yet committed), it clears again once that commits: a look in between reads the rows from before the
    change, and would otherwise keep them for CACHE_SECONDS (issue 280)."""
    _cache["gen"] += 1
    _cache["at"] = 0.0
    if db is not None:
        db.info["access_changed"] = True


@event.listens_for(Session, "after_commit")
def _committed(db: Session) -> None:
    if db.info.pop("access_changed", False):
        invalidate()


@event.listens_for(Session, "after_rollback")
def _rolled_back(db: Session) -> None:
    db.info.pop("access_changed", None)  # (nothing changed after all)


def _load() -> None:
    gen = _cache["gen"]
    try:
        rows = loader()
    except Exception:
        rows = None  # database unavailable: keep the last rows; the env lists still work
    if rows is not None:
        _cache["rows"] = rows
    if _cache["gen"] == gen:  # (changed meanwhile: what was loaded may be from before it, so it stays due)
        _cache["at"] = time.monotonic()


def _in_background() -> None:
    try:
        _load()
    finally:
        _refreshing.release()


def _rows() -> dict[str, dict]:
    """Everyone's access, at most CACHE_SECONDS old. On the event loop, rows that have merely aged are refreshed on a
    thread while the loop goes on with them: the loop never waits for the database there (Sentry ASKDND-V2-P). A change
    (`invalidate`) or the first look loads at once, on the loop through its own connection (`db.LoopSession`)."""
    if time.monotonic() - _cache["at"] <= CACHE_SECONDS:
        return _cache["rows"]
    if _cache["at"] and CACHE_SECONDS > 0 and _on_loop():  # (no cache, the tests': nothing to go on with)
        if _refreshing.acquire(blocking=False):
            threading.Thread(target=_in_background, daemon=True).start()
        return _cache["rows"]
    _load()
    return _cache["rows"]


# ------------------------------------------------------------------ the campaign you're in
# Set for each request by app/campaign_paths.py: who is asking, and the campaign in the address (/c/<slug>/…).
viewer: ContextVar[str] = ContextVar("viewer", default="")
path_slug: ContextVar[str | None] = ContextVar("path_slug", default=None)


def campaigns(rows: dict | None = None) -> list[dict]:
    return list(((_rows() if rows is None else rows).get(CAMPAIGNS)) or [])


def campaigns_for(email: str | None, rows: dict | None = None) -> list[dict]:
    """The campaigns this person can open: those they have a role in; every campaign for admins. People on the
    Railway lists with no role anywhere get the first campaign (as before there was more than one)."""
    rows = _rows() if rows is None else rows
    email = (email or "").strip().lower()
    every = campaigns(rows)
    if level(email, rows) is None:
        return []
    if level(email, rows) == ADMIN:
        return every
    mine = set((rows.get(email) or {}).get("roles") or {})
    if not mine and (config.is_allowed(email, config.ALLOWED_EMAILS) or config.is_allowed(email, config.REVIEWER_EMAILS)):
        return every[:1]
    return [c for c in every if c["id"] in mine]


def current_campaign(email: str | None = None, rows: dict | None = None) -> dict | None:
    """The campaign this person is in now: the one in the address if they may open it (None if not), else the one
    they last opened, else their first. None if they can't open any. With no one asking (background work, the
    upload API), the first campaign."""
    rows = _rows() if rows is None else rows
    email = (email if email is not None else viewer.get()).strip().lower()
    if not email:
        return (campaigns(rows) or [None])[0]
    mine = campaigns_for(email, rows)
    slug = path_slug.get()
    if slug is not None:
        return next((c for c in mine if c["slug"] == slug), None)
    last = (rows.get(email) or {}).get("current")
    return next((c for c in mine if c["id"] == last), None) or (mine[0] if mine else None)


def current_campaign_id(email: str | None = None) -> int | None:
    c = current_campaign(email)
    return c["id"] if c else None


def name_of(email: str | None) -> str:
    """Their name in askdnd (Manage › Accounts' Rename; Google's only fills an empty one at sign-in), "" if none. An
    account added with no name keeps its email as one until then: that's none."""
    name = (_rows().get((email or "").lower()) or {}).get("name") or ""
    return "" if name.lower() == (email or "").lower() else name


def shown_name(user: dict | None) -> str:
    """The name askdnd shows and records for a signed-in person: askdnd's own (name_of), else the sign-in's, else the
    email (issue 276: never Google's over a Rename)."""
    if not user:
        return ""
    return name_of(user.get("email")) or user.get("name") or user.get("email") or ""


def user_id(email: str | None) -> int | None:
    """Their askdnd id (the page knows whose a live roll is: app.js "rolls at once")."""
    return (_rows().get((email or "").lower()) or {}).get("id")


def is_owner(email: str | None) -> bool:
    return config.is_allowed(email, config.ADMIN_EMAILS)


def level(email: str | None, rows: dict[str, dict] | None = None) -> str | None:
    """The person's tool role (member or admin), or None if they can't sign in."""
    if not email:
        return None
    email = email.strip().lower()
    if is_owner(email):
        return ADMIN
    stored = ((_rows() if rows is None else rows).get(email) or {}).get("access")
    if stored == REMOVED:
        return None  # removed on Manage › Accounts
    if stored in TOOL_ROLES:
        return stored
    listed = config.is_allowed(email, config.ALLOWED_EMAILS) or config.is_allowed(email, config.REVIEWER_EMAILS)
    return MEMBER if listed else None


def sends_feedback(email: str | None, rows: dict[str, dict] | None = None) -> bool:
    """Whether this person can send notes about askdnd (app/fft/sending.py): admins, and accounts switched on for it on
    Manage › Accounts (Brett's test accounts, Nov 3)."""
    if level(email, rows) == ADMIN:
        return True
    return bool(email and ((_rows() if rows is None else rows).get(email.strip().lower()) or {}).get("feedback"))


def role(email: str | None, campaign_id: int | None = None, rows: dict[str, dict] | None = None) -> str | None:
    """The person's role in a campaign (the one they're in now if none is given), or None."""
    email = (email or "").strip().lower()
    rows = _rows() if rows is None else rows
    row = rows.get(email) or {}
    if campaign_id is None:
        here = current_campaign(email, rows)
        campaign_id = here["id"] if here else None
    r = (row.get("roles") or {}).get(campaign_id)
    if r in (None, PLAYER) and config.is_allowed(email, config.REVIEWER_EMAILS):
        return REVIEWER
    return r


def is_dm(email: str | None, campaign_id: int | None = None) -> bool:
    return role(email, campaign_id) == DM


# ------------------------------------------------------------------ what each role may do
# The single list of rules. app/auth.py (and pictures, suggestions) ask these, and the
# chart on Manage › Table is drawn from them, so the chart can't drift from the app.

def dm_over(viewer: str | None, person: str | None, rows: dict[str, dict] | None = None) -> bool:
    """The viewer is the DM of a campaign this person plays in (not as its DM): their character notes and anything a
    page of theirs shows are kept from the viewer, admin or not (CLAUDE.md › Visibility; View as, a feedback note's
    page and pictures)."""
    if not viewer or not person or viewer.strip().lower() == person.strip().lower():
        return False
    rows = rows if rows is not None else _rows()
    mine = (rows.get(viewer.strip().lower()) or {}).get("roles") or {}
    theirs = (rows.get(person.strip().lower()) or {}).get("roles") or {}
    return any(r == DM and cid in theirs and theirs[cid] != DM for cid, r in mine.items())


def allows(rule: str, tool: str | None, campaign_role: str | None = None) -> bool:
    """May someone with this tool role and this role in the campaign do `rule`?"""
    if tool not in TOOL_ROLES:
        return False
    runs = campaign_role in (REVIEWER, DM) or tool == ADMIN  # the DM includes Reviewer (Brett, 2026-10-22)
    return {
        "read": True,                       # recaps, sessions, campaign record, map, every character sheet
        "suggest": True,                    # corrections and additions (the DM's go straight in)
        "player_notes": campaign_role != DM,  # players' notes, pins, reminders: never the campaign's DM, even an admin
        "moderate": runs,                   # decide on the table's suggestions
        "story_extras": runs,               # pictures on campaign pages, glossary entries
        "edit_entries": runs,               # campaign entries: names, spellings, descriptions, relationships
        "review": runs,                     # recaps, Claude's questions, key moments, character refresh
        "house_rules": campaign_role == DM or tool == ADMIN,  # the DM's rulings on how askdnd rolls and reads things
        "table": campaign_role == DM or tool == ADMIN,  # who's at the table (a brand-new email stays an admin's)
        "see_table": campaign_role == DM or tool == ADMIN,  # Manage › Table: who plays which character (Brett, 2026-10-23)
        "settings": campaign_role == DM or tool == ADMIN,   # the campaign's name, DM's name, D&D Beyond id (Brett, 2026-10-23)
        "fight_hidden": campaign_role == DM or tool == ADMIN,  # a token the DM hid in D&D Beyond's VTT, in the fight band (app/fight.py)
        "fight_order": campaign_role == DM or tool == ADMIN,  # change the fight's order (app/initiative.py; in D&D Beyond only the DM does)
        "run_table": campaign_role == DM or tool == ADMIN,  # askdnd's table: places, maps, creatures, fog, the fight (app/places.py)
        # The DM's scene notes (app/scene_notes.py; Brett, Nov 6): the campaign's DM alone, never an admin as such
        "scene_notes": campaign_role == DM,
        "admin": tool == ADMIN,             # accounts, roles, characters, Usage, backups, campaign doc, tool corrections
    }[rule]


# (group, what it covers, rule; "own" = only on the character the person plays)
CHART = [
    ("Read", "Recaps, sessions, the campaign record, the map", "read"),
    ("Read", "Every character's page (Battle and Sheet) and Party", "read"),
    ("Read", "Players' notes, pins, reminders and shortlists", "player_notes"),
    ("Contribute", "Suggest corrections and additions", "suggest"),
    ("Contribute", "Notes, pins, reminders, shortlists, the Wild Shape switch and table rolls", "own"),
    ("Run the table", "Decide on the table's suggestions", "moderate"),
    ("Run the table", "Add pictures and glossary entries", "story_extras"),
    ("Run the table", "Draft, edit and publish recaps; answer Claude's questions", "review"),
    ("Run the table", "Edit campaign entries (names, spellings, descriptions, relationships)", "edit_entries"),
    ("Run the table", "Refresh characters from D&D Beyond", "review"),
    ("Run the table", "House rules: how askdnd rolls things at this table", "house_rules"),
    ("Run the table", "Table: add, change and remove people and characters here", "table"),
    ("Run the table", "See the Table: who plays which character, D&D Beyond links", "see_table"),
    ("Run the table", "Settings: the campaign's name, the DM's name, which finished VTT pieces the table gets", "settings"),
    ("Run the table", "See tokens the DM hid in D&D Beyond's VTT in the fight's order", "fight_hidden"),
    ("Run the table", "Change the fight's order (drag a row; Labs: Initiative from askdnd)", "fight_order"),
    ("Run the table", "askdnd's table: places and maps, creatures, fog and the fight", "run_table"),
    ("Run the table", "The DM's scene notes (the DM alone: not reviewers or admins)", "scene_notes"),
    ("Set up askdnd", "Table: roles, who plays which character, adding characters and D&D Beyond links", "admin"),
    ("Set up askdnd", "Accounts (who can sign in, admins), Campaigns, test campaigns, tool corrections", "admin"),
    ("Set up askdnd", "Usage (Claude spending), backups and imports, the campaign doc", "admin"),
]
# The chart's columns: the three campaign roles, then Admin (a tool role, on top of any campaign role)
COLUMNS = [("Player", MEMBER, PLAYER), ("Reviewer", MEMBER, REVIEWER), ("DM", MEMBER, DM), ("Admin", ADMIN, PLAYER)]
# Things askdnd doesn't do for anyone, so nobody expects them
NOT_INCLUDED = [
    "Change anything on D&D Beyond (prepare spells, learn Wild Shape forms, level up): do that there, then refresh",
    "Send email or invitations: tell people yourself once you've added them here",
    "Show anyone's Google account beyond their name, email and picture",
    "Let anyone remove or demote the owner (set on Railway)",
]


def chart() -> dict:
    """The access chart on Manage › Table: a cell per campaign role, plus Admin."""
    rows = []
    for group, what, rule in CHART:
        cells = ["own"] * len(COLUMNS) if rule == "own" else [
            "yes" if allows(rule, tool, r) else "no" for _, tool, r in COLUMNS]
        rows.append({"group": group, "what": what, "cells": cells})
    groups = [(g, [r for r in rows if r["group"] == g]) for g in dict.fromkeys(r["group"] for r in rows)]
    return {"columns": [c[0] for c in COLUMNS], "rows": rows, "groups": groups, "not_included": NOT_INCLUDED}


def summary(tool: str | None, campaign_role: str | None) -> str:
    """One line for a person's row on Table: what they can do in this campaign."""
    if tool not in TOOL_ROLES:
        return "Can't sign in."
    parts = {
        DM: "Runs this campaign (everything a reviewer does); never sees its players' notes, pins, shortlists or reminders",
        REVIEWER: "Reads everything; runs recaps, entries and suggestions",
        PLAYER: "Reads everything and suggests corrections",
        None: "No role in this campaign yet",
    }[campaign_role]
    if tool == ADMIN:
        parts += "; as admin, also sets up accounts and spending"
    return parts + "."
