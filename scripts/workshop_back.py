"""Switching askdnd's Workshop back from Workshop Vibes (Roadmap item 14, step 7; the plan's §4 › Switching back).

After `WORKSHOP=askdnd`, Workshop Vibes' `python -m wv.moves.askdnd export --since-switch` writes every row of product
askdnd made or changed after the switch, and the events after it. This applies that file to askdnd's database, run
inside askdnd's server (`railway ssh`, as restore_db.py is on staging):

    uv run python scripts/workshop_back.py --file export.json[.gz] [--dry-run]

How each row is placed:
- a numbered thing (an issue, note, idea, check, area, item, question, addition, step, chat, review run) by its number,
  which is askdnd's id: updated where it's there, added with that id where it isn't;
- a note that started in askdnd and was forwarded matches its askdnd note (`askdnd_note` in its context), whatever
  number Workshop Vibes gave it; one born in Workshop Vibes whose number askdnd has already used is added with a new id;
- everything else (a scope, a check's version, a line, a try, a link between two things…) by its parent's number and
  its version or place (`PLACE`); a link to such a row is written `{"$ref": table, "match": {…}}` and found the same way;
- the events after the switch are added at the end, each with a new id;
- the settings Workshop Vibes and askdnd share (`SETTINGS`) are replaced;
- then every table's id sequence is moved past its highest id.

It prints how many rows of each table it updated, added and couldn't place, and each it couldn't place with why. One
transaction: nothing is kept unless all of it is (`--dry-run` keeps nothing). Values are as askdnd's backups write them
(`{"$dt": …}`, `{"$b64": …}`).

The export's shape is read in one place, `read_export`: written against the plan before Workshop Vibes'
docs/move-askdnd.md was; when that lands with another shape, only `read_export` changes.
"""

import argparse
import gzip
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FORMAT = "wv-askdnd-export"
# Tables whose id is the thing's number in Workshop Vibes (numbers.start_after carries askdnd's ids on)
NUMBERED = ("fft_items", "fft_areas", "fft_ideas", "fft_issues", "fft_notes", "fft_checks", "fft_questions", "fft_additions",
            "fft_steps", "fft_chats", "fft_review_runs")
# Everything else, found by what identifies it among its parent's rows: its version, its place, or when it was made
PLACE = {
    "fft_scopes": ("item_id", "version"),
    "fft_check_versions": ("check_id", "version"),
    "fft_lines": ("note_id", "issue_id", "created_at"),
    "fft_tries": ("check_id", "created_at"),
    "fft_try_issues": ("try_id", "issue_id"),
    "fft_check_issues": ("check_id", "issue_id"),
    "fft_note_issues": ("note_id", "issue_id"),
    "fft_check_waits": ("check_id", "pr"),
    "fft_rounds": ("user_id", "created_at"),
    "fft_local_tries": ("title", "created_at"),
    "fft_doc_comments": ("doc", "created_at"),
    "fft_pulls": ("number",),
    "fft_reviews": ("key",),
    "fft_listeners": ("workspace_id", "name"),
    "fft_usage_readings": ("created_at",),
    "fft_seen": ("user_id", "issue_id"),
}
SETTINGS = ("fft_freeze", "fft_available", "fft_round_after", "fft_lane_rules", "tidy_up", "fft_usage_limits")
# Parents before children, so a child's parent is there when it's placed
ORDER = ("fft_items", "fft_areas", "fft_ideas", "fft_issues", "fft_notes", "fft_checks", "fft_check_versions", "fft_scopes",
         "fft_additions", "fft_steps", "fft_questions", "fft_lines", "fft_check_issues", "fft_note_issues", "fft_check_waits",
         "fft_rounds", "fft_tries", "fft_try_issues", "fft_local_tries", "fft_doc_comments", "fft_pulls", "fft_reviews",
         "fft_review_runs", "fft_chats", "fft_listeners", "fft_usage_readings", "fft_seen")


