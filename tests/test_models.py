import subprocess
import sys

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import characters
from app.config import sqlalchemy_url
from app.models import (
    Campaign,
    CampaignMember,
    Character,
    Entity,
    EntityAlias,
    EntityKind,
    Role,
    User,
)
from app.visibility import can_view_character_notes, can_view_published_story


def test_sqlalchemy_url_uses_psycopg():
    assert sqlalchemy_url("postgresql://u:p@h:5432/db") == "postgresql+psycopg://u:p@h:5432/db"
    assert sqlalchemy_url("postgres://h/db") == "postgresql+psycopg://h/db"
    assert sqlalchemy_url("postgresql+psycopg://h/db") == "postgresql+psycopg://h/db"
    assert sqlalchemy_url(None) == ""


def test_character_notes_hidden_from_dm():
    """A standing rule (CLAUDE.md › Privacy): character notes are visible to players but never the DM."""
    assert can_view_character_notes(Role.PLAYER)
    assert not can_view_character_notes(Role.DM)
    assert not can_view_character_notes(None)


def test_published_story_visible_to_whole_table():
    """A standing rule (CLAUDE.md › Privacy): everything except character notes is visible to everyone at the table
    once published."""
    assert can_view_published_story(Role.PLAYER)
    assert can_view_published_story(Role.DM)
    assert not can_view_published_story(None)


def make_campaign(db):
    campaign = Campaign(name="Test Campaign", slug="test")
    db.add(campaign)
    db.flush()
    return campaign


def test_renamed_character_found_by_old_name(db):
    campaign = make_campaign(db)
    player = User(email="player@example.com", name="Player")
    pc = Entity(campaign_id=campaign.id, kind=EntityKind.PC, name="No Name")
    pc.aliases.append(EntityAlias(alias="Sarkas", note="former name"))
    db.add_all([player, pc])
    db.flush()
    ch = Character(name=pc.name, owner_id=player.id)
    db.add(ch)
    characters.join(db, ch, pc)

    found = db.scalars(
        select(Entity).join(EntityAlias).where(EntityAlias.alias == "Sarkas")
    ).one()
    assert found.name == "No Name"


def test_role_is_per_campaign(db):
    one, two = Campaign(name="One", slug="one"), Campaign(name="Two", slug="two")
    user = User(email="dm@example.com", name="DM")
    db.add_all([one, two, user])
    db.flush()
    db.add_all([
        CampaignMember(campaign_id=one.id, user_id=user.id, role=Role.DM),
        CampaignMember(campaign_id=two.id, user_id=user.id, role=Role.PLAYER),
    ])
    db.flush()
    roles = {m.campaign.slug: m.role for m in db.scalars(select(CampaignMember))}
    assert roles == {"one": Role.DM, "two": Role.PLAYER}


def test_user_email_unique(db):
    db.add_all([User(email="a@example.com", name="A"), User(email="a@example.com", name="B")])
    with pytest.raises(IntegrityError):
        db.flush()


STAIRS = """
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

cfg = Config("alembic.ini")
revs = [r.revision for r in ScriptDirectory.from_config(cfg).walk_revisions("base", "heads")]
for rev in reversed(revs):
    command.upgrade(cfg, rev)
    command.downgrade(cfg, "-1")
    command.upgrade(cfg, rev)
command.downgrade(cfg, "base")
command.upgrade(cfg, "heads")
command.check(cfg)
command.downgrade(cfg, "base")
"""


def test_migrations_go_down_and_up_and_match_models(db_engine):
    """Each migration, from an empty database: up, down one, up again; then all the way down and up,
    and the models match the migrations (fails if app/models.py changes without a migration).

    A downgrade that fails, or an upgrade that can't run twice after its own downgrade, is
    caught here before a deploy needs it (foundations F3, docs/plans/2026-11-13-engineering-practices.md).
    """
    import os

    url = db_engine.url.render_as_string(hide_password=False)
    env = {"DATABASE_URL": url, "PATH": os.environ["PATH"]}
    from app.db import Base
    from tests.conftest import drop_everything

    drop_everything(db_engine)
    try:
        run = subprocess.run([sys.executable, "-c", STAIRS], env=env, capture_output=True, text=True)
        assert run.returncode == 0, run.stderr[-4000:]
    finally:
        subprocess.run(["alembic", "downgrade", "base"], env=env, capture_output=True)
        Base.metadata.create_all(db_engine)


