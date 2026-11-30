"""Tidy up (Roadmap item 53; Brett's picks A, A, A on docs/mockups/tidy-up/, Nov 30): the nightly review that goes
through what's still open and tidies what's done, replaced or forgotten.

What it changes itself, each through `change` so it's kept with exactly what puts it back (an event, `tidy_change`,
on the run), and only where Undo can put it back exactly (the review of #590): a check something newer replaced (or one
stranded when its plan's Roadmap item went to Not doing) is retired (never one a question is about, nor an open fix's last), a mockup's question decided elsewhere withdrawn, an
issue still to fix about the same thing as an older one joined into it (no check and no try of its own), a step of
Claude's that a merged pull request did ticked. Each says why. `undo` puts one back only while it's still as the change
left it (else it says what moved on); nothing is ever deleted.

What it only proposes (`propose`, a `tidy_proposal` event): closing an issue as working (only a person confirms a
fix) and moving a Roadmap item. Those wait as one ticked list in For you, done together with one press (`do`) or
let go (`let_go`)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fft import rules
from app.fft.models import (
    FftArea,
    FftCheck,
    FftCheckIssue,
    FftEvent,
    FftIssue,
    FftItem,
    FftNote,
    FftNoteIssue,
    FftPull,
    FftQuestion,
    FftReviewRun,
    FftStep,
    FftTryIssue,
)

KEY = "tidy_up"
CHANGES = ("retire", "withdraw", "join", "tick")
PROPOSALS = ("close", "move")
SAID = {"retire": "Retired", "withdraw": "Withdrawn", "join": "Joined", "tick": "Ticked", "close": "Close", "move": "Move"}


def _thing(ref: str):
    """(kind letter, id) from a mark like c142, q48, i203, s139, r10."""
    ref = (ref or "").strip().lower()
    if len(ref) < 2 or ref[0] not in "cqisr" or not ref[1:].isdigit():
        raise rules.RuleError("bad", f"“{ref}” isn't a mark (c142, q48, i203, s139, r10).")
    return ref[0], int(ref[1:])


def _running(run: FftReviewRun) -> None:
    if run.review != KEY or run.state != "running":
        raise rules.RuleError("bad", "Only a running Tidy up changes or proposes.")


def _not_in_round(db: Session, letter: str, n: int, into: str) -> None:
    """Nothing in Brett's open round moves under him (R11): a check or an issue whose area he's trying waits."""
    if rules.holding_round(db) is None or letter not in "ci":
        return
    things = [db.get(FftCheck if letter == "c" else FftIssue, n)]
    if into:
        things.append(db.get(FftIssue, _thing(into)[1]))
    whole = rules.holding_round(db).area_id is None
    for x in things:
        if x is None:
            continue
        area = db.get(FftArea, x.area_id) if x.area_id else None
        if (area is None and whole) or (area is not None and rules.in_open_round(db, area)):  # (no area: a round over all holds it, rules.may_merge)
            raise rules.RuleError("bad", "It's in Brett's open round: leave it till the round ends.")


def change(db: Session, actor: str, run: FftReviewRun, kind: str, ref: str, why: str, into: str = "") -> FftEvent:
    """One tidy change, made and kept with what puts it back."""
    _running(run)
    if kind not in CHANGES:
        raise rules.RuleError("bad", "retire, withdraw, join or tick.")
    if not why.strip():
        raise rules.RuleError("bad", "Say why, with its evidence.")
    if rules.frozen(db):
        raise rules.RuleError("bad", "Deploys are paused: Tidy up changes nothing while they are.")
    letter, n = _thing(ref)
    _not_in_round(db, letter, n, into)
    undo: dict = {}
    if kind == "retire":
        c = db.get(FftCheck, n) if letter == "c" else None
        if c is None or c.retired:
            raise rules.RuleError("bad", "No open check by that mark.")
        if db.scalar(select(FftQuestion.id).where(FftQuestion.about == "check", FftQuestion.about_id == c.id, FftQuestion.answered_at.is_(None)).limit(1)):
            raise rules.RuleError("bad", "A question is open about it: propose instead.")
        for issue in rules.check_issues(db, c):  # (never an open fix's last check: that's a gap, a fix with none)
            other = db.scalar(select(FftCheck.id).join(FftCheckIssue, FftCheckIssue.check_id == FftCheck.id)
                              .where(FftCheckIssue.issue_id == issue.id, FftCheck.retired.is_(False), FftCheck.id != c.id).limit(1))
            if issue.state != "closed" and other is None:
                raise rules.RuleError("bad", f"It's I{issue.id}'s only check: propose instead.")
        rules.retire(db, actor, c, why)
    elif kind == "withdraw":
        q = db.get(FftQuestion, n) if letter == "q" else None
        if q is None or q.answered_at is not None or q.about != "document":  # (a mockup's question: withdrawing it moves nothing else)
            raise rules.RuleError("bad", "Only an open question about a mockup: propose any other.")
        rules.withdraw(db, actor, q, why)
    elif kind == "join":
        issue = db.get(FftIssue, n) if letter == "i" else None
        target_letter, target_n = _thing(into)
        target = db.get(FftIssue, target_n) if target_letter == "i" else None
        if issue is None or target is None or issue.state != "to_fix" or target.state == "closed" or issue.id <= target.id:
            raise rules.RuleError("bad", "An issue still to fix joins an older open one.")
        if (db.scalar(select(FftCheckIssue.check_id).where(FftCheckIssue.issue_id == issue.id).limit(1)) is not None
                or db.scalar(select(FftTryIssue.try_id).where(FftTryIssue.issue_id == issue.id).limit(1)) is not None):
            raise rules.RuleError("bad", "It has a check or a try of its own: propose instead (Undo couldn't put that back exactly).")
        if issue.pr or db.scalar(select(FftPull.id).where(FftPull.branch.startswith(f"i{issue.id}-")).limit(1)) is not None:
            raise rules.RuleError("bad", "Its fix has a pull request: propose instead (joined, its fix would reach no one).")
        undo = {"state": issue.state, "notes": [x.id for x in db.scalars(select(FftNote).where(FftNote.issue_id == issue.id))],
                "links": [x.note_id for x in db.scalars(select(FftNoteIssue).where(FftNoteIssue.issue_id == issue.id))],
                "had": [x.note_id for x in db.scalars(select(FftNoteIssue).where(FftNoteIssue.issue_id == target.id))],
                "made_player": bool(issue.from_player and not target.from_player)}  # (only what this join flipped, as rules.join_issue keeps it)
        rules.close(db, actor, issue, "same", f"Same as I{target.id}", same_as=target)
    else:
        st = db.get(FftStep, n) if letter == "s" else None
        if st is None or st.done_at is not None or st.whose != "claude":
            raise rules.RuleError("bad", "No open step of Claude's by that mark: Brett ticks his own.")
        rules.tick_step(db, actor, st, True)
    return rules._event(db, actor, "tidy_change", "review", run.id, act=kind, ref=ref.lower(), into=into.lower(), why=why.strip()[:300], undo=undo)


def propose(db: Session, actor: str, run: FftReviewRun, kind: str, ref: str, why: str, section: str = "") -> FftEvent:
    """What only Brett may do, for his one list in For you."""
    _running(run)
    if kind not in PROPOSALS:
        raise rules.RuleError("bad", "close or move.")
    letter, n = _thing(ref)
    if kind == "close":
        issue = db.get(FftIssue, n) if letter == "i" else None
        if issue is None or issue.state != "ready":
            raise rules.RuleError("bad", "Close proposes an issue whose fix is live, Brett's to try.")
        if issue.confirm_by:
            raise rules.RuleError("bad", "A player is still to confirm it (R5): leave it to them.")
        saw = issue.state
    else:
        it = db.get(FftItem, n) if letter == "r" else None
        if it is None or it.standing or it.section not in rules.ROADMAP_SECTIONS or section not in rules.ROADMAP_SECTIONS or section == it.section:
            raise rules.RuleError("bad", "Move proposes an open Roadmap item and another section.")
        saw = it.section
    if not why.strip():
        raise rules.RuleError("bad", "Say why.")
    if any(p["act"] == kind and p["ref"] == ref.lower() for p in proposals(db)):
        raise rules.RuleError("stale", "It's proposed already.")
    let_go_ids = {e.data.get("of") for e in db.scalars(select(FftEvent).where(FftEvent.kind == "tidy_proposal_let_go"))
                  if not (e.data or {}).get("moved_on")}
    if any((e.data or {}).get("act") == kind and e.data.get("ref") == ref.lower() and e.data.get("saw") == saw
           for e in db.scalars(select(FftEvent).where(FftEvent.kind == "tidy_proposal", FftEvent.id.in_(let_go_ids or {0})))):
        raise rules.RuleError("stale", "Brett said Not now to it, and it hasn't changed since.")
    return rules._event(db, actor, "tidy_proposal", "review", run.id, act=kind, ref=ref.lower(), why=why.strip()[:300], section=section, saw=saw)


def _settled_ids(db: Session, kind: str) -> set[int]:
    return {e.data.get("of") for e in db.scalars(select(FftEvent).where(FftEvent.kind == kind))}


def changes(db: Session, run: FftReviewRun) -> list[dict]:
    """A run's changes, each with whether it's been undone."""
    undone = _settled_ids(db, "tidy_undone")
    return [{"id": e.id, **e.data, "said": SAID[e.data["act"]], "undone": e.id in undone}
            for e in db.scalars(select(FftEvent).where(FftEvent.kind == "tidy_change", FftEvent.thing_id == run.id).order_by(FftEvent.id))]


def proposals(db: Session, run: FftReviewRun | None = None) -> list[dict]:
    """Proposals not done or let go yet: a run's, or every run's (For you)."""
    settled = _settled_ids(db, "tidy_proposal_done") | _settled_ids(db, "tidy_proposal_let_go")
    q = select(FftEvent).where(FftEvent.kind == "tidy_proposal")
    if run is not None:
        q = q.where(FftEvent.thing_id == run.id)
    return [{"id": e.id, **e.data, "said": SAID[e.data["act"]], "run": e.thing_id}
            for e in db.scalars(q.order_by(FftEvent.id)) if e.id not in settled]


def undo(db: Session, actor: str, ev: FftEvent) -> None:
    """Put one change back as it was, only while it's still as the change left it (else it says what moved on)."""
    if ev.kind != "tidy_change":
        raise rules.RuleError("bad", "That isn't a Tidy up change.")
    if ev.id in _settled_ids(db, "tidy_undone"):
        raise rules.RuleError("stale", "It's been undone already.")
    d, (_, n) = ev.data, _thing(ev.data["ref"])
    moved = rules.RuleError("stale", f"{d['ref'].upper()} has moved on since: Undo would undo more than Tidy up did.")

    def later(thing: str, thing_id: int, step: int | None = None) -> bool:  # (anything done to it after Tidy up's change)
        evs = db.scalars(select(FftEvent).where(FftEvent.thing == thing, FftEvent.thing_id == thing_id, FftEvent.id > ev.id))
        return any(step is None or (e.data or {}).get("step") == step for e in evs)

    if d["act"] == "retire":
        c = db.get(FftCheck, n)
        if c is None or not c.retired or later("check", n):
            raise moved
        rules.restore(db, actor, c, "Undone from Tidy up")
    elif d["act"] == "withdraw":
        q = db.get(FftQuestion, n)
        if q is None or q.answered_at is None or not (q.answer_text or "").startswith("Withdrawn:") or later("question", n):
            raise moved
        q.answer_text, q.answered_at, q.answered_by = "", None, None
        rules._event(db, actor, "question_reopened", "question", q.id, by="tidy_undone")  # (its history and Handoffs see it open again)
    elif d["act"] == "join":
        issue = db.get(FftIssue, n)
        _, into = _thing(d.get("into") or "")
        target = db.get(FftIssue, into)
        u = d.get("undo", {})
        had = set(u.get("had") or [])
        if (issue is None or target is None or issue.state != "closed" or issue.same_as_id != target.id or target.state == "closed"
                or later("issue", n)):
            raise moved
        notes = list(db.scalars(select(FftNote).where(FftNote.id.in_(u.get("notes") or [0]))))
        if any(x.issue_id != target.id for x in notes) or any(
                nid not in had and db.get(FftNoteIssue, (nid, target.id)) is None and db.get(FftNote, nid).issue_id != target.id
                for nid in u.get("links") or []):  # (its notes went on elsewhere since: they'd come back to nothing)
            raise moved
        for note in notes:
            note.issue_id = issue.id
        for nid in u.get("links") or []:
            link = db.get(FftNoteIssue, (nid, target.id))
            if link is not None and nid not in had:  # (only the links the join made)
                db.delete(link)
            if db.get(FftNoteIssue, (nid, issue.id)) is None:
                db.add(FftNoteIssue(note_id=nid, issue_id=issue.id))
        db.flush()
        if u.get("made_player") and db.scalar(select(FftNote.id).where(FftNote.issue_id == target.id, FftNote.role != "admin").limit(1)) is None:
            target.from_player = False  # (only what the join flipped, and only while no player's note is left on it)
        issue.same_as_id, issue.close_reason, issue.close_words = None, "", ""
        rules._set_issue(db, actor, issue, u.get("state") or "to_fix", "issue_tidy_undone")
    else:
        st = db.get(FftStep, n)
        if st is None or st.done_at is None or later("item", st.item_id, step=st.id):
            raise moved
        rules.tick_step(db, actor, st, False)
    rules._event(db, actor, "tidy_undone", "review", ev.thing_id, of=ev.id)


