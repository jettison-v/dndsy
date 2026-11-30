"""Tidy up (Roadmap item 53; Brett's picks A, A, A on docs/mockups/tidy-up/, Nov 30): the nightly review changes what's
safe itself, each change kept with exactly what puts it back (Undo, Undo all), and only proposes what's Brett's
(closing an issue, moving a Roadmap item), as one ticked list in For you."""

import pytest
from sqlalchemy import select, text

from app.fft import rules, tidy
from app.fft.models import FftArea, FftEvent, FftNote, FftNoteIssue, FftStep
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
    rules.write_check(db, "claude", title="Short Rests keep slots, again", steps=["Press [Short Rest]."], expect="Slots stay spent.", issue_ids=[issue.id])
    older = rules.new_issue(db, "claude", "Sync waits for a reload")
    newer = rules.new_issue(db, "claude", "Sync's states don't move")
    note = FftNote(text="Sync is stuck", kind="problem", role="admin", first_name="Brett", issue_id=newer.id, state="filed")
    shared = FftNote(text="Sync and more", kind="problem", role="admin", first_name="Brett", issue_id=None, state="filed")
    db.add_all([note, shared])
    db.flush()
    db.add_all([FftNoteIssue(note_id=shared.id, issue_id=newer.id), FftNoteIssue(note_id=shared.id, issue_id=older.id)])
    q = rules.ask(db, "claude", about="document", about_id=None, text="Which way?", doc_path="docs/mockups/tidy-up/index.html")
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
    assert tidy.undo_all(db, "user:1", run) == (4, [])
    db.flush()
    assert not check.retired and q.answered_at is None and older.state == was
    assert newer.state == "to_fix" and newer.same_as_id is None and note.issue_id == newer.id and st.done_at is None
    assert db.get(FftNoteIssue, (shared.id, older.id)) is not None and db.get(FftNoteIssue, (shared.id, newer.id)) is not None  # (a link the older had stays)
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
    issue.state = "ready"
    it = rules.new_idea(db, "claude", "Practice build", section="now")
    db.flush()
    a = tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Its fix is live and its check passed twice")
    b = tidy.propose(db, "claude", run, "move", f"r{it.id}", "Untouched for 30 days", section="later")
    db.flush()
    page = admin.get("/manage/for-you").text
    assert 'data-tidy-proposals="2"' in page and 'data-do="tidy-do"' in page
    admin.post("/manage/for-you/tidy", data={"do": "do", "ids": [a.id], "shown": [a.id, b.id]})  # (he unticked the move)
    assert issue.state == "closed" and it.section == "now"
    assert [p["id"] for p in tidy.proposals(db)] == [b.id]
    admin.post("/manage/for-you/tidy", data={"do": "let_go", "shown": [b.id]})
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
    issue.state = "ready"
    db.flush()
    p = tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Live")
    db.flush()
    for who in (dm, player):
        who.post(f"/manage/work/reviews/runs/{run.id}/undo", data={"change": ev.id})
        who.post("/manage/for-you/tidy", data={"do": "do", "ids": [p.id], "shown": [p.id]})
    assert st.done_at is not None and issue.state != "closed"
    assert db.scalar(select(FftEvent).where(FftEvent.kind == "tidy_undone")) is None


def test_each_change_refuses_what_undo_could_not_put_back_exactly(db):
    """The review of #590: Tidy up changes only what Undo restores exactly; the rest it proposes."""
    run = _run(db)
    lone = rules.new_issue(db, "claude", "One check only")
    only = rules.write_check(db, "claude", title="Its only check", steps=["Look."], expect="It shows.", issue_ids=[lone.id])
    asked = rules.new_issue(db, "claude", "Asked about")
    a = rules.write_check(db, "claude", title="Asked about", steps=["Look."], expect="It shows.", issue_ids=[asked.id])
    rules.write_check(db, "claude", title="Asked about, again", steps=["Look."], expect="It shows.", issue_ids=[asked.id])
    rules.ask(db, "claude", about="check", about_id=a.id, text="Which way?")
    on_issue = rules.ask(db, "claude", about="issue", about_id=asked.id, text="Which way?")
    older, newer = rules.new_issue(db, "claude", "Older"), rules.new_issue(db, "claude", "Newer")
    it = rules.new_idea(db, "claude", "X", section="now")
    his = FftStep(item_id=it.id, text="Brett's step", whose="brett", place=1)
    db.add(his)
    db.flush()
    refused = [("retire", f"c{only.id}", ""), ("retire", f"c{a.id}", ""), ("withdraw", f"q{on_issue.id}", ""),
               ("join", f"i{older.id}", f"i{newer.id}"), ("tick", f"s{his.id}", "")]  # (older into newer: the wrong way)
    newer.state = "fixing"
    refused.append(("join", f"i{newer.id}", f"i{older.id}"))  # (no longer simply to fix)
    for kind, ref, into in refused:
        with pytest.raises(rules.RuleError):
            tidy.change(db, "claude", run, kind, ref, "Why", into=into)
    assert not only.retired and not a.retired and on_issue.answered_at is None and his.done_at is None


