"""Backstage › History: every recorded change, with Restore; and Undo for an import.

Two views of the same records (Manage layout, 2026-10-23):
- the campaign's History (/c/<campaign>/manage/history): only that campaign's changes;
- askdnd's History (/manage/history, admins): changes that belong to no campaign (accounts, a character in none),
  or one import's changes in every campaign.

Who sees what: reviewers and admins see story changes (entries, glossary,
sessions, campaign). Characters and People changes are admins only. Players'
notes appear only for people who may read player notes (never the DM).
"""

from collections import defaultdict

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import access, config, history, house_rules, picks, web
from app import character_views as views
from app import characters as chars
from app import roll_recipes as rr
from app.admin import _guard
from app.auth import can_see_character_notes, can_set_house_rules, is_admin, is_reviewer
from app.db import get_db
from app.models import CampaignCharacter, Character, Entity, EventEntity, Revision, Status, User
from app.templating import templates

router = APIRouter(prefix="/manage/history")

STORY = ("entities", "glossary_terms", "game_sessions", "campaigns", "story_events", "entity_aliases", "relationships", "facts")
ADMIN_ONLY = ("characters", "campaign_characters", "users", "campaign_members")
NOTES = ("player_notes", "character_picks")
HOUSE = ("house_rules",)
ENTRY_TABLES = ("entities", "entity_aliases", "relationships", "facts", "story_events")  # (about World entries)
FILTERS = {"": ("Everything", None), "entries": ("Entries", ("entities", "entity_aliases", "relationships", "facts")),
           "moments": ("Key moments", ("story_events",)), "glossary": ("Glossary", ("glossary_terms",)),
           "sessions": ("Sessions", ("game_sessions",)), "characters": ("Characters", ("characters", "campaign_characters")),
           "notes": ("Player notes", NOTES), "people": ("People", ("users", "campaign_members")), "campaign": ("Campaign", ("campaigns",)),
           "house": ("House rules", HOUSE)}


def visible_tables(user: dict) -> tuple[str, ...]:
    tables = STORY + HOUSE + (ADMIN_ONLY if is_admin(user) else ()) + (NOTES if can_see_character_notes(user) else ())
    return tables


def may_restore(db: Session, user: dict, rev: Revision) -> bool:
    if rev.table in STORY:
        return is_reviewer(user)
    if rev.table in HOUSE:
        return can_set_house_rules(user)
    if rev.table in ADMIN_ONLY:
        return is_admin(user)
    if rev.table in NOTES:
        ch = db.get(Character, rev.character_id) if rev.character_id else None
        return can_see_character_notes(user) and (is_admin(user) or (ch is not None and picks.can_edit(db, user, ch)))
    return False


def recent_imports(db: Session, limit: int = 10) -> list[dict]:
    """Imports recorded in history, newest first, for Backstage › Backups and imports."""
    rows = db.scalars(select(Revision).where(Revision.source == "import", Revision.batch.is_not(None))
                      .order_by(Revision.id.desc()).limit(5000))
    batches: dict[str, dict] = {}
    for r in rows:
        b = batches.setdefault(r.batch, {"batch": r.batch, "at": r.created_at, "actor": r.actor, "changes": 0, "things": set()})
        b["changes"] += 1
        b["things"].add(r.label)
    out = sorted(batches.values(), key=lambda b: b["at"], reverse=True)[:limit]
    for b in out:
        b["things"] = len(b["things"])
    return out


PAGE = 300  # changes shown at once


def _matching(db: Session, q, keep) -> list[Revision]:
    """The newest PAGE changes from `q` that `keep(revision, campaign id)` accepts (read in chunks)."""
    out: list[Revision] = []
    last = None
    while len(out) < PAGE:
        chunk = list(db.scalars((q.where(Revision.id < last) if last else q).order_by(Revision.id.desc()).limit(1000)))
        if not chunk:
            break
        where = history.campaigns_of(db, chunk)
        out += [r for r in chunk if keep(r, where[r.id])]
        last = chunk[-1].id
    return out[:PAGE]


