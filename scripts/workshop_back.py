"""Switching askdnd's Workshop back from Workshop Vibes (Roadmap item 14, step 7; the plan's §4 › Switching back).

After `WORKSHOP=askdnd`, Workshop Vibes' `python -m wv.moves.askdnd export --since-switch` writes every row of product
askdnd made or changed after the switch, as askdnd's tables name it, and the events after the copy's. This applies
that file to askdnd's database, run inside askdnd's server (`railway ssh`, as restore_db.py is on staging):

    uv run python scripts/workshop_back.py --file export.json[.gz] [--dry-run]

How each row is placed:
- a numbered thing (an issue, note, idea, check, area, item, question, addition, step, chat, review run) carries its
  number as `id`, which is askdnd's id: updated where it's there, added with that id where it isn't;
- a note that started in askdnd and was forwarded matches its askdnd note (`askdnd_note` in its context), whatever
  number Workshop Vibes gave it; one born there whose number askdnd's outbox already used is added with a new id;
- every other row by `askdnd_id` (one copied from askdnd), else by `match`: its parent's number and its version, or
  its place among its group (`place`: the nth by id); a link to a new row of that kind is in `refs`, found the same way;
- a line by what never changes: askdnd's own id for one from askdnd, else Workshop Vibes' name for it (conversation and
  place there), kept on a line askdnd wrote back; a player's words are never overwritten;
- every `note_id` (in a row, its match, its refs, an event) is askdnd's id for a forwarded note (`forwarded_notes`);
- the events after the copy's are added at the end, each with a new id, never twice (`wv_back_applied` keeps the last);
- askdnd's own settings (`SETTINGS`) are replaced; Workshop Vibes' own (`wv_settings`) and its own columns (`wv`) are not
  askdnd's and are left out; what Workshop Vibes no longer has (`gone`) is reported, never deleted here;
- then every table's id sequence is moved past its highest id.

It prints how many rows of each table it updated, added and couldn't place, and each it couldn't place with why. One
transaction: nothing is kept unless all of it is (`--dry-run` keeps nothing). Values are as askdnd's backups write them
(`{"$dt": …}`, `{"$b64": …}`). The file's shape is Workshop Vibes' `wv.moves.askdnd.export` (format
"wv-askdnd-back/1"), read in one place, `read_export`.
"""

import argparse
import gzip
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FORMAT = "wv-askdnd-back/1"
SETTINGS = ("fft_freeze", "fft_available", "fft_round_after", "fft_lane_rules", "tidy_up", "fft_usage_limits")
META = ("made", "wv", "refs", "askdnd_id", "askdnd_line", "askdnd_picture", "match", "wv_read_id", "wv_id")  # (the export's own words about a row, never columns)
# Parents before children, so a child's parent is there when it's placed
ORDER = ("fft_items", "fft_areas", "fft_ideas", "fft_issues", "fft_notes", "fft_checks", "fft_check_versions", "fft_scopes",
         "fft_additions", "fft_steps", "fft_questions", "fft_lines", "fft_pictures", "fft_check_issues", "fft_note_issues", "fft_check_waits",
         "fft_rounds", "fft_tries", "fft_try_issues", "fft_local_tries", "fft_doc_comments", "fft_pulls", "fft_reviews",
         "fft_review_runs", "fft_chats", "fft_listeners", "fft_usage_readings", "fft_seen")


def read_export(path: Path) -> dict:
    """The export as {"tables": {askdnd table: [rows]}, "events": [fft_events rows], "settings": {key: JSON text},
    "gone": {table: [askdnd ids]}}: the one function that knows the file's shape (gzipped or not)."""
    raw = path.read_bytes()
    data = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise SystemExit(f"{path} isn't Workshop Vibes' export for askdnd (format {FORMAT!r}).")
    return {"tables": {t: list(rows or []) for t, rows in (data.get("tables") or {}).items()},
            "events": list(data.get("events") or []), "settings": dict(data.get("settings") or {}),
            "gone": {t: list(ids or []) for t, ids in (data.get("gone") or {}).items()}, "made_at": data.get("made_at")}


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