EMPTY = """
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
import os

from alembic.script import ScriptDirectory

cfg = Config("alembic.ini")
command.downgrade(cfg, "base")
engine = create_engine(os.environ["DATABASE_URL"])
full = []
for rev in reversed([r.revision for r in ScriptDirectory.from_config(cfg).walk_revisions("base", "heads")]):
    command.upgrade(cfg, rev)  # (each version a backup may have been made at: --fresh builds to the backup's own)
    with engine.connect() as c:
        full += [f"{rev}:{t}" for t in inspect(engine).get_table_names() if t != "alembic_version"
                 and c.execute(text(f'SELECT 1 FROM "{t}" LIMIT 1')).first()]
    if full:
        break
engine.dispose()
print("FULL", full)
command.downgrade(cfg, "base")
"""


def test_a_database_built_from_the_migrations_is_empty_so_a_backup_loads(db_engine):
    """The restore drill (Nov 28): a backup loads only into empty tables (app/backup.py `load`), and both ways of
    restoring build them with the migrations first (scripts/restore_db.py: `alembic upgrade head`, or --fresh at the
    backup's version). The carry-over into Found, Fixed, Tried left a row in fft_items, fft_events and fft_listeners
    on an empty database, so no backup could be restored. Nothing a migration does may leave a row in a new database,
    at any version."""
    import os

    url = db_engine.url.render_as_string(hide_password=False)
    env = {"DATABASE_URL": url, "PATH": os.environ["PATH"]}
    from app.db import Base
    from tests.conftest import drop_everything

    drop_everything(db_engine)
    try:
        run = subprocess.run([sys.executable, "-c", EMPTY], env=env, capture_output=True, text=True)
        assert run.returncode == 0, run.stderr[-4000:]
        assert "FULL []" in run.stdout, run.stdout
    finally:
        subprocess.run(["alembic", "downgrade", "base"], env=env, capture_output=True)
        Base.metadata.create_all(db_engine)


def test_the_start_runs_on_a_database_newer_code_moved_on_so_a_way_back_starts(db_engine):
    """Issue 351: the website's start ran `alembic upgrade head`, which fails on a database newer code moved on (a
    version it doesn't know), so Railway's Rollback after a deploy that migrated never started. Its start
    (scripts/migrate.py, the Procfile) builds and brings a database up to date as before, and on a newer one starts
    without migrating (database changes only add), saying so; but not when this code's own migrations never ran there
    (another line of migrations: something it needs is missing), which it refuses, naming what's missing."""
    import os

    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, text

    from app.db import Base
    from tests.conftest import drop_everything

    url = db_engine.url.render_as_string(hide_password=False)
    env = {"DATABASE_URL": url, "PATH": os.environ["PATH"], "SENTRY_DSN": ""}
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    start = lambda: subprocess.run([sys.executable, "scripts/migrate.py"], env=env, capture_output=True, text=True)

    def version(set_to: str | None = None) -> str:
        engine = create_engine(url)
        with engine.begin() as c:
            if set_to:
                c.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": set_to})
            got = c.execute(text("SELECT version_num FROM alembic_version")).scalar()
        engine.dispose()
        return got

    drop_everything(db_engine)
    try:
        run = start()
        assert run.returncode == 0 and version() == head, run.stderr[-4000:]  # (an empty database: built, as before)
        version("f00dfeed1234")  # (as newer code leaves it)
        old = subprocess.run(["alembic", "upgrade", "head"], env=env, capture_output=True, text=True)
        assert old.returncode != 0  # (the old start: the way back never started)
        run = start()
        assert run.returncode == 0, run.stderr[-4000:]
        assert "f00dfeed1234" in run.stdout and "without migrating" in run.stdout and version() == "f00dfeed1234"
        # Another line of migrations (the independent review of #637): at a version this code doesn't know AND without
        # a column this code needs (its own migration never ran there). Starting would break, so it refuses, naming it
        engine = create_engine(url)
        with engine.begin() as c:
            c.execute(text("ALTER TABLE sent_notes DROP COLUMN idea_reason"))
        engine.dispose()
        run = start()
        assert run.returncode != 0 and "sent_notes.idea_reason" in run.stderr and version() == "f00dfeed1234"
    finally:
        drop_everything(db_engine)
        Base.metadata.create_all(db_engine)


