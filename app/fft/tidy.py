"""Tidy up (Roadmap item 53; Brett's picks A, A, A on docs/mockups/tidy-up/, Nov 30): the nightly review that goes
through what's still open and tidies what's done, replaced or forgotten.

What it changes itself, each through `change` so it's kept with exactly what puts it back (an event, `tidy_change`,
on the run): a check something newer replaced is retired, a question of Claude's decided elsewhere withdrawn, an issue
about the same thing as an older one joined into it (only one with no check of its own, so Undo restores it exactly),
a Roadmap step a merged pull request did ticked. Each says why. `undo` puts one back; nothing is ever deleted.

What it only proposes (`propose`, a `tidy_proposal` event): closing an issue as working (only a person confirms a
fix) and moving a Roadmap item. Those wait as one ticked list in For you, done together with one press (`do`) or
let go (`let_go`)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fft import rules
from app.fft.models import FftCheck, FftCheckIssue, FftEvent, FftIssue, FftItem, FftNote, FftNoteIssue, FftQuestion, FftReviewRun, FftStep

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
    undo: dict = {}
    if kind == "retire":
        c = db.get(FftCheck, n) if letter == "c" else None
        if c is None or c.retired:
            raise rules.RuleError("bad", "No open check by that mark.")
        rules.retire(db, actor, c, why)
    elif kind == "withdraw":
        q = db.get(FftQuestion, n) if letter == "q" else None
        if q is None or q.answered_at is not None:  # (every question is Claude's to Brett)
            raise rules.RuleError("bad", "No open question by that mark.")
        issue = db.get(FftIssue, q.about_id) if q.about == "issue" and q.about_id else None
        undo = {"issue": issue.id, "state": issue.state} if issue is not None else {}
        rules.withdraw(db, actor, q, why)
    elif kind == "join":
        issue = db.get(FftIssue, n) if letter == "i" else None
        target_letter, target_n = _thing(into)
        target = db.get(FftIssue, target_n) if target_letter == "i" else None
        if issue is None or target is None or issue.state == "closed" or target.state == "closed" or issue.id == target.id:
            raise rules.RuleError("bad", "Two open issues: the newer joins the older.")
        if db.scalar(select(FftCheckIssue.check_id).where(FftCheckIssue.issue_id == issue.id).limit(1)) is not None:
            raise rules.RuleError("bad", "It has a check of its own: propose it instead (Undo couldn't put that back exactly).")
        undo = {"state": issue.state, "notes": [x.id for x in db.scalars(select(FftNote).where(FftNote.issue_id == issue.id))],
                "links": [x.note_id for x in db.scalars(select(FftNoteIssue).where(FftNoteIssue.issue_id == issue.id))],
                "from_player": target.from_player}
        rules.close(db, actor, issue, "same", why, same_as=target)
    else:
        st = db.get(FftStep, n) if letter == "s" else None
        if st is None or st.done_at is not None:
            raise rules.RuleError("bad", "No open step by that mark.")
        rules.tick_step(db, actor, st, True)
    return rules._event(db, actor, "tidy_change", "review", run.id, act=kind, ref=ref.lower(), into=into.lower(), why=why.strip()[:300], undo=undo)


def propose(db: Session, actor: str, run: FftReviewRun, kind: str, ref: str, why: str, section: str = "") -> FftEvent:
    """What only Brett may do, for his one list in For you."""
    _running(run)
    if kind not in PROPOSALS:
        raise rules.RuleError("bad", "close or move.")
    letter, n = _thing(ref)
    if kind == "close" and (letter != "i" or db.get(FftIssue, n) is None):
        raise rules.RuleError("bad", "Close proposes an issue.")
    if kind == "move" and (letter != "r" or db.get(FftItem, n) is None or section not in rules.ROADMAP_SECTIONS):
        raise rules.RuleError("bad", "Move proposes a Roadmap item and its section.")
    if not why.strip():
        raise rules.RuleError("bad", "Say why.")
    return rules._event(db, actor, "tidy_proposal", "review", run.id, act=kind, ref=ref.lower(), why=why.strip()[:300], section=section)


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
    """Put one change back as it was."""
    if ev.kind != "tidy_change":
        raise rules.RuleError("bad", "That isn't a Tidy up change.")
    if ev.id in _settled_ids(db, "tidy_undone"):
        raise rules.RuleError("stale", "It's been undone already.")
    d, (_, n) = ev.data, _thing(ev.data["ref"])
    if d["act"] == "retire":
        c = db.get(FftCheck, n)
        if c is not None and c.retired:
            rules.restore(db, actor, c, "Undone from Tidy up")
    elif d["act"] == "withdraw":
        q = db.get(FftQuestion, n)
        if q is not None:
            q.answer_text, q.answered_at, q.answered_by = "", None, None
        issue = db.get(FftIssue, d["undo"]["issue"]) if d.get("undo", {}).get("issue") else None
        if issue is not None and issue.state != d["undo"]["state"]:
            rules._set_issue(db, actor, issue, d["undo"]["state"], "issue_tidy_undone")
    elif d["act"] == "join":
        issue = db.get(FftIssue, n)
        if issue is not None and issue.state == "closed":
            u = d.get("undo", {})
            for note in db.scalars(select(FftNote).where(FftNote.id.in_(u.get("notes") or [0]))):
                note.issue_id = issue.id
            target = db.get(FftIssue, issue.same_as_id) if issue.same_as_id else None
            for nid in u.get("links") or []:
                if target is not None:
                    link = db.get(FftNoteIssue, (nid, target.id))
                    if link is not None:
                        db.delete(link)
                if db.get(FftNoteIssue, (nid, issue.id)) is None:
                    db.add(FftNoteIssue(note_id=nid, issue_id=issue.id))
            if target is not None:
                target.from_player = bool(u.get("from_player"))
            issue.same_as_id, issue.close_reason, issue.close_words = None, "", ""
            rules._set_issue(db, actor, issue, u.get("state") or "to_fix", "issue_tidy_undone")
    else:
        st = db.get(FftStep, n)
        if st is not None and st.done_at is not None:
            rules.tick_step(db, actor, st, False)
    rules._event(db, actor, "tidy_undone", "review", ev.thing_id, of=ev.id)


def undo_all(db: Session, actor: str, run: FftReviewRun) -> int:
    n = 0
    for c in reversed(changes(db, run)):  # (last first: a later change may rest on an earlier one)
        if not c["undone"]:
            undo(db, actor, db.get(FftEvent, c["id"]))
            n += 1
    return n


def do(db: Session, actor: str, ids: list[int]) -> int:
    """Brett's Do these: each ticked proposal carried out (an issue closed as working, an item moved)."""
    open_ = {p["id"]: p for p in proposals(db)}
    n = 0
    for i in ids:
        p = open_.get(i)
        if p is None:
            continue
        letter, num = _thing(p["ref"])
        if p["act"] == "close":
            issue = db.get(FftIssue, num)
            if issue is not None and issue.state != "closed":
                rules.close(db, actor, issue, "works", "Closed from Tidy up's proposal: " + p["why"])
        else:
            it = db.get(FftItem, num)
            if it is not None and it.section in rules.ROADMAP_SECTIONS and it.section != p["section"]:
                rules.move_item(db, actor, it, p["section"])
        rules._event(db, actor, "tidy_proposal_done", "review", p["run"], of=i)
        n += 1
    return n


def let_go(db: Session, actor: str, ids: list[int]) -> int:
    """Not now: the proposals leave For you, nothing changed."""
    open_ = {p["id"] for p in proposals(db)}
    for i in ids:
        if i in open_:
            rules._event(db, actor, "tidy_proposal_let_go", "review", 0, of=i)
    return len(set(ids) & open_)
