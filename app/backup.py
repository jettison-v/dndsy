"""Whole-database backups: every table's rows in one gzipped JSON file.

Nightly, scripts/backup_db.py uploads one to S3 under v2/backups/ (never anywhere
else in the bucket, which the legacy app also uses) and keeps the last 30 days.
scripts/restore_db.py loads one into an empty database built with
`alembic upgrade` (to head, or to the backup's own version and then head).

The database never holds raw transcripts (CLAUDE.md), so backups don't either.
They do hold players' notes and the campaign record, so the bucket stays private.
"""

import base64
import gzip
import json
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Connection, MetaData, bindparam, insert, inspect, text

import app.models  # noqa: F401  (registers every table)
from app.db import Base

PREFIX = "v2/backups/"
KEEP_DAYS = 30
FORMAT = 1


def _json(v):
    if isinstance(v, (datetime, date)):
        return {"$dt": v.isoformat()}
    if isinstance(v, (bytes, memoryview)):
        return {"$b64": base64.b64encode(bytes(v)).decode()}
    if isinstance(v, Decimal):
        return float(v)
    return v


def _back(v, column):
    if isinstance(v, dict) and set(v) == {"$dt"}:
        return datetime.fromisoformat(v["$dt"]) if "T" in v["$dt"] else date.fromisoformat(v["$dt"])
    if isinstance(v, dict) and set(v) == {"$b64"}:
        return base64.b64decode(v["$b64"])
    return v


def tables(metadata: MetaData | None = None):
    return (metadata or Base.metadata).sorted_tables  # parents before children


def number_from(name: str) -> int:
    """Where today's code says a table's numbering starts (its `info`, app/fft/models.py `numbered_from`), else 0."""
    t = Base.metadata.tables.get(name)
    return int(t.info.get("number_from", 0)) if t is not None else 0


def dump(conn: Connection) -> dict:
    """Every row of every table, plus the database version (alembic)."""
    version = None
    if inspect(conn).has_table("alembic_version"):  # tests build the schema without alembic
        version = conn.execute(text("select version_num from alembic_version")).scalar()
    data = {"format": FORMAT, "made_at": datetime.now(UTC).isoformat(), "alembic": version, "tables": {}}
    for t in tables():
        rows = conn.execute(t.select().order_by(*t.primary_key.columns)).mappings()
        data["tables"][t.name] = [{k: _json(v) for k, v in r.items()} for r in rows]
    return data


def to_bytes(data: dict) -> bytes:
    return gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def from_bytes(raw: bytes) -> dict:
    data = json.loads(gzip.decompress(raw))
    if data.get("format") != FORMAT:
        raise ValueError("Not an askdnd backup (or a newer format).")
    return data


def load_order(live: MetaData) -> list:
    """The database's tables in the order a backup goes in: today's code's order, and a table the database has that
    today's code doesn't (a backup from before a table was dropped, restored at its own version and then upgraded:
    Roadmap item 64's 23 Workshop tables, Dec 4) just before the first table that points at it, so a row naming it
    (fft_tries' check) finds it loaded."""
    known = [live.tables[t.name] for t in tables() if t.name in live.tables]
    names = {t.name for t in known}
    extra = {n: t for n, t in live.tables.items() if n not in names and n != "alembic_version"}
    at = {t.name: i for i, t in enumerate(known)}
    need = dict.fromkeys(extra, len(known))  # (the place of the first known table that needs it, directly or through another)
    changed = True
    while changed:
        changed = False
        for t in [*known, *extra.values()]:
            mine = at.get(t.name, need.get(t.name))
            for fk in t.foreign_keys:
                parent = fk.column.table.name
                if parent in extra and parent != t.name and mine < need[parent]:
                    need[parent], changed = mine, True
    placed: set[str] = set()

    def place(name: str) -> list:  # its own extra parents first
        if name in placed:
            return []
        placed.add(name)
        parents = sorted({fk.column.table.name for fk in extra[name].foreign_keys} & extra.keys() - {name})
        return [*(t for p in parents for t in place(p)), extra[name]]

    order = []
    for i, t in enumerate([*known, None]):
        for name in sorted(n for n in extra if need[n] == i):
            order += place(name)
        if t is not None:
            order.append(t)
    return order