def _present(db: Session, r: Revision, people: dict[int, str]) -> dict:
    """A change in words people recognize (Brett, 2026-10-23): who plays a character by name, not account number;
    Wild Shape keeps by item name, as what was added or removed; a removed house rule as the ruling it was."""
    if r.field == "owner_id":
        name = lambda v: people.get(v, ("someone", ""))[0] if v else "Nobody"
        old, new = name(r.old), name(r.new)
        if old == new and r.old and r.new:  # two accounts with one name (an old and a new sign-in): say which
            old, new = f"{old} ({people[r.old][1]})", f"{new} ({people[r.new][1]})"
        return {"old": old, "new": new}
    if r.field == "wild_shape_keep":
        cc = db.get(CampaignCharacter, r.row_id)
        sheet = chars.character_summary(cc.character) if cc and cc.character else None
        label = lambda ref: ((views.find(sheet, ref) or {}).get("name") if sheet else None) or ref.split(":", 1)[-1].replace("-", " ").capitalize()
        before, after = set(r.old or []), set(r.new or [])
        bits = [f"Added {', '.join(sorted(label(x) for x in after - before))}" if after - before else "",
                f"removed {', '.join(sorted(label(x) for x in before - after))}" if before - after else ""]
        text = "; ".join(b for b in bits if b)
        return {"change": (text[:1].upper() + text[1:]) if text else "No change"}
    if r.table == "house_rules" and r.field == "deleted" and isinstance(r.old, dict):
        o = r.old
        text = house_rules.describe(o.get("field", ""), o.get("value", ""), rr.spell(o.get("target_key", "")))
        return {"old": f"{o.get('target_key', '')}: {text}" + (f" ({o['reason']})" if o.get("reason") else "")}
    if r.field == "deleted" and isinstance(r.old, dict):  # (what was deleted, by its name or words, not its fields: HI1)
        o = r.old
        said = next((str(o[k]) for k in ("name", "title", "term", "text", "summary", "value", "label") if o.get(k)), "")
        return {"old": " ".join(said.split())[:300] or "Something with no name"}
    return {"old": history.shown(r.old, r.field), "new": history.shown(r.new, r.field)}


@router.get("")
def history_page(request: Request, show: str = "", table: str = "", row: int | None = None, batch: str = "", older: int = 0,
                 db: Session = Depends(get_db)):
    in_campaign = access.path_slug.get() is not None
    user, denied = _guard(request, allow=is_reviewer if in_campaign else is_admin)
    if denied:
        return denied
    campaign = web.campaign(db) if in_campaign else None
    allowed = visible_tables(user)
    picked = [k for k in show.split(",") if k and k in FILTERS]  # (several at once, each a chip that turns on and off: AU4)
    tables = sorted({t for k in picked for t in FILTERS[k][1]}) if picked else allowed
    q = select(Revision).where(Revision.table.in_([t for t in tables if t in allowed]))
    if table and row is not None:
        q = q.where(Revision.table == table, Revision.row_id == row)
    if batch:
        q = q.where(Revision.batch == batch)
    if in_campaign:
        revs = _matching(db, q, lambda r, c: campaign is not None and c == campaign.id)
    elif batch:
        revs = _matching(db, q, lambda r, c: True)  # one import, in every campaign
    else:
        revs = _matching(db, q, lambda r, c: c is None)
    people = {u.id: (u.name if u.name and u.name != u.email else u.email, u.email) for u in db.scalars(select(User))}
    known = history.targets(db, revs)
    named = moments(db, revs, known)
    items = [_item(db, user, r, people, known, named, whole=True) for r in revs]  # (a line opens to its whole words: issue 177)
    entries = group_changes(items)
    days: dict[str, list] = defaultdict(list)
    for e in entries:
        days[e["at"].astimezone(config.TABLE_TIME).date()].append(e)  # (the table's day, never UTC's: the end-of-day review)
    for i, (_, entries) in enumerate(days.items()):  # (the newest week shows; older days wait behind the list's fold, in place: AU5)
        for e in entries:
            e["later"] = i >= DAYS_SHOWN
    private = _private_rows(db, campaign, revs, known)
    for e in entries_of(days):
        e["private"] = any(private(x["r"]) for x in e["items"])
    rows = [timeline_row(e) for e in entries_of(days)]
    keys = ([k for k, v in FILTERS.items() if k and set(v[1]) & set(allowed)] if in_campaign else ["people", "characters"])
    toggled = lambda k: ",".join(x for x in keys if (x in picked) != (x == k))  # (this chip's press: the set with it turned over)
    shown_filters = [{"key": k, "label": FILTERS[k][0], "on": k in picked, "show": toggled(k)} for k in keys]  # (no Everything chip: none on is everything)
    return templates.TemplateResponse(request, "admin_history.html", {
        "rows": rows, "show": show, "filters": shown_filters, "in_campaign": in_campaign, "campaign": campaign,
        "page_url": f"{web.base()}/manage/history" if in_campaign else "/manage/history",  # not "here": every page already has that (the campaign)
        "focus": revs[0].label if (table and row is not None and revs) else "", "batch": batch,
        "toast": request.session.pop("toast", None)})


