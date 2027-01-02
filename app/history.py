"""Version history: every change to the fields below is recorded as a Revision
(old value, new value, who, how), so anything edited in place can be restored.

It hooks into every database flush, so no page has to remember to record it.
Who and how come from context set elsewhere: auth.current_user sets the actor;
the importer, Claude rewrites, recap proposals and restores set the source.

Players' notes keep the same privacy in history: their revisions carry the
character id and are shown only to people who may read player notes.
"""

import contextvars
import secrets
from contextlib import contextmanager
from datetime import date, datetime
from enum import Enum

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from app.models import (
    Campaign,
    CampaignCharacter,
    CampaignMember,
    Character,
    CharacterPick,
    Entity,
    EntityAlias,
    EntityRelation,
    EventKind,
    Fact,
    GameSession,
    GlossaryTerm,
    HouseRule,
    PlayerNote,
    Revision,
    Role,
    Status,
    StoryEvent,
    User,
)

TRACKED = {
    Entity: ("name", "summary", "quest_open", "status"),
    GlossaryTerm: ("term", "description"),
    GameSession: ("title", "played_on"),
    Character: ("name", "ddb_id", "player_name", "owner_id"),
    CampaignCharacter: ("wild_shape_keep",),
    PlayerNote: ("title", "status", "data"),
    CharacterPick: ("note",),
    Campaign: ("name", "dm_name", "books"),
    User: ("name", "access"),
    CampaignMember: ("role", "left_on"),
    HouseRule: ("value", "reason"),
    StoryEvent: ("text", "kind", "status"),
    EntityAlias: ("alias", "misspelling", "note"),
    EntityRelation: ("type", "note"),
    Fact: ("text", "status"),
}
# Their whole content goes into history when deleted, so it can be brought back
KEEP_ON_DELETE = (PlayerNote, GlossaryTerm, StoryEvent, EntityAlias, EntityRelation, Fact, Entity, HouseRule)
# Everything needed to recreate a deleted row (besides its tracked fields)
DELETE_CONTEXT = {
    PlayerNote: ("kind", "character_id", "position", "campaign_id"),
    GlossaryTerm: ("campaign_id", "misheard_as"),
    StoryEvent: ("session_id", "position"),
    EntityAlias: ("entity_id",),
    EntityRelation: ("from_entity_id", "to_entity_id"),
    Fact: ("entity_id", "author_name", "author_email", "kind"),
    Entity: ("campaign_id", "kind"),
    HouseRule: ("campaign_id", "target_kind", "target_key", "field", "set_by"),
}
BRING_BACK = ("player_notes", "glossary_terms", "story_events", "entity_aliases", "relationships", "facts", "house_rules")
SOURCES = {"edit": "Edited", "import": "Import", "claude": "Claude rewrite accepted", "recap": "From a recap",
           "restore": "Restored", "undo-import": "Import undone", "cleanup": "Doubled key moments cleaned up"}
FIELD_LABELS = {"summary": "Description", "quest_open": "Quest", "status": "Published", "name": "Name", "term": "Term",
                "description": "Description", "title": "Title", "played_on": "Date played", "ddb_id": "D&D Beyond link",
                "player_name": "Player name", "owner_id": "Played by", "data": "Content", "note": "Note",
                "dm_name": "DM name", "access": "Access", "is_dm": "DM", "role": "Role", "left_on": "Left the campaign", "value": "Rule", "reason": "Why", "deleted": "Deleted",
                "wild_shape_keep": "Kept in Wild Shape", "books": "Books", "text": "Text", "kind": "Kind", "alias": "Name",
                "misspelling": "Misspelling", "type": "Relationship"}

_actor: contextvars.ContextVar[str] = contextvars.ContextVar("history_actor", default="")
_source: contextvars.ContextVar[tuple[str, str | None]] = contextvars.ContextVar("history_source", default=("edit", None))


def set_actor(email: str) -> None:
    _actor.set(email or "")


@contextmanager
def source(name: str, batch: str | None = None):
    """Mark changes made inside this block (e.g. source("import", batch))."""
    token = _source.set((name, batch))
    try:
        yield
    finally:
        _source.reset(token)


def mark(name: str) -> None:
    """Label the rest of this request's changes (they're saved when the page commits)."""
    _source.set((name, None))