def test_where_the_database_stands_against_this_code(db):
    """app/db_version.py, read by the start and the worker (issue 351): a version this code doesn't know is unknown;
    what's missing is only what this code's models need (a table or column), never what the database has besides; it
    runs on such a database only when nothing is missing."""
    from sqlalchemy import text

    from app import db_version

    conn = db.connection()
    conn.execute(text("DROP TABLE IF EXISTS alembic_version"))  # (another test may have left one: this test stands alone)
    assert db_version.unknown(conn) == [] and db_version.missing(conn) == [] and not db_version.runs_on(conn)  # (no version yet)
    conn.execute(text("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)"))
    conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": db_version.head()})
    assert db_version.unknown(conn) == [] and not db_version.runs_on(conn)  # (its own head)
    conn.execute(text("UPDATE alembic_version SET version_num = 'f00dfeed1234'"))
    conn.execute(text("ALTER TABLE sent_notes ADD COLUMN from_newer_code text"))  # (newer code's: not counted)
    conn.execute(text("CREATE TABLE from_newer_code (id int)"))
    assert db_version.unknown(conn) == ["f00dfeed1234"] and db_version.runs_on(conn)
    conn.execute(text("ALTER TABLE sent_notes DROP COLUMN idea_reason"))
    conn.execute(text("DROP TABLE note_issue_parts"))
    assert db_version.missing(conn) == ["note_issue_parts", "sent_notes.idea_reason"] and not db_version.runs_on(conn)


CARRY = """
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
import os

cfg = Config("alembic.ini")
command.downgrade(cfg, "base")
command.upgrade(cfg, "b4d6f8a0c2e3")  # (main before Found, Fixed, Tried: what askdnd.ai ran then)
engine = create_engine(os.environ["DATABASE_URL"])
with engine.begin() as c:
    c.execute(text("INSERT INTO areas (title, place, fixing) VALUES ('Manage', 1, false)"))
    c.execute(text("INSERT INTO feedback (sender, text, status, kind) VALUES ('Dev (admin)', 'Rest wraps on a phone.', 'new', 'broken')"))
engine.dispose()
try:
    command.upgrade(cfg, "heads")
    print("UPGRADED WITH OLD WORK")
except RuntimeError as e:
    print("REFUSED", "Roadmap item 64" in str(e))
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as c:
    print("AT", c.execute(text("SELECT version_num FROM alembic_version")).scalar())
engine.dispose()
command.downgrade(cfg, "base")
command.upgrade(cfg, "9a4d6b1e3f72")  # (askdnd.ai, which carried its old work long ago: the event says so)
engine = create_engine(os.environ["DATABASE_URL"])
with engine.begin() as c:
    c.execute(text("INSERT INTO areas (title, place, fixing) VALUES ('Manage', 1, false)"))
    c.execute(text("INSERT INTO fft_events (actor, kind, thing, thing_id, data) VALUES ('askdnd', 'carried_over', 'item', 1, '{}')"))
engine.dispose()
command.upgrade(cfg, "heads")
print("CARRIED ALREADY: UPGRADED")
command.downgrade(cfg, "base")
"""


def test_old_feedback_never_carried_is_refused_and_one_carried_already_upgrades(db_engine):
    """The carry-over into the Workshop (app/fft/carry.py) left askdnd with the Workshop (Roadmap item 64): its migration
    only checks now. A database still holding old Feedback never carried is refused, saying how to carry it, never
    passed over in silence; askdnd.ai, which carried its own long ago, and every new database upgrade as before."""
    import os

    url = db_engine.url.render_as_string(hide_password=False)
    env = {"DATABASE_URL": url, "PATH": os.environ["PATH"]}
    from app.db import Base
    from tests.conftest import drop_everything

    drop_everything(db_engine)
    try:
        run = subprocess.run([sys.executable, "-c", CARRY], env=env, capture_output=True, text=True)
        assert run.returncode == 0, run.stderr[-4000:]
        assert "REFUSED True" in run.stdout and "UPGRADED WITH OLD WORK" not in run.stdout, run.stdout[-2000:]
        assert "CARRIED ALREADY: UPGRADED" in run.stdout, run.stdout[-2000:]
    finally:
        subprocess.run(["alembic", "downgrade", "base"], env=env, capture_output=True)
        Base.metadata.create_all(db_engine)


