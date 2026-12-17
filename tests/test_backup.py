"""Whole-database backups (app/backup.py): a dump can be loaded back exactly, and
old-backup cleanup never reaches outside v2/backups/."""

from datetime import date

import pytest
from sqlalchemy import select, text

from app import backup, files
from app.importer import import_bundle
from app.models import Entity, EntityPicture, Revision


def test_a_backup_restores_every_row(db):
    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"},
                       "entities": [{"kind": "place", "name": "Oakhurst", "summary": "A town."}]})
    oak = db.scalar(select(Entity))
    key = files.put(db, oak.campaign_id, b"RIFF oak", "image/webp")
    db.add(EntityPicture(entity_id=oak.id, file_key=key, thumb_key=key))
    oak.summary = "Myna's hometown."
    db.flush()
    conn = db.connection()
    data = backup.from_bytes(backup.to_bytes(backup.dump(conn)))
    assert data["tables"]["entities"][0]["summary"] == "Myna's hometown."
    for t in reversed(backup.tables()):  # empty the database, then restore
        conn.execute(t.delete())
    counts = backup.load(conn, data)
    assert counts["entities"] == 1 and counts["revisions"] >= 1
    db.expire_all()
    restored = db.scalar(select(Entity))
    assert restored.summary == "Myna's hometown." and db.scalar(select(EntityPicture)).file_key == key
    assert db.scalar(select(Revision)).new == "Myna's hometown."
    assert conn.execute(text("select nextval(pg_get_serial_sequence('entities', 'id'))")).scalar() > restored.id


def test_a_restore_never_sets_the_note_tables_numbering_below_two_million(db):
    """Issue 334: the note path's tables number from two million (migration 09e1f7f7de7c), above every row copied from
    the old tables with its id kept. A restore set each numbering to its table's last row, so a backup whose notes were
    all copied ones (ids in the hundreds) numbered the next note just after them, back in the old range a way back copies
    into. After a restore every numbering is at or above both its last row and where it starts, whether the table had
    rows or none; another table's still goes on from its last row."""
    from app.fft.models import NUMBER_FROM, NoteEvent, NoteLine, SentNote

    note = SentNote(id=40, text="The coins", state="filed")
    db.add(note)
    db.flush()
    db.add(NoteLine(id=11, note_id=40, who="claude", to="sender", text="Which coins?"))
    db.add(NoteEvent(id=NUMBER_FROM + 4, actor="user:1", kind="note_sent", note_id=40))  # (one written since the move)
    import_bundle(db, {"campaign": {"slug": "main", "name": "Main"},
                       "entities": [{"kind": "place", "name": "Oakhurst", "summary": "A town."}]})
    db.flush()
    conn = db.connection()
    data = backup.from_bytes(backup.to_bytes(backup.dump(conn)))
    for t in reversed(backup.tables()):
        conn.execute(t.delete())
    backup.load(conn, data)

    def following(table):
        return conn.execute(text(f"select nextval(pg_get_serial_sequence('{table}', 'id'))")).scalar()

    assert following("sent_notes") == NUMBER_FROM and following("sent_note_lines") == NUMBER_FROM  # (copied rows only)
    assert following("note_events") == NUMBER_FROM + 5  # (a row above the floor: just after it)
    assert following("api_keys") == NUMBER_FROM and following("sent_note_pictures") == NUMBER_FROM  # (no rows at all)
    oak = db.scalar(select(Entity.id))
    assert following("entities") == oak + 1  # (a table with no floor: just after its last row, as before)
    assert backup.number_from("entities") == 0 and backup.number_from("sent_notes") == NUMBER_FROM


def test_two_tables_that_point_at_each_other_restore(db):
    """The restore drill (Nov 28): an old note names its check and the check names its note (feedback.check_id and
    checks.feedback_id), so whichever loads first points at a row not there yet; the load left every backup
    unrestorable. A link to a table not loaded yet goes in empty and is set once every row is in."""
    from app.models import Check, Feedback

    note = Feedback(sender="Player", text="The window hides", status="done")
    db.add(note)
    db.flush()
    check = Check(title="Open the window", feedback_id=note.id)
    db.add(check)
    db.flush()
    note.check_id = check.id
    db.flush()
    conn = db.connection()
    data = backup.from_bytes(backup.to_bytes(backup.dump(conn)))
    for t in reversed(backup.tables()):
        conn.execute(t.delete())
    counts = backup.load(conn, data)
    assert counts["feedback"] == 1 and counts["checks"] == 1
    db.expire_all()
    assert db.scalar(select(Feedback)).check_id == check.id and db.scalar(select(Check)).feedback_id == note.id