def new_batch() -> str:
    return secrets.token_hex(8)


def _json(v):
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def _entity_name(obj, entity_id) -> str:
    from sqlalchemy.orm import object_session

    e = object_session(obj).get(Entity, entity_id) if entity_id and object_session(obj) else None
    return e.name if e else "an entry"


def label(obj) -> str:
    if isinstance(obj, StoryEvent):
        gs = obj.session
        return f"Key moment, {'Session ' + str(gs.number) if gs and gs.number else 'a session'}"
    if isinstance(obj, EntityAlias):
        return f"Other name of {_entity_name(obj, obj.entity_id)}"
    if isinstance(obj, EntityRelation):
        return f"Relationship: {_entity_name(obj, obj.from_entity_id)} {obj.type.replace('_', ' ')} {_entity_name(obj, obj.to_entity_id)}"
    if isinstance(obj, Fact):
        return f"Fact on {_entity_name(obj, obj.entity_id)}"
    if isinstance(obj, Entity):
        return f"{obj.name} ({obj.kind.value if obj.kind else ''})"
    if isinstance(obj, GlossaryTerm):
        return f"Glossary: {obj.term}"
    if isinstance(obj, GameSession):
        return f"Session {obj.number}" if obj.number else f"Session of {obj.played_on}"
    if isinstance(obj, HouseRule):
        return f"House rule: {obj.target_key}"
    if isinstance(obj, CampaignMember):
        who = obj.user.name if obj.user else obj.user_id
        return f"Role: {who} in {obj.campaign.name if obj.campaign else 'a campaign'}"
    if isinstance(obj, CampaignCharacter):
        return f"Character: {obj.character.name if obj.character else obj.character_id}"
    if isinstance(obj, Character):
        return f"Character: {obj.name or obj.id}"
    if isinstance(obj, PlayerNote):
        return f"Note: {obj.title}"
    if isinstance(obj, CharacterPick):
        return f"Note on {obj.ref.split(':', 1)[-1]}"
    if isinstance(obj, Campaign):
        return f"Campaign: {obj.name}"
    if isinstance(obj, User):
        return f"Person: {obj.email}"
    return type(obj).__name__


def _character_id(obj) -> int | None:
    return getattr(obj, "character_id", None) if isinstance(obj, (PlayerNote, CharacterPick)) else None


@event.listens_for(Session, "before_flush")
def _record(session: Session, flush_context, instances) -> None:
    src, batch = _source.get()
    actor = _actor.get()
    for obj in list(session.dirty):
        fields = TRACKED.get(type(obj))
        if not fields or not session.is_modified(obj, include_collections=False):
            continue
        state = inspect(obj)
        for f in fields:
            hist = state.attrs[f].history
            if not hist.has_changes():
                continue
            old = hist.deleted[0] if hist.deleted else None
            new = hist.added[0] if hist.added else None
            if _json(old) == _json(new):
                continue
            session.add(Revision(table=type(obj).__tablename__, row_id=obj.id, label=label(obj)[:300], field=f,
                                 old=_json(old), new=_json(new), actor=actor, source=src, batch=batch,
                                 character_id=_character_id(obj)))
    for obj in list(session.deleted):
        if isinstance(obj, KEEP_ON_DELETE):
            content = {f: _json(getattr(obj, f)) for f in TRACKED[type(obj)]}
            content |= {f: _json(getattr(obj, f)) for f in DELETE_CONTEXT[type(obj)]}
            if isinstance(obj, StoryEvent):
                content["entity_ids"] = [e.id for e in obj.entities]
            session.add(Revision(table=type(obj).__tablename__, row_id=obj.id, label=label(obj)[:300], field="deleted",
                                 old=content, new=None, actor=actor, source=src, batch=batch,
                                 character_id=_character_id(obj)))


# ------------------------------------------------------------------ restore

MODELS = {m.__tablename__: m for m in TRACKED}


def _value(model, field: str, v):
    if model is Entity and field == "status":
        return Status(v) if v is not None else Status.DRAFT
    if model is GameSession and field == "played_on":
        return date.fromisoformat(v) if v else None
    if model is StoryEvent and field == "status":
        return Status(v) if v is not None else Status.DRAFT
    if model is StoryEvent and field == "kind":
        return EventKind(v)
    if model is CampaignMember and field == "role":
        return Role(v)
    if model is CampaignMember and field == "left_on":
        return date.fromisoformat(v) if v else None
    return v