MOVE = r'''
import json, os
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

cfg = Config("alembic.ini")
command.downgrade(cfg, "base")
command.upgrade(cfg, "1ec9037678e7")  # (before the note path's own tables)
engine = create_engine(os.environ["DATABASE_URL"])
with engine.begin() as c:
    for sql in (
        "INSERT INTO stored_files (key, content_type, size) VALUES ('f/full.png', 'image/png', 1), ('f/safe.png', 'image/png', 1)",
        "INSERT INTO fft_issues (id, title, state, close_reason, close_words) VALUES (701, 'The team''s title', 'closed', 'works', 'Fixed.'),"
        " (702, 'A part', 'ready', '', ''), (703, 'Named by no note', 'fixing', '', '')",
        "INSERT INTO fft_ideas (id, title, state, reason) VALUES (5, 'An idea', 'declined', 'Not now.')",
        "INSERT INTO fft_notes (id, first_name, role, kind, text, state, filed_as, issue_id) VALUES (40, 'Cole', 'player', 'problem', 'The coins', 'filed', 'issue', 701)",
        "INSERT INTO fft_notes (id, first_name, role, kind, text, state, filed_as, idea_id) VALUES (41, 'Lee', 'player', 'idea', 'A swim speed', 'filed', 'idea', 5)",
        "INSERT INTO fft_note_issues (note_id, issue_id) VALUES (40, 702)",
        """INSERT INTO fft_lines (id, note_id, issue_id, who, "to", text, context) VALUES
           (10, 40, NULL, 'sender', 'claude', 'Still broken.', '{"wv_held": true}'),
           (11, 40, NULL, 'claude', 'sender', 'Which coins?', '{}'),
           (12, 40, NULL, 'claude', '', 'Internal, on the note.', '{}'),
           (13, NULL, 701, 'admin', 'claude', 'Check the Wizard too.', '{}'),
           (14, NULL, 701, 'claude', 'sender', 'Being fixed.', '{}'),
           (15, NULL, 703, 'claude', 'sender', 'On an issue no note names.', '{}'),
           (16, 41, 703, 'sender', 'claude', 'Mine, on an issue not copied.', '{}'),
           (17, NULL, 701, 'admin', '', 'Internal, numbered above every copied line.', '{"kept": "old"}')""",
        "INSERT INTO fft_pictures (id, note_id, line_id, kind, key, safe_key) VALUES (20, 40, NULL, 'page', 'f/full.png', NULL),"
        " (21, NULL, 10, 'added', 'f/full.png', 'f/safe.png'), (22, NULL, 13, 'added', 'f/safe.png', 'f/safe.png')",
        "INSERT INTO fft_events (id, actor, kind, thing, thing_id, data) VALUES (30, 'user:1', 'note_sent', 'note', 40, '{}'),"
        " (31, 'claude', 'issue_moved', 'issue', 701, '{}')",
        """INSERT INTO fft_keys (id, name, key_hash, actor, scopes) VALUES (2, 'GitHub', repeat('0', 64), 'github', '["jobs"]')""",
    ):
        c.execute(text(sql))
    for t in ("fft_notes", "fft_lines", "fft_pictures", "fft_events", "fft_keys"):
        c.execute(text(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), (SELECT max(id) FROM {t}))"))
engine.dispose()


def following(c, table):
    """Its numbering's next value, without taking it."""
    seq = c.execute(text(f"SELECT pg_get_serial_sequence('{table}', 'id')")).scalar()
    return c.execute(text(f"SELECT CASE WHEN is_called THEN last_value + 1 ELSE last_value END FROM {seq}")).scalar()


MOVE_AT = "09e1f7f7de7c"  # (the move; the old tables go in the next migration)
command.upgrade(cfg, MOVE_AT)
engine = create_engine(os.environ["DATABASE_URL"])
out = {}
with engine.begin() as c:
    q = lambda sql: [list(r) for r in c.execute(text(sql))]
    out["issues"] = q("SELECT id, state, close_reason, close_words FROM note_issues ORDER BY id")
    out["notes"] = q("SELECT id, issue_id, idea_state, idea_reason FROM sent_notes ORDER BY id")
    out["parts"] = q("SELECT note_id, issue_id FROM note_issue_parts")
    out["lines"] = q("SELECT id, note_id, issue_id, context FROM sent_note_lines ORDER BY id")
    out["pictures"] = q("SELECT id, note_id, line_id, safe_key FROM sent_note_pictures ORDER BY id")
    out["events"] = q("SELECT id, note_id, kind FROM note_events ORDER BY id")
    out["keys"] = q("SELECT id, actor, scopes FROM api_keys")
    out["next"] = {t: following(c, t) for t in ("sent_notes", "sent_note_lines", "sent_note_pictures", "note_events", "api_keys",
                                                "fft_notes", "fft_lines", "fft_events", "fft_keys")}
    out["no_sequence"] = c.execute(text("SELECT pg_get_serial_sequence('note_issues', 'id')")).scalar()
    # after the move: a note, its issue and a line; Workshop Vibes' word on the idea and a part; and on note 40 a sender's
    # line, a picture and an event, each numbered where the old tables' uncopied rows (17, 22, 31) would have met them
    one = lambda sql: c.execute(text(sql)).scalar()
    c.execute(text("INSERT INTO note_issues (id, state) VALUES (704, 'fixing')"))
    pat = one("INSERT INTO sent_notes (first_name, role, kind, text, state, filed_as, issue_id) VALUES ('Pat', 'admin', 'problem', 'Rest wraps', 'filed', 'issue', 704) RETURNING id")
    one(f"""INSERT INTO sent_note_lines (note_id, who, "to", text) VALUES ({pat}, 'sender', '', 'Pat adds') RETURNING id""")
    out["new_line"] = one("""INSERT INTO sent_note_lines (note_id, who, "to", text, context) VALUES (40, 'sender', 'claude', 'And on Battle', '{"wv_sent": true}') RETURNING id""")
    out["new_picture"] = one("INSERT INTO sent_note_pictures (note_id, kind, key) VALUES (40, 'added', 'f/full.png') RETURNING id")
    out["new_event"] = one("INSERT INTO note_events (actor, kind, note_id) VALUES ('user:1', 'line_added', 40) RETURNING id")
    out["pat"] = pat
    c.execute(text("UPDATE sent_notes SET idea_state = 'shipped' WHERE id = 41"))
    c.execute(text("UPDATE note_issues SET state = 'closed' WHERE id = 702"))
    # an older copy, during the deploy: a note, and a reply it brought back onto note 40, numbered above the move
    c.execute(text("INSERT INTO fft_notes (first_name, role, kind, text) VALUES ('Old', 'player', 'problem', 'From an older copy')"))
    out["old_copy_line"] = one("""INSERT INTO fft_lines (note_id, who, "to", text, context) VALUES (40, 'claude', 'sender', 'Which ones?', '{"wv_key": "note:40:2"}') RETURNING id""")
    c.execute(text("""INSERT INTO sent_note_lines (note_id, who, "to", text, context) VALUES (40, 'claude', 'sender', 'Fixed now.', '{"wv_key": "note:40:3"}')"""))
engine.dispose()
command.downgrade(cfg, "-1")
engine = create_engine(os.environ["DATABASE_URL"])
with engine.begin() as c:
    q = lambda sql: [list(r) for r in c.execute(text(sql))]
    out["down_notes"] = q("SELECT id, text, issue_id FROM fft_notes ORDER BY id")
    out["down_issues"] = q("SELECT id, title, source, from_player, state FROM fft_issues WHERE id IN (702, 704) ORDER BY id")
    out["down_idea"] = q("SELECT state FROM fft_ideas WHERE id = 5")
    out["down_lines"] = c.execute(text("SELECT count(*) FROM fft_lines")).scalar()
    out["down_old_line"] = q("SELECT text, context FROM fft_lines WHERE id = 17")
    out["down_new_line"] = q(f"SELECT note_id, who, text, context FROM fft_lines WHERE id = {out['new_line']}")
    out["down_pictures"] = q(f"SELECT id, note_id, line_id FROM fft_pictures WHERE id IN (22, {out['new_picture']}) ORDER BY id")
    out["down_events"] = q(f"SELECT id, thing, thing_id, kind FROM fft_events WHERE id IN (31, {out['new_event']}) ORDER BY id")
    out["down_next"] = following(c, "fft_notes")
engine.dispose()
command.upgrade(cfg, MOVE_AT)
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as c:
    out["up_again"] = [r[0] for r in c.execute(text("SELECT id FROM sent_notes ORDER BY id"))]
    out["up_again_next"] = following(c, "sent_notes")
engine.dispose()
command.upgrade(cfg, "heads")  # (the old 11 go; what the note path reads stays)
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as c:
    out["old_left"] = [r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename LIKE 'fft%'"))]
    out["at_head"] = [r[0] for r in c.execute(text("SELECT id FROM sent_notes ORDER BY id"))]
engine.dispose()
command.downgrade(cfg, "base")
print("OUT", json.dumps(out, default=str))
'''


