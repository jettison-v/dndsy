"""The note path's rules (app/fft/rules.py; the v2 brief's R1, R5, T1, T2 and T6, docs/mockups/feedback-and-testing/):
a note is kept as askdnd's outbox and forwarded to Workshop Vibes, where the Workshop lives; a sender's own lines go the
same way; Does it work now? is their line there. And the lanes feedback.py picks with (app/fft/lanes.py)."""

import pytest
from sqlalchemy import select

from app.fft import lanes, rules, wv
from app.fft.models import NoteEvent, NoteIssue, NoteLine
from app.fft.rules import RuleError
from tests.table_setup import plain_id


def _player_note(db, words="The coins don't add up.", kind="problem", uid=None):
    return rules.send_note(db, user_id=uid, first_name="Cole Player", role="player", kind=kind, text=words,
                           context={"page": "Cole · Battle", "signed_in_as": "Cole (player)", "viewing_as_email": "x@example.com",
                                    "who": "someone@example.com"})


# ------------------------------------------------------------------ notes


def test_r1_a_note_is_held_for_workshop_vibes_with_no_email_kept(db):
    """A standing rule (Brett, Nov 6; T1, T2): a note waits for an admin (in Workshop Vibes now, which files it); nothing
    about it keeps an email or a full name."""
    n = _player_note(db)
    assert n.state == "waiting" and n.issue_id is None and n.first_name == "Cole"
    assert "signed_in_as" not in n.context and "viewing_as_email" not in n.context and "who" not in n.context and n.context["page"]
    assert n.context[wv.OUTBOX] is True and wv.outbox(db) == [n.id]  # (held: it goes to Workshop Vibes)
    mine = rules.send_note(db, user_id=None, first_name="Brett", role="admin", kind="problem", text="Rest wraps.")
    assert mine.state == "waiting" and mine.issue_id is None  # (filed in Workshop Vibes, never here)
    relayed = rules.send_note(db, user_id=None, first_name="Brett", role="admin", kind="problem", text="From staging.", staging=True)
    assert relayed.state == "waiting" and relayed.staging  # (T6: the relay can't prove who sent it)
    assert [e.kind for e in db.scalars(select(NoteEvent).where(NoteEvent.note_id == n.id))] == ["note_sent"]
    with pytest.raises(RuleError):
        rules.send_note(db, user_id=None, first_name="x", role="player", kind="", text="No kind picked")
    with pytest.raises(RuleError):
        rules.send_note(db, user_id=None, first_name="x", role="player", kind="problem", text="  ")
    odd = rules.send_note(db, user_id=None, first_name="pat@example.com", role="boss", kind="idea", text="An idea.")
    assert odd.first_name == "Someone" and odd.role == "member"


def test_a_senders_own_line_is_held_for_workshop_vibes(db):
    """T1: a player's own line keeps whether it's approved as it was written; it's held to go on to their note there."""
    n = _player_note(db)
    line = rules.add_line(db, "user:9", "Also on my phone.", note=n, approved=False)
    assert not line.approved and line.who == "sender" and line.context[wv.HELD] is True and wv.has_unsent(db, n.id)
    assert wv.lines_out(db) == []  # (it waits for its note to be in Workshop Vibes: issue 344)
    n.context = {**n.context, wv.NUMBER: 301}
    db.flush()
    assert wv.lines_out(db) == [line.id]
    with pytest.raises(RuleError):
        rules.add_line(db, "user:9", " ", note=n)


def test_r5_does_it_work_now_is_their_line_with_works_and_the_issue_is_theirs_no_longer(db):
    """R5 in Workshop Vibes: the player whose note prompted a fix says whether it works; their answer goes there as a line
    of theirs (`works` with it), and the mirrored issue here leaves their hands."""
    from app.models import User

    u = User(email="pat@example.com", name="Pat")
    db.add(u)
    db.flush()
    pat = u.id
    n = _player_note(db, uid=pat)
    issue = NoteIssue(id=900, state="ready", confirm_by=pat)
    db.add(issue)
    db.flush()
    n.issue_id = issue.id
    with pytest.raises(RuleError):
        rules.player_confirms(db, "user:1", issue, True, user_id=pat + 1)  # (not theirs)
    rules.player_confirms(db, f"user:{pat}", issue, False, "Still off by one.", user_id=pat)
    line = db.scalar(select(NoteLine).where(NoteLine.note_id == n.id))
    assert line.text == "Still broken. Still off by one." and line.who == "sender" and line.context[wv.WORKS] is False
    assert issue.state == "to_fix" and issue.confirm_by is None
    with pytest.raises(RuleError):
        rules.player_confirms(db, f"user:{pat}", issue, True, user_id=pat)  # (it isn't theirs to confirm now)
    issue.state, issue.confirm_by = "ready", pat
    rules.player_confirms(db, f"user:{pat}", issue, True, user_id=pat)
    assert issue.state == "closed" and issue.close_reason == "works"
    assert db.scalars(select(NoteLine).where(NoteLine.note_id == n.id).order_by(NoteLine.id.desc())).first().context[wv.WORKS] is True


# ------------------------------------------------------------------ lanes (feedback.py picks with Workshop Vibes' rules)


@pytest.mark.parametrize(("files", "lane"), [
    (["tests/test_x.py", "docs/MAP.md"], "ship"),
    (["app/fft/rules.py"], "ship"),
    (["app/templates/party.html", "app/fft/rules.py"], "look"),
    (["app/static/app.css"], "look"),
    (["app/access.py", "app/templates/party.html"], "careful"),
    (["extension/askdnd-bridge/vtt-page.js"], "look"),  # (Look plus the Mac Mini run since issue 199: it can't be tried locally)
], ids=plain_id)
def test_the_lane_is_picked_from_the_files_a_change_touches(files, lane):
    assert lanes.pick(files)[0] == lane


def test_a_database_change_that_alters_data_is_careful_and_one_that_only_adds_isnt():
    adds = "def upgrade():\n    op.add_column('x', sa.Column('y', sa.String()))\ndef downgrade():\n    op.drop_column('x', 'y')\n"
    alters = "def upgrade():\n    op.execute(\"UPDATE x SET y = 1\")\n"
    f = "migrations/versions/2026_12_09-abc_x.py"
    assert lanes.pick([f], read=lambda _: adds)[0] == "ship"  # (its downgrade's drop doesn't count)
    assert lanes.pick([f], read=lambda _: alters)[0] == "careful"


def test_an_add_only_sql_line_doesnt_make_a_plan_careful():
    f = "migrations/versions/2026_12_09-abc_x.py"
    index = "def upgrade():\n    op.execute(\"CREATE INDEX x_y ON x (y)\")\n"
    assert lanes.pick([f], read=lambda _: index)[0] == "ship"
    assert lanes.higher("careful", "look") and not lanes.higher("look", "careful")


def test_a_rule_that_is_off_picks_nothing_and_a_mini_run_is_named():
    rules_ = [{"name": "Bridge", "kind": "files", "lane": "look", "mini": True, "match": ["extension/*"]},
              {"name": "Off", "kind": "files", "lane": "careful", "on": False, "match": ["extension/*"]}]
    found = lanes.hits(["extension/askdnd-bridge/x.js"], rules=rules_)
    assert [r["name"] for r, _ in found] == ["Bridge"] and lanes.mini(found) == ["Bridge"]
    assert "Mac Mini" in lanes.pick(["extension/askdnd-bridge/x.js"], rules=rules_)[1]
    assert lanes.pick([], rules=rules_) == ("ship", "Nothing a person sees: no files")