def read_export(path: Path) -> dict:
    """The export as {"tables": {askdnd table: [rows in askdnd's columns]}, "events": [fft_events rows], "settings":
    {key: value}}: the one function that knows the file's shape. Expected: {"format": "wv-askdnd-export", "version": 1,
    "tables": {…}, "events": […], "settings": {…}} (gzipped or not), its rows already in askdnd's names (the move's one
    mapping table, run backward in Workshop Vibes)."""
    raw = path.read_bytes()
    data = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise SystemExit(f"{path} isn't Workshop Vibes' export for askdnd (format {FORMAT!r}).")
    if data.get("version") != 1:
        raise SystemExit(f"{path} is version {data.get('version')!r}; this reads version 1.")
    tables = data.get("tables") or {}
    return {"tables": {t: list(rows or []) for t, rows in tables.items()}, "events": list(data.get("events") or []),
            "settings": dict(data.get("settings") or {})}


class Report:
    def __init__(self):
        self.counts: dict[str, Counter] = {}
        self.missed: list[str] = []

    def count(self, table: str, what: str) -> None:
        self.counts.setdefault(table, Counter())[what] += 1

    def miss(self, table: str, why: str) -> None:
        self.count(table, "not placed")
        self.missed.append(f"{table}: {why}")

    def lines(self) -> list[str]:
        out = [f"{t:<22} " + ", ".join(f"{n} {w}" for w, n in sorted(c.items())) for t, c in sorted(self.counts.items())]
        return out + (["", "Not placed:"] + [f"  {m}" for m in self.missed] if self.missed else ["", "Every row placed."])


def _value(v, column):
    from app.backup import _back

    return _back(v, column)


def _clean(table, row: dict, report: Report, name: str) -> dict:
    """The row's values for askdnd's columns; any column askdnd doesn't have is reported, never written."""
    cols = {c.name: c for c in table.columns}
    unknown = sorted(k for k in row if k not in cols)
    if unknown:
        report.missed.append(f"{name}: columns askdnd doesn't have, left out: {', '.join(unknown)}")
    return {k: _value(v, cols[k]) for k, v in row.items() if k in cols}


def _find(db, table, match: dict):
    from sqlalchemy import and_, select

    conds = [table.c[k].is_(None) if v is None else table.c[k] == v for k, v in match.items()]
    return db.execute(select(table).where(and_(*conds)).limit(2)).mappings().all()


def _refs(db, meta, row: dict, report: Report, name: str) -> dict | None:
    """Links written as {"$ref": table, "match": {…}} turned into that row's id; None when one can't be found."""
    out = dict(row)
    for k, v in row.items():
        if isinstance(v, dict) and "$ref" in v:
            target = meta.tables.get(v["$ref"])
            found = _find(db, target, {mk: _value(mv, None) for mk, mv in (v.get("match") or {}).items()}) if target is not None else []
            if len(found) != 1:
                report.miss(name, f"its {k} points at {v['$ref']} {v.get('match')}, which askdnd has {len(found) or 'none'} of")
                return None
            out[k] = found[0]["id"]
    return out


def _forwarded(db, table, row: dict) -> int | None:
    """A note forwarded from askdnd: askdnd's own note's id (its context's askdnd_note), if askdnd has it."""
    ctx = row.get("context") if isinstance(row.get("context"), dict) else {}
    nid = ctx.get("askdnd_note")
    return nid if isinstance(nid, int) and _find(db, table, {"id": nid}) else None