def test_undo_refuses_what_moved_on_since(db):
    run = _run(db)
    it = rules.new_idea(db, "claude", "X", section="now")
    st = FftStep(item_id=it.id, text="A step", whose="claude", place=1)
    other = FftStep(item_id=it.id, text="Another", whose="claude", place=2)
    db.add_all([st, other])
    db.flush()
    moved = tidy.change(db, "claude", run, "tick", f"s{st.id}", "Built")
    kept = tidy.change(db, "claude", run, "tick", f"s{other.id}", "Built")
    rules.tick_step(db, "user:1", st, False)  # (Brett unticked it himself since)
    with pytest.raises(rules.RuleError):
        tidy.undo(db, "user:1", moved)
    n, left = tidy.undo_all(db, "user:1", run)
    assert n == 1 and len(left) == 1 and other.done_at is None
    assert [c["undone"] for c in tidy.changes(db, run)] == [False, True] and kept.id


def test_proposals_keep_what_they_saw_and_do_only_that(db):
    run = _run(db)
    issue = rules.new_issue(db, "claude", "Live fix")
    issue.state = "ready"
    it, standing = rules.new_idea(db, "claude", "Old idea", section="next"), rules.new_idea(db, "claude", "A rule", section="now")
    standing.standing = True
    db.flush()
    with pytest.raises(rules.RuleError):
        tidy.propose(db, "claude", run, "close", f"i{rules.new_issue(db, 'claude', 'Not live').id}", "Why")  # (not live yet)
    with pytest.raises(rules.RuleError):
        tidy.propose(db, "claude", run, "move", f"r{standing.id}", "Why", section="later")  # (a standing rule stays put)
    a = tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Its check passed")
    b = tidy.propose(db, "claude", run, "move", f"r{it.id}", "Untouched 30 days", section="later")
    with pytest.raises(rules.RuleError):
        tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Again")  # (no twice)
    rules.move_item(db, "user:1", it, "now")  # (Brett moved it himself since)
    assert tidy.do(db, "user:1", [a.id, b.id]) == (1, 1)
    assert issue.state == "closed" and it.section == "now" and tidy.proposals(db) == []


def test_not_now_lets_go_only_what_brett_saw(db, admin):
    run = _run(db)
    first = rules.new_issue(db, "claude", "First")
    first.state = "ready"
    db.flush()
    a = tidy.propose(db, "claude", run, "close", f"i{first.id}", "Live")
    later = rules.new_issue(db, "claude", "Later")
    later.state = "ready"
    db.flush()
    b = tidy.propose(db, "claude", run, "close", f"i{later.id}", "Live")  # (came after his page loaded)
    admin.post("/manage/for-you/tidy", data={"do": "let_go", "shown": [a.id]})
    assert [p["id"] for p in tidy.proposals(db)] == [b.id]
    admin.post("/manage/for-you/tidy", data={"do": "do", "ids": [b.id], "shown": []})  # (ticked but never shown: nothing)
    assert later.state == "ready"


def test_nothing_in_bretts_open_round_moves_under_him(db):
    """A standing rule (Brett, Nov 17, R11: while his round is open, nothing in the areas he's trying changes under him)."""
    run = _run(db)
    area = FftArea(item_id=rules.new_idea(db, "claude", "Battle", section="now").id, title="Battle", place=1)
    db.add(area)
    db.flush()
    issue = rules.new_issue(db, "claude", "In his round", area_id=area.id)
    check = rules.write_check(db, "claude", title="Old", steps=["Look."], expect="It shows.", issue_ids=[issue.id], area_id=area.id)
    rules.write_check(db, "claude", title="New", steps=["Look."], expect="It shows.", issue_ids=[issue.id], area_id=area.id)
    db.flush()
    rules.open_round(db, "user:1", None, area_id=area.id)
    db.flush()
    with pytest.raises(rules.RuleError):
        tidy.change(db, "claude", run, "retire", f"c{check.id}", "Replaced by New")
    assert not check.retired


