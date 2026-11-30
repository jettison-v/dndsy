"""Tidy up (Roadmap item 53; Brett's picks A, A, A on docs/mockups/tidy-up/, Nov 30): the nightly review changes what's
safe itself, each change kept with exactly what puts it back (Undo, Undo all), and only proposes what's Brett's
(closing an issue, moving a Roadmap item), as one ticked list in For you."""

import pytest
from sqlalchemy import select

from app.fft import rules, tidy
from app.fft.models import FftEvent, FftNote, FftStep
from app.importer import import_bundle
from tests.table_setup import BUNDLE


@pytest.fixture(autouse=True)
def table(db):
    import_bundle(db, BUNDLE)
    db.flush()


def _run(db):
    run = rules.ask_review(db, "user:1", tidy.KEY)
    db.flush()
    rules.start_review(db, "claude", session=True)
    run.state = "running"  # (Claude's session took it: running)
    db.flush()
    return run


def test_each_change_is_kept_with_what_undoes_it(db):
    run = _run(db)
    issue = rules.new_issue(db, "claude", "Short Rest restores slots")
    check = rules.write_check(db, "claude", title="Short Rests keep slots", steps=["Press [Short Rest]."], expect="Slots stay spent.", issue_ids=[issue.id])
    older = rules.new_issue(db, "claude", "Sync waits for a reload")
    newer = rules.new_issue(db, "claude", "Sync's states don't move")
    note = FftNote(text="Sync is stuck", kind="problem", role="admin", first_name="Brett", issue_id=newer.id, state="filed")
    db.add(note)
    q = rules.ask(db, "claude", about="issue", about_id=older.id, text="Which way?")
    it = rules.new_idea(db, "claude", "The table", section="now")
    st = FftStep(item_id=it.id, text="Weapon masteries", whose="claude", place=1)
    db.add(st)
    db.flush()
    was = older.state
    tidy.change(db, "claude", run, "retire", f"c{check.id}", "Replaced by a newer check")
    tidy.change(db, "claude", run, "withdraw", f"q{q.id}", "Decided on the Tables and Tabs mockup")
    tidy.change(db, "claude", run, "join", f"i{newer.id}", "Both say Sync waits for a reload", into=f"i{older.id}")
    tidy.change(db, "claude", run, "tick", f"s{st.id}", "Pull request 571 built it")
    db.flush()
    assert check.retired and q.answered_at is not None and newer.state == "closed" and note.issue_id == older.id and st.done_at is not None
    assert [c["act"] for c in tidy.changes(db, run)] == ["retire", "withdraw", "join", "tick"]
    assert tidy.undo_all(db, "user:1", run) == 4
    db.flush()
    assert not check.retired and q.answered_at is None and older.state == was
    assert newer.state != "closed" and newer.same_as_id is None and note.issue_id == newer.id and st.done_at is None
    assert all(c["undone"] for c in tidy.changes(db, run))
    with pytest.raises(rules.RuleError):
        tidy.undo(db, "user:1", db.get(FftEvent, tidy.changes(db, run)[0]["id"]))  # (once)


def test_it_never_does_what_is_bretts_and_refuses_what_undo_cannot_put_back(db):
    run = _run(db)
    issue, other = rules.new_issue(db, "claude", "A"), rules.new_issue(db, "claude", "B")
    rules.write_check(db, "claude", title="A check", steps=["Look."], expect="It shows.", issue_ids=[issue.id])
    db.flush()
    with pytest.raises(rules.RuleError):
        tidy.change(db, "claude", run, "join", f"i{issue.id}", "Same", into=f"i{other.id}")  # (it has a check of its own)
    with pytest.raises(rules.RuleError):
        tidy.change(db, "claude", run, "close", f"i{issue.id}", "Done")  # (closing is only proposed)
    with pytest.raises(rules.RuleError):
        tidy.change(db, "claude", run, "retire", "c1", "")  # (it says why)
    run.state = "done"
    with pytest.raises(rules.RuleError):
        tidy.change(db, "claude", run, "tick", "s1", "Why")  # (only while it runs)


def test_proposals_wait_in_for_you_and_brett_does_them_together(db, admin):
    run = _run(db)
    issue = rules.new_issue(db, "claude", "Apply to… flakes")
    it = rules.new_idea(db, "claude", "Practice build", section="now")
    db.flush()
    a = tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Its fix is live and its check passed twice")
    b = tidy.propose(db, "claude", run, "move", f"r{it.id}", "Untouched for 30 days", section="later")
    db.flush()
    page = admin.get("/manage/for-you").text
    assert 'data-tidy-proposals="2"' in page and 'data-do="tidy-do"' in page
    admin.post("/manage/for-you/tidy", data={"do": "do", "ids": [a.id]})  # (he unticked the move)
    assert issue.state == "closed" and it.section == "now"
    assert [p["id"] for p in tidy.proposals(db)] == [b.id]
    admin.post("/manage/for-you/tidy", data={"do": "let_go"})
    assert tidy.proposals(db) == [] and it.section == "now"


def test_the_result_window_lists_changes_with_undo(db, admin):
    run = _run(db)
    st = FftStep(item_id=rules.new_idea(db, "claude", "X", section="now").id, text="A step", whose="claude", place=1)
    db.add(st)
    db.flush()
    ev = tidy.change(db, "claude", run, "tick", f"s{st.id}", "Built")
    run.state, run.result = "done", {"summary": "Tidied.", "numbers": {"found": 1, "fixed": 1, "picks": 0, "open": 0}}
    db.flush()
    win = admin.get(f"/manage/work/reviews/runs/{run.id}").text
    assert f'data-tidy-change="{ev.id}"' in win and 'data-do="tidy-undo"' in win
    admin.post(f"/manage/work/reviews/runs/{run.id}/undo", data={"change": ev.id})
    assert st.done_at is None


def test_a_standing_rule_only_admins_undo_or_do_proposals(db, dm, player):
    """A standing rule (Brett, Nov 16: Development and For you are admins'): the DM and a player can't undo a change or do a proposal."""
    run = _run(db)
    st = FftStep(item_id=rules.new_idea(db, "claude", "X", section="now").id, text="A step", whose="claude", place=1)
    db.add(st)
    db.flush()
    ev = tidy.change(db, "claude", run, "tick", f"s{st.id}", "Built")
    issue = rules.new_issue(db, "claude", "Y")
    db.flush()
    p = tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Live")
    db.flush()
    for who in (dm, player):
        who.post(f"/manage/work/reviews/runs/{run.id}/undo", data={"change": ev.id})
        who.post("/manage/for-you/tidy", data={"do": "do", "ids": [p.id]})
    assert st.done_at is not None and issue.state != "closed"
    assert db.scalar(select(FftEvent).where(FftEvent.kind == "tidy_undone")) is None