def test_cleanup_only_touches_old_backups_in_v2():
    keys = ["v2/backups/askdnd-2026-08-01.json.gz", "v2/backups/askdnd-2026-10-18.json.gz",
            "pdfs/players-handbook.pdf", "backups/askdnd-2026-01-01.json.gz", "v2/backups/notes.txt"]
    assert backup.old_keys(keys, date(2026, 10, 19)) == ["v2/backups/askdnd-2026-08-01.json.gz"]
    assert backup.key_for(date(2026, 10, 19)) == "v2/backups/askdnd-2026-10-19.json.gz"


def test_overview_flags_missing_failed_and_overdue_backups(db):
    from datetime import UTC, datetime, timedelta

    from app.manage import backup_status
    from app.models import JobRun

    assert backup_status(db)["attention"] and backup_status(db)["text"] == "No backup recorded yet"
    now = datetime.now(UTC)
    db.add(JobRun(name="backup", status="ok", detail="v2/backups/x", started_at=now, finished_at=now - timedelta(hours=3)))
    db.flush()
    st = backup_status(db)
    assert not st["attention"] and st["text"] == "Last backup 3 hours ago"
    db.add(JobRun(name="backup", status="ok", detail="", started_at=now, finished_at=now - timedelta(hours=40)))
    db.flush()  # newest by id is now the 40-hour-old one: a missed night
    assert backup_status(db)["attention"] and backup_status(db)["text"] == "No backup for 1 night"  # (Brett's pick BK1: the nights missed)
    db.add(JobRun(name="backup", status="error", detail="AccessDenied", started_at=now, finished_at=now))
    db.flush()
    assert backup_status(db)["text"].startswith("Last backup failed")


def test_a_backup_rows_numbers_survive_a_night_that_swept_files():
    """The end-of-day review (Nov 25): a night that also deleted unused files adds ", 3 deleted unused" after its count,
    and the Files column went blank."""
    from types import SimpleNamespace

    from app.admin import backup_row

    run = SimpleNamespace(status="ok", detail="v2/backups/x.json.gz · 4.8 MB · 10,682 rows · 236 files, 3 deleted unused, 1 leftovers deleted")
    row = backup_row(run)
    assert (row["size"], row["rows"], row["files"]) == ("4.8 MB", "10,682", "236")


def test_the_workshop_tables_step_2_drops_are_copied_as_the_database_holds_them(db):
    """Roadmap item 64 (Brett's yes, Dec 3): before its step 2 drops them, the Workshop tables nothing reads are copied
    whole, read from the database itself (their models are gone, as on the night it ran), never restored as a backup;
    once none is left there's nothing to copy."""
    conn = db.connection()
    assert backup.kept_copy(conn, "workshop-tables") is None  # (a database without them: nothing to copy)
    conn.execute(text("CREATE TABLE fft_chats (id serial PRIMARY KEY, words text, said_at timestamptz DEFAULT now())"))
    conn.execute(text("INSERT INTO fft_chats (words) VALUES ('Keep going')"))
    copy = backup.from_bytes(backup.to_bytes(backup.kept_copy(conn, "workshop-tables")))
    assert copy["kind"] == "workshop-tables" and list(copy["tables"]) == ["fft_chats"]
    assert [r["words"] for r in copy["tables"]["fft_chats"]] == ["Keep going"] and "$dt" in copy["tables"]["fft_chats"][0]["said_at"]
    assert "fft_notes" not in copy["tables"]  # (the note path's old tables are a kept copy of their own)
    try:
        backup.load(db.connection(), copy)
        raise AssertionError("a kept copy loaded as a whole backup")
    except ValueError as e:
        assert "kept copy" in str(e)  # (never restored over a database: it's for reading)


def test_the_newest_backup_is_never_a_kept_copy():
    """The review of #623: the copy is uploaded after the night's backup, so by time alone it's newer; refreshing staging
    or the local copy from it would load 23 tables and nothing else."""
    assert backup.is_nightly("v2/backups/askdnd-2026-12-04.json.gz")
    assert not backup.is_nightly("v2/backups/keep/workshop-tables-2026-12-04.json.gz")
    assert not backup.is_nightly("v2/files/askdnd-2026-12-04.json.gz")