LONG = 160  # (before and after longer than this together: Open it, in the row)
DAYS_SHOWN = 7  # (the newest week of days with changes, then Show older: Brett's pick HI3, Nov 25)
RUN_SECONDS = 180  # (changes to many things alike within three minutes are one: a publish, Brett's pick HI1)
NOUNS = {"story_events": ("key moment", "key moments"), "entities": ("entry", "entries"), "glossary_terms": ("glossary term", "glossary terms"),
         "game_sessions": ("session", "sessions"), "characters": ("character", "characters"), "campaign_characters": ("character", "characters"),
         "users": ("person", "people"), "campaign_members": ("person", "people"), "facts": ("fact", "facts"),
         "relationships": ("relationship", "relationships"), "entity_aliases": ("name", "names"), "house_rules": ("house rule", "house rules"),
         "player_notes": ("note", "notes"), "character_picks": ("mark", "marks"), "campaigns": ("campaign", "campaigns")}


def moments(db: Session, revs: list[Revision], known: dict) -> dict[int, tuple[str, int | None]]:
    """Each key moment a page of changes is about, as {row id: (its words, its session's number)}, one read for all:
    from the moment itself, or, once it's deleted, from the change that deleted it (issue 123: a batch of published
    moments since deleted showed as 23 of "Key moment, a session")."""
    from app.models import GameSession

    ids = {r.row_id for r in revs if r.table == "story_events"}
    if not ids:
        return {}
    found = {i: (known.get(("story_events", i)).text, known.get(("story_events", i)).session_id) for i in ids if known.get(("story_events", i)) is not None}
    for r in revs:  # (a deletion on this page carries the words)
        if r.table == "story_events" and r.row_id not in found and isinstance(r.old, dict) and r.old.get("text"):
            found[r.row_id] = (r.old["text"], r.old.get("session_id"))
    gone = ids - found.keys()
    if gone:
        for d in db.scalars(select(Revision).where(Revision.table == "story_events", Revision.row_id.in_(gone), Revision.field == "deleted")):
            if isinstance(d.old, dict) and d.old.get("text"):
                found[d.row_id] = (d.old["text"], d.old.get("session_id"))
    numbers = dict(db.execute(select(GameSession.id, GameSession.number).where(GameSession.id.in_({sid for _, sid in found.values() if sid} or {0}))).all())
    return {i: (words, numbers.get(sid)) for i, (words, sid) in found.items()}


SHORT = 60  # (a key moment's words in History's list: the window shows them whole, issue 177)


def _subject(r: Revision, known: dict, named: dict | None = None, whole: bool = False) -> str:
    """What a change is about, named (Brett's pick HI1): a key moment by its own words and its session (issue 123), else
    the row's label. The list cuts a moment's words at SHORT; the window (`whole`) shows them all, as what you'd
    restore has to be read to be judged (issue 177: "I cannot see the full text so it is difficult to make a decision")."""
    if r.table == "story_events" and named and r.row_id in named:
        text, number = named[r.row_id]
        words = " ".join(str(text).split())
        if not whole and len(words) > SHORT:
            words = words[:SHORT] + "…"
        return (f"Session {number} · " if number else "") + f"“{words}”"
    return r.label or NOUNS.get(r.table, (r.table, r.table))[0].capitalize()