def _value(v):
    from app.backup import _back

    return _back(v, None)


def _clean(table, row: dict, report: Report, name: str) -> dict:
    """The row's values for askdnd's columns; any column askdnd doesn't have is reported, never written."""
    cols = {c.name for c in table.columns}
    unknown = sorted(k for k in row if k not in cols and k not in META)
    if unknown:
        report.missed.append(f"{name}: columns askdnd doesn't have, left out: {', '.join(unknown)}")
    return {k: _value(v) for k, v in row.items() if k in cols}


def _find(db, table, match: dict) -> list:
    """The ids of the rows matching `match` (its columns), oldest first (a link table without ids: one True per row);
    with `place`, only the nth of them. A column askdnd doesn't have matches nothing."""
    from sqlalchemy import and_, select

    match = dict(match)
    place = match.pop("place", None)
    if table.name == "fft_pictures":  # (a picture's `n`: its place among its note's, from 1)
        place = match.pop("n", place)
    if any(k not in table.c for k in match):
        return []
    for k, v in list(match.items()):  # (a link to an unnumbered row, named by that row's own match: a try's in try_issues)
        if isinstance(v, dict) and "$dt" not in v and "$b64" not in v:
            target = _target(table, k)
            found = _find(db, target, v) if target is not None else []
            if len(found) != 1:
                return []
            match[k] = found[0]
    conds = [table.c[k].is_(None) if v is None else table.c[k] == _value(v) for k, v in match.items()]
    if "id" in table.c:
        ids = list(db.scalars(select(table.c.id).where(and_(*conds)).order_by(table.c.id)))
    else:
        ids = [True] * len(db.execute(select(table).where(and_(*conds))).all())
    if isinstance(place, int):
        return ids[place - 1:place] if 0 < place <= len(ids) else []
    return ids


def _target(table, col: str):
    """The askdnd table a column links to (its foreign key), or None."""
    fk = next(iter(table.c[col].foreign_keys), None) if col in table.c else None
    return fk.column.table if fk is not None else None


def _forwarded(db, table, row: dict) -> int | None:
    """A note forwarded from askdnd: askdnd's own note's id (its context's askdnd_note), if askdnd has it."""
    ctx = row.get("context") if isinstance(row.get("context"), dict) else {}
    nid = ctx.get("askdnd_note")
    return nid if isinstance(nid, int) and _find(db, table, {"id": nid}) else None


def _update(db, table, rid: int, values: dict, report: Report, name: str) -> None:
    """A row brought up to date, and counted as updated only when something in it changed (a re-run says unchanged)."""
    from sqlalchemy import select, update

    now = db.execute(select(*[table.c[k] for k in values]).where(table.c.id == rid)).mappings().one_or_none() if values else None
    changed = {k: v for k, v in values.items() if now is None or now[k] != v}
    if not changed:
        report.count(name, "unchanged")
        return
    db.execute(update(table).where(table.c.id == rid).values(**changed))
    report.count(name, "updated")


def _numbered(db, table, name: str, raw: dict, row: dict, report: Report, fwd: dict | None = None) -> None:
    from sqlalchemy import insert, select

    fwd = {} if fwd is None else fwd
    rid = (_forwarded(db, table, row) or fwd.get(row.get("id"))) if name == "fft_notes" else None
    if rid is not None:  # (askdnd's own note: its outbox marks stay beside what Workshop Vibes says of it)
        mine = db.execute(select(table.c.context).where(table.c.id == rid)).scalar() or {}
        row["context"] = {**mine, **(row.get("context") or {}), "wv_number": row.get("id") or mine.get("wv_number")}
    else:
        rid = row.get("id")
        if not isinstance(rid, int):
            report.miss(name, f"a row without its number: {str(raw)[:80]}")
            return
        if name == "fft_notes" and _find(db, table, {"id": rid}):
            held = db.execute(select(table.c.context).where(table.c.id == rid)).scalar() or {}
            if held.get("wv_outbox") and held.get("wv_number") != rid:  # (askdnd's own outbox note has this id: a new id here,
                number = row.pop("id")  # its number there kept on it, so its children, its events and a re-run find it)
                row["context"] = {**(row.get("context") or {}), "wv_number": number}
                fwd[number] = db.execute(insert(table).values(**row).returning(table.c.id)).scalar()
                report.count(name, "added with a new id")
                return
    row["id"] = rid
    if _find(db, table, {"id": rid}):
        _update(db, table, rid, {k: v for k, v in row.items() if k != "id"}, report, name)
    else:
        db.execute(insert(table).values(**row))
        report.count(name, "added")