def test_a_kept_copy_goes_after_90_days_and_only_inside_keep():
    keys = ["v2/backups/keep/workshop-tables-2026-12-04.json.gz", "v2/backups/keep/workshop-tables-2026-08-01.json.gz",
            "v2/backups/askdnd-2026-08-01.json.gz", "v2/files/keep/workshop-tables-2026-01-01.json.gz"]
    assert backup.old_kept(keys, date(2027, 1, 1)) == ["v2/backups/keep/workshop-tables-2026-08-01.json.gz"]
    assert backup.old_keys(keys, date(2027, 1, 1)) == ["v2/backups/askdnd-2026-08-01.json.gz"]  # (the nightly cleanup never takes a kept copy)
    assert backup.keep_key(date(2026, 12, 4), "workshop-tables") == "v2/backups/keep/workshop-tables-2026-12-04.json.gz"
    later = ["v2/backups/keep/note-path-tables-2026-12-05.json.gz", "v2/backups/keep/note-path-tables-2026-09-01.json.gz"]
    assert backup.old_kept(later, date(2027, 1, 1)) == ["v2/backups/keep/note-path-tables-2026-09-01.json.gz"]  # (every kind)
    assert backup.keep_key(date(2026, 12, 5), "note-path-tables") == later[0]


def test_the_nightly_run_keeps_the_copy_once_and_lets_an_old_one_go(db, monkeypatch):
    from scripts import backup_db

    class S3:
        def __init__(self):
            self.put, self.gone = [], []

        def put_object(self, **kw):
            self.put.append(kw["Key"])

        def delete_object(self, **kw):
            self.gone.append(kw["Key"])

    class Engine:  # (the test's own connection, so the copy reads this test's rows)
        def connect(self):
            from contextlib import nullcontext
            return nullcontext(db.connection())

    monkeypatch.setattr(backup, "kept_copy", lambda conn, kind: {"kind": kind, "tables": {"fft_chats": [{"id": 1}]}})
    s3 = S3()
    said = backup_db.keep_tables(Engine(), s3, "b", ["v2/backups/askdnd-2026-12-03.json.gz"], date(2026, 12, 4))
    assert s3.put == ["v2/backups/keep/workshop-tables-2026-12-04.json.gz", "v2/backups/keep/note-path-tables-2026-12-04.json.gz"]
    assert "the Workshop tables kept" in said and "the note path's old tables kept" in said
    s3 = S3()
    kept = ["v2/backups/keep/workshop-tables-2026-12-04.json.gz", "v2/backups/keep/note-path-tables-2026-12-04.json.gz"]
    assert backup_db.keep_tables(Engine(), s3, "b", kept, date(2026, 12, 5)) == "" and s3.put == []  # (once each)
    backup_db.keep_tables(Engine(), s3, "b", kept, date(2027, 3, 10))
    assert s3.gone == kept


def test_a_copy_that_fails_leaves_the_night_s_backup_ok(db, monkeypatch, tmp_path):
    """The night's backup is saved before the copy: a copy that fails is said on its line and tried the next night,
    and the backup still counts as done (Overview stays green, the files are still swept)."""
    import sys
    from types import SimpleNamespace

    from scripts import backup_db

    class S3:
        def put_object(self, **kw):
            if "/keep/" in kw["Key"]:
                raise RuntimeError("refused")

        def list_objects_v2(self, **kw):
            return {"Contents": []}

        def delete_object(self, **kw):
            pass

    monkeypatch.setattr(backup, "kept_copy", lambda conn, kind: {"kind": kind, "tables": {}})  # (as on the night they were there)
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda *a, **k: S3()))
    monkeypatch.setenv("AWS_S3_BUCKET_NAME", "b")
    monkeypatch.setattr(backup_db.files, "sweep", lambda db, store: {"files": 3, "deleted": 0, "leftovers": 0, "missing": []})
    monkeypatch.setattr(backup_db.files, "S3", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["backup_db.py"])
    from contextlib import nullcontext

    class Engine:  # (the test's own connection)
        def connect(self):
            return nullcontext(db.connection())

    monkeypatch.setattr(backup_db, "Session", lambda engine: nullcontext(db))
    detail = backup_db.run(Engine())
    assert "not kept (tried again tomorrow)" in detail and "3 files" in detail