def _item(db: Session, user: dict, r: Revision, people: dict, known: dict, named: dict | None = None, whole: bool = False) -> dict:
    by_email = {e: n for n, e in people.values()}
    return {"r": r, "field": history.FIELD_LABELS.get(r.field, r.field), "source": history.SOURCES.get(r.source, r.source),
            "subject": _subject(r, known, named, whole), "short": _subject(r, known, named), "who": by_email.get((r.actor or "").lower(), r.actor or ""),  # (people by name: S5)
            **_present(db, r, people),
            "long": r.field in ("summary", "description", "data", "note", "deleted") or len(str(r.old or "")) + len(str(r.new or "")) > LONG,  # (a rule's data is for the window, not the row)
            "restorable": may_restore(db, user, r) and history.can_restore(db, r, known)}


def group_changes(items: list[dict]) -> list[dict]:
    """The changes, newest first, as History's rows (Brett's picks HI1 and AH1, Nov 25): one import is one row; the
    same field of one thing changed again and again is one row (changed 8 times, now Nobody); the same change to many
    things together (a session's 24 key moments published) is one row. Each row keeps its changes, in order."""
    out: list[dict] = []
    for x in items:
        r, last = x["r"], (out[-1] if out else None)
        if last is not None:
            y = last["items"][-1]["r"]
            same_batch = r.batch and r.batch == y.batch
            same_run = (r.table, r.row_id, r.field, r.actor) == (y.table, y.row_id, y.field, y.actor) and not r.batch and not y.batch
            alike = ((r.table, r.field, r.actor) == (y.table, y.field, y.actor) and r.new == y.new and r.row_id != y.row_id
                     and not r.batch and abs((y.created_at - r.created_at).total_seconds()) <= RUN_SECONDS)
            if same_batch or (same_run and last["kind"] in ("one", "run")) or (alike and last["kind"] in ("one", "alike")):
                last["items"].append(x)
                last["kind"] = "batch" if same_batch else "run" if same_run else "alike"
                continue
        out.append({"kind": "one", "items": [x]})
    for e in out:
        first, newest = e["items"][-1], e["items"][0]
        e["at"], e["ids"] = newest["r"].created_at, [x["r"].id for x in e["items"]]
        e["who"] = newest["who"]
        n = len(e["items"])
        if e["kind"] == "one":
            e["title"] = newest["short"]  # (a title stays short; the window's lines carry the whole words)
        elif e["kind"] == "batch":
            e["title"] = f"An import: {n} changes" if newest["r"].source in ("import", "undo-import") else f"{n} changes together"
        elif e["kind"] == "run":
            e["title"] = f"{newest['short']}: {newest['field'].lower()}"
            e["run"] = {"n": n, "since": first["r"].created_at, "now": newest.get("new") or newest.get("change") or "—"}  # (times through `clock`: the viewer's own)
        else:
            noun = NOUNS.get(newest["r"].table, ("thing", "things"))[1]
            field, value = newest["field"], str(newest.get("new") or "")
            if newest["r"].field == "deleted":
                e["title"] = f"{n} {noun} deleted"
            elif value.lower() == field.lower() or newest["r"].field == "status":
                e["title"] = f"{n} {noun} {value.lower() or field.lower()}"  # (24 key moments published)
            else:
                e["title"] = f"{n} {noun}: {field.lower()} → {value}" if value else f"{n} {noun}: {field.lower()} changed"
    return out