def load(conn: Connection, data: dict) -> dict[str, int]:
    """Insert a backup into a database whose tables are empty. Returns rows per table.

    The database may be built at the backup's own (older) version, `alembic upgrade <data["alembic"]>`, and
    upgraded to head afterwards, so data changes in later migrations run too (scripts/pull_beta.sh does this).
    So the tables as they are in the database are used, not as they are in today's code. A kept copy of some tables
    (`kept_copy`) is never one to load: refused; and so is a backup whose notes are only in the note path's old tables
    when the database already has its new ones (it would load none of them where they're read)."""
    if data.get("kind"):
        raise ValueError(f"This is a kept copy ({data['kind']}), not a whole backup: read it as JSON, never restore it.")
    live = MetaData()
    live.reflect(conn)
    if data["tables"].get("fft_notes") and not data["tables"].get("sent_notes") and "sent_notes" in live.tables:
        raise ValueError("This backup is from before the note path's own tables (Roadmap item 64, step 3): its notes are "
                         "only in the old ones, which today's database no longer reads. Build the database at the backup's "
                         f"own version (alembic upgrade {data.get('alembic')}), load it there, then upgrade to head, which "
                         "copies them over (scripts/restore_db.py --fresh does this for staging).")
    order = load_order(live)
    counts = {}
    for t in order:
        if conn.execute(t.select().limit(1)).first() is not None:
            raise ValueError(f"Table {t.name} isn't empty: restore into a fresh database.")
    # A link to a table not loaded yet (two tables that point at each other, as feedback and checks do, or a row
    # pointing at a later row of its own table) goes in empty, and is set once every row is in (the restore drill,
    # Nov 28: feedback.check_id named a check not yet loaded)
    loaded, later = set(), []
    for t in order:
        rows = data["tables"].get(t.name) or []
        late = [fk.parent.name for fk in t.foreign_keys if fk.column.table.name not in loaded and fk.parent.nullable
                and (not rows or fk.parent.name in rows[0])]  # (a column the backup hasn't keeps its default)
        if rows:
            cols = {c.name: c for c in t.columns}
            values = [{k: _back(v, cols.get(k)) for k, v in r.items() if k in cols} for r in rows]
            pk = [c.name for c in t.primary_key.columns]
            if late and len(pk) == 1:
                fill = [{"_pk": v[pk[0]], **{f"_v_{c}": v[c] for c in late}} for v in values if any(v.get(c) is not None for c in late)]
                if fill:
                    later.append((t, pk[0], late, fill))
                values = [{**v, **dict.fromkeys(late)} for v in values]
            conn.execute(insert(t), values)
        loaded.add(t.name)
        counts[t.name] = len(rows)
        pk = list(t.primary_key.columns)
        floor = number_from(t.name)
        if len(pk) == 1 and pk[0].autoincrement and (rows or floor) and conn.dialect.name == "postgresql":
            # its numbering goes on after its last row, and never below where a table's numbering starts (the note
            # path's tables number from two million, above every row copied from the old ones; issue 334)
            conn.execute(text(f"select setval(pg_get_serial_sequence('{t.name}', '{pk[0].name}'), "  # noqa: S608
                              f"greatest((select max({pk[0].name}) from {t.name}), {floor - 1}, 1))"))
    for t, pk, late, fill in later:
        conn.execute(t.update().where(t.c[pk] == bindparam("_pk")).values({c: bindparam(f"_v_{c}") for c in late}), fill)
    return counts


# ------------------------------------------------------------------ a copy of the tables that leave askdnd

# The Workshop tables nothing in askdnd reads since Roadmap item 64's step 1 (askdnd's Workshop is Workshop Vibes'),
# dropped in its step 2 with Brett's yes (Dec 3), after a copy of each is kept 90 days beside the nightly backups
# (`kept_copy`, written once by the nightly run, scripts/backup_db.py; keep/workshop-tables-2026-12-04). Workshop Vibes
# holds what they held.
WORKSHOP_GONE = ("fft_check_waits", "fft_scopes", "fft_additions", "fft_steps", "fft_checks", "fft_check_versions",
                 "fft_check_issues", "fft_doc_comments", "fft_rounds", "fft_try_issues", "fft_local_tries", "fft_questions",
                 "fft_listeners", "fft_seen", "fft_pulls", "fft_sent_docs", "fft_doc_versions", "fft_sent_files", "fft_chats",
                 "fft_reviews", "fft_review_runs", "fft_usage_readings", "fft_push_subs")