def test_undoing_a_join_refuses_once_its_notes_went_on(db):
    """The review of #590: Undo of a join whose target was joined on since would bring the issue back with no notes."""
    run = _run(db)
    first, older, newer = (rules.new_issue(db, "claude", w) for w in ("First", "Older", "Newer"))
    note = FftNote(text="Seen", kind="problem", role="player", first_name="Player", issue_id=newer.id, state="filed")
    newer.from_player = True
    db.add(note)
    db.flush()
    ev = tidy.change(db, "claude", run, "join", f"i{newer.id}", "Same", into=f"i{older.id}")
    assert older.from_player and note.issue_id == older.id
    rules.close(db, "user:1", older, "same", "Same", same_as=first)  # (Brett joined the older one on, since)
    with pytest.raises(rules.RuleError):
        tidy.undo(db, "user:1", ev)
    assert newer.state == "closed" and note.issue_id == first.id


def test_undoing_a_join_keeps_a_players_mark_another_note_brought(db):
    run = _run(db)
    older, newer = rules.new_issue(db, "claude", "Older"), rules.new_issue(db, "claude", "Newer")
    newer.from_player = True
    mine = FftNote(text="Seen", kind="problem", role="player", first_name="Player", issue_id=newer.id, state="filed")
    db.add(mine)
    db.flush()
    ev = tidy.change(db, "claude", run, "join", f"i{newer.id}", "Same", into=f"i{older.id}")
    db.add(FftNote(text="Me too", kind="problem", role="player", first_name="Other", issue_id=older.id, state="filed"))
    db.flush()
    tidy.undo(db, "user:1", ev)
    assert older.from_player and mine.issue_id == newer.id  # (a player's note is still on the older one)


def test_undo_refuses_when_someone_changed_it_after(db):
    run = _run(db)
    issue = rules.new_issue(db, "claude", "Two checks")
    c = rules.write_check(db, "claude", title="Old", steps=["Look."], expect="It shows.", issue_ids=[issue.id])
    rules.write_check(db, "claude", title="New", steps=["Look."], expect="It shows.", issue_ids=[issue.id])
    db.flush()
    ev = tidy.change(db, "claude", run, "retire", f"c{c.id}", "Replaced by New")
    rules.restore(db, "user:1", c, "Not yet")
    rules.retire(db, "claude", c, "For another reason")  # (retired again, by someone else)
    with pytest.raises(rules.RuleError):
        tidy.undo(db, "user:1", ev)
    assert c.retired


def test_undoing_a_withdrawal_reopens_the_question_in_its_history(db):
    run = _run(db)
    q = rules.ask(db, "claude", about="document", about_id=None, text="Which?", doc_path="docs/mockups/tidy-up/index.html")
    db.flush()
    ev = tidy.change(db, "claude", run, "withdraw", f"q{q.id}", "Picked on the page")
    tidy.undo(db, "user:1", ev)
    assert q.answered_at is None
    assert db.scalar(select(FftEvent).where(FftEvent.kind == "question_reopened", FftEvent.thing_id == q.id)) is not None


def test_it_refuses_a_join_with_a_pull_request_and_a_close_a_player_confirms(db, player):
    run = _run(db)
    older, newer = rules.new_issue(db, "claude", "Older"), rules.new_issue(db, "claude", "Newer")
    newer.pr = "https://github.com/o/r/pull/600"
    live = rules.new_issue(db, "claude", "Live")
    live.state, live.confirm_by = "ready", db.scalar(text("SELECT id FROM users LIMIT 1"))
    assert live.confirm_by
    db.flush()
    with pytest.raises(rules.RuleError):
        tidy.change(db, "claude", run, "join", f"i{newer.id}", "Same", into=f"i{older.id}")
    with pytest.raises(rules.RuleError):
        tidy.propose(db, "claude", run, "close", f"i{live.id}", "Live")


def test_not_now_holds_till_it_changes_and_proposals_count_in_for_you(db, admin):
    run = _run(db)
    issue = rules.new_issue(db, "claude", "Live")
    issue.state = "ready"
    db.flush()
    p = tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Live")
    db.flush()
    assert admin.get("/manage/for-you/count").json()["n"] >= 1
    before = admin.get("/manage/for-you/count").json()["n"]
    tidy.let_go(db, "user:1", [p.id])
    db.flush()
    assert admin.get("/manage/for-you/count").json()["n"] == before - 1
    with pytest.raises(rules.RuleError):
        tidy.propose(db, "claude", run, "close", f"i{issue.id}", "Still live")  # (he said Not now; nothing changed)


def test_a_round_over_every_area_holds_what_has_no_area(db):
    run = _run(db)
    issue = rules.new_issue(db, "claude", "No area")
    c = rules.write_check(db, "claude", title="Old", steps=["Look."], expect="It shows.", issue_ids=[issue.id])
    rules.write_check(db, "claude", title="New", steps=["Look."], expect="It shows.", issue_ids=[issue.id])
    rules.open_round(db, "user:1", None)
    db.flush()
    with pytest.raises(rules.RuleError):
        tidy.change(db, "claude", run, "retire", f"c{c.id}", "Replaced")