def target(db: Session, rev: Revision, known: dict | None = None):
    if known is not None and (rev.table, rev.row_id) in known:
        return known[(rev.table, rev.row_id)]
    model = MODELS.get(rev.table)
    return db.get(model, rev.row_id) if model else None


def targets(db: Session, revs: list[Revision]) -> dict:
    """The rows a page of changes is about, one read per table (Nov 20: History looked each one up on its own, ~400
    reads a page): {(table, row id): the row, or None where it's gone}."""
    want: dict[str, set[int]] = {}
    for r in revs:
        if r.table in MODELS:
            want.setdefault(r.table, set()).add(r.row_id)
    out: dict = {}
    for table, ids in want.items():
        model = MODELS[table]
        found = {o.id: o for o in db.scalars(select(model).where(model.id.in_(ids)))}
        out |= {(table, i): found.get(i) for i in ids}
    return out


def can_restore(db: Session, rev: Revision, known: dict | None = None) -> bool:
    """`known`: `targets` of the page it's on, so a page asks once per table, not once per change."""
    if rev.field == "deleted":
        return rev.table in BRING_BACK and target(db, rev, known) is None
    obj = target(db, rev, known)
    if isinstance(obj, Character) and rev.field == "owner_id" and rev.old and db.get(User, rev.old) is None:
        return False  # (who played it then has no account any more)
    return obj is not None and rev.field in TRACKED.get(type(obj), ())


def _changed(rev: Revision) -> None:
    """Rules cached in memory (house rules) are read again after a restore."""
    if rev.table == "house_rules":
        from app import house_rules

        house_rules.invalidate()


def restore(db: Session, rev: Revision) -> str:
    """Put back the value from before this change (or recreate a deleted note or term)."""
    with source("restore"):
        if rev.field == "deleted":
            c = dict(rev.old or {})
            if rev.table == "player_notes":
                db.add(PlayerNote(character_id=c["character_id"], kind=c["kind"], title=c.get("title", ""),
                                  status=c.get("status", ""), data=c.get("data") or {}, position=c.get("position", 0),
                                  campaign_id=c.get("campaign_id")))
            elif rev.table == "glossary_terms":
                db.add(GlossaryTerm(campaign_id=c["campaign_id"], term=c.get("term", ""), description=c.get("description", ""),
                                    misheard_as=c.get("misheard_as") or []))
            elif rev.table == "story_events":
                ev = StoryEvent(session_id=c["session_id"], position=c.get("position", 0), kind=EventKind(c["kind"]),
                                text=c.get("text", ""), status=Status(c.get("status") or Status.DRAFT.value),
                                by_hand=True)  # (a person brought it back: a redraft leaves it)
                ev.entities = [e for e in (db.get(Entity, i) for i in c.get("entity_ids") or []) if e]
                db.add(ev)
            elif rev.table == "entity_aliases":
                db.add(EntityAlias(entity_id=c["entity_id"], alias=c.get("alias", ""), note=c.get("note", ""),
                                   misspelling=bool(c.get("misspelling"))))
            elif rev.table == "relationships":
                db.add(EntityRelation(from_entity_id=c["from_entity_id"], to_entity_id=c["to_entity_id"], type=c.get("type", ""),
                                      note=c.get("note", "")))
            elif rev.table == "facts":
                db.add(Fact(entity_id=c["entity_id"], text=c.get("text", ""), status=c.get("status", "merged"),
                            author_name=c.get("author_name", ""), author_email=c.get("author_email", ""), kind=c.get("kind", "addition")))
            elif rev.table == "house_rules":
                db.add(HouseRule(campaign_id=c["campaign_id"], target_kind=c["target_kind"], target_key=c["target_key"],
                                 field=c["field"], value=c.get("value", ""), reason=c.get("reason", ""), set_by=c.get("set_by", "")))
            db.flush()
            _changed(rev)
            return f"Brought back {rev.label}"
        obj = target(db, rev)
        if obj is None:
            raise ValueError("That no longer exists.")
        if not _put_back(db, obj, rev):
            raise ValueError("That person no longer has an account.")
        if isinstance(obj, StoryEvent):
            obj.by_hand, obj.superseded = True, False  # (a person's choice: a redraft leaves it)
        db.flush()
        _changed(rev)
    return f"Restored {FIELD_LABELS.get(rev.field, rev.field).lower()} of {rev.label}"