def _unnumbered(db, table, name: str, raw: dict, row: dict, report: Report) -> None:
    from sqlalchemy import insert

    for col, key in (raw.get("refs") or {}).items():  # (a link to a new row of an unnumbered kind, by that row's own key)
        target = _target(table, col)
        found = _find(db, target, key or {}) if target is not None else []
        if len(found) != 1:
            report.miss(name, f"its {col} names a row askdnd has {len(found) or 'none'} of ({key})")
            return
        row[col] = found[0]
    if isinstance(raw.get("askdnd_id"), int) and "id" in table.c:
        found = _find(db, table, {"id": raw["askdnd_id"]})
    else:
        match = raw.get("match")
        if not isinstance(match, dict) or not match:
            report.miss(name, f"a row with nothing to place it by: {str(raw)[:80]}")
            return
        found = _find(db, table, match)
        if len(found) > 1:
            report.miss(name, f"{len(found)} rows match {match}")
            return
    row.pop("id", None)
    if name == "fft_pictures":
        _picture(db, table, raw, row, found, report)
        return
    if found and "id" in table.c:
        _update(db, table, found[0], row, report, name)
    elif found:  # (a link table without ids: it's there already)
        report.count(name, "already there")
    else:
        db.execute(insert(table).values(**row))
        report.count(name, "added")


def _picture(db, table, raw: dict, row: dict, report: Report) -> None:
    """A picture: one askdnd has (`askdnd_id`) is never changed; one made there is stored in askdnd's file storage (S3
    under v2/files/; its bytes `wv.body`, `wv.safe_body`, types `content_type`, `safe_type`), `key` and `safe_key`
    filled in, on its note or on its line (a line made there found by its stable key, never by place), and added once:
    the same bytes on the same note or line are the same picture (a key is the bytes' own hash), so a re-run adds none."""
    import base64
    import hashlib

    from sqlalchemy import insert, or_, select

    from app import files
    from app.fft.models import FftLine, FftPicture

    mine = next((v for v in (raw.get("askdnd_id"), raw.get("askdnd_picture"), (raw.get("wv") or {}).get("askdnd_picture")) if isinstance(v, int)), None)
    if isinstance(mine, int) and _find(db, table, {"id": mine}):
        report.count("fft_pictures", "already there")
        return
    ref = (raw.get("refs") or {}).get("line_id")
    if row.get("line_id") is None and isinstance(ref, dict):
        name = _line_name(ref)
        line = db.get(FftLine, ref["askdnd_line"]) if isinstance(ref.get("askdnd_line"), int) else None
        line = line or (db.scalar(select(FftLine).where(FftLine.context["wv_key"].as_string() == name)) if name else None)
        if line is None:
            report.miss("fft_pictures", f"a picture on a line askdnd doesn't have ({ref})")
            return
        row["line_id"], row["note_id"] = line.id, None
    wv = raw.get("wv") or {}

    def body(v) -> bytes:
        return bytes(_value(v)) if isinstance(v, dict) else base64.b64decode(v)

    try:
        full = body(wv["body"])
        safe = body(wv["safe_body"]) if wv.get("safe_body") else full
    except (KeyError, ValueError, TypeError) as e:
        report.miss("fft_pictures", f"a picture on note {row.get('note_id')} that can't be read ({type(e).__name__}: {e})")
        return
    # (the same picture is the same bytes, wherever askdnd keeps it: a key ends in the bytes' own hash; Workshop Vibes
    # holds a forwarded picture's safe copy only, askdnd both)
    on = FftPicture.line_id == row["line_id"] if row.get("line_id") else FftPicture.note_id == row.get("note_id")
    hashes = {hashlib.sha256(b).hexdigest() for b in (full, safe)}
    same = or_(*[c.like(f"%/{h}.%") for h in hashes for c in (FftPicture.key, FftPicture.safe_key)])
    if db.scalar(select(FftPicture.id).where(on, same)):
        report.count("fft_pictures", "already there")
        return
    try:
        row["key"] = files.put(db, None, full, wv["content_type"])
        row["safe_key"] = files.put(db, None, safe, wv.get("safe_type") or wv["content_type"]) if safe != full else row["key"]
    except (KeyError, files.FileError) as e:
        report.miss("fft_pictures", f"a picture on note {row.get('note_id')} that can't be kept ({type(e).__name__}: {e})")
        return
    row.pop("id", None)
    db.execute(insert(table).values(**row))
    report.count("fft_pictures", "added")