def _private_rows(db: Session, campaign, revs: list[Revision], known: dict):
    """Which changes a line is drawn `data-private` for (issue 323), so a note sent from History never carries them: a
    player's notes and marks (T5), and anything about a hidden World entry, its names, facts and ties, and a key moment
    that names one (CLAUDE.md › Hidden is as if it didn't exist). An entry deleted or merged away counts as hidden when
    its saved content (the `deleted` revision's) says it wasn't published; a fact, name, tie or key moment whose row is
    gone, when what it saved names an entry that isn't a published one (or it saved none)."""
    # (askdnd's own History, no campaign, is where a deleted entry's changes go: its campaign can't be found any more)
    here = [Entity.campaign_id == campaign.id] if campaign is not None else []
    naming: set[int] = set()
    saved: dict[tuple[str, int], dict] = {}  # (table, row id): the content a gone row's deletion kept
    published, hidden = set(), set()
    if any(r.table in ENTRY_TABLES for r in revs):
        for i, status in db.execute(select(Entity.id, Entity.status).where(*here)):
            (published if status == Status.PUBLISHED else hidden).add(i)
    if hidden:
        naming = set(db.scalars(select(EventEntity.event_id).where(EventEntity.entity_id.in_(hidden))))
    gone: dict[str, set[int]] = {}
    for r in revs:
        if r.table in ENTRY_TABLES and known.get((r.table, r.row_id)) is None:
            gone.setdefault(r.table, set()).add(r.row_id)
    for table, ids in gone.items():
        for d in db.scalars(select(Revision).where(Revision.table == table, Revision.field == "deleted", Revision.row_id.in_(ids))):
            if isinstance(d.old, dict):
                saved[(d.table, d.row_id)] = d.old

    def names(content: dict) -> set:
        ids = {content.get(a) for a in ("entity_id", "from_entity_id", "to_entity_id")} | set(content.get("entity_ids") or [])
        return ids - {None}

    def private(r: Revision) -> bool:
        if r.table in NOTES:
            return True
        if r.table not in ENTRY_TABLES:
            return False
        obj = known.get((r.table, r.row_id))
        if r.table == "entities":
            if obj is not None:
                return obj.status != Status.PUBLISHED
            content = r.old if r.field == "deleted" and isinstance(r.old, dict) else saved.get((r.table, r.row_id))
            return not content or content.get("status") != Status.PUBLISHED.value
        if obj is not None:
            if r.table == "story_events":
                return r.row_id in naming
            return bool({getattr(obj, a, None) for a in ("entity_id", "from_entity_id", "to_entity_id")} - {None} - published)
        content = r.old if r.field == "deleted" and isinstance(r.old, dict) else saved.get((r.table, r.row_id))
        return not content or bool(names(content) - published)

    return private


def entries_of(days: dict) -> list[dict]:
    return [e for entries in days.values() for e in entries]


def timeline_row(e: dict) -> dict:
    """A History row as a line of the one timeline (Brett's pick 14A, Dec 1): what changed, and how, on the line; who,
    by their mark; it opens to its before and after with Restore (admin_history.html `change`)."""
    x = e["items"][0]
    r = x["r"]
    if e.get("run"):
        sub = f"changed {e['run']['n']} times since {e['run']['since'].astimezone(config.TABLE_TIME):%-I:%M %p} · now {e['run']['now']}"
    elif e["kind"] != "one":
        sub = ""
    elif r.field == "deleted":
        sub = "deleted: " + _cut(x.get("old"))
    elif x.get("change"):
        sub = x["change"]
    elif x["long"]:
        sub = f"{x['field'].lower()} changed"
    else:
        sub = f"{x['field'].lower()}: {x.get('old')} → {x.get('new')}"
    if r.source in ("import", "undo-import") and e["kind"] == "one":
        sub = f"{sub} · {x['source']}" if sub else x["source"]
    person = "@" in (r.actor or "")
    return web.timeline_row(e["at"], e["title"], who=e["who"] or "askdnd", mine=person, event=f"history-{e['kind']}", sub=sub,
                            later=e["later"], opens=True, e=e,
                            attrs=f' data-kind="{e["kind"]}" data-revs="{",".join(str(i) for i in e["ids"])}"' + (" data-private" if e.get("private") else ""))


def _cut(words, n: int = 140) -> str:
    words = str(words or "")
    return words[:n] + ("…" if len(words) > n else "")


@router.post("/{rev_id:int}/restore")
def restore(request: Request, rev_id: int, db: Session = Depends(get_db)):
    user, denied = _guard(request, allow=is_reviewer)
    if denied:
        return denied
    rev = db.get(Revision, rev_id)
    if rev is None or rev.table not in visible_tables(user) or not may_restore(db, user, rev) or not history.can_restore(db, rev):
        request.session["toast"] = web.notice("That can't be restored.", "warn")
    else:
        request.session["toast"] = history.restore(db, rev)
        db.commit()
    return RedirectResponse(request.headers.get("referer") or f"{web.base()}/manage/history", status_code=303)


@router.post("/undo-import")
def undo_import(request: Request, batch: str = Form(...), db: Session = Depends(get_db)):
    user, denied = _guard(request)  # admins
    if denied:
        return denied
    done, skipped = history.undo_import(db, batch)
    db.commit()
    request.session["toast"] = f"Import undone: {done} change{'s' if done != 1 else ''} put back" + (
        f", {skipped} left alone (changed again since)" if skipped else "")
    return RedirectResponse("/manage/backups", status_code=303)