def _put_back(db: Session, obj, rev: Revision) -> bool:
    """The old value on its row. Who plays a character goes back with its written name as it stands, but not one written
    since, for whoever played it meanwhile (issue 461). One written since stays when it's nobody's leftover (issue 498):
    the same person plays it already, it's the name the character had when they did (put back first), or the character
    had a name and no account before, and it was only corrected. False when that person has no account any more."""
    if isinstance(obj, Character) and rev.field == "owner_id":
        user = db.get(User, rev.old) if rev.old else None
        if rev.old and user is None:
            return False
        if obj.owner_id == rev.old:
            return True
        its = db.scalars(select(Revision).where(Revision.table == rev.table, Revision.row_id == obj.id, Revision.field.in_(("player_name", "owner_id")),
                                                Revision.id >= rev.id - 1).order_by(Revision.id)).all()
        names, later = [r for r in its if r.field == "player_name"], [r for r in its if r.field == "owner_id" and r.id > rev.id]
        again = next((r for r in later if r.new not in (None, rev.new)), None)  # (someone else: not nobody, nor the same person once more)
        since = [r for r in names if r.id > rev.id]
        beside = next((r for r in names if r.id < rev.id and r.created_at == rev.created_at), None)  # (written in the same save)
        obj.owner, obj.owner_id = user, rev.old
        theirs = {r.old for r in names if r.id < rev.id} | {r.old for r in since[:1] if not beside}  # (cleared in the same save, recorded just before; or as it stood)
        came = {r.id for r in since for o in later if o.new and o.id == r.id + 1 and o.created_at == r.created_at}  # (names written in the same save as a player)
        corrected = rev.old is None and all(r.old and r.id not in came and (again is None or r.id < again.id) for r in since)
        # (not one written since someone else played it, or that came with a player)
        if beside and (not since or (beside.new and not later)):
            obj.player_name = beside.old or ""  # (the next player's name came with them, and goes with them, corrected or not: issues 508, 511)
        elif since and not corrected and (obj.player_name or "") not in theirs:
            obj.player_name = ""
    setattr(obj, rev.field, _value(type(obj), rev.field, rev.old))
    return True


def undo_import(db: Session, batch: str) -> tuple[int, int]:
    """Put back everything one import changed, newest first. A field changed again
    since the import is left alone. Returns (restored, skipped)."""
    done = skipped = 0
    named = lambda r: (r.table, r.field) == ("characters", "player_name")
    revs = list(db.scalars(select(Revision).where(Revision.batch == batch).order_by(Revision.id.desc())))
    revs.sort(key=named)  # (who plays a character first: its written name goes back with them, or not at all)
    back: dict[int, bool] = {}  # {character id: whether who played it before is back}, for those the import gave to someone
    with source("undo-import", batch=None):
        for rev in revs:
            if rev.field == "deleted":
                continue
            obj = target(db, rev)
            same = obj is not None and _json(getattr(obj, rev.field)) == rev.new
            if named(rev) and rev.row_id in back:
                same = back[rev.row_id]
            if not same or not _put_back(db, obj, rev):
                skipped += 1
                same = False
            else:
                done += 1
            if (rev.table, rev.field) == ("characters", "owner_id"):
                back[rev.row_id] = same
        db.flush()
    return done, skipped


# ------------------------------------------------------------------ which campaign a change belongs to

# How a row leads to its campaign: (its column, what that column points at). Deleted rows keep the column in `old`.
LEADS_TO = {
    "entities": ("campaign_id", "campaign"), "glossary_terms": ("campaign_id", "campaign"),
    "game_sessions": ("campaign_id", "campaign"), "campaigns": ("id", "campaign"), "house_rules": ("campaign_id", "campaign"),
    "campaign_members": ("campaign_id", "campaign"), "campaign_characters": ("campaign_id", "campaign"),
    "player_notes": ("campaign_id", "campaign"), "story_events": ("session_id", "session"),
    "entity_aliases": ("entity_id", "entity"), "relationships": ("from_entity_id", "entity"), "facts": ("entity_id", "entity"),
    "characters": ("id", "character"), "character_picks": ("character_id", "character"),
}