def test_a_table_todays_code_dropped_loads_before_what_points_at_it():
    """A backup from before a table was dropped, restored at its own version (refresh staging, pull_beta.sh, the restore
    drill): the database has tables today's code doesn't, and each goes in before the first table pointing at it, its
    own parents before it (Dec 4: fft_tries named checks that were never loaded, Roadmap item 64)."""
    from sqlalchemy import Column, ForeignKeyConstraint, Integer, MetaData, Table

    live = MetaData()
    for t in backup.tables():
        t.to_metadata(live)
    Table("gone_areas", live, Column("id", Integer, primary_key=True))
    Table("gone_checks", live, Column("id", Integer, primary_key=True), Column("area_id", Integer),
          ForeignKeyConstraint(["area_id"], ["gone_areas.id"]))
    Table("gone_alone", live, Column("id", Integer, primary_key=True))
    live.tables["sent_notes"].append_column(Column("check_id", Integer))  # (as fft_tries named a check, before step 3)
    live.tables["sent_notes"].append_constraint(ForeignKeyConstraint(["check_id"], ["gone_checks.id"]))
    names = [t.name for t in backup.load_order(live)]
    assert names.index("gone_areas") < names.index("gone_checks") < names.index("sent_notes")
    assert "gone_alone" in names and len(names) == len(set(names)) == len(live.tables)
    assert [n for n in names if not n.startswith("gone_")] == [t.name for t in backup.tables()]


def test_the_note_path_s_old_tables_are_copied_whole_before_they_go(db):
    """Roadmap item 64, step 3 (Brett's yes, Dec 4): the note path's old tables were kept 90 days, every row as the
    database held them, before its second pull request dropped them (Dec 8); a kept copy is never restored, and once
    they're gone there's nothing to copy, so the nightly run makes no new one and never fails for want of them."""
    conn = db.connection()
    assert backup.kept_copy(conn, "note-path-tables") is None  # (today's database: dropped)
    conn.execute(text("CREATE TABLE fft_notes (id serial PRIMARY KEY, text text, created_at timestamptz DEFAULT now())"))
    conn.execute(text("INSERT INTO fft_notes (text) VALUES ('The coins')"))
    copy = backup.from_bytes(backup.to_bytes(backup.kept_copy(conn, "note-path-tables")))
    assert copy["kind"] == "note-path-tables" and list(copy["tables"]) == ["fft_notes"]
    assert [r["text"] for r in copy["tables"]["fft_notes"]] == ["The coins"] and "sent_notes" not in copy["tables"]
    with pytest.raises(ValueError, match="kept copy"):
        backup.load(conn, copy)


def test_a_backup_from_before_the_move_is_refused_where_notes_are_read_now(db):
    """A backup made before the note path's own tables (its notes only in fft_notes), loaded into a database that has
    them: refused, saying to build at the backup's own version and upgrade (the migration copies them), never loaded
    so that Notes you sent comes up empty."""
    old = {"format": backup.FORMAT, "alembic": "1ec9037678e7", "tables": {"fft_notes": [{"id": 1, "text": "The coins"}]}}
    with pytest.raises(ValueError, match="alembic upgrade 1ec9037678e7"):
        backup.load(db.connection(), old)


def test_a_kept_copy_never_holds_a_phones_push_keys():
    """A kept copy empties the columns nothing can use once their table is gone (issue 326): a phone's push address and
    keys; the row stays. A copy written before, scrubbed, says how many it emptied."""
    data = {"tables": {"fft_push_subs": [{"id": 1, "endpoint": "https://push.example/x", "p256dh": "k", "auth": "a", "device": "iphone"}]}}
    assert backup.scrub(data) == 3
    assert data["tables"]["fft_push_subs"] == [{"id": 1, "endpoint": "", "p256dh": "", "auth": "", "device": "iphone"}]
    assert backup.scrub(data) == 0
    assert set(backup.NEVER_KEPT) <= set(backup.WORKSHOP_GONE) | set(backup.NOTE_PATH_GONE)