def apply(db, data: dict) -> Report:
    """Place every row of the export (see the module's docstring), in the caller's transaction."""
    from sqlalchemy import insert, select, update

    from app.db import Base
    from app.fft import models  # noqa: F401  (registers the tool's tables)
    from app.models import ToolSetting

    meta, report = Base.metadata, Report()
    tables = data["tables"]
    for name in [t for t in tables if t not in ORDER]:
        report.missed.append(f"{name}: a table askdnd doesn't take back ({len(tables[name])} rows)")
    for name in ORDER:
        table = meta.tables[name]
        for raw in tables.get(name, []):
            row = _refs(db, meta, _clean(table, raw, report, name), report, name)
            if row is None:
                continue
            if name in NUMBERED:
                rid = _forwarded(db, table, row) if name == "fft_notes" else None
                if rid is not None:  # (askdnd's own note: its outbox marks stay beside what Workshop Vibes says of it)
                    mine = db.execute(select(table.c.context).where(table.c.id == rid)).scalar() or {}
                    row["context"] = {**mine, **(row.get("context") or {}), "wv_number": row.get("id") or mine.get("wv_number")}
                if rid is None:
                    rid = row.get("id")
                    if not isinstance(rid, int):
                        report.miss(name, f"a row without its number: {str(raw)[:80]}")
                        continue
                    if name == "fft_notes" and _find(db, table, {"id": rid}):
                        held = db.execute(select(table.c.context).where(table.c.id == rid)).scalar() or {}
                        if held.get("wv_outbox") and held.get("wv_number") != rid:  # (askdnd's own outbox note has this id: a new id here)
                            row.pop("id")
                            db.execute(insert(table).values(**row))
                            report.count(name, "added with a new id")
                            continue
                row["id"] = rid
                if _find(db, table, {"id": rid}):
                    db.execute(update(table).where(table.c.id == rid).values(**{k: v for k, v in row.items() if k != "id"}))
                    report.count(name, "updated")
                else:
                    db.execute(insert(table).values(**row))
                    report.count(name, "added")
                continue
            key = PLACE[name]
            if any(k not in row for k in key):
                report.miss(name, f"a row without {', '.join(k for k in key if k not in row)}: {str(raw)[:80]}")
                continue
            found = _find(db, table, {k: row[k] for k in key})
            row.pop("id", None)
            if len(found) > 1:
                report.miss(name, f"{len(found)} rows match {', '.join(f'{k}={row[k]}' for k in key)}")
            elif found:
                where = [table.c[k] == row[k] if row[k] is not None else table.c[k].is_(None) for k in key]
                db.execute(update(table).where(*where).values(**row))
                report.count(name, "updated")
            else:
                db.execute(insert(table).values(**row))
                report.count(name, "added")
    events = meta.tables["fft_events"]
    for raw in data["events"]:
        row = _refs(db, meta, _clean(events, raw, report, "fft_events"), report, "fft_events")
        if row is None:
            continue
        row.pop("id", None)
        db.execute(insert(events).values(**row))
        report.count("fft_events", "added")
    for k, v in data["settings"].items():
        if k not in SETTINGS:
            report.missed.append(f"setting {k}: not one askdnd takes back")
            continue
        row = db.get(ToolSetting, k) or ToolSetting(key=k)
        row.value = v if isinstance(v, str) else json.dumps(v)
        db.merge(row)
        report.count("tool_settings", "replaced")
    _bump(db, meta)
    return report


def _bump(db, meta) -> None:
    """Every fft table's id sequence past its highest id, so the next row askdnd makes doesn't collide."""
    from sqlalchemy import text

    for name in (*ORDER, "fft_events"):
        table = meta.tables[name]
        if "id" in table.c and table.c.id.autoincrement:
            db.execute(text(f"SELECT setval(pg_get_serial_sequence(:t, 'id'), GREATEST(COALESCE((SELECT max(id) FROM {name}), 0), 1))"),  # noqa: S608 (a table name from askdnd's own list)
                       {"t": name})


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Apply Workshop Vibes' export to askdnd after switching back (WORKSHOP=askdnd).")
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--dry-run", action="store_true", help="say what it would do, keep nothing")
    a = p.parse_args(argv)
    from app.db import SessionLocal
    from app.fft import host

    if host.home() != "askdnd":
        print(f"WORKSHOP is {host.home()!r}: switch it back to askdnd first (the Railway variable), then apply this.")
        return 1
    data = read_export(a.file)
    with SessionLocal() as db:
        report = apply(db, data)
        if a.dry_run:
            db.rollback()
        else:
            db.commit()
    print(("Would place (nothing kept):" if a.dry_run else "Placed:") + "\n" + "\n".join(report.lines()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