def campaigns_of(db: Session, revs: list[Revision]) -> dict[int, int | None]:
    """{revision id: the campaign its change belongs to}, None for askdnd as a whole (accounts; a character in no
    campaign). A character's changes belong to the campaign it's in now."""
    pointers: dict[int, tuple[str, int | None]] = {}
    live: dict[str, set[int]] = {}
    for r in revs:
        col, kind = LEADS_TO.get(r.table, (None, None))
        if kind is None:
            pointers[r.id] = ("", None)
        elif col == "id":
            pointers[r.id] = (kind, r.row_id)
        elif r.field == "deleted":
            pointers[r.id] = (kind, (r.old or {}).get(col))
        else:
            live.setdefault(r.table, set()).add(r.row_id)
    values: dict[tuple[str, int], int | None] = {}
    for table, ids in live.items():
        model = MODELS[table]
        col = LEADS_TO[table][0]
        values |= {(table, i): v for i, v in db.execute(select(model.id, getattr(model, col)).where(model.id.in_(ids)))}
    for r in revs:
        if r.id not in pointers:
            pointers[r.id] = (LEADS_TO[r.table][1], values.get((r.table, r.row_id)))
        if pointers[r.id][1] is None and r.character_id:  # a player's note from before notes had a campaign
            pointers[r.id] = ("character", r.character_id)
    want = {k: {i for kk, i in pointers.values() if kk == k and i} for k in ("session", "entity", "character")}
    via = {("session", i): c for i, c in db.execute(select(GameSession.id, GameSession.campaign_id).where(GameSession.id.in_(want["session"])))}
    via |= {("entity", i): c for i, c in db.execute(select(Entity.id, Entity.campaign_id).where(Entity.id.in_(want["entity"])))}
    via |= {("character", i): c for i, c in db.execute(select(CampaignCharacter.character_id, CampaignCharacter.campaign_id).where(
        CampaignCharacter.character_id.in_(want["character"]), CampaignCharacter.left_on.is_(None)))}
    return {rid: (i if kind == "campaign" else via.get((kind, i))) for rid, (kind, i) in pointers.items()}


def _item(v, field: str) -> str:
    """One entry of a list in a note: a step reads "Bonus action: Wild Shape", a turn "Turn 1 · Setup: …"."""
    if not isinstance(v, dict):
        return shown(v, field)
    if "text" in v and set(v) <= {"kind", "text", "ref"}:
        return f"{str(v.get('kind') or '').capitalize()}: {v['text']}" if v.get("kind") else str(v["text"])
    if "label" in v:
        rest = {k: x for k, x in v.items() if k != "label"}
        body = shown(rest, field) if any(x not in ("", None, [], {}) for x in rest.values()) else ""
        return f"{v['label']}: {body}" if body and body != "—" else str(v["label"])
    return shown(v, field)


def shown(value, field: str) -> str:
    """A value as the history page shows it."""
    if field == "quest_open":
        return {True: "Open", False: "Done", None: "Not set"}.get(value, str(value))
    if field == "status":
        return "Published" if value == Status.PUBLISHED.value else "Not published"
    if field == "is_dm":
        return "Yes" if value else "No"
    if field == "role":
        return {"dm": "DM", "reviewer": "Reviewer", "player": "Player"}.get(value, str(value))
    if field == "access":
        return {"member": "Member", "admin": "Admin", "removed": "Removed"}.get(value, str(value))
    if value is None or value == "":
        return "—"
    if isinstance(value, dict):  # a deleted row or a note's content: what a person wrote, not the row's bookkeeping
        hidden = {"position", "set_by", "target_kind"}
        return " · ".join(f"{k.replace('_', ' ').capitalize()}: {shown(v, k)}" for k, v in value.items()
                          if v not in ("", None, [], {}) and k not in hidden and not k.endswith("_id"))
    if isinstance(value, list):  # e.g. a combo's turns, each with its steps
        sep = " / " if any(isinstance(v, (dict, list)) for v in value) else ", "
        return sep.join(_item(v, field) for v in value if v not in ("", None, [], {})) or "—"
    return str(value)