# The note path's old tables, nothing read once its step 3 copied their rows into its own (Brett's yes, Dec 4): kept
# the same way (keep/note-path-tables-2026-12-05), then dropped in step 3's second pull request (Brett's yes, Dec 8;
# migration b97ac5387765). With both sets gone, `kept_copy` finds nothing and the nightly run makes no new copy; the
# kinds stay listed so the copies already kept still go after their 90 days (`old_kept`).
NOTE_PATH_GONE = ("fft_notes", "fft_lines", "fft_pictures", "fft_issues", "fft_ideas", "fft_note_issues", "fft_events",
                  "fft_keys", "fft_items", "fft_areas", "fft_tries")
# Columns a kept copy never holds: secrets nothing can use once their table is gone (a phone's push subscription is
# its address and keys; issue 326). The row stays, those columns empty.
NEVER_KEPT = {"fft_push_subs": ("endpoint", "p256dh", "auth")}
KEPT = {"workshop-tables": WORKSHOP_GONE, "note-path-tables": NOTE_PATH_GONE}  # (each kind of kept copy, by the name it's kept under)
KEEP_PREFIX = PREFIX + "keep/"  # (never pruned with the nightly ones: `old_keys` reads only askdnd-<day> names)
KEEP_COPY_DAYS = 90


def kept_copy(conn: Connection, kind: str) -> dict | None:
    """Every row of the tables a kept copy of `kind` holds (KEPT), read as the database holds them (not through today's
    models, which lose them once they're dropped): None once none of them is left. It's for reading, never restoring
    (`load` refuses it): gzip'd JSON, {"kind", "alembic", "tables": {name: [row, …]}}, a time as {"$dt"} and bytes as
    {"$b64"} (`_back` reads them); to put rows back into a table, check out a commit from before the drop."""
    names = KEPT[kind]
    live = MetaData()
    live.reflect(conn, only=lambda name, _: name in names)
    if not live.tables:
        return None
    version = conn.execute(text("select version_num from alembic_version")).scalar() if inspect(conn).has_table("alembic_version") else None
    data = {"format": FORMAT, "made_at": datetime.now(UTC).isoformat(), "alembic": version, "kind": kind, "tables": {}}
    for name in names:
        if name in live.tables:
            t = live.tables[name]
            rows = conn.execute(t.select().order_by(*t.primary_key.columns)).mappings()
            blank = NEVER_KEPT.get(name, ())
            data["tables"][name] = [{k: "" if k in blank else _json(v) for k, v in r.items()} for r in rows]
    return data


def scrub(data: dict) -> int:
    """A kept copy written before NEVER_KEPT, with those columns emptied (issue 326): how many values it emptied."""
    n = 0
    for name, cols in NEVER_KEPT.items():
        for row in data.get("tables", {}).get(name) or []:
            for c in cols:
                if row.get(c):
                    row[c] = ""
                    n += 1
    return n


def keep_key(day: date, kind: str) -> str:
    return f"{KEEP_PREFIX}{kind}-{day.isoformat()}.json.gz"


def old_kept(keys: list[str], today: date) -> list[str]:
    """Kept copies older than KEEP_COPY_DAYS, of every kind, only ever inside v2/backups/keep/."""
    out = []
    for k in keys:
        kind = next((x for x in KEPT if k.startswith(f"{KEEP_PREFIX}{x}-")), None)
        if kind is None or not k.endswith(".json.gz"):
            continue
        try:
            day = date.fromisoformat(k.removeprefix(f"{KEEP_PREFIX}{kind}-").removesuffix(".json.gz"))
        except ValueError:
            continue
        if (today - day).days > KEEP_COPY_DAYS:
            out.append(k)
    return out


def key_for(day: date) -> str:
    return f"{PREFIX}askdnd-{day.isoformat()}.json.gz"


def is_nightly(key: str) -> bool:
    """A whole-database backup (askdnd-<day>), never a kept copy beside them (keep/): "the newest backup" is only ever
    one of these (scripts/fetch_backup.py; the review of #623: a kept copy made the same night is newer)."""
    return key.startswith(PREFIX + "askdnd-") and key.endswith(".json.gz")


def old_keys(keys: list[str], today: date) -> list[str]:
    """Backups older than KEEP_DAYS, only ever inside v2/backups/."""
    out = []
    for k in keys:
        if not k.startswith(PREFIX) or not k.endswith(".json.gz"):
            continue
        try:
            day = date.fromisoformat(k.removeprefix(PREFIX + "askdnd-").removesuffix(".json.gz"))
        except ValueError:
            continue
        if (today - day).days > KEEP_DAYS:
            out.append(k)
    return out