def test_the_note_path_moves_to_its_own_tables_keeping_ids_and_never_an_internal_line(db_engine):
    """A standing rule (R2; Roadmap item 64 step 3, Brett's yes Dec 4): the move copies every note with its id, its split
    parts, the idea it joined and its pictures (a safe copy never made stays none), and only the lines its sender may
    read: never a line between the team and Claude, nor one on an issue no note names, nor an issue's title. The old
    tables' numbering moves on a million, the new tables' starts at two million, above both, and
    the issues' mirror has none (Workshop Vibes' numbers). So a row written after the move never shares a number with an
    old row the copy left behind: undone, each goes back whole beside them (the review of #628). Then it moves again,
    and the next migration drops the old 11 (step 3's second pull request), leaving the note path's rows as they are."""
    import json
    import os

    url = db_engine.url.render_as_string(hide_password=False)
    env = {"DATABASE_URL": url, "PATH": os.environ["PATH"]}
    from app.db import Base
    from tests.conftest import drop_everything

    drop_everything(db_engine)
    try:
        run = subprocess.run([sys.executable, "-c", MOVE], env=env, capture_output=True, text=True)
        assert run.returncode == 0, run.stderr[-4000:]
        out = json.loads(run.stdout.split("OUT ", 1)[1])
    finally:
        subprocess.run(["alembic", "downgrade", "base"], env=env, capture_output=True)
        Base.metadata.create_all(db_engine)
    assert out["issues"] == [[701, "closed", "works", "Fixed."], [702, "ready", "", ""]]  # (703: no note names it)
    assert out["notes"] == [[40, 701, "", ""], [41, None, "declined", "Not now."]] and out["parts"] == [[40, 702]]
    assert [x[0] for x in out["lines"]] == [10, 11, 14, 16]  # (R2: 12, 13 and 15 never copied)
    assert out["lines"][0][3] == {"wv_held": True} and out["lines"][3][2] is None  # (its issue not copied: none)
    assert out["pictures"] == [[20, 40, None, None], [21, None, 10, "f/safe.png"]]  # (22 was on a line not copied)
    assert out["events"] == [[30, 40, "note_sent"]] and out["keys"] == [[2, "github", ["jobs"]]]
    nxt, new = out["next"], 2_000_000
    assert [nxt[t] for t in ("sent_notes", "sent_note_lines", "sent_note_pictures", "note_events", "api_keys")] == [new] * 5
    assert [nxt[t] for t in ("fft_notes", "fft_lines", "fft_events", "fft_keys")] == [1_000_041, 1_000_017, 1_000_031, 1_000_002]
    assert out["no_sequence"] is None and out["pat"] == new and out["new_picture"] == new and out["new_event"] == new
    assert out["old_copy_line"] == 1_000_017  # (an older copy's write, numbered above every copied row)
    assert out["down_notes"] == [[40, "The coins", 701], [41, "A swim speed", None], [1_000_041, "From an older copy", None], [new, "Rest wraps", 704]]
    assert out["down_issues"] == [[702, "A part", "", False, "closed"], [704, "Rest wraps", "note", False, "fixing"]]
    assert out["down_idea"] == [["shipped"]] and out["down_lines"] == 12 and out["down_next"] == new + 1
    assert out["down_old_line"] == [["Internal, numbered above every copied line.", {"kept": "old"}]]  # (never overwritten)
    assert out["down_new_line"] == [[40, "sender", "And on Battle", {"wv_sent": True}]]
    assert out["down_pictures"] == [[22, None, 13], [new, 40, None]] and out["down_events"] == [[31, "issue", 701, "issue_moved"], [new, "note", 40, "line_added"]]
    assert out["up_again"] == [40, 41, 1_000_041, new] and out["up_again_next"] == new + 1
    assert out["old_left"] == [] and out["at_head"] == out["up_again"]