APPLIED = "wv_back_applied"  # (a ToolSetting: the last export applied, {"made_at", "last_event"}: a re-run adds no event twice)


def _applied(db) -> dict:
    from app.models import ToolSetting

    row = db.get(ToolSetting, APPLIED)
    try:
        return json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        return {}


def _save_applied(db, value: dict) -> None:
    from app.models import ToolSetting

    row = db.get(ToolSetting, APPLIED) or ToolSetting(key=APPLIED)
    row.value = json.dumps(value)
    db.merge(row)


def forwarded_notes(db, rows: list[dict]) -> dict[int, int]:
    """Workshop Vibes' number → askdnd's id for every note askdnd forwarded (its number there is its own, not askdnd's):
    from askdnd's own record (`wv_number` in a note's context) and the export's (`askdnd_note` in its context). A copied
    note's number is askdnd's id already."""
    from sqlalchemy import select

    from app.fft.models import FftNote

    out = {n: i for i, n in db.execute(select(FftNote.id, FftNote.context["wv_number"].as_integer())
                                       .where(FftNote.context.has_key("wv_number"))).all() if isinstance(n, int)}
    for r in rows:
        ctx = r.get("context") if isinstance(r.get("context"), dict) else {}
        if isinstance(r.get("id"), int) and isinstance(ctx.get("askdnd_note"), int):
            out[r["id"]] = ctx["askdnd_note"]
    return out


def _remap(row: dict, fwd: dict) -> dict:
    """Every `note_id` (in the row, its `match` and its `refs`) as askdnd's id for a forwarded note."""
    def one(d):
        if isinstance(d, dict):
            return {k: (fwd.get(v, v) if k == "note_id" and isinstance(v, int) else one(v)) for k, v in d.items()}
        return d

    return one(row)


def _line_name(match: dict) -> str | None:
    """A line's name in Workshop Vibes (its conversation, by number there, and its place), from its match: what askdnd
    keeps on a line it wrote back or took back (`wv_key`)."""
    on = "note" if match.get("note_id") is not None else "issue"
    number = match.get("note_id") if on == "note" else match.get("issue_id")
    return f"{on}:{number}:{match.get('place')}" if isinstance(number, int) and isinstance(match.get("place"), int) else None