RESTORE = r"""
import importlib.util, json, os
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, create_engine, text
from app import backup

url = os.environ["DATABASE_URL"]
cfg = Config("alembic.ini")
command.downgrade(cfg, "base")
command.upgrade(cfg, "09e1f7f7de7c")  # (the nights before the drop: the note path's own tables, the old 11 beside them)
engine = create_engine(url)
with engine.begin() as c:
    for sql in (
        "INSERT INTO stored_files (key, content_type, size) VALUES ('f/page.png', 'image/png', 1)",
        "INSERT INTO fft_items (id, title) VALUES (1, 'Fixes and polish')",
        "INSERT INTO fft_areas (id, item_id, title) VALUES (2, 1, 'Battle')",
        "INSERT INTO fft_ideas (id, item_id, title) VALUES (5, 1, 'A swim speed')",
        "INSERT INTO fft_issues (id, area_id, title, same_as_id) VALUES (701, 2, 'The coins', NULL), (702, 2, 'Same', 701)",
        "INSERT INTO fft_tries (id, check_id, version, result, blocked_by, replaces_id) VALUES (9, 5, 1, 'fail', 702, NULL), (10, 5, 2, 'fail', 701, 9)",
        "UPDATE fft_issues SET origin_try_id = 10 WHERE id = 701",  # (an issue and a try that name each other)
        "INSERT INTO fft_notes (id, first_name, role, kind, text, issue_id, idea_id, try_id) VALUES (40, 'Cole', 'player', 'problem', 'The coins', 701, 5, 9)",
        "INSERT INTO fft_note_issues (note_id, issue_id) VALUES (40, 702)",
        "INSERT INTO fft_lines (id, note_id, issue_id, who, text) VALUES (11, 40, 701, 'sender', 'Still broken.')",
        "INSERT INTO fft_pictures (id, note_id, line_id, key) VALUES (20, 40, 11, 'f/page.png')",
        "INSERT INTO fft_events (id, actor, kind, thing, thing_id) VALUES (30, 'user:1', 'note_sent', 'note', 40)",
        "INSERT INTO fft_keys (id, name, key_hash, actor) VALUES (2, 'GitHub', repeat('0', 64), 'github')",
        "INSERT INTO sent_notes (id, first_name, role, kind, text) VALUES (40, 'Cole', 'player', 'problem', 'The coins')",
        "INSERT INTO sent_note_pictures (id, note_id, key) VALUES (20, 40, 'f/page.png')",
    ):
        c.execute(text(sql))
    # (as those nights' database held them: a table added since, gifts, wasn't in their backups, nor a column added since)
    then, every = MetaData(), backup.tables
    then.reflect(c)
    backup.tables = lambda metadata=None: [then.tables[t.name] for t in every(metadata) if t.name in then.tables]
    data = backup.dump(c)  # (what today's code knows, then the old 11, as those nights' backups held them)
    backup.tables = every
    data["tables"].update(backup.kept_copy(c, "note-path-tables")["tables"])
data = backup.from_bytes(backup.to_bytes(data))
engine.dispose()
spec = importlib.util.spec_from_file_location("restore_db", "scripts/restore_db.py")
restore_db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore_db)
assert restore_db.known(data["alembic"])  # (refresh staging, pull_beta.sh: built at the backup's own version, loaded, upgraded)
command.downgrade(cfg, "base")
command.upgrade(cfg, data["alembic"])
with create_engine(url).begin() as c:
    counts = backup.load(c, data)
command.upgrade(cfg, "heads")
engine = create_engine(url)
with engine.connect() as c:
    out = {"alembic": data["alembic"], "counts": {k: v for k, v in counts.items() if k.startswith("fft_")},
           "left": [r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename LIKE 'fft%'"))],
           "notes": [list(r) for r in c.execute(text("SELECT id, text FROM sent_notes"))],
           "pictures": [list(r) for r in c.execute(text("SELECT id, key FROM sent_note_pictures"))]}
engine.dispose()
command.downgrade(cfg, "base")
print("OUT", json.dumps(out))
"""


def test_a_backup_from_before_the_note_path_s_old_tables_went_still_restores(db_engine):
    """Roadmap item 64, step 3's second pull request (Dec 8): a nightly backup made while the old 11 were there (their
    issues and tries name each other) restores with today's code, built at its own version, loaded, then upgraded,
    which drops them; the note path's own rows come through. Step 2 found a pre-drop backup that couldn't load (#625)."""
    import json
    import os
    import subprocess
    import sys

    from app.db import Base
    from tests.conftest import drop_everything

    url = db_engine.url.render_as_string(hide_password=False)
    drop_everything(db_engine)
    try:
        run = subprocess.run([sys.executable, "-c", RESTORE], env={"DATABASE_URL": url, "PATH": os.environ["PATH"]},
                             capture_output=True, text=True)
        assert run.returncode == 0, run.stderr[-4000:]
        out = json.loads(run.stdout.split("OUT ", 1)[1])
    finally:
        subprocess.run(["alembic", "downgrade", "base"], env={"DATABASE_URL": url, "PATH": os.environ["PATH"]}, capture_output=True)
        Base.metadata.create_all(db_engine)
    assert out["alembic"] == "09e1f7f7de7c" and set(out["counts"]) == set(backup.NOTE_PATH_GONE)
    assert out["counts"]["fft_issues"] == out["counts"]["fft_tries"] == 2 and out["counts"]["fft_notes"] == 1
    assert out["left"] == [] and out["notes"] == [[40, "The coins"]] and out["pictures"] == [[20, "f/page.png"]]