def undo_all(db: Session, actor: str, run: FftReviewRun) -> tuple[int, list[str]]:
    """Every change of a run put back, last first (a later change may rest on an earlier one); what moved on since
    stays, named."""
    n, kept = 0, []
    for c in reversed(changes(db, run)):
        if not c["undone"]:
            try:
                undo(db, actor, db.get(FftEvent, c["id"]))
                n += 1
            except rules.RuleError as e:
                kept.append(str(e))
    return n, kept


def do(db: Session, actor: str, ids: list[int]) -> tuple[int, int]:
    """Brett's Do these: each ticked proposal carried out (an issue closed as working, an item moved), only while it's
    as the proposal saw it; one that moved on since leaves the list undone. (done, moved on)"""
    open_ = {p["id"]: p for p in proposals(db)}
    n = stale = 0
    for i in ids:
        p = open_.get(i)
        if p is None:
            continue
        _, num = _thing(p["ref"])
        if p["act"] == "close":
            issue = db.get(FftIssue, num)
            ok = issue is not None and issue.state == p.get("saw") and not issue.confirm_by
            if ok:
                rules.close(db, actor, issue, "works", "Works now")  # (its senders read these words; the why stays on the proposal)
        else:
            it = db.get(FftItem, num)
            ok = it is not None and not it.standing and it.section == p.get("saw")
            if ok:
                rules.move_item(db, actor, it, p["section"])
        if ok:
            rules._event(db, actor, "tidy_proposal_done", "review", p["run"], of=i)
            n += 1
        else:
            rules._event(db, actor, "tidy_proposal_let_go", "review", p["run"], of=i, moved_on=True)
            stale += 1
    return n, stale


def let_go(db: Session, actor: str, ids: list[int]) -> int:
    """Not now: the proposals leave For you, nothing changed."""
    open_ = {p["id"]: p for p in proposals(db)}
    for i in ids:
        if i in open_:
            rules._event(db, actor, "tidy_proposal_let_go", "review", open_[i]["run"], of=i)  # (only those shown: one that came since stays)
    return len(set(ids) & open_.keys())