def _line(db, table, raw: dict, row: dict, report: Report) -> None:
    """A line, by what never changes: askdnd's own id for one that came from askdnd (a sender's line it forwarded, or
    one copied), else Workshop Vibes' name for it (its conversation and place there), which askdnd keeps on a line it
    wrote back. Never by its place here (the two sides number differently), and never a player's words overwritten."""
    from sqlalchemy import insert, select

    from app.fft.models import FftLine

    rid = next((v for v in (raw.get("askdnd_id"), raw.get("askdnd_line"), (raw.get("wv") or {}).get("askdnd_line")) if isinstance(v, int)), None)
    name = _line_name(raw.get("match") or {})
    found = db.get(FftLine, rid) if isinstance(rid, int) else None
    if found is None and name:
        found = db.scalar(select(FftLine).where(FftLine.context["wv_key"].as_string() == name))
    row.pop("id", None)
    if found is not None:
        keep = {k: v for k, v in row.items() if not (k == "text" and found.who == "sender") and k != "context"}
        if name and (found.context or {}).get("wv_key") != name:  # (askdnd's own line: its name there kept, so what points at it finds it)
            keep["context"] = {**(found.context or {}), "wv_key": name}
        _update(db, table, found.id, keep, report, "fft_lines")
        return
    if name is None:
        report.miss("fft_lines", f"a line with nothing to place it by: {str(raw)[:80]}")
        return
    db.execute(insert(table).values(**(row | {"context": {**(row.get("context") or {}), "wv_key": name}})))
    report.count("fft_lines", "added")


def apply(db, data: dict) -> Report:
    """Place every row of the export (see the module's docstring), in the caller's transaction."""
    from sqlalchemy import insert

    from app.db import Base
    from app.fft import models  # noqa: F401  (registers the tool's tables)
    from app.models import ToolSetting

    meta, report = Base.metadata, Report()
    tables = data["tables"]
    fwd = forwarded_notes(db, tables.get("fft_notes", []))
    applied = _applied(db)
    for name in [t for t in tables if t not in ORDER]:
        report.missed.append(f"{name}: a table askdnd doesn't take back ({len(tables[name])} rows)")
    for name in ORDER:
        table = meta.tables[name]
        for raw in tables.get(name, []):
            row = _clean(table, raw, report, name)
            if name == "fft_lines" and "askdnd_id" in raw:
                _line(db, table, raw, _remap(row, fwd), report)
            elif name == "fft_pictures":
                _picture(db, table, raw, _remap(row, fwd), report)
            elif "match" in raw or "askdnd_id" in raw:
                _unnumbered(db, table, name, _remap(dict(raw), fwd), _remap(row, fwd), report)
            else:
                _numbered(db, table, name, raw, row if name == "fft_notes" else _remap(row, fwd), report, fwd)
    events = meta.tables["fft_events"]
    last = applied.get("last_event") or 0
    for raw in data["events"]:
        if isinstance(raw.get("wv_id"), int) and raw["wv_id"] <= last:
            report.count("fft_events", "applied before")  # (a re-run: never twice)
            continue
        row = _clean(events, raw, report, "fft_events")
        row.pop("id", None)
        if row.get("thing") == "note" and isinstance(row.get("thing_id"), int):
            row["thing_id"] = fwd.get(row["thing_id"], row["thing_id"])
        if isinstance(row.get("data"), dict):
            row["data"] = {k: fwd.get(v, v) if k in ("note", "from_note") and isinstance(v, int) else v for k, v in row["data"].items()}
        db.execute(insert(events).values(**row))
        report.count("fft_events", "added")
        last = max(last, raw.get("wv_id") or 0)
    _save_applied(db, {"made_at": data.get("made_at"), "last_event": last})
    for k, v in data["settings"].items():
        if k not in SETTINGS:
            report.missed.append(f"setting {k}: not one askdnd takes back")
            continue
        value = v if isinstance(v, str) else json.dumps(v)
        row = db.get(ToolSetting, k)
        try:
            same = row is not None and json.loads(row.value or "null") == json.loads(value)
        except ValueError:
            same = row is not None and row.value == value
        if same:
            continue  # (as it is already: nothing to say)
        row = row or ToolSetting(key=k)
        row.value = value
        db.merge(row)
        report.count("tool_settings", "replaced")
    for name, ids in data["gone"].items():
        if ids:
            report.missed.append(f"{name}: Workshop Vibes no longer has {len(ids)} (askdnd ids {', '.join(map(str, ids[:10]))}); kept here")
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
