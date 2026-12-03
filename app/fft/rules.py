"""Every change to Found, Fixed, Tried goes through here (the v2 brief's rules R1–R18 and trust T1–T8,
docs/mockups/feedback-and-testing/index.html): each function checks its rule, changes the rows, and writes the event in
the same transaction (`_event`). Nothing else sets a state. Callers commit; a refused change raises `RuleError`.

Words: an actor is "user:<id>", "claude", "mini" (the Mac Mini's runs) or "askdnd" (askdnd by itself)."""

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import event, func, or_, select
from sqlalchemy.orm import Session

from app.fft import host, taxonomy
from app.fft.models import (
    FftAddition,
    FftArea,
    FftChat,
    FftCheck,
    FftCheckIssue,
    FftCheckVersion,
    FftCheckWait,
    FftDocComment,
    FftDocVersion,
    FftEvent,
    FftIdea,
    FftIssue,
    FftItem,
    FftLine,
    FftListener,
    FftLocalTry,
    FftNote,
    FftNoteIssue,
    FftPull,
    FftQuestion,
    FftReview,
    FftReviewRun,
    FftRound,
    FftScope,
    FftSentDoc,
    FftSentFile,
    FftStep,
    FftTry,
    FftTryIssue,
    FftUsageReading,
)

KINDS = ("problem", "idea", "question")
ROLES = ("admin", "dm", "player", "member")
ISSUE_STATES = ("to_fix", "fixing", "asks", "merge_ok", "ready", "closed")
CLOSE_REASONS = ("works", "wont", "same", "cant_repro", "withdrawn")
DEVICES = ("laptop", "iphone", "ipad", "mac_mini")
WHERE = ("live", "staging", "local")
CANT = ("later", "blocked", "wrong")
# Whose turn each issue state is (the pill, brief §4): brett, claude, player (a player confirms), closed
ISSUE_TURN = {"to_fix": "claude", "fixing": "claude", "asks": "brett", "merge_ok": "brett", "ready": "brett", "closed": "closed"}
CONFIRM_DAYS = 3  # a player's fix is theirs to confirm, then Brett's (R5)
UNDO = timedelta(minutes=1)  # approving, and a pass's notices, wait this long (R5, Undo)
ROUND_IDLE = timedelta(hours=12)  # an open round ends itself (R11)
LOCK = timedelta(minutes=20)  # a claim lapses unless renewed: every call Claude makes to askdnd renews it (item 39, 3 of 4; `heartbeat`)


class RuleError(ValueError):
    """A change a rule refuses: `code` for the caller (409 for a stale page, 400 otherwise), `words` for a person."""

    def __init__(self, code: str, words: str):
        super().__init__(words)
        self.code, self.words = code, words


def now() -> datetime:
    return datetime.now(UTC)


def _event(db: Session, actor: str, kind: str, thing: str, thing_id: int, area_id: int | None = None, **data) -> FftEvent:
    ev = FftEvent(actor=actor, kind=kind, thing=thing, thing_id=thing_id, area_id=area_id, data=data)
    db.add(ev)
    return ev


def _expect(row, attr: str, seen: str | None) -> None:
    """R14: a change made from a page that's out of date is refused with what changed, never applied over it."""
    if seen is not None and getattr(row, attr) != seen:
        raise RuleError("stale", f"It changed while you were looking: it's {getattr(row, attr)} now, not {seen}.")


def _clean_context(ctx: dict) -> dict:
    """T2: no email and no full name, ever, in what's kept about a note's page (who was signed in or viewing as), at any
    depth."""
    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if "email" not in k and k != "signed_in_as" and not (isinstance(x, str) and "@" in x)}
        if isinstance(v, list):
            return [clean(x) for x in v if not (isinstance(x, str) and "@" in x)]
        return v
    out = clean(ctx or {})
    if isinstance(out.get("viewing_as"), str):
        out["viewing_as"] = out["viewing_as"].split(" ")[0]  # (a first name only)
    return out


# ------------------------------------------------------------------ notes (R1, R2)


def send_note(db: Session, *, user_id: int | None, first_name: str, role: str, kind: str, text: str, url: str = "",
              page: str = "", context: dict | None = None, html: str = "", staging: bool = False,
              try_id: int | None = None) -> FftNote:
    """R1: a player's note waits for an admin; an admin's is filed at once (a problem as an issue, an idea on the
    ideas list, a question for Claude to answer). A note relayed from staging always waits (T6): the relay names its
    sender but can't prove it."""
    if kind not in KINDS:
        raise RuleError("bad", "Say what it is: a problem, an idea or a question.")
    if not (text or "").strip():
        raise RuleError("bad", "Write what it's about.")
    if role not in ROLES:
        role = "member"
    first_name = "" if "@" in (first_name or "") else (first_name or "").split(" ")[0]
    note = FftNote(user_id=user_id, first_name=(first_name or "Someone")[:60], role=role, kind=kind,
                   text=text.strip(), url=url[:1000], page=page[:120], context=_clean_context(context or {}),
                   html=html or "", staging=staging, try_id=try_id)
    db.add(note)
    db.flush()
    _event(db, f"user:{user_id}" if user_id else "askdnd", "note_sent", "note", note.id, note_kind=kind, role=role, staging=staging)
    if host.moved():  # (the Workshop is in Workshop Vibes: askdnd keeps it as the outbox, and it waits for an admin there; step 7)
        from app.fft import wv

        wv.hold(db, note)
    elif role == "admin" and not staging:
        _file_own(db, note, f"user:{user_id}")
    return note


def _file_own(db: Session, note: FftNote, actor: str) -> None:
    if note.kind == "problem":
        file_issue(db, actor, note)
    elif note.kind == "idea":
        file_idea(db, actor, note)
    else:
        note.state, note.filed_as = "filed", "question"
        _event(db, actor, "note_filed", "note", note.id, as_="question")


def _first_words(text: str, n: int = 90) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…"


def file_issue(db: Session, actor: str, note: FftNote, title: str = "", kind: str = "") -> FftIssue:
    """A note becomes a new issue (Claude's: to fix): a fix, or an improvement (by default as its sender called it)."""
    _waiting_or_own(note)
    kind = kind or ("improvement" if note.kind == "idea" else "fix")
    if kind not in ISSUE_KINDS:
        raise RuleError("bad", "A fix or an improvement.")
    issue = FftIssue(title=(title or _first_words(note.text))[:120], from_player=note.role != "admin", source="note", **({"kind": kind} if kind != "fix" else {}))
    db.add(issue)
    db.flush()
    note.state, note.filed_as, note.issue_id = "filed", "issue", issue.id
    _approve_lines(db, note)
    _event(db, actor, "issue_new", "issue", issue.id, from_note=note.id)
    _event(db, actor, "note_filed", "note", note.id, as_="issue", issue=issue.id)
    return issue


def on_issue(issue_id: int):
    """The notes on an issue: filed as it, or the evidence of a part it was split into (issue 22). Every reader of an
    issue's notes asks this, never `FftNote.issue_id` alone."""
    return or_(FftNote.issue_id == issue_id, FftNote.id.in_(select(FftNoteIssue.note_id).where(FftNoteIssue.issue_id == issue_id)))


def issues_of_note(db: Session, note: FftNote) -> list[int]:
    """Every issue a note is on, the one it was filed as first, then its split parts in order."""
    if not note.issue_id:
        return []
    return [note.issue_id] + list(db.scalars(select(FftNoteIssue.issue_id).where(FftNoteIssue.note_id == note.id).order_by(FftNoteIssue.issue_id)))


def split_issue(db: Session, actor: str, issue: FftIssue, parts: list[tuple[str, str]], title: str = "", feature: str = "") -> list[FftIssue]:
    """Split… (issue 22, Brett's pick 2A, Nov 21): an open issue with several problems in it becomes several issues. This
    one keeps the first (its title and Feature may change with it); each other part is a new issue (a title, a Feature:
    this one's if none), of the same kind, with every note of this one as its evidence, so their senders hear how each
    turns out. Claude splits the same way when it sorts a note (`/api/fft/issues`, `feedback.py issue <id> split`)."""
    if issue.state == "closed":
        raise RuleError("stale", "It's closed: reopen it first.")
    parts = [(t.strip(), f.strip()) for t, f in parts if t.strip()]
    if not parts:
        raise RuleError("bad", "Give each part a title.")
    if title.strip() and title.strip() != issue.title:
        retitle(db, actor, issue, title)
    if feature and feature != issue.feature:
        set_feature(db, actor, issue, feature)
    notes = list(db.scalars(select(FftNote.id).where(on_issue(issue.id))))
    made = []
    for t, f in parts:
        new = new_issue(db, actor, t, feature=f or issue.feature, kind=issue.kind, source=source_of(issue, bool(notes)))  # (its parts came from where it did)
        new.from_player = issue.from_player
        for nid in notes:
            db.add(FftNoteIssue(note_id=nid, issue_id=new.id))
        _event(db, actor, "issue_split_from", "issue", new.id, area_id=new.area_id, issue=issue.id)
        made.append(new)
    db.flush()
    _event(db, actor, "issue_split", "issue", issue.id, area_id=issue.area_id, into=[m.id for m in made])
    return made


def join_issue(db: Session, actor: str, note: FftNote, issue: FftIssue) -> FftIssue:
    """R2: "same as": the note joins an issue already filed; its sender hears that issue's outcome, never another
    reporter's words or the issue's title. Unjoin from the issue's history."""
    _waiting_or_own(note)
    if issue.state == "closed" and issue.close_reason == "same" and issue.same_as_id:
        issue = db.get(FftIssue, issue.same_as_id)
    note.state, note.filed_as, note.issue_id = "filed", "issue", issue.id
    made_player = held = False
    if note.role != "admin":  # (R17 retired, Nov 19: approving a player's note is the OK for its fix; nothing is held)
        made_player, issue.from_player = not issue.from_player, True
    _approve_lines(db, note)
    _event(db, actor, "note_joined", "note", note.id, issue=issue.id, area_id=issue.area_id,
           **({"made_player": True} if made_player else {}), **({"held": True} if held else {}))  # (what Undo puts back)
    return issue


def unjoin(db: Session, actor: str, note: FftNote) -> FftIssue:
    """A note joined by mistake leaves its issue and becomes an issue of its own."""
    if note.filed_as != "issue" or note.issue_id is None:
        raise RuleError("bad", "It isn't joined to an issue.")
    was = db.get(FftIssue, note.issue_id)
    issue = new_issue(db, actor, _first_words(note.text)[:120], feature=was.feature if was else "", source="note")  # (its own issue_new, and
    issue.from_player = note.role != "admin"                                                      # the Feature it came from)
    note.issue_id = issue.id
    _event(db, actor, "note_unjoined", "note", note.id, was=was.id if was else None, issue=issue.id)
    return issue


def file_idea(db: Session, actor: str, note: FftNote, idea: FftIdea | None = None) -> FftIdea:
    _waiting_or_own(note)
    if idea is None:
        idea = FftIdea(title=_first_words(note.text)[:120])
        db.add(idea)
        db.flush()
    note.state, note.filed_as, note.idea_id = "filed", "idea", idea.id
    _approve_lines(db, note)
    _event(db, actor, "note_filed", "note", note.id, as_="idea", idea=idea.id)
    return idea


def answer_note(db: Session, actor: str, note: FftNote, words: str, user_id: int | None = None) -> FftLine:
    """A question someone sent, answered (its sender reads the answer)."""
    if not words.strip():
        raise RuleError("bad", "Write the answer.")
    if note.state == "waiting":
        _approve_lines(db, note)
    note.state, note.filed_as = "filed", "answered"
    line = add_line(db, actor, words, note=note, to="sender", user_id=user_id)
    _event(db, actor, "note_filed", "note", note.id, as_="answered")
    return line


def decline(db: Session, actor: str, note: FftNote, words: str = "") -> None:
    if note.state != "waiting":
        raise RuleError("stale", "It's already been decided.")
    note.state = "declined"
    if words.strip():
        add_line(db, actor, words, note=note, to="sender")
    _event(db, actor, "note_declined", "note", note.id)


def undo_decision(db: Session, actor: str, note: FftNote) -> None:
    """Undo an approve or decline within a minute, while nothing else has happened to what it made."""
    last = db.scalar(select(FftEvent).where(FftEvent.thing == "note", FftEvent.thing_id == note.id,
                                            FftEvent.kind.in_(("note_filed", "note_joined", "note_declined"))).order_by(FftEvent.id.desc()))
    if last is None or now() - (last.at or now()) > UNDO:
        raise RuleError("late", "It's too late to undo that; change it from its page.")
    if note.filed_as == "issue" and note.issue_id:
        issue = db.get(FftIssue, note.issue_id)
        others = list(db.scalars(select(FftNote).where(FftNote.issue_id == issue.id, FftNote.id != note.id)))
        if last.kind == "note_filed":  # (an issue this note made: gone if nothing else came to it)
            later = db.scalar(select(func.count()).select_from(FftEvent).where(FftEvent.thing == "issue", FftEvent.thing_id == issue.id,
                                                                               FftEvent.kind != "issue_new"))
            if not others and not later:
                db.delete(issue)
        else:  # (joined to an issue that was there before: it stays, as it was before the join; the review of PR #417)
            said = last.data or {}
            if said.get("made_player"):
                issue.from_player = False
            if said.get("held") and issue.state == "merge_ok":
                _set_issue(db, actor, issue, "fixing", "issue_unmarked", undone=note.id)
    if note.filed_as == "idea" and note.idea_id and (idea := db.get(FftIdea, note.idea_id)):
        others = db.scalar(select(func.count()).select_from(FftNote).where(FftNote.idea_id == idea.id, FftNote.id != note.id))
        if not others:  # (a Roadmap idea this note made: gone with it, while nothing was added to it since)
            it = db.get(FftItem, idea.item_id) if idea.item_id else None
            if it is not None and latest_scope(db, it) is None and not db.scalar(select(func.count()).select_from(FftStep).where(FftStep.item_id == it.id)) \
                    and db.scalar(select(func.count()).select_from(FftAddition).where(FftAddition.item_id == it.id)) <= 1:
                note.idea_id = None
                db.flush()
                db.delete(idea)
                db.delete(it)
    note.state, note.filed_as, note.issue_id, note.idea_id = "waiting", "", None, None
    _event(db, actor, "note_undone", "note", note.id)


def _waiting_or_own(note: FftNote) -> None:
    """Only a note still waiting can be decided (an admin's is decided as it's sent)."""
    if note.state != "waiting":
        raise RuleError("stale", "It's already been decided.")


def add_line(db: Session, actor: str, text: str, *, note: FftNote | None = None, issue: FftIssue | None = None,
             to: str = "", who: str | None = None, user_id: int | None = None, approved: bool = True) -> FftLine:
    """A line of conversation. A player's own line (who="sender", not an admin) waits for approval (T1)."""
    if not (text or "").strip():
        raise RuleError("bad", "Write something first.")
    who = who or ("claude" if actor == "claude" else "admin" if actor.startswith("user:") else "askdnd")
    line = FftLine(note_id=note.id if note else None, issue_id=issue.id if issue else None, who=who, user_id=user_id,
                   to=to, text=text.strip(), approved=approved)
    db.add(line)
    db.flush()
    _event(db, actor, "line_added", "note" if note else "issue", (note or issue).id, line=line.id, to=to, approved=approved)
    if note is not None and who == "sender" and host.moved():  # (its sender's own words go on to Workshop Vibes: step 7)
        from app.fft import wv

        wv.hold_line(db, line)
    return line


def _approve_lines(db: Session, note: FftNote) -> None:
    """The sender's own lines, approved with their note; Claude's question back waits for Brett's Send (send_ask), never
    approved with it (the review of Nov 27: an approve after an Undo had sent it)."""
    for line in db.scalars(select(FftLine).where(FftLine.note_id == note.id, FftLine.approved.is_(False), FftLine.who == "sender")):
        line.approved = True


def ask_back(db: Session, actor: str, note: FftNote, text: str) -> FftLine:
    """Ask back (R10's slice 5, Brett's pick on its scope, Nov 27): one question Claude writes for a vague note's sender.
    It waits for Brett's Send in For you (a player only hears from askdnd through him); their answer comes back onto
    the note as their own line, approved first as every player's line is (T1)."""
    if note.state != "filed":
        raise RuleError("bad", "Only a note that's been filed: approve it first.")
    if not note.user_id:
        raise RuleError("bad", "This note has no sender to ask.")
    if db.scalar(select(FftLine.id).where(FftLine.note_id == note.id, FftLine.who == "claude", FftLine.to == "sender", FftLine.approved.is_(False))):
        raise RuleError("bad", "A question to its sender already waits for Brett's Send.")
    line = add_line(db, actor, text, note=note, to="sender", who="claude", approved=False)
    _event(db, actor, "ask_back", "note", note.id, line=line.id)
    return line


def send_ask(db: Session, actor: str, line: FftLine, send: bool) -> None:
    """Brett's Send on Claude's question to a note's sender (it reaches them), or Don't send (it stays in the note's
    conversation as Claude's, never seen by them)."""
    if line.who != "claude" or line.to != "sender" or line.approved:
        raise RuleError("bad", "Not a question waiting for your Send.")
    if send:
        line.approved = True
    else:
        line.to, line.approved = "", True  # (kept: a line is never deleted, R6; to no one, so its sender never reads it)
    _event(db, actor, "ask_sent" if send else "ask_dropped", "note", line.note_id or 0, line=line.id)


def approve_line(db: Session, actor: str, line: FftLine) -> None:
    """A player's added words (or "still broken") approved: now Claude may read them."""
    if line.who != "sender":  # (Claude's question to a sender is sent with send_ask, never approved here: the review of #554)
        raise RuleError("bad", "Only a player's own words are approved.")
    line.approved = True
    _event(db, actor, "line_approved", "note", line.note_id or 0, line=line.id)


# ------------------------------------------------------------------ issues (R4, R8, R9, R13, R17)


def _set_issue(db: Session, actor: str, issue: FftIssue, to: str, kind: str, **data) -> None:
    was = issue.state
    issue.state = to
    _event(db, actor, kind, "issue", issue.id, area_id=issue.area_id, **{"from": was, "to": to}, **data)


ISSUE_KINDS = ("fix", "improvement")  # (Brett, Nov 20: a change to a Product Area is a fix, it's broken, or an improvement,
# make it better; an idea that needs discussion is the Roadmap's)


# Where an issue came from (R10's slice 5): its window and Feedback's Who found it say so, in these words
SOURCES = {"note": "A note", "check": "A check", "sentry": "Sentry", "speed": "The speed numbers", "live_test": "The nightly live test",
           "iphone": "The iPhone check", "review": "A review", "claude": "Claude"}
SOURCE_FROM = {"note": "from a note", "check": "from a check", "sentry": "from Sentry", "speed": "from the speed numbers",
               "live_test": "from the nightly live test", "iphone": "from the iPhone check", "review": "from a review", "claude": "Claude's"}


def source_of(issue: FftIssue, has_notes: bool = False) -> str:
    """Where an issue came from: its own source, or, made before it was kept, what it holds says (a person's note, a
    check's try, Sentry's and the speed numbers' own titles), else Claude."""
    if issue.source in SOURCES:
        return issue.source
    if issue.from_player or has_notes:
        return "note"
    if issue.origin_try_id:
        return "check"
    if issue.feature == "errors" and issue.title.startswith("Error:"):
        return "sentry"
    if issue.feature == "speed" and issue.title.startswith("Slow:"):
        return "speed"
    return "claude"


def new_issue(db: Session, actor: str, title: str, area_id: int | None = None, origin_try_id: int | None = None,
              feature: str = "", kind: str = "fix", source: str = "") -> FftIssue:
    if not title.strip():
        raise RuleError("bad", "Give it a title.")
    if kind not in ISSUE_KINDS:
        raise RuleError("bad", "A fix or an improvement.")
    if source and source not in SOURCES:
        raise RuleError("bad", "Where it came from: " + ", ".join(SOURCES) + ".")
    source = source or ("check" if origin_try_id else "claude")
    issue = FftIssue(title=title.strip()[:120], area_id=area_id, origin_try_id=origin_try_id, source=source, **({"kind": kind} if kind != "fix" else {}))
    db.add(issue)
    db.flush()
    _event(db, actor, "issue_new", "issue", issue.id, area_id=area_id, origin_try=origin_try_id)
    if feature:
        set_feature(db, actor, issue, feature)
    return issue


def set_kind(db: Session, actor: str, issue: FftIssue, kind: str) -> None:
    """A fix or an improvement (Nov 20), with its event."""
    if kind not in ISSUE_KINDS:
        raise RuleError("bad", "A fix or an improvement.")
    if issue.kind != kind:
        was, issue.kind = issue.kind, kind
        _event(db, actor, "issue_kind", "issue", issue.id, area_id=issue.area_id, was=was, became=kind)  # (never "to": that's a state)


def retitle(db: Session, actor: str, issue: FftIssue, title: str) -> None:
    """A new title, with its event (the page's Rename… and Claude's do=title alike; the review of PR #417)."""
    if not title.strip():
        raise RuleError("bad", "Give it a title.")
    issue.title = title.strip()[:120]
    _event(db, actor, "issue_title", "issue", issue.id, area_id=issue.area_id)


def set_feature(db: Session, actor: str, issue: FftIssue, key: str) -> None:
    """The Feature an issue is about (the Product Taxonomy; Brett, Nov 18). A fix goes into its Product Area's batch;
    one in a Roadmap build's batch stays there. Its checks with no batch yet follow it."""
    f = taxonomy.feature(key)
    if f is None:
        raise RuleError("bad", f"There's no Feature “{key}”: feedback.py features lists them.")
    was = issue.feature
    issue.feature = f.key
    area = db.get(FftArea, issue.area_id) if issue.area_id else None
    if area is None or area.key or area.archived:
        into = taxonomy.batch(db, f.area)
        if issue.area_id != into.id:
            move_issue(db, actor, issue, into.id)
    for c in db.scalars(select(FftCheck).join(FftCheckIssue, FftCheckIssue.check_id == FftCheck.id)
                        .where(FftCheckIssue.issue_id == issue.id, FftCheck.area_id.is_(None))):
        c.area_id = issue.area_id
    _event(db, actor, "issue_feature", "issue", issue.id, area_id=issue.area_id, was=was, feature=f.key)  # (never "to": that's a state)


def move_issue(db: Session, actor: str, issue: FftIssue, area_id: int | None) -> None:
    """R8: moved to another area; its checks are worked out again (check_state reads issues live). A check follows it
    when every issue the check tries is now in that area (The Work Pages, Nov 20: a plan's test round holds its
    issues' checks; check 33 stayed behind its issue 8); one trying issues in other plans too stays where it is."""
    was = issue.area_id
    issue.area_id = area_id
    db.flush()
    for c in db.scalars(select(FftCheck).join(FftCheckIssue, FftCheckIssue.check_id == FftCheck.id)
                        .where(FftCheckIssue.issue_id == issue.id, FftCheck.retired.is_(False))):
        theirs = set(db.scalars(select(FftIssue.area_id).join(FftCheckIssue, FftCheckIssue.issue_id == FftIssue.id).where(FftCheckIssue.check_id == c.id)))
        if c.area_id != area_id and c.area_id in (was, None) and theirs == {area_id}:
            c.area_id = area_id
            _event(db, actor, "check_moved", "check", c.id, area_id=area_id, was=was, issue=issue.id)
    _event(db, actor, "issue_moved", "issue", issue.id, area_id=area_id, was=was)


def start_fixing(db: Session, actor: str, issue: FftIssue) -> None:
    if issue.state != "to_fix":
        raise RuleError("stale", f"It's {issue.state}, not waiting to be fixed.")
    _set_issue(db, actor, issue, "fixing", "issue_fixing")


def fix_ready(db: Session, actor: str, issue: FftIssue, pr: str) -> None:
    """Claude's fix is in a pull request. (R17 retired, Brett's pick 5, Nov 19: approving a player's note is the OK
    for its fix, and its plan's lane decides the testing; nothing waits for a second OK.)"""
    if issue.state not in ("to_fix", "fixing"):
        raise RuleError("stale", f"It's {issue.state}.")
    if not pr.startswith("https://"):
        raise RuleError("bad", "The fix's pull request is an https:// link.")
    issue.pr = pr
    _event(db, actor, "issue_pr", "issue", issue.id, area_id=issue.area_id, pr=pr)


def ok_merge(db: Session, actor: str, issue: FftIssue) -> None:
    """Brett's OK on a player-prompted fix (R17, retired Nov 19: kept for an issue still held from before)."""
    if issue.state != "merge_ok":
        raise RuleError("stale", f"It's {issue.state}, not waiting for your OK.")
    _set_issue(db, actor, issue, "fixing", "issue_merge_okd")


def may_merge(db: Session, issue: FftIssue) -> tuple[bool, str]:
    """R11 and Deploys: may this issue's fix merge to askdnd.ai now? Not while deploys are paused; not while Brett's
    sitting is testing its area (a lighter round, Nov 19: a round holds only its own area, ▶ Try it nothing)."""
    if issue.state == "merge_ok":
        return False, "It waits for Brett's OK to merge (held from before R17 was retired)."
    if frozen(db):
        return False, "Deploys are paused: nothing merges until Brett chooses another (a fix for something broken at the table, with his OK)."
    if issue.area_id:
        held = in_open_round(db, db.get(FftArea, issue.area_id))
    else:  # (in no area: held only by a round over every area)
        r = holding_round(db)
        held = r is not None and r.area_id is None
    if held and not stops_round(db, issue):  # (only its own area: a lighter round, Brett's pick Nov 19)
        return False, "Brett's round is testing this area: it merges when the round ends (only an issue that stops his round may)."
    if issue.area_id and mini_owed(db.get(FftArea, issue.area_id)):  # (issue 199: the bridge and the extension)
        return False, "Claude's Mac Mini run is owed first (feedback.py mini --area <id> \"what it showed\")."
    return True, ""



# ------------------------------------------------------------------ lanes, incidents and the freeze (the work flow, slice 3)

LANES = ("ship", "look", "careful")  # (Brett's picks, Nov 19: how much of his testing a plan needs)
LANE_SAID = {"ship": "Ship", "look": "Look", "careful": "Careful", "": "No lane yet"}
INCIDENT_DAYS = 30
CLAUDE_AI_LOOKED = "fft_claude_ai_looked"  # (a ToolSetting: when Claude last looked at claude.ai; Handoffs, Roadmap item 45)
LISTENING_SINCE = "fft_listening_since"  # (a ToolSetting: when listening last began after a gap; issue 178: the look's
# clock counts from there, not across a night no one listened)
LISTENING_BREAK = timedelta(minutes=15)  # (a gap this long is a break: shorter ones, between turns of work, keep the clock,
# or each would push an overdue look out again: the review of #546)


def claude_ai_looked(db: Session) -> None:
    """Claude looked at claude.ai for Brett's comments and picks (its sync in or out): Handoffs' claude.ai row."""
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, CLAUDE_AI_LOOKED) or ToolSetting(key=CLAUDE_AI_LOOKED)
    row.value = now().isoformat()
    db.add(row)


def wake_claude(db: Session, actor: str, what: str, key: str = "") -> None:
    """A missed handoff's button (Roadmap item 45, Brett's pick CQ3): Wake Claude, or Bring in now for claude.ai. An event,
    which ends Claude's listener at once (its wait returns on anything new), kept with who pressed it."""
    _event(db, actor, "claude_woken", "tool", 0, what=what[:20], key=key[:40])


FREEZE = "fft_freeze"  # (a ToolSetting: who turned it on and when, or empty; Brett, Nov 19: a switch, kept by hand)


def lane_of(area: FftArea) -> str:
    """The lane its plan takes: Careful while an incident's 30 days run, whatever was picked."""
    if area.careful_until and area.careful_until > now():
        return "careful"
    return area.lane or ""


def set_lane(db: Session, actor: str, area: FftArea, lane: str, why: str = "", admin: bool = False) -> None:
    """A plan's lane: up by anyone (rules, Claude, Brett), saying why; down only on an admin's word; never below
    Careful while an incident's days run. Kept with who and why, and an event."""
    if lane not in LANES:
        raise RuleError("bad", "Ship, Look or Careful.")
    was = area.lane or ""
    if was and LANES.index(lane) < LANES.index(was) and not admin:
        raise RuleError("bad", f"It's {LANE_SAID[was]}: only an admin moves a plan down a lane.")
    if lane != "careful" and lane_of(area) == "careful" and area.careful_until and area.careful_until > now():
        raise RuleError("bad", f"An incident keeps it Careful until {area.careful_until:%b %-d}.")
    if lane == was:
        return
    area.lane, area.lane_by, area.lane_why = lane, actor[:80], why.strip()[:300]
    _event(db, actor, "area_lane", "area", area.id, area_id=area.id, **{"from": was, "to": lane, "why": area.lane_why})


def mini_owed(area: FftArea) -> bool:
    """Is Claude's Mac Mini run owed before this plan's pull request merges (issue 199)? Asked, and not run since."""
    return area.mini_wanted_at is not None and (area.mini_ran_at is None or area.mini_ran_at < area.mini_wanted_at)


def want_mini(db: Session, actor: str, area: FftArea, why: str) -> None:
    """A pull request touches a lane rule that asks for the Mac Mini run (the bridge, the extension): it's owed again,
    whatever ran before, so a later change is tried too."""
    area.mini_wanted_at, area.mini_why = now(), why.strip()[:300]
    _event(db, actor, "area_mini_wanted", "area", area.id, area_id=area.id, why=area.mini_why)


def mini_ran(db: Session, actor: str, area: FftArea, words: str) -> None:
    """Claude ran the Mac Mini's test seats on this plan's change (docs/live-test-plan.md's Part 1): what it showed."""
    if area.mini_wanted_at is None:
        raise RuleError("bad", "No Mac Mini run is owed on this plan.")
    if not words.strip():
        raise RuleError("bad", "Say what the run showed.")
    area.mini_ran_at = now()
    _event(db, actor, "area_mini_ran", "area", area.id, area_id=area.id, words=words.strip()[:300])


def incident(db: Session, actor: str, area: FftArea, why: str = "") -> None:
    """It broke at the table (a leak, a broken game night): only that Product Area is Careful for 30 days."""
    area.careful_until = now() + timedelta(days=INCIDENT_DAYS)
    was = area.lane or ""
    area.lane, area.lane_by, area.lane_why = "careful", actor[:80], (why.strip() or "An incident at the table")[:300]
    _event(db, actor, "area_incident", "area", area.id, area_id=area.id, **{"from": was, "until": area.careful_until.isoformat(), "why": area.lane_why})


def freeze_state(db: Session) -> dict:
    """The game-night freeze: {"on": bool, "by": who, "since": iso}."""
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, FREEZE)
    try:
        data = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        data = {}
    return {"on": bool(data), "by": data.get("by", ""), "since": data.get("since", ""), "why": data.get("why", "")}


def frozen(db: Session) -> bool:
    return freeze_state(db)["on"]


def freeze_lets(db: Session, merged: str) -> bool:
    """Whether main's change at `merged` (when it reached main: epoch seconds from GitHub's push, or an ISO time with
    its offset) deploys: always when not paused; while paused, only if it reached main before the pause began, so
    what's on its way finishes and nothing new starts (issue 110). Anything unreadable waits."""
    st = freeze_state(db)
    if not st["on"]:
        return True
    try:
        at = datetime.fromtimestamp(int(merged), UTC) if merged.strip().isdigit() else datetime.fromisoformat(merged)
        if at.tzinfo is None:
            return False
        return bool(st["since"]) and at <= datetime.fromisoformat(st["since"])
    except (ValueError, TypeError, OverflowError, OSError):
        return False


def set_freeze(db: Session, actor: str, on: bool, by: str = "", why: str = "") -> None:
    """Brett's switch (Nov 19): on before a game, off after. While it's on, nothing merges and GitHub's tests stop a
    deploy (the Server tests' first step asks /api/fft/freeze); a fix for something broken at the table may go."""
    from app.fft.host import ToolSetting

    if frozen(db) == on:
        return
    row = db.get(ToolSetting, FREEZE) or ToolSetting(key=FREEZE)
    row.value = json.dumps({"by": by or actor, "since": now().isoformat(), "why": why.strip()[:120]}) if on else ""  # (why: Brett, Nov 19, optional)
    db.merge(row)
    _event(db, actor, "freeze_on" if on else "freeze_off", "tool", 0, **({"why": why.strip()[:120]} if on and why.strip() else {}))
    if on and available_state(db)["on"]:  # (game night: nobody is trying things locally; Brett chose it, so no why to show)
        set_available(db, actor, False)


def _set_freeze_why(db: Session, actor: str, why: str) -> None:
    """A new reason for a pause already on (Brett's pick, Nov 19): the bar says it; when it began stays."""
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, FREEZE)
    data = json.loads(row.value)
    data["why"] = why.strip()[:120]
    row.value = json.dumps(data)
    _event(db, actor, "freeze_why", "tool", 0, why=data["why"])


# ------------------------------------------------------------------ Available (Brett, Nov 19: local tries while he's around)

AVAILABLE = "fft_available"  # (a ToolSetting: {"by", "since", "until"} while on; {"off_at", "why"} after)
AVAILABLE_HOURS = 2  # (his pick: the backstop)
QUIET_MINUTES = 30  # (his pick of three signals: quiet in askdnd, a try unanswered, game night)


def available_state(db: Session) -> dict:
    """{"on", "by", "since", "until", "off_at", "why"}: whether Brett is around to try Look work on his Mac."""
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, AVAILABLE)
    try:
        data = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        data = {}
    return {"on": bool(data.get("since")), "by": data.get("by", ""), "actor": data.get("actor", ""), "since": data.get("since", ""), "until": data.get("until", ""),
            "off_at": data.get("off_at", ""), "why": data.get("why", "")}


def set_available(db: Session, actor: str, on: bool, by: str = "", why: str = "") -> None:
    """Brett's switch. On: Look work waits for his try on his Mac (a local try in For you) until it's off. Off, by
    hand or by itself (`why`): every local try still waiting is left, and merges as Look work does."""
    from app.fft.host import ToolSetting

    st = available_state(db)
    if st["on"] == on:
        return
    row = db.get(ToolSetting, AVAILABLE) or ToolSetting(key=AVAILABLE)
    t = now()
    if on:
        row.value = json.dumps({"by": by or actor, "actor": actor, "since": t.isoformat(), "until": (t + timedelta(hours=AVAILABLE_HOURS)).isoformat()})
    else:
        row.value = json.dumps({"off_at": t.isoformat(), "why": why})
        for lt in db.scalars(select(FftLocalTry).where(FftLocalTry.answer == "")):
            lt.answer, lt.answered_at = "left", t
            _event(db, "askdnd", "local_left", "local", lt.id, area_id=lt.area_id, why=why or "turned off")
    db.merge(row)
    _event(db, actor, "available_on" if on else "available_off", "tool", 0, **({"why": why} if why else {}))


MODES = ("available", "independent", "frozen")  # (Brett, Nov 19: one choice, "Deploys": After my local try, When tests pass, Paused)


def mode_of(db: Session) -> str:
    """How Claude works now: frozen (game night), available (Brett tries visible work on his Mac first), or
    independent (the default: it merges, he tries it after)."""
    return "frozen" if frozen(db) else "available" if available_state(db)["on"] else "independent"


def set_mode(db: Session, actor: str, mode: str, by: str = "", why: str = "") -> None:
    """Brett's one choice. Each mode turns the others off: Frozen ends Available, Available ends the freeze."""
    if mode not in MODES:
        raise RuleError("bad", "After my local try, When tests pass, or Paused.")
    if mode == "frozen":
        if frozen(db):  # (paused again: only its reason changes, and it stays paused since when it was)
            _set_freeze_why(db, actor, why)
        else:
            set_freeze(db, actor, True, by=by, why=why)  # (it ends local tries)
    else:
        set_freeze(db, actor, False)
        set_available(db, actor, mode == "available", by=by)


def check_available(db: Session, last_seen: datetime | None = None) -> dict:
    """Turns Available off by itself (Brett, Nov 19: "smarter … the duration can be the back stop"): quiet in askdnd for
    30 minutes, a local try unanswered for 30 minutes, or the 2 hours are up. Read wherever it's shown or asked."""
    st = available_state(db)
    if not st["on"]:
        return st
    t = now()
    quiet = timedelta(minutes=QUIET_MINUTES)
    since = datetime.fromisoformat(st["since"])
    acted = db.scalar(select(func.max(FftEvent.at)).where(FftEvent.actor == st["actor"])) if st["actor"] else None  # (his own presses)
    if last_seen is None and st["actor"].startswith("user:") and st["actor"][5:].isdigit():  # (his pages: the gear's count marks them)
        from app.fft import host

        u = host.account_by_id(db, int(st["actor"][5:]))
        last_seen = u.last_seen_at if u is not None else None
    seen = max([x for x in (last_seen, acted, since) if x is not None])
    waiting = db.scalar(select(func.min(FftLocalTry.created_at)).where(FftLocalTry.answer == ""))
    why = ("the 2 hours are up" if t >= datetime.fromisoformat(st["until"]) else
           "a try waited 30 minutes" if waiting is not None and t - waiting >= quiet else
           "quiet for 30 minutes" if t - seen >= quiet else "")
    if why:
        set_available(db, "askdnd", False, why=why)
    return available_state(db)


def new_local_try(db: Session, actor: str, title: str, area: FftArea | None, changed: list[str], look_at: str, path: str,
                  pr: str = "") -> FftLocalTry:
    """Claude's change, waiting for Brett's try on his Mac. Only while he's Available."""
    if not available_state(db)["on"]:
        raise RuleError("bad", "Deploys aren't set to After my local try: Look work merges, and Brett tries it after it's live.")
    if not title.strip() or not changed:
        raise RuleError("bad", "Say what it is and what changed.")
    if not path.startswith("/"):
        raise RuleError("bad", "The page to open is a path on askdnd, like /party.")
    lt = FftLocalTry(title=title.strip()[:120], area_id=area.id if area else None, changed=[c.strip()[:300] for c in changed if c.strip()][:8],
                     look_at=look_at.strip()[:1000], path=path[:300], pr=pr[:300])
    db.add(lt)
    db.flush()
    _event(db, actor, "local_new", "local", lt.id, area_id=lt.area_id)
    return lt


def answer_local_try(db: Session, actor: str, lt: FftLocalTry, answer: str, words: str = "") -> None:
    """Looks good (it may merge) or Something's off (his words go to Claude; it goes back to its plan)."""
    if lt.answer:
        raise RuleError("stale", "It's been answered already.")
    if answer not in ("good", "off"):
        raise RuleError("bad", "Looks good, or something's off.")
    if answer == "off" and not words.strip():
        raise RuleError("bad", "Say what's off.")
    lt.answer, lt.words, lt.answered_at = answer, words.strip()[:4000], now()
    _event(db, actor, "local_" + answer, "local", lt.id, area_id=lt.area_id, **({"words": lt.words} if lt.words else {}))


def wait_for_deploy(db: Session, actor: str, check: FftCheck, pr: str) -> None:
    """The check reaches For you only once a deploy carrying this pull request is live (Brett, Nov 20)."""
    if not pr.strip():
        raise RuleError("bad", "Which pull request is its change in?")
    if db.scalar(select(FftPull.id).where(_names_pull_any(pr), FftPull.live_at.is_not(None)).limit(1)):
        return  # (already live: no release will come for it, so it would wait for good; issue 138)
    db.add(FftCheckWait(check_id=check.id, pr=pr.strip()[:300]))
    _event(db, actor, "check_waits", "check", check.id, area_id=check.area_id, pr=pr.strip()[:300])


def deployed(db: Session, actor: str, prs: list[str]) -> list[int]:
    """A deploy is live with these pull requests: the checks waiting for them are let through (to For you)."""
    out = []
    for w in db.scalars(select(FftCheckWait).where(FftCheckWait.pr.in_(prs))):
        out.append(w.check_id)
        db.delete(w)
        _event(db, actor, "check_deployed", "check", w.check_id, pr=w.pr)
    return out


def fix_live(db: Session, actor: str, issue: FftIssue, commit: str) -> None:
    """R4: merged and live: ready to try. A player who reported it confirms it (R5)."""
    if issue.state not in ("fixing", "to_fix"):
        raise RuleError("stale", f"It's {issue.state}.")
    issue.fixed_in = commit[:40]
    reporter = db.scalar(select(FftNote.user_id).where(on_issue(issue.id), FftNote.role != "admin", FftNote.user_id.isnot(None)))
    if reporter:
        issue.confirm_by, issue.confirm_since = reporter, now()
    _set_issue(db, actor, issue, "ready", "issue_live", commit=commit)
    db.flush()
    _after_live(db, actor)  # (Brett's round, if it waited for this to go live)


def rollback(db: Session, actor: str, commit: str) -> list[int]:
    """R9: a fix rolled back: its issues are Claude's again; checks waiting on them leave To try."""
    back = list(db.scalars(select(FftIssue).where(FftIssue.fixed_in == commit, FftIssue.state == "ready")))
    for issue in back:
        issue.fixed_in, issue.confirm_by, issue.confirm_since = "", None, None
        _set_issue(db, actor, issue, "fixing", "issue_rolled_back", commit=commit)
    return [i.id for i in back]


def _relink(db: Session, issue: FftIssue, to: FftIssue) -> None:
    """Every check and try that named `issue` names `to` instead (Same as)."""
    for ci in list(db.scalars(select(FftCheckIssue).where(FftCheckIssue.issue_id == issue.id))):
        if db.get(FftCheckIssue, (ci.check_id, to.id)) is None:
            db.add(FftCheckIssue(check_id=ci.check_id, issue_id=to.id))
        db.delete(ci)
    for ti in list(db.scalars(select(FftTryIssue).where(FftTryIssue.issue_id == issue.id))):
        if db.get(FftTryIssue, (ti.try_id, to.id)) is None:
            db.add(FftTryIssue(try_id=ti.try_id, issue_id=to.id, blocking=ti.blocking, how=ti.how, stops_round=ti.stops_round))
        db.delete(ti)
    db.flush()


def close(db: Session, actor: str, issue: FftIssue, reason: str, words: str = "", same_as: FftIssue | None = None,
          seen: str | None = None) -> None:
    """Closing needs a reason its senders read. "Same as" moves its notes to the other issue (R2, R8)."""
    _expect(issue, "state", seen)
    if reason not in CLOSE_REASONS:
        raise RuleError("bad", "Say why: works now, won't do, same as, can't reproduce, or withdrawn.")
    if issue.state == "closed":
        raise RuleError("stale", "It's already closed.")
    if reason == "same":
        if same_as is None or same_as.id == issue.id:
            raise RuleError("bad", "Same as which issue?")
        issue.same_as_id = same_as.id
        if issue.from_player and not same_as.from_player:  # (a player's words now share it; R17 retired, nothing held)
            same_as.from_player = True
        for note in db.scalars(select(FftNote).where(FftNote.issue_id == issue.id)):
            note.issue_id = same_as.id
        for link in list(db.scalars(select(FftNoteIssue).where(FftNoteIssue.issue_id == issue.id))):  # (a split part's notes too)
            if db.get(FftNoteIssue, (link.note_id, same_as.id)) is None and db.get(FftNote, link.note_id).issue_id != same_as.id:
                db.add(FftNoteIssue(note_id=link.note_id, issue_id=same_as.id))
            db.delete(link)
        _relink(db, issue, same_as)  # (R8: a check this one held is now held by the other, never released early)
    issue.close_reason, issue.close_words = reason, words.strip()
    _set_issue(db, actor, issue, "closed", "issue_closed", reason=reason)


def unclose_same(db: Session, actor: str, issue: FftIssue, target: FftIssue, *, notes: list[FftNote], links: list[int], had: set[int],
                 made_player: bool, state: str) -> None:
    """A "same as" close put back exactly (Tidy up's Undo, issue 247: only rules.py changes states): its notes and the
    links the join made come back to it, the player mark only if the join set it and no player's note is left."""
    for note in notes:
        note.issue_id = issue.id
    for nid in links:
        link = db.get(FftNoteIssue, (nid, target.id))
        if link is not None and nid not in had:  # (only the links the join made)
            db.delete(link)
        if db.get(FftNoteIssue, (nid, issue.id)) is None:
            db.add(FftNoteIssue(note_id=nid, issue_id=issue.id))
    db.flush()
    if made_player and db.scalar(select(FftNote.id).where(FftNote.issue_id == target.id, FftNote.role != "admin").limit(1)) is None:
        target.from_player = False
    issue.same_as_id, issue.close_reason, issue.close_words = None, "", ""
    _set_issue(db, actor, issue, state, "issue_tidy_undone")


def reopen_question(db: Session, actor: str, q: FftQuestion, by: str) -> None:
    """A withdrawn question open again (Tidy up's Undo): its history and Handoffs see it waiting on Brett."""
    q.answer_text, q.answered_at, q.answered_by = "", None, None
    _event(db, actor, "question_reopened", "question", q.id, by=by)


def reopen(db: Session, actor: str, issue: FftIssue, by_try: int | None = None) -> None:
    """A closed issue came back: Claude's to fix again, and it says so (`by_try`: the try that saw it again, so a
    correction of that try puts back only what it changed)."""
    if issue.state != "closed":
        raise RuleError("stale", "It isn't closed.")
    issue.reopened += 1
    issue.close_reason = issue.close_words = ""
    issue.fixed_in, issue.confirm_by, issue.confirm_since = "", None, None
    _set_issue(db, actor, issue, "to_fix", "issue_reopened", **({"by_try": by_try} if by_try else {}))


def confirm_due(db: Session, actor: str = "askdnd") -> list[int]:
    """R5: a player's confirmation unanswered for three days becomes Brett's."""
    late = list(db.scalars(select(FftIssue).where(FftIssue.state == "ready", FftIssue.confirm_by.isnot(None),
                                                 FftIssue.confirm_since < now() - timedelta(days=CONFIRM_DAYS))))
    for issue in late:
        issue.confirm_by = None
        _event(db, actor, "issue_confirm_brett", "issue", issue.id, area_id=issue.area_id)
    return [i.id for i in late]


def player_confirms(db: Session, actor: str, issue: FftIssue, works: bool, words: str = "", user_id: int | None = None) -> None:
    """Does it work now? Yes closes it; still broken sends it back to Claude, the words waiting for approval (T1)."""
    if issue.state != "ready" or issue.confirm_by != user_id:
        raise RuleError("stale", "It isn't yours to confirm now.")
    if host.moved():  # (in Workshop Vibes: their answer goes there as a line of theirs, and the issue moves there; step 7)
        from app.fft import wv

        note = db.scalar(select(FftNote).where(on_issue(issue.id), FftNote.user_id == user_id))
        if note is not None:
            said = "It works now." if works else ("Still broken. " + words).strip()
            wv.hold_line(db, add_line(db, actor, said, note=note, to="claude", who="sender", user_id=user_id), works=works)
        issue.state, issue.confirm_by, issue.confirm_since = ("closed" if works else "to_fix"), None, None  # (theirs no longer:
        if works:  # replies leave it be until their answer is there: wv.has_unsent)
            issue.close_reason = "works"
        return
    if works:
        issue.close_reason = "works"
        _set_issue(db, actor, issue, "closed", "issue_confirmed", by="player")
        return
    note = db.scalar(select(FftNote).where(on_issue(issue.id), FftNote.user_id == user_id))
    if note is not None and words.strip():
        add_line(db, actor, "Still broken. " + words, note=note, to="claude", who="sender", user_id=user_id, approved=False)
    issue.confirm_by = issue.confirm_since = None
    _set_issue(db, actor, issue, "to_fix", "issue_still_broken", by="player")


# ------------------------------------------------------------------ checks (R7, R16, R18)


IDEA_STATES = ("new", "roadmap", "shipped", "declined")


def idea_state(db: Session, actor: str, idea: FftIdea, to: str, words: str = "") -> None:
    """An idea taken onto the Roadmap, built, back to new, or declined with why (its senders read it)."""
    if to not in IDEA_STATES:
        raise RuleError("bad", "On the Roadmap, built, back to new, or declined.")
    was, idea.state = idea.state, to
    if to == "declined":
        idea.reason = words.strip()[:500]
    _event(db, actor, "idea_" + to, "idea", idea.id, **{"from": was, "to": to})


def new_area(db: Session, actor: str, item: FftItem, title: str) -> FftArea:
    """A Roadmap build's own batch (fixes are batched by Product Area: taxonomy.batch)."""
    if item.standing:
        raise RuleError("bad", "Fixes are batched by Product Area: give each issue its Feature (do: feature).")
    if not title.strip():
        raise RuleError("bad", "Give it a title.")
    place = (db.scalar(select(func.max(FftArea.place)).where(FftArea.item_id == item.id)) or 0) + 1
    a = FftArea(item_id=item.id, title=title.strip()[:80], place=place)
    db.add(a)
    db.flush()
    _event(db, actor, "area_new", "area", a.id, area_id=a.id, item=item.id)
    return a


def new_item(db: Session, actor: str, title: str, section: str = "next", standing: bool = False) -> FftItem:
    if section not in ("now", "next", "later"):
        raise RuleError("bad", "section: now, next or later")
    if not title.strip():
        raise RuleError("bad", "Give it a title.")
    it = FftItem(title=title.strip()[:120], section=section, standing=standing, place=(db.scalar(select(func.max(FftItem.place))) or 0) + 1)
    db.add(it)
    db.flush()
    _event(db, actor, "item_new", "item", it.id)
    return it


def item_next(db: Session, actor: str, item: FftItem, step: str, whose: str) -> None:
    """A Roadmap item's next step and whose it is."""
    if whose not in ("brett", "claude", ""):
        raise RuleError("bad", 'whose: "brett", "claude" or ""')
    item.next_step, item.next_whose = step[:200], whose
    _event(db, actor, "item_next", "item", item.id, whose=whose)


# ------------------------------------------------------------------ the Roadmap (Brett's picks, Nov 20, docs/mockups/roadmap-in-askdnd/)
#
# An idea that needs discussion is a Roadmap item: its scope is worked out as versions (Claude writes each, saying what
# changed), Brett's additions are kept on it in his words with Claude's answer, he gives one OK (Scope looks right), and
# its steps, each his or Claude's, carry it out; the plans building it are its areas, in Development. Done (shipped,
# not doing) leaves the list for its History.

ROADMAP_SECTIONS = ("now", "next", "later", "paused")  # (what's open, in this order; shipped and not_doing are History)
SIZES = ("", "S", "M", "L")
ANSWERS = ("in", "later", "question")


def item_rank():
    """The one order: Now, Next, Later, then the rest; Brett's drag within each (R15 and Development follow it)."""
    from sqlalchemy import case

    return case((FftItem.section == "now", 0), (FftItem.section == "next", 1), (FftItem.section == "later", 2), else_=3)


def new_idea(db: Session, actor: str, title: str, words: str = "", section: str = "next", where: str = "askdnd",
             user_id: int | None = None) -> FftItem:
    """A Roadmap idea: an item with no scope yet, its first addition the idea in its maker's words."""
    if section not in ("now", "next", "later"):
        raise RuleError("bad", "Now, Next or Later.")
    it = new_item(db, actor, title, section)
    if words.strip():
        add_to_item(db, actor, it, words, where=where, user_id=user_id)
    return it


def set_item(db: Session, actor: str, item: FftItem, *, title: str | None = None, why: str | None = None,
             size: str | None = None, status: str | None = None, result: str | None = None, why_from: str | None = None) -> None:
    """A Roadmap item's title, why it matters (its first line the headline, each line after it a point: Brett's pick
    Nov 21), the decisions behind it, size (S, M, L), status line or result (what it changed, its numbers)."""
    if title is not None:
        if not title.strip():
            raise RuleError("bad", "Give it a title.")
        item.title = title.strip()[:120]
    if why is not None:
        item.why = why.strip()[:2000]
    if why_from is not None:
        item.why_from = why_from.strip()[:400]
    if size is not None:
        if size not in SIZES:
            raise RuleError("bad", "S, M or L.")
        item.size = size
    if status is not None:
        item.status = status.strip()[:200]
    if result is not None:
        item.result = result.strip()[:4000]
    _event(db, actor, "item_set", "item", item.id, **{k: True for k, v in (("title", title), ("why", why), ("size", size), ("status", status),
                                                                           ("result", result), ("why_from", why_from)) if v is not None})


def ask_scope(db: Session, actor: str, item: FftItem, asked: bool = True) -> None:
    """Scope it (Brett's pick Nov 21, issue 60): an item with no scope goes first in Claude's queue (`pick_next`), and is in
    Claude's hands (`views.gaps`) until its first version is written; Not now takes it back to its place."""
    if item.standing or item.section not in ROADMAP_SECTIONS:
        raise RuleError("bad", "Only an item on the Roadmap is scoped.")
    if asked and latest_scope(db, item) is not None:
        raise RuleError("stale", "It has a scope already.")
    if asked == (item.scope_asked_at is not None):
        return
    item.scope_asked_at = now() if asked else None
    _event(db, actor, "item_scope_asked" if asked else "item_scope_unasked", "item", item.id)


def scope_asked(db: Session) -> list[FftItem]:
    """The items Brett pressed Scope it on that have no scope yet, the first asked first."""
    q = (select(FftItem).where(FftItem.standing.is_(False), FftItem.section.in_(ROADMAP_SECTIONS), FftItem.scope_asked_at.is_not(None))
         .order_by(FftItem.scope_asked_at, FftItem.id))
    return [it for it in db.scalars(q) if latest_scope(db, it) is None]


def builds_done(db: Session) -> list[tuple[FftItem, datetime]]:
    """Open Roadmap items whose every step is done, each with when its last step was ticked: finished, waiting for
    Claude to ship it with its result (issue 72, Brett Nov 22: nothing told Claude when he ticked the last one). Not one
    Brett paused or held, nor one whose plans still have open issues (those are Claude's work already)."""
    last = (select(FftStep.item_id, func.max(FftStep.done_at).label("at")).group_by(FftStep.item_id)
            .having(func.count() == func.count(FftStep.done_at)).subquery())
    q = (select(FftItem, last.c.at).join(last, last.c.item_id == FftItem.id)
         .where(FftItem.standing.is_(False), FftItem.section.in_(("now", "next", "later")), FftItem.held.is_(False)).order_by(FftItem.id))
    out = []
    for it, at in db.execute(q).all():
        plans = db.scalars(select(FftArea).where(FftArea.item_id == it.id, FftArea.archived.is_(False)))
        if not any(area_open_issues(db, a) for a in plans):
            out.append((it, at))
    return out


def move_item(db: Session, actor: str, item: FftItem, section: str) -> None:
    """Now, Next, Later or Paused (a shipped item comes back with this too: Reopen)."""
    if section not in ROADMAP_SECTIONS:
        raise RuleError("bad", "Now, Next, Later or Paused.")
    if item.standing:
        raise RuleError("bad", "Fixes and polish stays where it is.")
    was, item.section = item.section, section
    if section != "shipped":
        item.shipped_at = None
    _event(db, actor, "item_moved", "item", item.id, was=was, section=section)
    if was in ("shipped", "not_doing"):  # (Reopen: its ideas go back onto the Roadmap with it, so their senders read it so;
        # the review of #553. Only those shipping or Not doing moved: never one declined in its own right, with its own why)
        # (only the ideas whose latest change was this item's: one declined on its own since stays so; the review of Nov 27)
        latest: dict[int, FftEvent] = {}
        for e in db.scalars(select(FftEvent).where(FftEvent.thing == "idea", FftEvent.kind.like("idea_%"),
                                                   FftEvent.thing_id.in_(select(FftIdea.id).where(FftIdea.item_id == item.id))).order_by(FftEvent.id)):
            latest[e.thing_id] = e
        moved = {i for i, e in latest.items() if e.kind in ("idea_shipped", "idea_declined") and (e.data or {}).get("by_item") == item.id}
        for idea in db.scalars(select(FftIdea).where(FftIdea.item_id == item.id, FftIdea.id.in_(moved or {0}))):
            idea.state, idea.reason = "roadmap", ""
            _event(db, actor, "idea_roadmap", "idea", idea.id)


def ship_item(db: Session, actor: str, item: FftItem, not_doing: bool = False, result: str | None = None) -> None:
    """Shipped (or Not doing): off the list, into its History, with the day, and its result (what it changed and its
    numbers; for Not doing, why not: Brett, Nov 20). A shipped item without one is a gap of Claude's (`views.gaps`)."""
    if item.standing:
        raise RuleError("bad", "Fixes and polish never ships.")
    if item.section == "not_doing" and not not_doing:  # (Not doing to shipped: back on the Roadmap first, so its ideas follow; the review of Nov 27)
        raise RuleError("bad", "It's Not doing: move it back onto the Roadmap first.")
    left = [] if not_doing else list(db.scalars(select(FftStep).where(FftStep.item_id == item.id, FftStep.done_at.is_(None))))
    if left:  # (Brett, Nov 24: R42 sat in History at 5 of 7 with Claude's next step showing; tick each, or remove it)
        raise RuleError("bad", f"{len(left)} step{'s' if len(left) != 1 else ''} still open: tick each, or remove one that won't be done.")
    if unsent(db, item):  # (his words in a review never go unsent or lost: piece 2)
        raise RuleError("bad", f"Brett's review of it has {unsent(db, item)} unsent: he sends or discards it first.")
    item.review_at = None
    item.section, item.shipped_at = ("not_doing" if not_doing else "shipped"), now()
    _close_decisions(db, actor, item, "Not doing" if not_doing else "Shipped")
    item.scope_asked_at = None  # (done: a Scope it press doesn't come back with it)
    if result is not None and result.strip():
        item.result = result.strip()[:4000]
    if not not_doing and (share := usage_shares(db).get(item.id)) and "of a week" not in (item.result or ""):
        item.result = ((item.result or "").rstrip() + f"\nIt used about {share:.0f}% of a week of Claude's plan.").strip()[:4000]
        # (each item's share, so the next one's estimate is better: Roadmap item 34)
    _event(db, actor, "item_not_doing" if not_doing else "item_shipped", "item", item.id)
    # Its ideas follow it, so each idea's sender reads it on Notes you sent (R10's slice 5): built, or not to be built
    # after all, in words written for them (never the item's result, which is Brett's and Claude's)
    # (one already shipped with it follows it to Not doing too, or its sender goes on reading it built: issue 180)
    follow = ("roadmap", "shipped") if not_doing else ("roadmap",)
    for idea in db.scalars(select(FftIdea).where(FftIdea.item_id == item.id, FftIdea.state.in_(follow))):
        idea.state = "declined" if not_doing else "shipped"
        if not_doing:
            idea.reason = "it won't be built after all"
        _event(db, actor, "idea_declined" if not_doing else "idea_shipped", "idea", idea.id, by_item=item.id)


def add_to_item(db: Session, actor: str, item: FftItem, words: str, where: str = "askdnd", user_id: int | None = None) -> FftAddition:
    """Brett's addition, in his words: said in chat (Claude writes it down, `where="chat"`) or added in askdnd. It
    reaches Claude's inbox; Claude answers it on the item and writes the scope's next version."""
    if not words.strip():
        raise RuleError("bad", "Say what to add.")
    if where not in ("askdnd", "chat", "discussion"):
        raise RuleError("bad", "In askdnd, in chat, or in a discussion with Claude.")
    a = FftAddition(item_id=item.id, words=words.strip()[:8000], where=where, user_id=user_id)
    db.add(a)
    db.flush()
    _event(db, actor, "item_addition", "item", item.id, addition=a.id, where=where)
    return a


def answer_addition(db: Session, actor: str, addition: FftAddition, answer: str, words: str = "", scope_version: int | None = None) -> None:
    """Claude's answer to an addition: in scope (in which version), later, or a question back."""
    if answer not in ANSWERS:
        raise RuleError("bad", "In scope, later, or a question.")
    addition.answer, addition.answer_words, addition.scope_version = answer, words.strip()[:2000], scope_version
    _event(db, actor, "item_answered", "item", addition.item_id, addition=addition.id, answer=answer)


def latest_scope(db: Session, item: FftItem) -> FftScope | None:
    """An item's newest scope (every item's in one read per request, issue 142)."""
    return _memo(db, "scopes", lambda: latest_scopes(db, None)).get(item.id)


def write_scope(db: Session, actor: str, item: FftItem, *, what: str, inside: list[str], not_now: list[str] | None = None,
                questions: list[str] | None = None, changed: str = "", suggested: list[str] | None = None) -> FftScope:
    """The scope's next version: what it is, what's in, what's not now, open questions (with Claude's suggested answer
    to each, in their order), and what changed. Brett's OK is on a version: a new one waits for it again."""
    if not what.strip() or not [x for x in inside if x.strip()]:
        raise RuleError("bad", "Say what it is and what's in.")
    last = latest_scope(db, item)
    sc = FftScope(item_id=item.id, version=(last.version + 1) if last else 1, what=what.strip()[:4000],
                  inside=[x.strip()[:400] for x in inside if x.strip()], not_now=[x.strip()[:400] for x in (not_now or []) if x.strip()],
                  questions=[x.strip()[:400] for x in (questions or []) if x.strip()], changed=changed.strip()[:2000], actor=actor)
    qs = [x for x in (questions or []) if x.strip()]
    sc.suggested = [(x or "").strip()[:400] for x in (suggested or [])][:len(qs)]
    db.add(sc)
    db.flush()
    _event(db, actor, "item_scope", "item", item.id, version=sc.version)
    # (its open questions are decisions on the item, under Needs you; an earlier version's still open are superseded:
    # nothing that will change waits on Brett)
    _close_decisions(db, actor, item, f"Superseded by scope version {sc.version}", scope_only=True)
    for n, text in enumerate(sc.questions):
        sug = sc.suggested[n] if len(sc.suggested) > n else ""
        ask(db, actor, about="item", about_id=item.id, text=text, choices=[{"label": sug, "detail": ""}] if sug else [],
            mine=0 if sug else None, from_scope=sc.version)
    return sc


def agree_scope(db: Session, actor: str, item: FftItem, user_id: int | None = None, seen: int | None = None) -> FftScope:
    """Scope looks right: Brett's one OK, on the version he read (R14: a newer one written meanwhile is refused). His
    comments and answers on it go with it."""
    sc = latest_scope(db, item)
    if sc is None:
        raise RuleError("bad", "There's no scope yet.")
    if seen is not None and sc.version != seen:
        raise RuleError("stale", f"Claude wrote version {sc.version} while you were reading: read it first.")
    if sc.agreed_at is None:
        _send_drafted_answers(db, actor, item, user_id)  # (his review's draft answers go with his OK: piece 2)
        _send_held(db, actor, item)
        sc.agreed_at, sc.agreed_by = now(), user_id
        item.review_at = None
        _close_decisions(db, actor, item, f"Left open at your OK on scope version {sc.version}", scope_only=True)  # (as an unanswered open question lapsed before)
        _event(db, actor, "item_agreed", "item", item.id, version=sc.version)
    return sc


# Reviewing a scope (issue 54, Brett's picks on docs/mockups/roadmap-scope-review/, Nov 20): comments on a line or the
# whole of it and answers to its open questions are held, his own, until he answers the scope: Scope looks right, or
# Needs changes…, which makes it Claude's turn to answer each one and write the next version.

def scope_line(sc: FftScope, key: str) -> str | None:
    """A line of a scope by its key: "what", "in:2", "not:0", "q:1"; None if it has no such line."""
    if key == "what":
        return sc.what
    kind, _, n = key.partition(":")
    rows = {"in": sc.inside, "not": sc.not_now, "q": sc.questions}.get(kind)
    return rows[int(n)] if rows is not None and n.isdigit() and int(n) < len(rows) else None


def waits_on_brett(sc: FftScope | None) -> bool:
    """A scope waiting for his answer: not agreed, and no changes asked of it."""
    return sc is not None and sc.agreed_at is None and sc.changes_at is None


def comment_on_scope(db: Session, actor: str, item: FftItem, words: str, on_line: str = "", user_id: int | None = None,
                     draft: bool | None = None) -> FftAddition | None:
    """Brett's comment on the latest scope (a line of it, or the whole), or his answer to one of its open questions
    ("q:<n>"). It reaches Claude as he writes it, as an addition does (Roadmap item 51, his scope v4, Nov 30: held until
    he answered, his comment on R51 sat unsent), and stays as he wrote it: Claude may already be answering it, so a
    second answer is a new one, never an edit of the first. Anything still held from before goes with it."""
    sc = latest_scope(db, item)
    if sc is None:
        raise RuleError("bad", "There's no scope yet.")
    text = None
    if on_line:
        text = scope_line(sc, on_line)
        if text is None:
            raise RuleError("bad", "That line isn't in this version.")
    if not words.strip():
        if on_line.startswith("q:"):
            return None  # (an empty answer: nothing to send)
        raise RuleError("bad", "Say what to change, or what's missing.")
    if (draft or (draft is None and item.review_at is not None)) and waits_on_brett(sc):  # (a review: a draft only Brett sees, sent with it; piece 2, his pick 1A. Send now: draft=False; nothing waiting, a page from before: at once)
        if item.review_at is None:
            item.review_at = now()
        a = FftAddition(item_id=item.id, words=words.strip()[:8000], where="askdnd", user_id=user_id, on_line=on_line[:12],
                        line_text=(text or "")[:2000], on_version=sc.version, held=True)
        db.add(a)
        db.flush()
        return a
    if item.review_at is None:
        _send_held(db, actor, item)  # (held before reviews began: out now, ahead of it; a review's drafts wait for its Send)
    a = FftAddition(item_id=item.id, words=words.strip()[:8000], where="askdnd", user_id=user_id, on_line=on_line[:12],
                    line_text=(text or "")[:2000], on_version=sc.version, held=False)
    db.add(a)
    db.flush()
    _event(db, actor, "item_addition", "item", item.id, addition=a.id, where="askdnd", on=on_line)
    return a


# ------------------------------------------------------------------ a review on a Roadmap item (Roadmap item 55, piece 2)
# Brett's picks 1A and 2A on docs/mockups/roadmap-item-page-2/ (GitHub's way): his first comment offers Send now or
# Start a review; once one is started, his comments and answers wait as drafts only he sees, sent together with Send,
# Needs changes or Scope looks right, or Discarded. Nothing in a draft reaches Claude until it's sent.

def reply(db: Session, actor: str, item: FftItem, to: FftAddition, words: str, user_id: int | None = None, draft: bool | None = None) -> FftAddition:
    """Brett's reply in a comment's thread (Roadmap item 55, piece 3): on the same line as the comment that began it,
    sent or drafted the way a comment is (a review open while the scope waits keeps it as a draft)."""
    root = db.get(FftAddition, to.reply_to) if to.reply_to else to
    if root is None or root.item_id != item.id:
        raise RuleError("bad", "That comment isn't on this item.")
    if root.held:  # (a draft is reworded, not answered: deleting it would take its replies too; the review of #613)
        raise RuleError("bad", "It's still a draft in your review: change it instead.")
    if not words.strip():
        raise RuleError("bad", "Write your reply first.")
    sc = latest_scope(db, item)
    drafting = (draft or (draft is None and item.review_at is not None)) and waits_on_brett(sc)
    if drafting and item.review_at is None:
        item.review_at = now()
    a = FftAddition(item_id=item.id, words=words.strip()[:8000], where="askdnd", user_id=user_id, on_line=root.on_line, line_text=root.line_text,
                    on_version=root.on_version, held=bool(drafting), reply_to=root.id)  # (its thread's version, never a newer one: the review of #613)
    db.add(a)
    db.flush()
    if not drafting:
        _event(db, actor, "item_addition", "item", item.id, addition=a.id, where="askdnd", on=root.on_line, reply_to=root.id)
    return a


def thread_resolved(thread: list[FftAddition]) -> bool:
    """A thread is resolved once Claude has answered every message in it and none of the answers asks Brett something:
    taken into a version (in) or set aside (later). A draft, a message unanswered or a question back keeps it open."""
    return bool(thread) and all(not a.held and a.answer in ("in", "later") for a in thread)


def draft_answer(db: Session, q: FftQuestion, choice: int | None = None, text: str = "", picks: list | None = None) -> None:
    """His answer to a decision, kept as a draft in the item's review: a choice or words from its foot, or `picks` saved on
    its mockup (with `text`, his notes there), each keeping what the other drafted. Each channel's words are what it just
    sent, empty included, and never show in the other (the review of #613: they shared one field)."""
    if q.item_id is None or q.answered_at is not None:
        raise RuleError("stale", "It's already answered, or a newer scope replaced it.")
    if picks is not None:
        if not picks:
            raise RuleError("bad", "Pick something first.")
        q.draft_picks = picks
        q.picked_version = doc_version(db, q.doc_path) if q.doc_path else None  # (the version they were made on: piece 3)
        q.draft_notes = text.strip()[:8000]
    else:
        if choice is None and not text.strip():
            raise RuleError("bad", "Pick an answer, or say it in words.")
        if choice is not None and not 0 <= choice < len(q.choices or []):
            raise RuleError("bad", "That isn't one of its answers.")
        q.draft_choice, q.draft_text = choice, text.strip()[:8000]
    q.draft_at = now()
    item = db.get(FftItem, q.item_id)
    if item.review_at is None:
        item.review_at = now()


def unsent(db: Session, item: FftItem) -> int:
    """How many drafts wait unsent in his review of the item (0 with none open): its Roadmap row and For you say so."""
    if item.review_at is None:
        return 0
    comments, answers = review_drafts(db, item)
    return len(comments) + len(answers)


def edit_draft(db: Session, addition: FftAddition, words: str) -> None:
    """A draft comment reworded before it's sent (once sent it stays as he wrote it)."""
    if not addition.held:
        raise RuleError("bad", "It's been sent to Claude already.")
    if not words.strip():
        raise RuleError("bad", "Say what to change, or Delete it.")
    addition.words = words.strip()[:8000]


def clear_draft_answer(db: Session, q: FftQuestion) -> None:
    """A draft answer taken out of his review: the decision waits again. Once it's answered there's no draft to take out
    (a page left open: the review of #613)."""
    if q.answered_at is not None:
        raise RuleError("stale", "It's already answered: the answer stays as sent.")
    q.draft_choice, q.draft_text, q.draft_at, q.draft_picks, q.draft_notes, q.picked_version = None, "", None, [], "", None


def review_drafts(db: Session, item: FftItem) -> tuple[list[FftAddition], list[FftQuestion]]:
    """What waits in his review of the item: his draft comments and his draft answers, oldest first."""
    comments = list(db.scalars(select(FftAddition).where(FftAddition.item_id == item.id, FftAddition.held.is_(True)).order_by(FftAddition.id)))
    answers = [d for d in decisions(db, item) if d.draft_at is not None]
    return comments, answers


def _send_drafted_answers(db: Session, actor: str, item: FftItem, user_id: int | None) -> int:
    n = 0
    for d in decisions(db, item):
        if d.draft_at is not None:
            text, held = "", []
            if d.draft_picks:  # (the picks line first, then his notes, as sent at once)
                text = picks_said(d.draft_picks) + (f"\n\n{d.draft_notes}" if d.draft_notes else "")
                if d.doc_path:  # (his comments pinned on its mockup go with its picks, as they do sent at once: issue 24)
                    held = held_comments(db, d.doc_path, user_id)
                    text += comments_said(held)
            if d.draft_text:  # (then his words at the decision's foot)
                text = f"{text}\n\n{d.draft_text}" if text else d.draft_text
            answer(db, actor, d, choice=d.draft_choice, text=text[:8000], user_id=user_id, picks=d.draft_picks or None)
            for c in held:
                c.question_id, c.sent_at = d.id, now()
            d.draft_choice, d.draft_text, d.draft_at, d.draft_picks, d.draft_notes = None, "", None, [], ""
            n += 1
    return n


def send_review(db: Session, actor: str, item: FftItem, verdict: str = "", user_id: int | None = None, seen: int | None = None,
                words: str = "") -> int:
    """The review sent: every draft answer, then every draft comment, then his verdict ("" just sends; "agree" is Scope
    looks right; "changes" is Needs changes), in one go. Returns how many drafts went."""
    if verdict not in ("", "agree", "changes"):
        raise RuleError("bad", "Send, Scope looks right or Needs changes.")
    if words.strip() and verdict != "changes" and latest_scope(db, item) is not None:  # (a comment on the whole scope written in the review's panel: in it; Needs changes takes it as what to change)
        comment_on_scope(db, actor, item, words, user_id=user_id, draft=True)
    n = _send_drafted_answers(db, actor, item, user_id)
    n += _send_held(db, actor, item)
    if verdict == "agree":
        agree_scope(db, actor, item, user_id, seen)
    elif verdict == "changes":
        ask_changes(db, actor, item, words, user_id, seen)
    elif not n:
        raise RuleError("bad", "Nothing in your review yet.")
    item.review_at = None
    _event(db, actor, "item_review", "item", item.id, n=n, verdict=verdict or "send")
    return n


def discard_review(db: Session, item: FftItem) -> None:
    """His review dropped: its drafts gone, nothing sent."""
    comments, answers = review_drafts(db, item)
    for a in comments:
        db.delete(a)
    for d in answers:
        clear_draft_answer(db, d)
    item.review_at = None
    db.flush()


def drop_held(db: Session, addition: FftAddition) -> None:
    """Take back a comment not sent yet."""
    if not addition.held:
        raise RuleError("bad", "It's been sent to Claude already.")
    db.delete(addition)
    db.flush()


def _send_held(db: Session, actor: str, item: FftItem) -> int:
    rows = list(db.scalars(select(FftAddition).where(FftAddition.item_id == item.id, FftAddition.held.is_(True))))
    for a in rows:
        a.held = False
    if rows:
        _event(db, actor, "item_comments", "item", item.id, n=len(rows), answers=sum(1 for a in rows if a.on_line.startswith("q:")))
    return len(rows)


def commented_on(db: Session, item: FftItem, sc: FftScope) -> bool:
    """Has Brett commented on this version (a line or the whole; an answer to a question isn't saying what to change)?"""
    return db.scalar(select(FftAddition.id).where(FftAddition.item_id == item.id, FftAddition.on_version == sc.version, FftAddition.where == "askdnd",
                                                 ~FftAddition.on_line.like("q:%")).limit(1)) is not None


def ask_changes(db: Session, actor: str, item: FftItem, words: str = "", user_id: int | None = None, seen: int | None = None) -> FftScope:
    """Needs changes…: his comments and answers on the version he read reach Claude, with anything more he writes, and
    it's Claude's turn to answer each one and write the next version (R14: a newer one written meanwhile is refused)."""
    sc = latest_scope(db, item)
    if sc is None:
        raise RuleError("bad", "There's no scope yet.")
    if seen is not None and sc.version != seen:
        raise RuleError("stale", f"Claude wrote version {sc.version} while you were reading: read it first.")
    if sc.agreed_at is not None:
        raise RuleError("bad", f"You said version {sc.version} looks right: add to the item instead.")
    if words.strip():
        a = FftAddition(item_id=item.id, words=words.strip()[:8000], where="askdnd", user_id=user_id, on_version=sc.version, held=True)
        db.add(a)
        db.flush()
    _send_drafted_answers(db, actor, item, user_id)  # (his review's draft answers go with it: piece 2)
    item.review_at = None
    said = commented_on(db, item, sc)  # (his comments on it, sent as he wrote them: they say what)
    if not _send_held(db, actor, item) and not said and sc.changes_at is None:
        raise RuleError("bad", "Say what to change: comment on a line, or write it here.")
    sc.changes_at = now()
    _event(db, actor, "item_changes", "item", item.id, version=sc.version)
    return sc


def _next_from_steps(db: Session, item: FftItem) -> None:
    """The item's next step is its first not done (R15 skips an item whose next step is Brett's)."""
    first = db.scalar(select(FftStep).where(FftStep.item_id == item.id, FftStep.done_at.is_(None)).order_by(FftStep.place, FftStep.id))
    item.next_step, item.next_whose = (first.text, first.whose) if first else ("", "")


def add_step(db: Session, actor: str, item: FftItem, text: str, whose: str = "claude") -> FftStep:
    if whose not in ("brett", "claude"):
        raise RuleError("bad", "Brett's or Claude's.")
    if not text.strip():
        raise RuleError("bad", "Say what the step is.")
    place = (db.scalar(select(func.max(FftStep.place)).where(FftStep.item_id == item.id)) or 0) + 1
    st = FftStep(item_id=item.id, text=text.strip()[:200], whose=whose, place=place)
    db.add(st)
    db.flush()
    _next_from_steps(db, item)
    _event(db, actor, "item_step", "item", item.id, step=st.id, whose=whose)
    return st


def tick_step(db: Session, actor: str, step: FftStep, done: bool = True) -> None:
    item = db.get(FftItem, step.item_id)
    step.done_at = now() if done else None
    db.flush()
    _next_from_steps(db, item)
    _event(db, actor, "item_step_done" if done else "item_step_open", "item", item.id, step=step.id)


def remove_step(db: Session, actor: str, step: FftStep) -> None:
    item = db.get(FftItem, step.item_id)
    db.delete(step)
    db.flush()
    _next_from_steps(db, item)
    _event(db, actor, "item_step_removed", "item", item.id)


def file_roadmap_idea(db: Session, actor: str, note: FftNote, title: str = "") -> FftItem:
    """A note that needs discussion becomes a Roadmap idea (Brett, Nov 20: the second type of work). Its idea record
    keeps the note's senders tied to the item, so they hear when it ships."""
    idea = file_idea(db, actor, note)
    it = new_idea(db, actor, title or idea.title, note.text, where="askdnd")
    idea.item_id, idea.state = it.id, "roadmap"
    return it


def idea_to_roadmap(db: Session, actor: str, idea: FftIdea) -> FftItem:
    """An idea from before the Roadmap was in askdnd, made a Roadmap idea (its notes' words its first additions)."""
    if idea.item_id:
        return db.get(FftItem, idea.item_id)
    notes = list(db.scalars(select(FftNote).where(FftNote.idea_id == idea.id).order_by(FftNote.id)))
    it = new_idea(db, actor, idea.title, notes[0].text if notes else "")
    idea.item_id, idea.state = it.id, "roadmap"
    _event(db, actor, "idea_roadmap", "idea", idea.id, item=it.id)
    return it


def idea_to_issue(db: Session, actor: str, idea: FftIdea, kind: str = "improvement") -> FftIssue:
    """An idea that's really a change to a Product Area: an issue (an improvement, as a rule) its notes now belong to."""
    issue = new_issue(db, actor, idea.title, kind=kind, source="note")  # (an idea came from a note)
    for n in db.scalars(select(FftNote).where(FftNote.idea_id == idea.id)):
        n.filed_as, n.issue_id, n.idea_id = "issue", issue.id, None
        issue.from_player = issue.from_player or n.role != "admin"
    idea.state, idea.reason = "declined", f"Now issue {issue.id}"
    _event(db, actor, "idea_issue", "idea", idea.id, issue=issue.id)
    return issue


def test_campaign_of(db: Session, path: str) -> str:
    """The test campaign a check's page is in (its name), or "": `/c/<slug>/…`, or a character in one."""
    import re

    from app.fft import host

    m = re.match(r"^/c/([^/?#]+)", path or "")
    if m:
        return host.test_campaign_name(db, slug=m.group(1))
    m = re.match(r"^/characters/(\d+)", path or "")
    return host.test_campaign_name(db, character_id=int(m.group(1))) if m else ""


def write_check(db: Session, actor: str, *, title: str, steps: list[str], expect: str, path: str = "", why: str = "",
                area_id: int | None = None, devices: list[str] | None = None, issue_ids: list[int] | None = None,
                minutes: int = 2, makes: bool = False, as_character: int | None = None, before: str = "", now: str = "",
                people: bool = False, need_goal: bool = False) -> FftCheck:
    """A check: what to try, version 1. One that `makes` something runs in a test campaign, never the table's
    (docs/testing-guide.md; the old tool refused it, and the review of PR #417 found the new one didn't).
    `as_character`: tried through that character's player's eyes (View as). Its goal first (Clearer checks, Roadmap
    item 6): what was wrong `before`, what's true `now`; `need_goal` refuses one without them or without what you should
    see (Claude's checks, through the API). `people`: it needs more than one person, so it's tried in a round of its own."""
    if need_goal and not (before.strip() and now.strip() and expect.strip()):
        raise RuleError("bad", "A check needs its goal (what was wrong before, what's true now) and what you should see.")
    if not title.strip() or not steps:
        raise RuleError("bad", "A check needs its title and steps.")
    if makes and not test_campaign_of(db, path):
        raise RuleError("bad", "A check that makes something runs in a test campaign: give it a page in one (/c/<test campaign>/…).")
    devices = [d for d in (devices or ["laptop"]) if d in DEVICES] or ["laptop"]
    if area_id is None and issue_ids:  # (a check is tried with the batch its issues are in)
        area_id = db.scalar(select(FftIssue.area_id).where(FftIssue.id.in_(issue_ids), FftIssue.area_id.is_not(None)).order_by(FftIssue.id))
    check = FftCheck(title=title.strip()[:160], area_id=area_id, devices=devices, minutes=max(1, min(60, minutes)), makes=makes,
                     as_character=as_character, people=people)
    db.add(check)
    db.flush()
    db.add(FftCheckVersion(check_id=check.id, version=1, path=path[:500], steps=steps, expect=expect, why=why,
                           before=before.strip()[:600], now=now.strip()[:600]))
    for iid in issue_ids or []:
        db.add(FftCheckIssue(check_id=check.id, issue_id=iid))
    _event(db, actor, "check_written", "check", check.id, area_id=area_id, issues=issue_ids or [])
    return check


def new_version(db: Session, actor: str, check: FftCheck, *, steps: list[str], expect: str, path: str = "", why: str,
                before: str | None = None, now: str | None = None, people: bool | None = None) -> int:
    """R7: every edit is a new version; earlier tries keep theirs. Its pre-flight starts again (R18). Its goal carries
    over unless given; `people` changes what it needs."""
    if not why.strip():
        raise RuleError("bad", "Say why it changed.")
    last = db.scalar(select(FftCheckVersion).where(FftCheckVersion.check_id == check.id, FftCheckVersion.version == check.version))
    before = (last.before if last else "") if before is None else before.strip()[:600]
    now = (last.now if last else "") if now is None else now.strip()[:600]
    if people is not None:
        check.people = people
    if check.makes and not test_campaign_of(db, path):
        raise RuleError("bad", "A check that makes something runs in a test campaign: give it a page in one (/c/<test campaign>/…).")
    check.version += 1
    check.preflight = ""
    db.add(FftCheckVersion(check_id=check.id, version=check.version, path=path[:500], steps=steps, expect=expect, why=why, before=before, now=now))
    _event(db, actor, "check_version", "check", check.id, area_id=check.area_id, version=check.version)
    return check.version


def preflight(db: Session, actor: str, check: FftCheck, passed: bool, why: str = "") -> None:
    """R18: a check is tried automatically before it reaches Brett; one that fails it never does."""
    check.preflight = "passed" if passed else "failed"
    _event(db, actor, "check_preflight", "check", check.id, area_id=check.area_id, passed=passed, why=why[:300])


def retire(db: Session, actor: str, check: FftCheck, why: str = "") -> None:
    check.retired = True
    _event(db, actor, "check_retired", "check", check.id, area_id=check.area_id, why=why[:300])


def restore(db: Session, actor: str, check: FftCheck, why: str) -> None:
    """A check retired by mistake, back as it was (its versions and tries untouched)."""
    if not check.retired:
        raise RuleError("stale", "It isn't retired.")
    if not why.strip():
        raise RuleError("bad", "Say why it's back.")
    check.retired = False
    _event(db, actor, "check_restored", "check", check.id, area_id=check.area_id, why=why[:300])


def link_issue(db: Session, actor: str, check: FftCheck, issue: FftIssue) -> None:
    if db.get(FftCheckIssue, (check.id, issue.id)) is None:
        db.add(FftCheckIssue(check_id=check.id, issue_id=issue.id))
        _event(db, actor, "check_linked", "check", check.id, area_id=check.area_id, issue=issue.id)


# ------------------------------------------------------------------ tries (R3, R5, R6, R7, R10)


@dataclass
class Found:
    """One issue a failed try names: an existing one still happening (`issue_id`), or a new one (`title`)."""

    issue_id: int | None = None
    title: str = ""
    blocking: bool = True
    stops_round: bool = False
    words: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ what check_state reads, loaded once (Nov 20)
#
# A page asks where many checks stand (For you, Development, a plan, the counts on every Backstage page), and each used
# to read its own links, tries and issues: 150 to 500 small queries a page, about a second on askdnd.ai where each query
# crosses Railway's network. Now the first ask in a request reads them all in four queries and keeps them on the
# session (`db.info`); any change drops them (a flush, a commit or rollback, an UPDATE or DELETE run on the session),
# and pending changes are flushed first, as autoflush would, so nothing is ever read stale.

FACTS = "fft_check_facts"


def _facts(db: Session) -> dict:
    if db.new or db.dirty or db.deleted:
        db.flush()
    f = db.info.get(FACTS)
    if f is not None:
        return f
    links: dict[int, set[int]] = {}
    for c, i in db.execute(select(FftCheckIssue.check_id, FftCheckIssue.issue_id)):
        links.setdefault(c, set()).add(i)
    last: dict[tuple, FftTry] = {}
    by_check: dict[int, list[FftTry]] = {}
    for t in db.scalars(select(FftTry).where(FftTry.replaced.is_(False)).order_by(FftTry.id)):
        last[(t.check_id, t.device, t.actor)] = t
        by_check.setdefault(t.check_id, []).append(t)
    named: dict[int, list[tuple[int, bool]]] = {}  # (a live try's id → the issues it named, and whether each blocks)
    for t_id, i, b in db.execute(select(FftTryIssue.try_id, FftTryIssue.issue_id, FftTryIssue.blocking)
                                 .join(FftTry, FftTry.id == FftTryIssue.try_id).where(FftTry.replaced.is_(False))):
        named.setdefault(t_id, []).append((i, b))
    issues = {i.id: i for i in db.scalars(select(FftIssue))}
    versions = {(v.check_id, v.version): v for v in db.scalars(select(FftCheckVersion))}
    waiting = set(db.scalars(select(FftCheckWait.check_id)))
    f = {"waiting": waiting, "links": links, "last": last, "by_check": by_check, "named": named, "issues": issues, "versions": versions, "memo": {}}
    db.info[FACTS] = f
    return f


def check_issues(db: Session, check: FftCheck) -> list[FftIssue]:
    """The issues a check tries the fix of, oldest first (from the request's facts: no query per check)."""
    f = _facts(db)
    return [f["issues"][i] for i in sorted(f["links"].get(check.id, ())) if i in f["issues"]]


def check_version(db: Session, check: FftCheck) -> FftCheckVersion | None:
    return _facts(db)["versions"].get((check.id, check.version))


def _memo(db: Session, key: str, make):
    """A value worked out once per request until anything changes (kept with the facts, dropped with them)."""
    m = _facts(db)["memo"]
    if key not in m:
        m[key] = make()
    return m[key]


def _forget(session, *_) -> None:
    session.info.pop(FACTS, None)


for _when in ("after_flush", "after_commit", "after_soft_rollback"):
    event.listen(Session, _when, _forget)


@event.listens_for(Session, "do_orm_execute")
def _forget_on_write(state) -> None:
    if not state.is_select:  # (an UPDATE, DELETE or INSERT run on the session, not through the ORM's flush)
        state.session.info.pop(FACTS, None)


def _blocking_issues(db: Session, check: FftCheck) -> list[FftIssue]:
    """The issues that hold a check: those it tries the fix of, and those a live try named as stopping it."""
    f = _facts(db)
    linked = f["links"].get(check.id, set())
    named = [x for t in f["by_check"].get(check.id, []) for x in f["named"].get(t.id, [])]
    nonblocking = {i for i, b in named if not b}
    ids = (linked | {i for i, b in named if b}) - (nonblocking - linked)
    return sorted((f["issues"][i] for i in ids if i in f["issues"]), key=lambda i: i.id)


def record_try(db: Session, actor: str, check: FftCheck, *, result: str, device: str = "laptop", where: str = "live",
               app_version: str = "", user_id: int | None = None, round_id: int | None = None,
               found: list[Found] | None = None, cant_kind: str = "", blocked_by: int | None = None, why: str = "",
               seen: dict | None = None) -> FftTry:
    """One go at a check. Passed: R5. Failed: R3 (each issue new or still happening; blocking or not). Can't try: R7.
    The Mac Mini's pass is recorded but confirms nothing (R10, R16)."""
    if check.retired:
        raise RuleError("stale", "That check is retired.")
    if result not in ("passed", "failed", "cant"):
        raise RuleError("bad", "Passed, failed, or can't try.")
    if device not in DEVICES or where not in WHERE:
        raise RuleError("bad", "Which device, and where?")
    if seen is not None:
        state = check_state(db, check)["devices"].get(device)
        if state is not None and seen.get(device) is not None and state != seen[device]:
            raise RuleError("stale", f"It changed while you were looking: it's {state} on your {device} now.")
    if result == "failed" and not found:
        raise RuleError("bad", "Say what's wrong.")
    if result == "cant" and cant_kind not in CANT:
        raise RuleError("bad", "Later, blocked by an issue, or the check is wrong?")
    if cant_kind == "blocked" and blocked_by is None:
        raise RuleError("bad", "Blocked by which issue?")
    t = FftTry(check_id=check.id, version=check.version, user_id=user_id, actor="mini" if actor == "mini" else "person",
               device=device, where=where, app_version=app_version[:40], result=result, cant_kind=cant_kind,
               blocked_by=blocked_by, why=why, round_id=round_id)
    db.add(t)
    db.flush()
    if round_id:
        r = db.get(FftRound, round_id)
        if r is not None:
            r.last_at = now()
    _event(db, actor, "try_" + result, "try", t.id, area_id=check.area_id, check=check.id, device=device, where=where)
    if result == "failed":
        for f in found or []:
            _name_issue(db, actor, check, t, f)
    elif result == "passed":
        _passed(db, actor, check, t, user_id)
    elif cant_kind == "wrong":
        check.asks = False
        _event(db, actor, "check_wrong", "check", check.id, area_id=check.area_id)
    return t


def still_happening(db: Session, actor: str, issue: FftIssue, check: FftCheck | None = None, by_try: int | None = None) -> None:
    """A fixed issue seen again: Claude's to fix (a closed one reopens, saying it came back). `by_try`: the try that saw
    it, kept on the event so correcting that try undoes only this (the review of PR #417)."""
    if issue.state == "closed":
        reopen(db, actor, issue, by_try=by_try)
    elif issue.state in ("ready", "merge_ok", "fixing"):
        issue.fixed_in, issue.confirm_by, issue.confirm_since = "", None, None
        _set_issue(db, actor, issue, "to_fix", "issue_still_happening", check=check.id if check else None,
                   **({"by_try": by_try} if by_try else {}))


def fix_failed(db: Session, actor: str, issue: FftIssue, why: str) -> None:
    """Claude's own live try of a fix failed (issue 74, found with issue 70): the issue goes back to To fix, so its check
    leaves Brett's For you (it reads fixing until the next fix is live), and he's told why. Only a fix in hand or live:
    a closed issue comes back with reopen."""
    if issue.state not in ("ready", "merge_ok", "fixing"):
        raise RuleError("stale", "Only a fix being made, waiting to merge or live can go back to To fix.")
    if not why.strip():
        raise RuleError("bad", "Say what the try showed.")
    still_happening(db, actor, issue)
    add_line(db, actor, why, issue=issue, to="")


def _name_issue(db: Session, actor: str, check: FftCheck, t: FftTry, f: Found) -> FftIssue:
    if f.issue_id:
        issue = db.get(FftIssue, f.issue_id)
        how = "still"
        still_happening(db, actor, issue, check, by_try=t.id)
    else:
        known = db.scalar(select(FftIssue.feature).join(FftCheckIssue, FftCheckIssue.issue_id == FftIssue.id)
                          .where(FftCheckIssue.check_id == check.id, FftIssue.feature != "").order_by(FftIssue.id))
        issue = new_issue(db, actor, f.title, area_id=check.area_id, origin_try_id=t.id, feature=known or "")  # (what its check tries)
        how = "new"
    db.add(FftTryIssue(try_id=t.id, issue_id=issue.id, blocking=f.blocking, how=how, stops_round=f.stops_round))
    if f.blocking:
        link_issue(db, actor, check, issue)
    for w in f.words:
        add_line(db, actor, w, issue=issue, to="claude", who="admin")
    return issue


def add_found(db: Session, actor: str, t: FftTry, f: Found) -> FftIssue:
    """Another issue on a try already failed (✗ Another…: the same button again, screen 4)."""
    if t.result != "failed" or t.replaced:
        raise RuleError("stale", "That try isn't a failed one any more.")
    check = db.get(FftCheck, t.check_id)
    if f.issue_id and db.scalar(select(FftTryIssue).where(FftTryIssue.try_id == t.id, FftTryIssue.issue_id == f.issue_id)):
        raise RuleError("bad", "This try already named that issue.")
    issue = _name_issue(db, actor, check, t, f)
    _event(db, actor, "try_found", "try", t.id, area_id=check.area_id, issue=issue.id)
    return issue


def note_on_issue(db: Session, actor: str, issue: FftIssue, *, user_id: int | None, first_name: str, text: str, url: str = "",
                  page: str = "", context: dict | None = None, html: str = "", try_id: int | None = None) -> FftNote:
    """What an admin saw while trying a check, kept as their note on the issue it found (an admin's words need no
    approval, R1): the words, the page, the pictures (kept by the caller)."""
    if not (text or "").strip():
        raise RuleError("bad", "Say what's wrong.")
    note = FftNote(user_id=user_id, first_name=(first_name or "Someone").split(" ")[0][:60], role="admin", kind="problem",
                   text=text.strip(), url=url[:1000], page=page[:120], context=_clean_context(context or {}), html=html or "",
                   state="filed", filed_as="issue", issue_id=issue.id, try_id=try_id)
    db.add(note)
    db.flush()
    _event(db, actor, "note_sent", "note", note.id, note_kind="problem", role="admin", staging=False)
    _event(db, actor, "note_joined", "note", note.id, issue=issue.id, area_id=issue.area_id)
    return note


def _untried_anywhere(db: Session, issue: FftIssue) -> bool:
    """Does a check of this issue still wait for a person on one of its devices (the Mac Mini's runs confirm nothing)?"""
    for c in db.scalars(select(FftCheck).join(FftCheckIssue, FftCheckIssue.check_id == FftCheck.id)
                        .where(FftCheckIssue.issue_id == issue.id, FftCheck.retired.is_(False))):
        if any(state != "passed" for dev, state in check_state(db, c)["devices"].items() if dev != "mac_mini"):
            return True
    return False


def back_to_ready(db: Session, actor: str, issue: FftIssue) -> None:
    """An issue closed as working while a check of it still waited for a device: back to ready to try (the rule above
    keeps it from happening again)."""
    if issue.state != "closed" or issue.close_reason != "works" or not _untried_anywhere(db, issue):
        raise RuleError("stale", "It's not one closed early.")
    issue.close_reason = ""
    _set_issue(db, actor, issue, "ready", "issue_live", again="a device left to try")


def _failing_elsewhere(db: Session, issue: FftIssue, check: FftCheck, device: str) -> bool:
    """Is this issue still failing on another check, or on another device this check requires?"""
    rows = db.execute(select(FftTry.check_id, FftTry.device, FftTry.id).join(FftTryIssue, FftTryIssue.try_id == FftTry.id)
                      .where(FftTryIssue.issue_id == issue.id, FftTryIssue.blocking.is_(True), FftTry.replaced.is_(False))).all()
    for cid, dev, _tid in rows:
        if cid == check.id and dev == device:
            continue
        other = db.get(FftCheck, cid)
        if other is None or other.retired:
            continue
        if check_state(db, other)["devices"].get(dev) == "failed":
            return True
    return False


def _passed(db: Session, actor: str, check: FftCheck, t: FftTry, user_id: int | None) -> None:
    """R5: only blocking issues, fixed and live, with no failing try left elsewhere and every device each of their checks
    needs passed, close: works now (or wait for the player who reported it). An automated pass confirms nothing (R16).
    (Brett's round, Nov 18: a laptop pass closed issues whose checks still waited for the iPhone.)"""
    if actor == "mini":
        return
    for issue in _blocking_issues(db, check):
        if issue.state != "ready" or _failing_elsewhere(db, issue, check, t.device) or _untried_anywhere(db, issue):
            continue
        if issue.confirm_by and issue.confirm_by != user_id:
            continue  # (a player's to confirm first; Brett's after three days)
        issue.close_reason = "works"
        _set_issue(db, actor, issue, "closed", "issue_closed", reason="works", by_try=t.id)


def correct_try(db: Session, actor: str, t: FftTry, result: str, why: str, user_id: int | None = None) -> FftTry:
    """R6: a correction is a new try that replaces the old, both kept. An issue the old try alone created (no note, no
    fix, named by no other try) closes as withdrawn; one it marked still happening goes back to ready to try."""
    if t.replaced:
        raise RuleError("stale", "That try was already corrected.")
    if result not in ("passed", "cant", "untried"):
        raise RuleError("bad", "Passed, can't try, or back to to try.")
    if not why.strip():
        raise RuleError("bad", "Say why, for the history.")
    t.replaced = True
    new = FftTry(check_id=t.check_id, version=t.version, user_id=user_id, actor=t.actor, device=t.device, where=t.where,
                 app_version=t.app_version, result=result, why=why, replaces_id=t.id, round_id=t.round_id,
                 cant_kind="later" if result == "cant" else "")
    db.add(new)
    db.flush()
    check = db.get(FftCheck, t.check_id)
    _event(db, actor, "try_corrected", "try", new.id, area_id=check.area_id, replaces=t.id, result=result)
    for ti in db.scalars(select(FftTryIssue).where(FftTryIssue.try_id == t.id)):
        issue = db.get(FftIssue, ti.issue_id)
        if ti.how == "new" and issue.origin_try_id == t.id and issue.state != "closed":
            used = db.scalar(select(func.count()).select_from(FftNote).where(FftNote.issue_id == issue.id,  # (the tester's own note with this try doesn't count)
                                                                              or_(FftNote.try_id.is_(None), FftNote.try_id != t.id))) or issue.pr \
                or db.scalar(select(func.count()).select_from(FftTryIssue).where(FftTryIssue.issue_id == issue.id, FftTryIssue.try_id != t.id))
            if not used:
                issue.close_reason = "withdrawn"
                _set_issue(db, actor, issue, "closed", "issue_closed", reason="withdrawn", by_correction=new.id)
            # (withdrawn, or kept for its other uses: either way this check no longer holds it, R6)
            db.execute(FftCheckIssue.__table__.delete().where(FftCheckIssue.check_id == check.id, FftCheckIssue.issue_id == issue.id))
        elif ti.how == "still" and issue.state == "to_fix":
            # (only what this try changed goes back: an issue already to fix when it was named stays to fix)
            prior = db.scalar(select(FftEvent.data).where(FftEvent.thing == "issue", FftEvent.thing_id == issue.id,
                                                          FftEvent.kind.in_(("issue_still_happening", "issue_reopened")),
                                                          FftEvent.data["by_try"].as_integer() == t.id).order_by(FftEvent.id.desc()))
            back = (prior or {}).get("from")
            if back in ISSUE_STATES and back != "to_fix":
                if back == "closed":
                    issue.close_reason = "works"
                _set_issue(db, actor, issue, back, "issue_unmarked", by_correction=new.id)
    if t.result == "passed":  # (a pass undone: what it closed as working is ready to try again, R5 and R6)
        for ev in db.scalars(select(FftEvent).where(FftEvent.kind == "issue_closed", FftEvent.thing == "issue",
                                                    FftEvent.data["by_try"].as_integer() == t.id)):
            issue = db.get(FftIssue, ev.thing_id)
            if issue is not None and issue.state == "closed" and issue.close_reason == "works":
                issue.close_reason = ""
                _set_issue(db, actor, issue, "ready", "issue_unmarked", by_correction=new.id)
    if result == "passed":
        _passed(db, actor, check, new, user_id)
    return new


def check_state(db: Session, check: FftCheck) -> dict:
    """Where a check stands, per required device and overall, worked out from its live tries and its issues (never
    kept): to_try (first time, or `again` once a fix is live), passed, failed (a try failed and its issues aren't
    fixed), fixing (its fix isn't live yet), later, blocked, wrong (the check must be rewritten), preflight (Claude
    hasn't tried this version itself yet, R18), retired; and whose turn it is."""
    if check.retired:
        return {"state": "retired", "turn": "closed", "devices": {}, "again": False}
    blocking = _blocking_issues(db, check)
    open_claude = [i for i in blocking if i.state in ("to_fix", "fixing", "asks", "merge_ok")]
    devices = {}
    again = False
    f = _facts(db)
    for dev in check.devices or ["laptop"]:
        last = f["last"].get((check.id, dev, "mini" if dev == "mac_mini" else "person"))
        if last is None or last.result == "untried":
            devices[dev] = "fixing" if open_claude else "to_try"
        elif last.result == "failed":
            named = {i for i, b in f["named"].get(last.id, []) if b}
            still = [i for i in blocking if i.id in named and i.state != "ready" and i.state != "closed"]
            devices[dev] = "failed" if still or open_claude else "to_try"
            again = again or devices[dev] == "to_try"
        elif last.result == "passed":
            devices[dev] = "fixing" if open_claude else "passed"
        elif last.cant_kind == "blocked":
            b = f["issues"].get(last.blocked_by) if last.blocked_by else None
            devices[dev] = "to_try" if b is None or b.state in ("ready", "closed") else "blocked"
        elif last.cant_kind == "wrong":
            devices[dev] = "to_try" if last.version < check.version else "wrong"
        else:
            devices[dev] = "later"
    vals = list(devices.values())
    state = next((s for s in ("failed", "fixing", "wrong", "blocked", "to_try", "later") if s in vals), "passed")
    if check.asks and state != "passed":
        state = "asks"
    turn = {"failed": "claude", "fixing": "claude", "wrong": "claude", "blocked": "claude", "to_try": "brett", "later": "brett",
            "asks": "brett", "passed": "closed"}[state]
    if turn == "brett" and not any(d != "mac_mini" for d in check.devices or ["laptop"]):
        turn = "claude"  # (only the Mac Mini runs it: Claude's, never Brett's)
    if state == "to_try" and check.preflight != "passed":  # (R18: it never reaches Brett until it passes its own try)
        state, turn = ("wrong" if check.preflight == "failed" else "preflight"), "claude"
    if turn == "brett" and check.id in f["waiting"]:  # (its change isn't live yet: it waits for its deploy, Nov 20)
        state, turn = "deploying", "claude"
    return {"state": state, "turn": turn, "devices": devices, "again": again}


# ------------------------------------------------------------------ rounds, areas, the one order (R11, R12, R15)


def open_round(db: Session, actor: str, user_id: int | None, area_id: int | None = None, holds: bool = True) -> FftRound:
    """A sitting of tries. `holds` (a lighter round, Brett's pick Nov 19): ▶ Start round holds Claude's merges in its
    own area(s); ▶ Try it on one check opens one that holds nothing. A round already open is kept as it is."""
    _expire_rounds(db)
    r = db.scalar(select(FftRound).where(FftRound.ended_at.is_(None), FftRound.user_id == user_id))
    if r is None:
        r = FftRound(user_id=user_id, area_id=area_id, holds=holds)
        db.add(r)
        db.flush()
        _event(db, actor, "round_opened", "round", r.id, area_id=area_id)
    return r


def end_round(db: Session, actor: str, r: FftRound) -> None:
    if r.ended_at is None:
        r.ended_at = now()
        _event(db, actor, "round_ended", "round", r.id, area_id=r.area_id)


def _expire_rounds(db: Session) -> None:
    """Rounds idle past ROUND_IDLE end (once a request until something changes, issue 142: one read, not one a call)."""
    if _memo(db, "rounds_expired", lambda: False):
        return
    for r in db.scalars(select(FftRound).where(FftRound.ended_at.is_(None), FftRound.last_at < now() - ROUND_IDLE)):
        end_round(db, "askdnd", r)
    if not (db.new or db.dirty or db.deleted):
        _facts(db)["memo"]["rounds_expired"] = True


def round_open(db: Session) -> FftRound | None:
    _expire_rounds(db)
    return db.scalar(select(FftRound).where(FftRound.ended_at.is_(None)).order_by(FftRound.id.desc()))


def stops_round(db: Session, issue: FftIssue) -> bool:
    return bool(db.scalar(select(func.count()).select_from(FftTryIssue).where(FftTryIssue.issue_id == issue.id, FftTryIssue.stops_round.is_(True))))


def lock_area(db: Session, owner: str, area: FftArea) -> None:
    """R11: one area is Claude's at a time; the lock has an owner and lapses."""
    held = db.scalar(select(FftArea).where(FftArea.lock_owner != "", FftArea.lock_until > now(), FftArea.id != area.id))
    if held is not None:
        raise RuleError("busy", f"{held.title} is already in hand ({held.lock_owner}); one area at a time.")
    if area.lock_owner and area.lock_owner != owner[:60] and area.lock_until and area.lock_until > now():
        raise RuleError("busy", f"It's already in hand ({area.lock_owner}).")
    area.lock_owner, area.lock_until = owner[:60], now() + LOCK
    _event(db, owner, "area_locked", "area", area.id, area_id=area.id)


def unlock_area(db: Session, owner: str, area: FftArea) -> None:
    if area.lock_owner and area.lock_owner != owner[:60] and area.lock_until and area.lock_until > now():
        raise RuleError("busy", f"It's in someone else's hand ({area.lock_owner}).")
    area.lock_owner, area.lock_until = "", None
    _event(db, owner, "area_unlocked", "area", area.id, area_id=area.id)


def order_items(db: Session, actor: str, ids: list[int]) -> None:
    """Brett's one order: the Roadmap's items, top first (dragged on Development's Your order tab, which lists only those with plans:
    the items dragged come first in their new order, the rest keep theirs after them)."""
    rows = {it.id: it for it in db.scalars(select(FftItem))}
    moved = [x for x in dict.fromkeys(ids) if x in rows]
    rest = [it.id for it in sorted(rows.values(), key=lambda it: (it.place, it.id)) if it.id not in moved]
    for n, i in enumerate(moved + rest):
        rows[i].place = n + 1
    _event(db, actor, "items_ordered", "item", 0, order=[x for x in ids if x in rows])


def order_areas(db: Session, actor: str, item: FftItem, ids: list[int]) -> None:
    """An item's areas in Brett's order; Claude takes the first that's its turn (R15)."""
    rows = {a.id: a for a in db.scalars(select(FftArea).where(FftArea.item_id == item.id))}
    for n, i in enumerate(x for x in ids if x in rows):
        rows[i].place = n + 1
    _event(db, actor, "areas_ordered", "item", item.id, order=[x for x in ids if x in rows])


def _hand_made(area: FftArea) -> None:
    if area.key:
        raise RuleError("bad", "A Product Area's batch follows the list (app/data/taxonomy.json): change it there.")


def rename_area(db: Session, actor: str, area: FftArea, title: str) -> None:
    _hand_made(area)
    if not title.strip():
        raise RuleError("bad", "Give it a name.")
    was, area.title = area.title, title.strip()[:80]
    _event(db, actor, "area_renamed", "area", area.id, area_id=area.id, was=was)


def move_area(db: Session, actor: str, area: FftArea, item: FftItem) -> None:
    """To another Roadmap item, at its end."""
    _hand_made(area)
    was, area.item_id = area.item_id, item.id
    area.place = (db.scalar(select(func.max(FftArea.place)).where(FftArea.item_id == item.id, FftArea.id != area.id)) or 0) + 1
    _event(db, actor, "area_moved", "area", area.id, area_id=area.id, **{"from": was, "to": item.id})


def merge_area(db: Session, actor: str, area: FftArea, into: FftArea) -> None:
    """Its issues and checks join another area; it's archived (kept, so its history reads)."""
    _hand_made(area)
    if into.id == area.id or into.archived:
        raise RuleError("bad", "Merge it into another open area.")
    for i in db.scalars(select(FftIssue).where(FftIssue.area_id == area.id)):
        i.area_id = into.id
    for c in db.scalars(select(FftCheck).where(FftCheck.area_id == area.id)):
        c.area_id = into.id
    area.archived, area.lock_owner, area.lock_until = True, "", None
    _event(db, actor, "area_merged", "area", area.id, area_id=into.id, into=into.id)


def hold_area(db: Session, actor: str, area: FftArea, held: bool) -> None:
    """Below Work's cut line, or back above it (The Work Pages, Nov 20): Claude takes only the plans above the line."""
    if area.held == held:
        return
    area.held = held
    _event(db, actor, "area_held" if held else "area_let_go", "area", area.id, area_id=area.id)


def archive_area(db: Session, actor: str, area: FftArea) -> None:
    """Out of the list; only once nothing in it is open (an empty area drops off by itself)."""
    _hand_made(area)
    if area_open_issues(db, area) or any(check_state(db, c)["turn"] != "closed" for c in area_checks(db, area)):
        raise RuleError("bad", "It still has open issues or checks: move or merge them first.")
    area.archived, area.lock_owner, area.lock_until = True, "", None
    _event(db, actor, "area_archived", "area", area.id, area_id=area.id)


def _by_area(rows) -> dict[int, list]:
    out: dict[int, list] = {}
    for r in rows:
        out.setdefault(r.area_id, []).append(r)
    return out


def area_open_issues(db: Session, area: FftArea) -> list[FftIssue]:
    """An area's open issues, oldest first (every area's from the request's facts: no query per area, issue 142)."""
    by = _memo(db, "open_issues", lambda: _by_area(i for i in sorted(_facts(db)["issues"].values(), key=lambda i: i.id) if i.state != "closed"))
    return list(by.get(area.id, ()))


def local_try_areas(db: Session) -> set[int]:
    """The areas with a local try waiting on Brett's answer (one read per request, issue 142)."""
    return _memo(db, "local_tries", lambda: set(db.scalars(select(FftLocalTry.area_id).where(FftLocalTry.answer == "", FftLocalTry.area_id.is_not(None)))))


def area_checks(db: Session, area: FftArea) -> list[FftCheck]:
    """An area's checks not retired, oldest first (every area's in one read per request, issue 142)."""
    by = _memo(db, "area_checks", lambda: _by_area(db.scalars(select(FftCheck).where(FftCheck.retired.is_(False)).order_by(FftCheck.id))))
    return list(by.get(area.id, ()))


def area_done(db: Session, area: FftArea) -> bool:
    """R12: done when its issues are all closed and its checks passed or retired."""
    return not area_open_issues(db, area) and all(check_state(db, c)["state"] == "passed" for c in area_checks(db, area))


def area_turn(db: Session, area: FftArea) -> str:
    """Whose turn an area is: claude (issues to fix, checks failed or wrong), brett (checks to try, questions), done."""
    issues = area_open_issues(db, area)
    states = [check_state(db, c)["state"] for c in area_checks(db, area)]
    if any(i.state in ("to_fix", "fixing") for i in issues) or any(s in ("failed", "fixing", "wrong", "blocked", "preflight") for s in states):
        return "claude"
    if any(i.state in ("asks", "merge_ok", "ready") for i in issues) or any(s in ("to_try", "later", "asks") for s in states):
        return "brett"
    if build_open(db, area):
        return "claude"
    return "done"


def build_open(db: Session, area: FftArea) -> bool:
    """A Roadmap build's plan with work left: its item's scope agreed, not shipped, a step of Claude's not done (item 39:
    a plan with no issues showed as done and vanished from Development, taking its lane with it, Nov 24)."""
    it = db.get(FftItem, area.item_id)
    if it is None or it.standing or it.section not in ("now", "next", "later") or it.next_whose == "brett":
        return False  # (its next step is Brett's: it waits on him, not Claude)
    sc = latest_scope(db, it)
    if sc is None or sc.agreed_at is None:
        return False
    return db.scalar(select(FftStep.id).where(FftStep.item_id == it.id, FftStep.done_at.is_(None), FftStep.whose != "brett").limit(1)) is not None


def holding_round(db: Session) -> FftRound | None:
    """The open round that holds Claude's merges, if any (▶ Try it's never does: a lighter round, Nov 19)."""
    _expire_rounds(db)
    return _memo(db, "holding_round", lambda: db.scalar(select(FftRound).where(FftRound.ended_at.is_(None), FftRound.holds.is_(True)).order_by(FftRound.id.desc())))


# ------------------------------------------------------------------ the heads-up before holding (a lighter round, item 3)

AFTER = "fft_round_after"  # (a ToolSetting: {"user_id", "area_id", "prs", "since"}: Brett's round waits for these to go live)


def round_areas(db: Session, area_id: int | None = None) -> set[int]:
    """The areas a round would hold: ▶ Just this area, that one; ▶ Start round, every area with a check in his turn."""
    if area_id:
        return {area_id}
    return {a.id for a in db.scalars(select(FftArea).where(FftArea.archived.is_(False)))
            if any(check_state(db, c)["turn"] == "brett" for c in area_checks(db, a))}


def in_flight(db: Session, area_ids: set[int] | None = None, whole: bool = False) -> list[dict]:
    """Claude's changes about to go live (Brett, Nov 19: "maybe it warns when I am going to be stopping something"):
    issues being fixed whose pull request is attached and not yet live, one entry per pull request. `area_ids` keeps
    those areas' (None: every one); `whole` adds the issues in no area, which a round over every area holds too."""
    out: dict[str, dict] = {}
    for i in db.scalars(select(FftIssue).where(FftIssue.state == "fixing", FftIssue.pr != "").order_by(FftIssue.id)):
        if area_ids is not None and not (i.area_id in area_ids or (whole and i.area_id is None)):
            continue
        g = out.setdefault(i.pr, {"pr": i.pr, "n": i.pr.rstrip("/").rsplit("/", 1)[-1], "titles": [], "areas": [], "area_ids": set()})
        g["titles"].append(i.title)
        g["area_ids"].add(i.area_id)
        area = db.get(FftArea, i.area_id) if i.area_id else None
        if area is not None and area.title not in g["areas"]:
            g["areas"].append(area.title)
    return list(out.values())


def after_state(db: Session) -> dict:
    """Whether Brett's round waits for changes to go live first, and which ({"on", "user_id", "area_id", "prs", "since"})."""
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, AFTER)
    try:
        data = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        data = {}
    return {"on": bool(data), "user_id": data.get("user_id"), "area_id": data.get("area_id"), "prs": data.get("prs", []), "since": data.get("since", "")}


def wait_for_live(db: Session, actor: str, user_id: int | None, area_id: int | None) -> list[dict]:
    """Let it go live first: Brett's round opens by itself once the changes it would hold are live (`fix_live`)."""
    from app.fft.host import ToolSetting

    flight = in_flight(db, round_areas(db, area_id), whole=not area_id)
    if not flight:
        raise RuleError("stale", "Nothing is about to go live there now: start your round.")
    row = db.get(ToolSetting, AFTER) or ToolSetting(key=AFTER)
    row.value = json.dumps({"user_id": user_id, "area_id": area_id, "prs": [g["pr"] for g in flight], "since": now().isoformat()})
    db.merge(row)
    _event(db, actor, "round_after", "tool", 0, area_id=area_id, prs=[g["pr"] for g in flight])
    return flight


def cancel_wait(db: Session, actor: str) -> None:
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, AFTER)
    if row is not None and row.value:
        row.value = ""
        _event(db, actor, "round_after_off", "tool", 0)


def _after_live(db: Session, actor: str) -> FftRound | None:
    """A change Brett's round waited for is live: once none of them is still on its way, his round opens (it holds)."""
    from app.fft.host import ToolSetting

    st = after_state(db)
    if not st["on"]:
        return None
    if db.scalar(select(func.count()).select_from(FftIssue).where(FftIssue.state == "fixing", FftIssue.pr.in_(st["prs"]))):
        return None
    db.get(ToolSetting, AFTER).value = ""
    r = open_round(db, actor, st["user_id"], st["area_id"])
    _event(db, actor, "round_after_live", "round", r.id, area_id=st["area_id"])
    return r


def in_open_round(db: Session, area: FftArea) -> bool:
    """Is this area held by Brett's sitting (R11, lightened Nov 19): its own area, or for a round over all of them,
    every area with a check in his turn."""
    r = holding_round(db)
    if r is None:
        return False
    if r.area_id is not None:
        return r.area_id == area.id
    return any(check_state(db, c)["turn"] == "brett" for c in area_checks(db, area))


@dataclass
class Pick:
    area: FftArea | None
    why: str
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (what, why)
    blocker: bool = False
    item: FftItem | None = None  # (a Roadmap build that's next and has no plan of its own: its next step is Claude's)
    reason: str = "queue"  # (which rule picked it: blocker, scope, shipped_fix, quiet_claim, queue; tests and pages read this, never `why`)


def is_build(db: Session, it: FftItem, *, scope: FftScope | bool | None = False, areas: list[FftArea] | None = None) -> bool:
    """A Roadmap item in Development's queue (issue 62): its scope agreed (Brett's one OK) and not shipped, or a plan of
    its own still open (a build from before the Roadmap's scopes). `scope` and `areas`, when given, are its latest scope
    and its open areas read beforehand for many items at once (`queue_entries`; issue 94: a query each, every item)."""
    if it.standing or it.section not in ("now", "next", "later"):  # (paused waits on the Roadmap)
        return False
    sc = latest_scope(db, it) if scope is False else scope
    if sc is not None and sc.agreed_at is not None:
        return True
    if areas is None:
        areas = list(db.scalars(select(FftArea).where(FftArea.item_id == it.id, FftArea.archived.is_(False))))
    return any(area_turn(db, a) != "done" or area_open_issues(db, a) for a in areas)


def latest_scopes(db: Session, item_ids: list[int] | None) -> dict[int, FftScope]:
    """Each item's latest scope, in one read (`latest_scope` for many; None: every item's)."""
    if item_ids is not None and not item_ids:
        return {}
    q = select(FftScope.item_id, func.max(FftScope.version).label("v"))
    newest = (q.where(FftScope.item_id.in_(item_ids)) if item_ids is not None else q).group_by(FftScope.item_id).subquery()
    return {sc.item_id: sc for sc in db.scalars(select(FftScope).join(
        newest, (FftScope.item_id == newest.c.item_id) & (FftScope.version == newest.c.v)))}


def queue_entries(db: Session) -> list[tuple[str, FftItem | FftArea]]:
    """Development's one queue (issue 62, Brett's picks Nov 20, docs/mockups/one-development-queue/): every Product Area
    batch ("a", Fixes and polish's areas) and every Roadmap build ("i", `is_build`) in his one drag order (`queue_place`);
    any not placed yet after those, in the order they had: the batches, then the builds by the Roadmap's order."""
    rows: list[tuple[tuple, str, FftItem | FftArea]] = []
    standing = db.scalar(select(FftItem).where(FftItem.standing.is_(True)))
    if standing is not None:
        for n, a in enumerate(db.scalars(select(FftArea).where(FftArea.item_id == standing.id, FftArea.archived.is_(False)).order_by(FftArea.place, FftArea.id))):
            rows.append(((a.queue_place is None, a.queue_place or 0, 0, n), "a", a))
    builds = db.scalars(select(FftItem).where(FftItem.standing.is_(False), FftItem.section.in_(("now", "next", "later")))
                        .order_by(item_rank(), FftItem.place, FftItem.id))
    builds = list(builds)
    scopes = latest_scopes(db, [it.id for it in builds])
    open_areas: dict[int, list[FftArea]] = {it.id: [] for it in builds}
    for a in db.scalars(select(FftArea).where(FftArea.item_id.in_(list(open_areas)), FftArea.archived.is_(False)).order_by(FftArea.id)):
        open_areas[a.item_id].append(a)
    for n, it in enumerate(x for x in builds if is_build(db, x, scope=scopes.get(x.id), areas=open_areas[x.id])):
        rows.append(((it.queue_place is None, it.queue_place or 0, 1, n), "i", it))
    return [(k, x) for _, k, x in sorted(rows, key=lambda r: r[0])]


def order_queue(db: Session, actor: str, keys: list[str]) -> None:
    """Brett's drag on Development's queue: "a<id>" a batch, "i<id>" a build, in his order (issue 62)."""
    n = 0
    for k in keys:
        thing = db.get(FftArea if k[:1] == "a" else FftItem, int(k[1:])) if k[:1] in ("a", "i") and k[1:].isdigit() else None
        if thing is not None:
            n += 1
            thing.queue_place = n
    _event(db, actor, "queue_ordered", "queue", 0, order=keys[:100])


def hold_item(db: Session, actor: str, item: FftItem, held: bool = True) -> None:
    """A Roadmap build below Development's line (or back above it): Claude doesn't take it (issue 62)."""
    if item.held != held:
        item.held = held
        _event(db, actor, "item_held" if held else "item_let_go", "item", item.id)


def _areas_ready(db: Session, q, turn=None) -> list[FftArea]:
    """The areas of a query that are Claude's to take now: Claude's turn, not held, not in Brett's open round, open."""
    def item_ok(a: FftArea) -> bool:
        it = db.get(FftItem, a.item_id)
        return it is None or it.standing or not (it.held or it.next_whose == "brett")  # (a build Brett holds, or whose next step is his)

    return [a for a in db.scalars(q.where(FftArea.archived.is_(False)).distinct().order_by(FftArea.id))
            if not a.held and item_ok(a) and (turn or area_turn)(db, a) == "claude" and not in_open_round(db, a)]


def pick_next(db: Session) -> Pick:
    """R15: a blocker first (an issue that stops Brett's round); then an item Brett pressed Scope it on; otherwise Development's one queue from the top (issue 62:
    the Product Area batches and the Roadmap builds in his order), skipping a held row, a build whose next step is his and a
    plan in his open round or claimed by a session now; the first that's Claude's (`_ready`, the order the Board's Ready
    column shows too). A build with plans of its own is taken by its plan; one without, as itself (its next step)."""
    r = round_open(db)
    if r is not None:
        stop = db.scalar(select(FftIssue).join(FftTryIssue, FftTryIssue.issue_id == FftIssue.id)
                         .where(FftTryIssue.stops_round.is_(True), FftIssue.state.in_(("to_fix", "fixing"))))
        if stop is not None and stop.area_id:
            return Pick(db.get(FftArea, stop.area_id), f"Blocker: “{stop.title}” stops Brett's round.", blocker=True, reason="blocker")
    for it in scope_asked(db):  # (Scope it: Brett asked, so first after a blocker, Nov 21)
        return Pick(None, f"{it.title}: write its scope (Brett pressed Scope it)", item=it, reason="scope")
    skipped: list[tuple[str, str]] = []
    for p in _ready(db, skipped=skipped):
        p.skipped = skipped
        return p
    return Pick(None, "Nothing is Claude's turn.", skipped)


# ------------------------------------------------------------------ questions (R13)


def ask(db: Session, actor: str, *, about: str, about_id: int | None, text: str, choices: list[dict] | None = None,
        mine: int | None = None, doc_path: str = "", doc_version: str = "", item_id: int | None = None,
        from_scope: int | None = None) -> FftQuestion:
    """A question for Brett. One about a Roadmap item, or naming one (`item_id`), is a decision on that item (Roadmap item
    55: one decision per ask, owned by its item): asked once, answered once, shown under its Needs you. A decision may
    offer a single choice (Claude's suggestion) or none, since it can always be answered in words."""
    if about not in ("issue", "check", "area", "document", "review", "item"):
        raise RuleError("bad", "About an issue, a check, an area, a document, a review's run, or a Roadmap item.")
    if not text.strip():
        raise RuleError("bad", "Ask something.")
    if about == "item":
        item_id = about_id
    if about == "area" and about_id and item_id is None:  # (an area of a Roadmap build: a decision on its item)
        area = db.get(FftArea, about_id)
        owner = db.get(FftItem, area.item_id) if area is not None and area.item_id else None
        item_id = owner.id if owner is not None and not owner.standing else None
    if item_id is not None and db.get(FftItem, item_id) is None:
        raise RuleError("bad", "There's no such Roadmap item.")
    choices = choices or []
    if choices and not (1 if item_id else 2) <= len(choices) <= 4:
        raise RuleError("bad", "Two to four answers to tap.")
    if mine is not None and not 0 <= mine < len(choices):
        raise RuleError("bad", "Your pick is one of the answers.")
    if about == "document" and not doc_path:
        raise RuleError("bad", "A decision names its document.")
    if doc_path:  # (whatever it's about, the mockup it asks on: one Backstage › Documents lists, so For you can open it)
        from app.fft.host import doc_id, find

        sent = db.scalar(select(FftSentDoc.id).where(FftSentDoc.source == doc_path))  # (sent this moment: before the list's cache sees it)
        if find(doc_id(doc_path)) is None and sent is None:
            raise RuleError("bad", "That document isn't in docs/library.json, nor sent to askdnd (feedback.py page send).")
    q = FftQuestion(about=about, about_id=about_id, text=text.strip(), choices=choices, mine=mine, doc_path=doc_path, doc_version=doc_version,
                    item_id=item_id, from_scope=from_scope)
    db.add(q)
    db.flush()
    if about == "issue" and about_id:
        issue = db.get(FftIssue, about_id)
        if issue is not None and issue.state in ("to_fix", "fixing"):
            _set_issue(db, actor, issue, "asks", "issue_asks", question=q.id)
    if about == "check" and about_id:
        c = db.get(FftCheck, about_id)
        if c is not None:
            c.asks = True
    _event(db, actor, "question_asked", "question", q.id, about=about, about_id=about_id, item=item_id)
    return q


def _close_decisions(db: Session, actor: str, item: FftItem, why: str, scope_only: bool = False) -> None:
    """An item's open decisions withdrawn, saying why: superseded by a new scope version (its scope's only), left open
    at Brett's OK, or the item shipped or not done (the review of #612: none waits on him for an item that has moved on)."""
    q = select(FftQuestion).where(FftQuestion.item_id == item.id, FftQuestion.answered_at.is_(None)).with_for_update()
    if scope_only:
        q = q.where(FftQuestion.from_scope.is_not(None))
    for d in db.scalars(q):
        withdraw(db, actor, d, why)


def decisions(db: Session, item: FftItem, open_only: bool = True) -> list[FftQuestion]:
    """An item's decisions, oldest first: the open ones (Needs you), or all of them (the Why tab's Decided). A withdrawn
    one is never shown."""
    q = select(FftQuestion).where(FftQuestion.item_id == item.id).order_by(FftQuestion.id)
    if open_only:
        q = q.where(FftQuestion.answered_at.is_(None))
    return [x for x in db.scalars(q) if not (x.answer_text or "").startswith("Withdrawn:")]


def answer(db: Session, actor: str, q: FftQuestion, *, choice: int | None, text: str = "", user_id: int | None = None,
           picks: list | None = None) -> None:
    """R13: the answer names its question, so a newer one can't take it; it moves the thing back to Claude. `picks`: the
    picks made on its mockup, saved from inside askdnd, which answer it on their own (Brett's round, Nov 18)."""
    if q.answered_at is not None:
        raise RuleError("stale", "It's already answered.")
    if choice is None and not text.strip() and not picks:
        raise RuleError("bad", "Pick an answer or write one.")
    if choice is not None and not 0 <= choice < len(q.choices or []):
        raise RuleError("bad", "That isn't one of its answers.")
    q.answer_choice, q.answer_text, q.answered_at, q.answered_by = choice, text.strip(), now(), user_id
    if picks:
        q.picks = picks
        if q.picked_version is None and q.doc_path:  # (the mockup's version they were made on; a draft's was kept when drafted: piece 3)
            q.picked_version = doc_version(db, q.doc_path)
    _settled(db, actor, q)
    _event(db, actor, "question_answered", "question", q.id, choice=choice)


def withdraw(db: Session, actor: str, q: FftQuestion, why: str) -> None:
    """Nothing superseded waits on Brett (Nov 19): a question a later pick or mockup has answered or replaced is
    withdrawn by Claude with why. It leaves For you as an answer would, and its issue or check moves on the same way."""
    if q.answered_at is not None:
        raise RuleError("stale", "It's already answered.")
    if not why.strip():
        raise RuleError("bad", "Say why it's withdrawn.")
    q.answer_text, q.answered_at, q.answered_by = "Withdrawn: " + why.strip(), now(), None
    _settled(db, actor, q)
    _event(db, actor, "question_withdrawn", "question", q.id)


def _settled(db: Session, actor: str, q: FftQuestion) -> None:
    """A question no longer waits: its issue goes back to where it was when Claude asked, once nothing else waits on it;
    its check stops asking."""
    if q.about == "issue" and q.about_id:
        issue = db.get(FftIssue, q.about_id)
        if issue is not None and issue.state == "asks":
            open_q = db.scalar(select(func.count()).select_from(FftQuestion).where(FftQuestion.about == "issue", FftQuestion.about_id == issue.id,
                                                                                   FftQuestion.answered_at.is_(None), FftQuestion.id != q.id))
            if not open_q:  # (back to where it was when Claude asked: a fix under way stays under way, so it goes live
                # with its merge; the review of PR #417)
                asked = db.scalar(select(FftEvent.data).where(FftEvent.thing == "issue", FftEvent.thing_id == issue.id,
                                                              FftEvent.kind == "issue_asks").order_by(FftEvent.id.desc()))
                back = (asked or {}).get("from")
                _set_issue(db, actor, issue, back if back in ("to_fix", "fixing") else "to_fix", "issue_answered", question=q.id)
                live = db.scalar(select(FftPull).where(or_(FftPull.issue_id == issue.id, _names_pull_any(issue.pr or "")), FftPull.live_at.is_not(None))
                                 .order_by(FftPull.live_at.desc()).limit(1))
                if live is not None and issue.state in ("fixing", "to_fix") and issue.pr:  # (its fix went live while it
                    fix_live(db, actor, issue, live.merge_commit or "")  # asked: release_live skipped it; issue 137)
    if q.about == "check" and q.about_id:
        c = db.get(FftCheck, q.about_id)
        if c is not None:
            c.asks = False
    if q.about == "review" and q.about_id:  # (a review that waited on him carries on: Roadmap item 46)
        db.execute(func.pg_advisory_xact_lock(REVIEW_LOCK))  # (one move at a time with its session's own: issue 287)
        run = db.get(FftReviewRun, q.about_id)
        if run is not None and run.state == "waiting" and run.question_id == q.id:
            from app.fft import reviews

            held = reviews.holding_run(db)  # (another started after two hours' wait: this one waits its turn again, issue 245)
            _review_state(db, actor, run, "asked" if held is not None and held.id != run.id else "running", question=q.id)


# ------------------------------------------------------------------ listeners (T8)

SETTLE = timedelta(seconds=5)  # read only events this old, so one saved out of order isn't skipped
INBOX_PAGE = 500  # (events an inbox reads at a time)


def listener(db: Session, name: str, area_id: int | None = None) -> FftListener:
    li = db.scalar(select(FftListener).where(FftListener.name == name))
    if li is None:
        li = FftListener(name=name[:60], area_id=area_id)
        db.add(li)
        db.flush()
    elif area_id is not None and li.area_id != area_id:  # (one made before it said its area hears only that area now)
        li.area_id = area_id
    return li


QUIET_THINGS = frozenset({"pull"})  # (kept on the record, never in an inbox: GitHub reports every test run, Nov 24)
# askdnd's own bookkeeping, kept on the record and never in an inbox (item 42's step, Nov 24: the listener woke for
# "Area 19: unlocked" each time a pull request opened, and for "Page 7: landed" each deploy): a claim taken or let go,
# and a sent page whose repo copy went live. What Claude must act on reaches it as a gap instead.
QUIET_KINDS = frozenset({"area_locked", "area_unlocked", "page_landed", "push_sent"})  # (a push askdnd sent: on the record only)


def heard(e: FftEvent, listener_actor: str) -> bool:
    """Whether an inbox shows this event: not what the listener did itself (nor another session of its own, "claude:…",
    claiming or sending a page), nothing that only keeps the record (a pull request's every change: a red one or one that
    conflicts reaches Claude as a gap instead; a claim taken or let go; a sent page landing), and a scheduled job only when it failed (Nov 24: the listener woke every
    few minutes for GitHub's routine reports)."""
    if e.actor == listener_actor or e.actor.split(":", 1)[0] == listener_actor or e.thing in QUIET_THINGS or e.kind in QUIET_KINDS:
        return False
    return not (e.kind == "job_ran" and (e.data or {}).get("result") != "failed")


def _heard(db: Session, li: FftListener) -> None:
    """A listener asked just now. When no listener had asked for LISTENING_BREAK, listening begins again here: kept as
    LISTENING_SINCE, so Handoffs' claude.ai look is due 15 minutes from now, not from a look before the break."""
    from app.fft.host import ToolSetting

    t = now()
    last = db.scalar(select(func.max(FftListener.heard_at)))
    if last is None or t - last >= LISTENING_BREAK:
        row = db.get(ToolSetting, LISTENING_SINCE) or ToolSetting(key=LISTENING_SINCE)
        row.value = t.isoformat()
        db.add(row)
    li.heard_at = t


def unread(db: Session, li: FftListener, peek: bool = False, actor: str = "") -> list[FftEvent]:
    """What this listener hasn't read (one area's only, for an area's own chat); marked read unless `peek`. `actor`: the
    listener's own, whose events `heard` drops, dropped here in the query too (issue 141: 500 of its own first, and a
    peek never moved past them, so the note after them was never heard)."""
    q = select(FftEvent).where(FftEvent.id > li.read_id, FftEvent.at <= func.now() - SETTLE,
                               FftEvent.thing.not_in(QUIET_THINGS), FftEvent.kind.not_in(QUIET_KINDS)).order_by(FftEvent.id)  # (in the query: a page of 500 quiet ones would hide what's after them)
    if actor:
        q = q.where(FftEvent.actor != actor, ~FftEvent.actor.startswith(actor + ":", autoescape=True),  # (as `heard` reads it)
                    or_(FftEvent.kind != "job_ran", FftEvent.data["result"].astext == "failed"))
    if li.area_id is not None:
        q = q.where(FftEvent.area_id == li.area_id)
    rows = list(db.scalars(q.limit(INBOX_PAGE)))
    _heard(db, li)
    if rows and not peek:
        li.read_id = rows[-1].id
    return rows


# ------------------------------------------------------------------ pull requests, as GitHub reports them
#
# Item 39, A sturdier loop (scope v4, Brett's OK Nov 24): askdnd learns from GitHub itself, so no pull request goes
# unrecorded and none has to be remembered. GitHub runs scripts/github_report.py on each pull request event, each test
# run and each push to main, and it sends what it sees; a whole list of the open ones (`snapshot`) also closes any this
# record still holds open. Each is linked to its work: by its branch name first (`a12-…` an area, `i110-…` an issue,
# `r39-…` a Roadmap item: the name a claim gives it), else by an issue that names it. One with nothing behind it is
# Upkeep (Dependabot's always are): no pull request without a card.

PULL_STATES = ("open", "merged", "closed")
PULL_TESTS = ("", "running", "passed", "failed")
PULL_FIELDS = ("title", "branch", "by_bot", "state", "tests", "merge_state", "auto_merge", "head", "merge_commit", "base")
_BRANCH_MARK = re.compile(r"^([air])(\d{1,7})-")


def _names_pull(column, number: int):
    """A link column that names this pull request (…/pull/480, …/pull/480/files, …/pull/480#…), never /pull/4800."""
    tail = f"/pull/{number}"
    return or_(column.like(f"%{tail}"), column.like(f"%{tail}/%"), column.like(f"%{tail}#%"))


def _names_pull_any(link: str):
    """FftPull rows this issue's pull request link names (…/pull/480 in its `pr`), or none."""
    m = re.search(r"/pull/(\d+)(?:$|[/#?])", link or "")
    return FftPull.number == int(m.group(1)) if m else FftPull.id == 0


def pull_link(db: Session, p: FftPull) -> tuple[int | None, int | None, int | None]:
    """The work a pull request is for: (issue, area, item), each None when it has none."""
    issue = area = item = None
    m = _BRANCH_MARK.match(p.branch or "")
    if m:
        kind, n = m.group(1), int(m.group(2))
        issue = db.get(FftIssue, n) if kind == "i" else None
        area = db.get(FftArea, n) if kind == "a" else None
        item = db.get(FftItem, n) if kind == "r" else None
    if not (issue or area or item):
        issue = db.scalar(select(FftIssue).where(_names_pull(FftIssue.pr, p.number)).order_by(FftIssue.id))
    if issue is not None and area is None and issue.area_id:
        area = db.get(FftArea, issue.area_id)
    if area is not None and item is None:
        item = db.get(FftItem, area.item_id)
    return (issue.id if issue else None, area.id if area else None, item.id if item else None)


def _pull_value(field_: str, raw):
    if field_ in ("by_bot", "auto_merge"):
        return bool(raw)
    v = str(raw or "").strip()
    if field_ == "state" and v not in PULL_STATES:
        raise RuleError("bad", f"state: one of {', '.join(PULL_STATES)}")
    if field_ == "tests" and v not in PULL_TESTS:
        raise RuleError("bad", f"tests: one of {', '.join(x or '(none)' for x in PULL_TESTS)}")
    if field_ in ("head", "merge_commit") and v and not re.fullmatch(r"[0-9a-f]{7,40}", v):
        raise RuleError("bad", f"{field_}: a commit's id")
    if field_ == "base":
        return v[:200] or "main"
    return v.lower() if field_ == "merge_state" else v


def _when(raw) -> datetime | None:
    """GitHub's time (ISO 8601, "Z" for UTC), or None when it sent none."""
    if raw in (None, ""):
        return None
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        raise RuleError("bad", "closed_at: a time GitHub gives (ISO 8601)") from None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def pulls_seen(db: Session, actor: str, rows: list[dict], snapshot: bool = False) -> list[FftPull]:
    """What GitHub reports: each pull request as it is now (`number` and the PULL_FIELDS; `updated`: brought up to date
    with main just now, which only an older reporter sent: since Nov 24 Claude does it, a gap); `closed_at`: when a closed one closed). With `snapshot`, `rows` are all the open ones, so one this record holds open that isn't among
    them has closed. Each change is an event (the round trip reads them)."""
    seen, clean, out, at = set(), [], [], now()
    for r in rows:  # (all checked before any is kept: a report with one bad row changes nothing)
        try:
            number = int(r.get("number"))
        except (TypeError, ValueError):
            raise RuleError("bad", "number: a pull request's number") from None
        if number <= 0 or number in seen:
            raise RuleError("bad", f"number {number}: once each, above 0")
        seen.add(number)
        vals = {f: _pull_value(f, r[f]) for f in PULL_FIELDS if f in r}
        clean.append((number, {f: v[:200] if isinstance(v, str) else v for f, v in vals.items()}, bool(r.get("updated")), _when(r.get("closed_at"))))
    for number, vals, updated, closed_at in clean:
        p = db.scalar(select(FftPull).where(FftPull.number == number))
        fresh = p is None
        if fresh:
            p = FftPull(number=number)
            db.add(p)
        changed = {}
        for f, v in vals.items():
            if fresh or getattr(p, f) != v:
                changed[f] = v
                setattr(p, f, v)
        if updated:
            p.updated_by_askdnd_at = at
            changed["updated"] = True
        if p.state == "open":
            p.closed_at = None  # (reopened)
        elif closed_at is not None:
            p.closed_at = closed_at  # (GitHub's own time wins: the order of merges says what's inside a deploy)
        elif p.closed_at is None:
            p.closed_at = at
        link = pull_link(db, p)
        if link != (p.issue_id, p.area_id, p.item_id):
            p.issue_id, p.area_id, p.item_id = link
            changed["link"] = list(link)
        p.reported_at = at
        db.flush()
        if fresh and p.state == "open":
            _pull_opened(db, actor, p)
        if fresh or changed:
            _event(db, actor, "pull_new" if fresh else "pull_changed", "pull", p.id, area_id=p.area_id, number=number,
                   **({"to": p.state} if "state" in changed or fresh else {}), changes={k: v for k, v in changed.items() if k != "title"})
        if "state" in changed and p.state == "closed":
            _mini_let_go(db, actor, p)
        elif "state" in changed and p.state == "open":
            _mini_again(db, actor, p)
        out.append(p)
    if snapshot:
        for p in db.scalars(select(FftPull).where(FftPull.state == "open", FftPull.number.not_in(seen or {0}))):
            p.state, p.closed_at = "closed", at
            _event(db, actor, "pull_changed", "pull", p.id, area_id=p.area_id, number=p.number, to="closed", changes={"state": "closed", "missing": True})
            _mini_let_go(db, actor, p)
    return out


def _mini_again(db: Session, actor: str, p: FftPull) -> None:
    """A pull request reopened after its close let its plan's Mac Mini run go: owed again (the review of #594)."""
    area = db.get(FftArea, p.area_id) if p.area_id else None
    if area is None or mini_owed(area):
        return
    if db.scalar(select(FftEvent.id).where(FftEvent.kind == "area_mini_let_go", FftEvent.thing_id == area.id,
                                           FftEvent.data["pull"].as_integer() == p.number).limit(1)) is not None:
        want_mini(db, actor, area, area.mini_why or f"Pull request {p.number} reopened")


def _mini_let_go(db: Session, actor: str, p: FftPull) -> None:
    """Issue 208: a pull request closed without merging takes its owed Mac Mini run with it, once its plan has no other
    on its way (a later one that touches the bridge asks again), so the plan never holds every later fix."""
    area = db.get(FftArea, p.area_id) if p.area_id else None
    if area is None or not mini_owed(area):
        return
    if db.scalar(select(FftPull.id).where(FftPull.area_id == area.id, FftPull.id != p.id,
                                          (FftPull.state == "open") | ((FftPull.state == "merged") & FftPull.live_at.is_(None))).limit(1)) is not None:
        return
    area.mini_wanted_at = None
    _event(db, actor, "area_mini_let_go", "area", area.id, area_id=area.id, pull=p.number)


def _pull_opened(db: Session, actor: str, p: FftPull) -> None:
    """A new pull request: its work's claim is released (Building → Shipping), or, for work nobody claimed, it's marked
    unclaimed (a gap). Dependabot's and Upkeep are no one's to claim."""
    if p.by_bot or pull_upkeep(p):
        return
    plans = [db.get(FftArea, p.area_id)] if p.area_id else list(db.scalars(select(FftArea).where(FftArea.item_id == (p.item_id or 0))))
    held = [a for a in plans if a is not None and a.lock_owner]  # (a lapsed claim too: left on, it led Ready as "went
    for a in held:  # quiet" while its pull request was under review; issue 139)
        a.lock_owner, a.lock_until = "", None
        _event(db, actor, "area_unlocked", "area", a.id, area_id=a.id, by_pull=p.number)
    if not held:
        p.unclaimed = True


def pull_upkeep(p: FftPull) -> bool:
    """Nothing behind it: an Upkeep card of its own."""
    return not (p.issue_id or p.area_id or p.item_id)


# Deploys mark themselves live (item 39, 2 of 4; scope v4, Brett's OK Nov 24). main only changes through pull requests, so
# the version askdnd.ai runs is a pull request's merge commit, and every pull request merged into main up to it is inside it
# (one merged into another branch rides in with the one that carried that branch into main: issue 248).
# app/main.py asks once a new version has run a minute (Railway has switched to it by then), and every GitHub report
# asks again, so one merged just before the deploy is caught too. Each one released once: its issues become ready to
# try (R4) and the checks that waited for it reach For you. It only adds: after a rollback in Railway, what was released
# stays released until the rollback rule runs (R9, `rollback`); a version no pull request askdnd knows is a gap.

def version_pull(db: Session, version: str) -> FftPull | None:
    """The merged pull request whose merge commit is this version (askdnd.ai's commit, full or shortened), if GitHub has
    reported it."""
    version = (version or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,40}", version):
        return None
    return next((p for p in db.scalars(select(FftPull).where(FftPull.state == "merged", FftPull.merge_commit != ""))
                 if p.merge_commit.startswith(version) or version.startswith(p.merge_commit)), None)


def release_live(db: Session, actor: str, version: str) -> dict:
    """Release every merged pull request inside `version` (askdnd.ai's commit) not released yet. Returns what it did."""
    version = (version or "").strip().lower()
    out = {"live": [], "issues": [], "checks": []}
    if not re.fullmatch(r"[0-9a-f]{7,40}", version):
        return out
    anchor = version_pull(db, version)
    if anchor is None or anchor.closed_at is None:
        return out  # (GitHub hasn't said which pull request it is yet: its next report asks again)
    at = now()
    mains = list(db.scalars(select(FftPull).where(FftPull.state == "merged", FftPull.live_at.is_(None), FftPull.closed_at <= anchor.closed_at,
                                                  FftPull.base == "main")
                            .order_by(FftPull.closed_at).with_for_update(skip_locked=True)))  # (one released by a release running now is skipped)
    stacked, todo = [], [(p.branch, p.closed_at) for p in mains if p.branch]  # (issue 248: one merged into another branch goes live with what carried it into main)
    while todo:
        branch, by = todo.pop()
        for q in db.scalars(select(FftPull).where(FftPull.state == "merged", FftPull.live_at.is_(None), FftPull.base == branch,
                                                  FftPull.closed_at <= by).with_for_update(skip_locked=True)):  # (only what was in it when it merged)
            if q not in stacked and q not in mains:
                stacked.append(q)
                if q.branch:
                    todo.append((q.branch, by))
    for p in mains + stacked:
        p.live_at = at
        _event(db, actor, "pull_live", "pull", p.id, area_id=p.area_id, number=p.number, commit=version[:40])
        out["live"].append(p.number)
        for i in db.scalars(select(FftIssue).where(or_(FftIssue.id == (p.issue_id or 0), _names_pull(FftIssue.pr, p.number)),
                                                   FftIssue.state.in_(("fixing", "to_fix"))).order_by(FftIssue.id)):
            fix_live(db, actor, i, version)
            out["issues"].append(i.id)
        waits = [w.pr for w in db.scalars(select(FftCheckWait).where(_names_pull(FftCheckWait.pr, p.number)))]
        out["checks"] += deployed(db, actor, waits)
    return out


# ------------------------------------------------------------------ claims (item 39, 3 of 4; scope v4, Brett's OK Nov 24)
#
# Claude doesn't choose its work: it asks askdnd, which hands over the top of Ready (`pick_next`) and records the claim
# (the area's lock: one at a time). The session's own listener renews it (`heartbeat`, from its inbox and wait, which
# run in the background all the while it works), so a claim lapses only when the session stops; a lapsed one goes back to the front of Ready. Opening the pull request
# releases it (Building → Shipping, `pulls_seen`); one opened for work nobody claimed is a gap (`unclaimed`).

def claim(db: Session, owner: str, area: FftArea | None = None) -> tuple[FftArea | None, str, bool]:
    """(the claimed area, why it's next, whether it was already this owner's). One at a time: an owner holding a live
    claim gets it back. `area`: claim this one by hand (work already under way)."""
    held = db.scalar(select(FftArea).where(FftArea.lock_owner == owner[:60], FftArea.lock_until > now()))
    if held is not None and (area is None or area.id == held.id):
        return held, "Still yours: one piece at a time", True
    if area is None:
        pick = pick_next(db)
        area = pick.area
        if area is None and pick.item is not None and pick.reason == "scope":  # (writing a scope is no build: no plan
            return None, pick.why, False  # made or locked for it; issue 140)
        if area is None and pick.item is not None:  # (a build with no plan yet: its plan is made now)
            area = new_area(db, owner, pick.item, f"{pick.item.title}: the build"[:80])
            db.flush()
        if area is None:
            return None, pick.why, False
        why = pick.why
    else:
        why = f"Claimed by hand: {area.title}"
    lock_area(db, owner, area)
    for p in db.scalars(select(FftPull).where(or_(FftPull.area_id == area.id, (FftPull.item_id == area.item_id) & FftPull.area_id.is_(None)),
                                              FftPull.unclaimed.is_(True), FftPull.state == "open")):
        p.unclaimed = False
    return area, why, False


def heartbeat(db: Session, owner: str) -> int:
    """A session checked in (its listener's inbox or wait, `owner` "claude:<listener>"): its own live claim runs another
    LOCK from now; another session's never does. Writes only when it has under 19 minutes left, so a burst of calls costs
    one write. A claim already lapsed stays lapsed: it's back in Ready."""
    from sqlalchemy import update as _update

    soon = now() + LOCK - timedelta(minutes=1)
    got = db.execute(_update(FftArea).where(FftArea.lock_owner == owner[:60], FftArea.lock_until > now(), FftArea.lock_until < soon)
                     .values(lock_until=now() + LOCK))
    return got.rowcount or 0


def ready_areas(db: Session, turn=None) -> list[tuple[FftArea, str, str]]:
    """Ready, in the order Claude takes it (item 39, the Board's Ready column): each area Claude may take now, with the
    rule that put it there (Pick.reason) and its one line of why. The same order `pick_next` takes (`_ready`, one place;
    the backend look-back's LB4), after a blocker and Scope it, which hand over first and aren't plans in the queue."""
    out: list[tuple[FftArea, str, str]] = []
    for p in _ready(db, turn):
        if p.area is not None:
            why = {"shipped_fix": "A fix to what just shipped: your try found it",
                   "quiet_claim": "Back from a claim that went quiet: first in line"}.get(p.reason)
            out.append((p.area, p.reason, why or f"Your order: {len(out) + 1}" + (f" ({p.item.title})" if p.item else "")))
    return out


def _ready(db: Session, turn=None, skipped: list[tuple[str, str]] | None = None):
    """Ready work in the one order Claude takes it, as Picks: a fix to what just shipped, then a claim that went quiet,
    then Development's queue from the top (Brett's order): a batch, or a build's plans, each Claude's turn, not held, not
    in his open round and not claimed by a session right now; a build with no plan Claude may take is itself, once its
    scope is agreed (its next step). `skipped` collects what was passed over and why (R15)."""
    skipped = skipped if skipped is not None else []
    turn_of = turn or area_turn
    seen: set[int] = set()

    def claimed(a: FftArea) -> bool:
        return bool(a.lock_owner and a.lock_until and a.lock_until > now())

    shipping = set(db.scalars(select(FftPull.area_id).where(FftPull.state == "open", FftPull.area_id.is_not(None))))
    # (an area whose pull request is open is Shipping, not Ready: claim handed it back; issue 139)

    for a in _areas_ready(db, select(FftArea).join(FftIssue, FftIssue.area_id == FftArea.id)
                          .where(FftIssue.origin_try_id.isnot(None), FftIssue.state.in_(("to_fix", "fixing"))), turn):
        if a.id not in seen and not claimed(a) and a.id not in shipping:
            seen.add(a.id)
            yield Pick(a, f"A fix to what just shipped: {a.title} (a try of Brett's found it)", reason="shipped_fix")
    for a in _areas_ready(db, select(FftArea).where(FftArea.lock_owner != "", FftArea.lock_until <= now()), turn):
        if a.id not in seen and a.id not in shipping:
            seen.add(a.id)
            yield Pick(a, f"Back from a claim that went quiet: {a.title}", reason="quiet_claim")

    def plan_ok(area: FftArea, name: str) -> bool:
        if area.id in seen or turn_of(db, area) != "claude":
            return False
        if area.id in shipping:
            skipped.append((name, "its pull request is open"))
            return False
        if area.held:  # (below Development's line: Brett holds it)
            skipped.append((name, "held below the line"))
            return False
        if in_open_round(db, area):
            skipped.append((name, "in Brett's open round"))
            return False
        if claimed(area):
            skipped.append((name, "claimed by a session now"))
            return False
        return True

    for kind, x in queue_entries(db):
        if kind == "a":
            if plan_ok(x, x.title):
                seen.add(x.id)
                yield Pick(x, x.title)
            continue
        if x.held:
            skipped.append((x.title, "held below the line"))
            continue
        if x.next_whose == "brett":
            skipped.append((x.title, f"its next step is Brett's ({x.next_step})" if x.next_step else "its next step is Brett's"))
            continue
        took = taken = has_plans = False
        for a in db.scalars(select(FftArea).where(FftArea.item_id == x.id, FftArea.archived.is_(False)).order_by(FftArea.place, FftArea.id)):
            has_plans = True
            taken = taken or claimed(a)
            if plan_ok(a, f"{x.title} › {a.title}"):
                seen.add(a.id)
                took = True
                yield Pick(a, f"{x.title} › {a.title}", item=x)
        if took or taken:
            continue  # (its plans are Ready, or one is being built now: not a second plan for the same build)
        if has_plans:  # (plans none of which is Claude's turn now: never an empty second plan beside them; issue 140)
            skipped.append((x.title, "its plans aren't Claude's turn"))
            continue
        sc = latest_scope(db, x)
        if sc is not None and sc.agreed_at is not None:
            yield Pick(None, f"{x.title}: {x.next_step or 'write its steps'}", item=x)


# ------------------------------------------------------------------ pages sent without a merge (item 39, scope v7)

PAGE_KINDS = ("guide", "plan", "design", "earlier")
PAGE_FILES = (".html", ".md", ".css", ".js", ".json", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".woff2")
PAGE_FILE_MAX = 3_000_000  # bytes, each
PAGE_TOTAL_MAX = 12_000_000
PAGE_FILES_MAX = 60


def page_home(source: str) -> str:
    """The folder a sent page's files may be in, under docs/ without the "docs/": a mockup's own folder
    (mockups/<name>/), a design's folder (its source, ending /), or for a page in a shared folder (docs/, artifacts/)
    only the page itself."""
    rel = source.removeprefix("docs/")
    parts = rel.split("/")
    if rel.endswith("/"):
        return rel
    if len(parts) >= 3 and parts[0] == "mockups":
        return f"mockups/{parts[1]}/"
    return rel


def send_page(db: Session, actor: str, entry: dict, files: dict[str, bytes]) -> FftSentDoc:
    """A page Claude sends before its repo copy lands (Brett, Nov 24: "pushing transactional, data-only items without a
    PR and a merge"): its Documents entry and its files, kept until the repo's copy is newer. Only ever opened in
    Documents' sealed frame (app/documents.py), never run by askdnd; sending again replaces what was sent."""
    from app.fft.host import documents

    source = str(entry.get("source") or "")
    rel = source.removeprefix("docs/")
    if not source.startswith("docs/") or not documents.safe(rel.rstrip("/")) or not rel.endswith(("/", ".html", ".md")):
        raise RuleError("bad", "A page's source is its docs/ path: an .html or .md file, or a design's folder ending /.")
    if entry.get("kind") not in PAGE_KINDS:
        raise RuleError("bad", "Its kind is one of " + ", ".join(PAGE_KINDS) + ".")
    clean = {k: str(entry.get(k) or "")[:n] for k, n in (("title", 120), ("kind", 10), ("status", 120), ("date", 20), ("what", 1200), ("link", 200))}
    if not clean["title"]:
        raise RuleError("bad", "A page needs its title.")
    if clean["link"] and not re.fullmatch(r"https://claude\.ai/(?:code/)?artifact/[A-Za-z0-9_-]+", clean["link"]):
        raise RuleError("bad", "Its link is its claude.ai artifact address, or nothing.")
    home = page_home(source)
    if not files or len(files) > PAGE_FILES_MAX:
        raise RuleError("bad", f"Send the page's files: one to {PAGE_FILES_MAX}.")
    for path, body in files.items():
        inside = path == home if not home.endswith("/") else path.startswith(home)
        if not inside or not documents.safe(path) or not path.lower().endswith(PAGE_FILES):
            raise RuleError("bad", f"{path}: a sent page's files are in its own folder ({home}), of the kinds a page uses.")
        if len(body) > PAGE_FILE_MAX:
            raise RuleError("bad", f"{path} is over {PAGE_FILE_MAX // 1_000_000} MB.")
    if sum(len(b) for b in files.values()) > PAGE_TOTAL_MAX:
        raise RuleError("bad", f"A page's files come to at most {PAGE_TOTAL_MAX // 1_000_000} MB.")
    if not rel.endswith("/") and rel not in files and documents.inside_docs(rel) is None:
        raise RuleError("bad", "Send the page itself with its files.")
    at = now()
    doc = db.scalar(select(FftSentDoc).where(FftSentDoc.source == source))
    if doc is None:
        doc = FftSentDoc(source=source)
        db.add(doc)
    doc.entry, doc.sent_at = clean, at
    for gone in db.scalars(select(FftSentFile).where(FftSentFile.path.not_in(list(files)))):  # (a send replaces the page whole)
        if (gone.path.startswith(home) if home.endswith("/") else gone.path == home):
            db.delete(gone)
    for path, body in files.items():
        f = db.scalar(select(FftSentFile).where(FftSentFile.path == path))
        if f is None:
            f = FftSentFile(path=path, body=body, digest="")
            db.add(f)
        f.body, f.digest, f.sent_at = body, hashlib.sha256(body).hexdigest(), at
    whole = hashlib.sha256(b"".join(p.encode() + b"\0" + hashlib.sha256(files[p]).digest() for p in sorted(files))).hexdigest()
    last = db.scalar(select(FftDocVersion).where(FftDocVersion.doc == source).order_by(FftDocVersion.n.desc()))
    if last is None or last.digest != whole:  # (a send that changes it is its next version, kept: piece 3)
        db.add(FftDocVersion(doc=source, n=(last.n if last else 0) + 1, digest=whole, body=files.get(rel) or files.get(rel + "index.html"), sent_at=at))  # (a folder's: its index page)
    db.flush()
    _event(db, actor, "page_sent", "page", doc.id, source=source, title=clean["title"], files=sorted(files))
    documents.invalidate()
    return doc


def doc_version(db: Session, doc: str) -> int:
    """A mockup's version now: the number of its latest send (0 for one only ever in the repo)."""
    return db.scalar(select(func.max(FftDocVersion.n)).where(FftDocVersion.doc == doc)) or 0


def prune_landed_pages(db: Session, actor: str = "askdnd") -> list[str]:
    """After a deploy: a sent file the repo now has the same is removed, and a sent entry the repo lists the same, with
    none of its files still waiting, too, so the repo's copy (and any later change to it) is the one shown. Returns the
    sources that landed. Run in a deploy's first minute (app/main.py `release_now`)."""
    from app.fft.host import documents

    left = []
    for f in db.scalars(select(FftSentFile)):
        if documents.repo_digest(f.path) == f.digest:
            db.delete(f)
        else:
            left.append(f.path)
    repo = {e["source"]: e for e in documents.repo_library()}
    landed = []
    for d in db.scalars(select(FftSentDoc)):
        home = page_home(d.source)
        waiting = any(p == home if not home.endswith("/") else p.startswith(home) for p in left)
        if d.source in repo and documents.same_entry(d.entry or {}, repo[d.source]) and not waiting:
            _event(db, actor, "page_landed", "page", d.id, source=d.source)
            db.delete(d)
            landed.append(d.source)
    db.flush()
    documents.invalidate()
    return landed


# ------------------------------------------------------------------ comments and picks in either place (item 39, 6 of 6)
# Brett, Nov 24: "I would like to be able to make updates in either place and have them merge" (his pick A on Pages and
# comments, both places). Only a Claude session can reach claude.ai, so Claude brings claude.ai's comments and picks in
# when it checks in (each turn, when askdnd wakes it, on Send to Claude, at least every 10 minutes while listening) and
# hands askdnd's out to the page's own store. Each copy keeps where it was made, so nothing is brought in twice.

def doc_question(db: Session, doc: str, open_only: bool) -> FftQuestion | None:
    """The newest question asking about a mockup (its open one, with `open_only`)."""
    q = select(FftQuestion).where(FftQuestion.doc_path == doc)
    if open_only:
        q = q.where(FftQuestion.answered_at.is_(None))
    return db.scalar(q.order_by(FftQuestion.id.desc()))


def picks_said(picks: list, where: str = "") -> str:
    return f"Picks{where}: " + "; ".join(f"{p.get('label') or p.get('value')}" for p in picks if p.get("value"))


def answer_notes(text: str) -> str:
    """A picks answer's own notes: the answer is the picks line ("Picks: …", "Picks (on claude.ai): …"), then his notes,
    then the comments that went with them (and, when picks were changed on claude.ai, what they were before). The one
    reader of that shape: the picks form and claude.ai's copy both ask it (the end-of-day review, Nov 25: three
    readers had drifted, and one showed the picks line as notes)."""
    rest = (text or "").split("\n\n", 1)[1] if "\n\n" in (text or "") else ""
    for mark in ("Comments on the mockup:", "Before:"):
        rest = rest.split(mark)[0]
    return rest.strip()


def comments_said(comments: list) -> str:
    if not comments:
        return ""
    return "\n\nComments on the mockup:\n" + "\n".join(
        f"Pin {c.n}" + (" (on claude.ai)" if c.origin == "claude.ai" else "") + (f" (near “{c.near}”)" if c.near else "") + f": {c.words}" for c in comments)


def held_comments(db: Session, doc: str, user_id: int | None) -> list[FftDocComment]:
    """Comments waiting to go with the picks: his own made in askdnd, and those brought in from claude.ai."""
    return list(db.scalars(select(FftDocComment).where(FftDocComment.doc == doc, FftDocComment.sent_at.is_(None),
                                                       or_(FftDocComment.user_id == user_id, FftDocComment.origin == "claude.ai"))
                           .order_by(FftDocComment.n)))


def comments_sent(db: Session, actor: str, doc: str, user_id: int | None) -> int:
    """Send now (issue 116, Brett, Nov 25: "I do not want to Save my picks when my comments could change my decision"):
    his held comments go to Claude at once, with the mockup's open question, which stays open for his picks. Returns
    how many went (0 when none were waiting)."""
    q = doc_question(db, doc, open_only=True)
    held = [c for c in held_comments(db, doc, user_id) if c.user_id == user_id]  # (his own: those from claude.ai Claude has read already)
    if q is None:  # (its question closed another way, picks on claude.ai, an answer or a withdrawal: they still go, the review of #598)
        last = doc_question(db, doc, open_only=False)
        for c in held:
            c.question_id, c.sent_at = (last.id if last else None), now()
        if held:
            _event(db, actor, "doc_comment_sent", "doc", 0, doc=doc, n=len(held))
        return len(held)
    for c in held:
        c.question_id, c.sent_at = q.id, now()
    if held:
        _event(db, actor, "doc_comments_sent", "question", q.id, doc=doc, n=len(held))
    return len(held)


def comment_add(db: Session, actor: str, doc: str, user_id: int | None, *, page: str, x: float, y: float, near: str,
                words: str) -> FftDocComment:
    """A comment pinned on a mockup (issue 24). While its question is open it waits to go with his picks (or Send
    now); on a page with no open question there are no picks to wait for, so it goes to Claude at once (issue 266,
    Brett, Nov 30: comment on any page)."""
    n = (db.scalar(select(func.max(FftDocComment.n)).where(FftDocComment.doc == doc)) or 0) + 1
    row = FftDocComment(doc=doc, page=page[:300], n=n, x=x, y=y, near=near.strip()[:200], words=words, user_id=user_id,
                        doc_version=doc_version(db, doc))  # (the version it was made on: piece 3)
    db.add(row)
    if doc_question(db, doc, open_only=True) is None:
        last = doc_question(db, doc, open_only=False)
        row.sent_at, row.question_id = now(), (last.id if last else None)
        db.flush()
        _event(db, actor, "doc_comment_sent", "doc", 0, doc=doc, n=row.n)
    return row


def comments_in(db: Session, actor: str, doc: str, comments: list[dict]) -> int:
    """Comments made on claude.ai, brought in: each once (claude.ai's mark), placed by the words it was pinned to. While
    the mockup's question is open they wait to go with the picks, as askdnd's own do; after, they're sent at once."""
    asked = doc_question(db, doc, open_only=True)
    seen = set(db.scalars(select(FftDocComment.ext_id).where(FftDocComment.doc == doc, FftDocComment.origin == "claude.ai")))
    n = db.scalar(select(func.max(FftDocComment.n)).where(FftDocComment.doc == doc)) or 0
    added, version = 0, doc_version(db, doc)  # (the version they were made on, read once)
    for c in comments:
        ext, words = str(c.get("ext_id") or "")[:64], str(c.get("words") or "").strip()[:2000]
        if not ext or not words or ext in seen:
            continue
        seen.add(ext)
        n += 1
        made = _made_at(c.get("at"))
        row = FftDocComment(doc=doc, page=str(c.get("page") or "")[:300], n=n, x=0.0, y=0.0, near=str(c.get("near") or "").strip()[:200],
                            words=words, user_id=None, origin="claude.ai", ext_id=ext, made_at=made, doc_version=version)
        if asked is None:
            row.sent_at = now()
            last = doc_question(db, doc, open_only=False)
            row.question_id = last.id if last else None
        db.add(row)
        added += 1
    if added:
        db.flush()
        _event(db, actor, "doc_comments_in", "doc", 0, doc=doc, added=added)
    return added


def picks_in(db: Session, actor: str, doc: str, picks: list, notes: str, at) -> str:
    """Picks saved on claude.ai, brought in. They answer the mockup's open question, with the comments waiting to go with
    them; with none open, the newest wins: picks newer than the answer askdnd has replace it (and say so), older ones
    are left. Returns "answered", "changed", "older", "same" or "none"."""
    picks = [{k: str(p.get(k, ""))[:200] for k in ("name", "value", "label")} for p in (picks or [])[:60] if isinstance(p, dict)]
    if not any(p["value"] for p in picks):
        return "none"
    made = _made_at(at)
    if made is None:
        return "older"  # (no time on them: never let them win over an answer askdnd has; the review of #599)
    notes = (notes or "").strip()[:4000]
    q = doc_question(db, doc, open_only=True)
    if q is not None and made < q.created_at:
        return "older"  # (picks from before this question was asked answer an earlier one, never this one: the review of #599)
    if q is not None:
        held = held_comments(db, doc, None)
        said = picks_said(picks, " (on claude.ai)") + (f"\n\n{notes}" if notes else "") + comments_said(held)
        answer(db, actor, q, choice=None, text=said[:8000], user_id=None, picks=picks)
        q.answered_at = min(made, q.answered_at)  # (when he made them: the newest picks win, wherever they were made)
        for c in held:
            c.question_id, c.sent_at = q.id, now()
        return "answered"
    last = db.scalar(select(FftQuestion).where(FftQuestion.doc_path == doc, func.jsonb_array_length(FftQuestion.picks) > 0)
                     .order_by(FftQuestion.answered_at.desc()))
    if last is None:
        return "none"
    if {(p["name"], p["value"]) for p in last.picks if p.get("value")} == {(p["name"], p["value"]) for p in picks if p["value"]}:
        return "same"  # (the same picks in any order: the page's and its script's orders differ)
    if last.answered_at is not None and last.answered_at >= made:
        return "older"
    last.picks = picks
    last.answer_text = (picks_said(picks, " (changed on claude.ai)") + (f"\n\n{notes}" if notes else "") + "\n\nBefore: " + last.answer_text)[:8000]
    last.answered_at = made
    _event(db, actor, "picks_changed", "question", last.id, doc=doc)
    return "changed"


def _made_at(at) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(at).replace("Z", "+00:00")) if at else None
    except ValueError:
        return None
    return t if t is None or t.tzinfo else t.replace(tzinfo=UTC)


def doc_out(db: Session, doc: str) -> dict:
    """What askdnd has for a mockup that claude.ai's copy should show: the comments made in askdnd, and the newest picks
    with when they were made (the page's own store keeps the newer of the two)."""
    rows = db.scalars(select(FftDocComment).where(FftDocComment.doc == doc, FftDocComment.origin == "askdnd").order_by(FftDocComment.n))
    last = db.scalar(select(FftQuestion).where(FftQuestion.doc_path == doc, func.jsonb_array_length(FftQuestion.picks) > 0)
                     .order_by(FftQuestion.answered_at.desc()))
    notes = answer_notes(last.answer_text) if last is not None else ""
    return {"doc": doc,
            "comments": [{"n": c.n, "near": c.near, "words": c.words, "at": c.created_at.isoformat() if c.created_at else "",
                          "sent": c.sent_at is not None} for c in rows],
            "picks": {"picks": last.picks, "notes": notes, "at": last.answered_at.isoformat()} if last is not None and last.answered_at else None}


IN_PLAY_DAYS = 3  # (a page is in play this long after its question, its last version or a comment of Brett's; 14 in item 50's scope v5, 3 since Dec 1: the sweep read 64 pages a run)
CLAUDE_AI_READS = "fft_claude_ai_reads"  # (a ToolSetting: {doc: when its comments and picks were last read on claude.ai})
READ_LATE = timedelta(minutes=75)  # (a page in play unread this long is a gap: the hourly sweep's hour and its few minutes; 30 while it ran every 15, Dec 1)
UNREAD_GAPS = os.getenv("APP_ENV", "development") == "production"  # (askdnd.ai itself; tests turn it on)


def docs_to_check(db: Session, every: bool = False) -> list[dict]:
    """The pages Claude reads on claude.ai (Roadmap item 50, scope v5): those in play (a question about it open, asked or
    answered, a version sent, or a comment of Brett's brought in, in the last IN_PLAY_DAYS days), each with when it was
    last read; `every`: each page with a claude.ai link, for the nightly look at the decided ones' comments."""
    from app.fft.host import documents

    since = now() - timedelta(days=IN_PLAY_DAYS)
    recent = set(db.scalars(select(FftQuestion.doc_path).where(FftQuestion.doc_path != "",
                                                              or_(FftQuestion.answered_at.is_(None), FftQuestion.answered_at >= since,
                                                                  FftQuestion.created_at >= since))))
    recent |= set(db.scalars(select(FftSentDoc.source).where(FftSentDoc.sent_at >= since)))
    recent |= set(db.scalars(select(FftDocComment.doc).where(FftDocComment.created_at >= since)))  # (made on claude.ai or in askdnd)
    reads = doc_reads(db)
    began = min(reads.values()) if reads else None  # (a page never read: what came after the sweep's first look)
    came = _in_play_at(db, recent, {d: reads.get(d, began) for d in recent if reads.get(d, began)})
    out = []
    for e in documents.library():
        if e.get("link") and (every or e["source"] in recent):
            q = doc_question(db, e["source"], open_only=True)
            at, play = reads.get(e["source"]), came.get(e["source"])
            out.append({"doc": e["source"], "title": e["title"], "link": e["link"], "open_question": q.id if q else None,
                        "in_play": e["source"] in recent, "read_at": at.isoformat() if at else None,
                        "in_play_at": play.isoformat() if play else None})
    return out


def _in_play_at(db: Session, docs: set[str], after: dict[str, datetime]) -> dict[str, datetime]:
    """When each page came into play since it was last read (`after`: its read, or when the sweep began for one never
    read): the first question asked or answered, version sent or comment made after it (issue 282). The first, not the
    newest, so ongoing work on a page never keeps putting its look off (the review of #608); none after it, and the
    page counts from its read."""
    if not docs:
        return {}
    since = now() - timedelta(days=IN_PLAY_DAYS)
    out: dict[str, datetime] = {}
    for q in (select(FftQuestion.doc_path, FftQuestion.created_at).where(FftQuestion.doc_path.in_(docs), FftQuestion.created_at >= since),
              select(FftQuestion.doc_path, FftQuestion.answered_at).where(FftQuestion.doc_path.in_(docs), FftQuestion.answered_at >= since),
              select(FftSentDoc.source, FftSentDoc.sent_at).where(FftSentDoc.source.in_(docs), FftSentDoc.sent_at >= since),
              select(FftDocComment.doc, FftDocComment.created_at).where(FftDocComment.doc.in_(docs), FftDocComment.created_at >= since)):
        for doc, at in db.execute(q):
            floor = after.get(doc)
            if at is not None and (floor is None or at > floor) and (doc not in out or at < out[doc]):
                out[doc] = at
    return out


def doc_reads(db: Session) -> dict[str, datetime]:
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, CLAUDE_AI_READS)
    try:
        return {k: datetime.fromisoformat(v) for k, v in (json.loads(row.value) if row and row.value else {}).items()}
    except (ValueError, TypeError, AttributeError):
        return {}


def doc_read(db: Session, doc: str) -> None:
    """This page's comments and picks were just read on claude.ai (its sync in): the proof the sweep reached it."""
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, CLAUDE_AI_READS, with_for_update=True)  # (two reads at once: the second waits, never overwrites)
    if row is None:
        row = ToolSetting(key=CLAUDE_AI_READS, value="{}")
        db.add(row)
    try:
        reads = json.loads(row.value or "{}")
    except ValueError:
        reads = {}
    reads[doc] = now().isoformat()
    row.value = json.dumps(reads)


def docs_unread(db: Session) -> list[dict]:
    """Pages in play not read when due: a gap in Claude's hands, so a page the sweep skipped shows (scope v5). Each is
    due READ_LATE after the latest of its last read (the sweep's first read, for one never read), when it came into play
    and when listening last began; in the quiet hours READ_LATE after their hourly look, counted as Handoffs counts its
    own (issue 178), so 90 minutes. Each says since when it's late. Only on askdnd.ai itself (UNREAD_GAPS): the local
    copy's reads froze at its pull."""
    from app.fft import quiet
    from app.fft.host import ToolSetting

    if not UNREAD_GAPS:
        return []
    reads = doc_reads(db)
    if not reads:
        return []  # (nothing read yet since this began: no page is late until the sweep's first look)
    began = min(reads.values())
    row = db.get(ToolSetting, LISTENING_SINCE)
    try:
        listening = datetime.fromisoformat(row.value) if row is not None and row.value else None
    except ValueError:
        listening = None
    t, out = now(), []
    for d in docs_to_check(db):
        # (from the later of its read and when it came into play: a page newly in play, or back in play, isn't late the
        # moment it is; issue 282)
        base = max(x for x in (datetime.fromisoformat(d["read_at"]) if d["read_at"] else began,
                               datetime.fromisoformat(d["in_play_at"]) if d["in_play_at"] else None, listening) if x)
        due = base + READ_LATE
        if quiet.quiet(due):  # (in the quiet hours its hourly look, then the same slack: 90 minutes, as CLAUDE.md says)
            due = quiet.next_look(base, READ_LATE) + READ_LATE
        if t > due:
            out.append(d | {"late_since": due})
    return out


# ------------------------------------------------------------------ what Brett says in chat (item 42, his pick 2A)
# Brett, Nov 24: "We need to work here until we are completed … I am not sure what you want me to do in askdnd right now
# that I have not already done here." Each message he sends in the Code tab is saved as it arrives; Claude files it onto
# its item or issue (or as just chat), and one left unfiled is a gap, so nothing said only in chat is lost. His OK on a
# scope stays his own press in askdnd: saving his words never gives it.

# Not his words: a claude.ai comment (it comes in through the page's check-in, not twice), and what the app itself sends
# as a message (a background task's notice, a hook's feedback, a system reminder; Nov 24: the first one saved was a notice)
CHAT_SKIP = ("[Artifact comment sent to Claude]", "<task-notification>", "<system-reminder", "[SYSTEM NOTIFICATION", "Stop hook feedback", "Another Claude session sent a message")
CHAT_FILED = ("item", "issue", "chat")


def chat_said(db: Session, actor: str, words: str, session: str = "", at=None) -> FftChat | None:
    """His message, as he sent it. Nothing for an empty one or a claude.ai comment relayed as a message."""
    words = (words or "").strip()
    if not words or words.startswith(CHAT_SKIP):
        return None
    c = FftChat(words=words[:20000], session=(session or "")[:64], said_at=_made_at(at) or now())
    db.add(c)
    db.flush()
    return c


def chat_file(db: Session, actor: str, c: FftChat, as_: str, thing_id: int | None = None) -> FftChat:
    """Filed: onto a Roadmap item (an addition in his words, said in chat), onto an issue (a line of his to Claude, which
    Claude answers there), or as just chat (a reply that needs no record: "Pressed it", "Thanks")."""
    if c.filed_as:
        raise RuleError("stale", f"Chat {c.id} is filed already ({c.filed_as}).")
    if as_ not in CHAT_FILED:
        raise RuleError("bad", "File it onto an item, an issue, or as just chat.")
    if as_ == "item":
        it = db.get(FftItem, thing_id or 0)
        if it is None:
            raise RuleError("bad", "Which Roadmap item?")
        add_to_item(db, actor, it, c.words, where="chat")
    elif as_ == "issue":
        i = db.get(FftIssue, thing_id or 0)
        if i is None:
            raise RuleError("bad", "Which issue?")
        add_line(db, actor, c.words, issue=i, who="admin", to="claude")
    c.filed_as, c.filed_id, c.filed_at = as_, thing_id if as_ != "chat" else None, now()
    _event(db, actor, "chat_filed", "chat", c.id, filed_as=as_, onto=thing_id)
    return c


# ------------------------------------------------------------------ reviews (Roadmap item 46)
# Brett's picks on docs/mockups/review-catalog/ (version 6): one run at a time; none starts while Deploys is Paused
# (a run asked meanwhile waits and says so); a run that needs him asks in For you and waits; it ends done (with its one
# page and the same few numbers), stopped or skipped. app/fft/reviews.py reads; only these change a run.

REVIEW_LOCK = 4646  # (Postgres advisory lock: picking up the next run)
REVIEW_MOVES = {"asked": ("starting", "stopped", "skipped"), "starting": ("running", "stopped", "skipped", "done"),
                "running": ("waiting", "done", "stopped"), "waiting": ("running", "asked", "done", "stopped")}


RESUMED = ("running", "done")  # (a run answered while another ran waits its turn again, but its own session may still be
# on it: it carries on or finishes, never lost and begun again; issue 281)


def _review_state(db: Session, actor: str, run: FftReviewRun, to: str, **data) -> None:
    resumed = run.state == "asked" and run.started_at is not None and to in RESUMED
    if to not in REVIEW_MOVES.get(run.state, ()) and not resumed:
        raise RuleError("stale", f"This run is {run.state}: it can't be {to} from there.")
    _event(db, actor, "review_" + to, "review", run.id, **{"from": run.state, "to": to, "review": run.review, **data})
    run.state = to
    if to in ("done", "stopped", "skipped") and run.question_id:  # (nothing superseded waits on Brett: ended from waiting,
        # or from running after it carried on past its question; run 1's review found the second)
        q = db.get(FftQuestion, run.question_id)
        if q is not None and q.answered_at is None:
            withdraw(db, actor, q, f"The review ended ({to}) before you answered.")
    if to == "starting":
        run.started_at = now()
    if to in ("done", "stopped", "skipped"):
        run.ended_at = now()


def _review_inputs(key: str, inputs: dict) -> dict:
    """What Run… asked, checked against what that review asks (Polish an area: two steps; Dig into a feature: four)."""
    from app.fft import reviews

    r = reviews.review(key)
    fills = reviews.fills()
    inputs = {k: v for k, v in (inputs or {}).items() if v not in (None, "", [])}
    for k in ("feature", "area", "device", "depth", "words", "focus"):
        if k in inputs and not isinstance(inputs[k], str):
            raise RuleError("bad", f"{k}: words")
    if r["launch"] == "dig":
        f = taxonomy.feature(inputs.get("feature", ""))
        if f is None:
            raise RuleError("bad", "Which feature? Pick one from its area.")
        against = inputs.get("against") or ["books", "sheet"]
        if not isinstance(against, list) or not set(against) <= {a["key"] for a in fills["against"]}:
            raise RuleError("bad", "Check it against the books, the sheet, the house rules or the map.")
        device = inputs.get("device", "laptop")
        if device not in {d["key"] for d in fills["devices"]}:
            raise RuleError("bad", "On a laptop or a phone.")
        depth = inputs.get("depth", "deep")
        if depth not in {d["key"] for d in fills["depths"]}:
            raise RuleError("bad", "A quick look or all the way.")
        issues, characters = inputs.get("issues") or [], inputs.get("characters") or []
        if not (isinstance(issues, list) and all(type(i) is int for i in issues)):
            raise RuleError("bad", "issues: a list of issue numbers")
        if not (isinstance(characters, list) and all(isinstance(c, str) for c in characters)):
            raise RuleError("bad", "characters: a list of names")
        return {"feature": inputs["feature"], "issues": issues[:20], "words": str(inputs.get("words", ""))[:2000],
                "against": against, "characters": [c[:60] for c in characters[:8]], "device": device, "depth": depth}
    if r["launch"] == "polish":
        area = inputs.get("area", "")
        if area not in {a.key for a in taxonomy.areas()}:
            raise RuleError("bad", "Which area? Pick one.")
        devices = inputs.get("devices") or ["laptop"]
        if not isinstance(devices, list) or not set(devices) <= {d["key"] for d in fills["devices"]}:
            raise RuleError("bad", "On a laptop, a phone, or both.")
        return {"area": area, "focus": str(inputs.get("focus", ""))[:500], "devices": devices}
    return {}


def ask_review(db: Session, actor: str, key: str, inputs: dict | None = None, how: str = "asked") -> FftReviewRun:
    """Run now, Run…, or its slot came (`how` scheduled): a run is asked, and starts when it's its turn."""
    from app.fft import reviews

    r = reviews.review(key)
    if r is None:
        raise RuleError("bad", f"There's no review “{key}”: app/fft/reviews.json lists them.")
    if how not in ("asked", "scheduled"):
        raise RuleError("bad", "A run is asked or scheduled.")
    if how == "scheduled" and reviews.cadence(db, key) in ("on_demand", "off"):
        raise RuleError("bad", f"{r['title']} has no schedule.")
    checked = _review_inputs(key, inputs or {})  # (what's wrong with the asking first, then whether it's its turn)
    waiting = db.scalar(select(FftReviewRun).where(FftReviewRun.review == key, FftReviewRun.state == "asked"))
    if waiting is not None:
        raise RuleError("busy", f"{r['title']} is already waiting its turn (run {waiting.id}).")
    run = FftReviewRun(review=key, how=how, asked_by=actor, inputs=checked)
    db.add(run)
    db.flush()
    _event(db, actor, "review_asked", "review", run.id, review=key, how=how)
    return run


REVIEW_STALE = timedelta(minutes=30)  # (Starting this long, or Running this long past its time limit: its session stopped)


def reap_reviews(db: Session, actor: str) -> None:
    """A run whose session stopped under it is stopped, so it never holds the others (issue 185: run 6 sat at Starting
    and blocked every review). Starting moves on within minutes, and a running one stops itself at its time limit;
    one waiting on Brett waits."""
    from app.fft import reviews

    t = now()
    for run in db.scalars(select(FftReviewRun).where(FftReviewRun.state.in_(("starting", "running")))):
        # (measured from when it last moved: one back from waiting on Brett starts its time again; the review of #574)
        since = db.scalar(select(func.max(FftEvent.at)).where(FftEvent.thing == "review", FftEvent.thing_id == run.id,
                                                              FftEvent.kind == "review_" + run.state)) or run.started_at
        if since is None:
            continue
        limit = timedelta(minutes=int((reviews.review(run.review) or {}).get("limit") or 60))
        if t - since > (REVIEW_STALE if run.state == "starting" else limit + REVIEW_STALE):
            stop_review(db, actor, run, "Its session stopped before it finished" if run.state == "running" else "Its session stopped before it began")


def _merged_since(db: Session, key: str, run: FftReviewRun) -> bool:
    """Whether a pull request merged since this review's last finished run (or ever, before its first)."""
    last = db.scalar(select(FftReviewRun.started_at).where(FftReviewRun.review == key, FftReviewRun.id != run.id,
                                                           FftReviewRun.state == "done").order_by(FftReviewRun.id.desc()).limit(1))
    q = select(FftPull.id).where(FftPull.state == "merged")
    if last is not None:
        q = q.where(FftPull.closed_at > last)
    return db.scalar(q.limit(1)) is not None


def finishing(db: Session, run: FftReviewRun) -> bool:
    """A run waiting its turn that began before (answered while another ran) and its own session may still be on: it's
    begun again only once quiet as long as a running one is let run (the review of #608)."""
    from app.fft import reviews

    if run.state != "asked" or run.started_at is None:
        return False
    last = db.scalar(select(func.max(FftEvent.at)).where(FftEvent.thing == "review", FftEvent.thing_id == run.id))
    limit = timedelta(minutes=int((reviews.review(run.review) or {}).get("limit") or 60))
    return last is not None and now() - last < limit + REVIEW_STALE


def start_review(db: Session, actor: str, session: bool = False) -> FftReviewRun | None:
    """The next run, if one may start: none while Deploys is Paused or while another runs; else the oldest asked one
    becomes Starting. Claude calls it when it picks up reviews (`feedback.py review next`; a session says so, and only a
    session picks up a review that needs one, issue 186). A scheduled run with nothing merged since its review's last is
    skipped, saying so (`skip_unchanged`, issue 187)."""
    from app.fft import reviews

    db.execute(func.pg_advisory_xact_lock(REVIEW_LOCK))  # (one pick-up at a time: the hourly task and a listening session may ask together)
    reap_reviews(db, actor)
    if frozen(db) or reviews.holding_run(db) is not None:
        return None
    for run in db.scalars(select(FftReviewRun).where(FftReviewRun.state == "asked").order_by(FftReviewRun.id)):
        if run.how == "scheduled" and (reviews.review(run.review) or {}).get("skip_unchanged") and not _merged_since(db, run.review, run):
            skip_review(db, actor, run, "Nothing merged since its last run")
            continue
        if reviews.needs_session(run.review) and not session:
            continue  # (it waits for a session: the hourly task can't run it)
        if db.scalar(select(FftReviewRun.id).where(FftReviewRun.review == run.review, FftReviewRun.state.in_(reviews.LIVE)).limit(1)):
            continue  # (one of its own still waits on Brett: never two runs of a review at once, the review of #594)
        if finishing(db, run):
            continue
        _review_state(db, actor, run, "starting")
        return run
    return None


def review_on(db: Session, actor: str, run: FftReviewRun, on: str) -> None:
    """Running, and what it's on (its row says so)."""
    if not on.strip():
        raise RuleError("bad", "Say what it's on.")
    if run.state != "running":
        _review_state(db, actor, run, "running")
    run.doing = on.strip()[:200]


def review_waits(db: Session, actor: str, run: FftReviewRun, q: FftQuestion) -> None:
    """It needs him: its question is in For you, and its row says Waiting on you; it carries on with the rest."""
    if q.about != "review" or q.about_id != run.id or q.answered_at is not None:
        raise RuleError("bad", "Ask the question about this run (feedback.py ask … about the review) first.")
    _review_state(db, actor, run, "waiting", question=q.id)
    run.question_id = q.id


def finish_review(db: Session, actor: str, run: FftReviewRun, result: dict) -> None:
    """Done: its one page and its numbers (found, fixed, picks, open), the same every run."""
    if not isinstance(result, dict) or not str(result.get("summary", "")).strip():
        raise RuleError("bad", "A run ends with its summary.")
    nums = result.get("numbers") or {}
    if not isinstance(nums, dict) or any(type(nums.get(k, 0)) is not int or nums.get(k, 0) < 0 for k in ("found", "fixed", "picks", "open")):
        raise RuleError("bad", "numbers: found, fixed, picks and open, each a count.")
    findings = result.get("findings") or []
    if not isinstance(findings, list) or not all(isinstance(f, dict) and str(f.get("what", "")).strip() for f in findings):
        raise RuleError("bad", "findings: each says what it found.")
    run.result = {"summary": str(result["summary"]).strip()[:2000], "covered": str(result.get("covered", ""))[:2000],
                  "missed": str(result.get("missed", ""))[:2000],
                  "findings": [{k: str(f.get(k, ""))[:400] for k in ("what", "became", "ref")} for f in findings[:50]],
                  "numbers": {k: nums.get(k, 0) for k in ("found", "fixed", "picks", "open")}}
    run.doing = ""
    _review_state(db, actor, run, "done", **run.result["numbers"])


def stop_review(db: Session, actor: str, run: FftReviewRun, why: str = "") -> None:
    """Stop (on its row while it waits or runs; or Claude, at its time limit)."""
    run.why = (why or "Stopped").strip()[:300]
    _review_state(db, actor, run, "stopped", why=run.why)


def skip_review(db: Session, actor: str, run: FftReviewRun, why: str) -> None:
    """Nothing to look at (Go over the week with no merged change since its last run)."""
    if not why.strip():
        raise RuleError("bad", "Say why it's skipped.")
    run.why = why.strip()[:300]
    _review_state(db, actor, run, "skipped", why=run.why)


def set_review(db: Session, actor: str, key: str, cadence: str | None = None, scheduled: bool | None = None) -> FftReview:
    """How often a review runs, and whether its schedule is on (turned on once it has run once)."""
    from app.fft import reviews

    if reviews.review(key) is None:
        raise RuleError("bad", f"There's no review “{key}”.")
    row = reviews.setting(db, key)
    if row is None:
        row = FftReview(key=key)
        db.add(row)
    if cadence is not None:
        if cadence not in reviews.CADENCES:
            raise RuleError("bad", "Nightly, weekly, monthly, each phase, on demand, or not now.")
        if cadence != row.cadence and row.scheduled:
            row.scheduled_at = now()  # (a new cadence's slots count from now: none before it is caught up)
        row.cadence = cadence
        if cadence not in reviews.SLOTTED:
            row.scheduled = False  # (no slots, no schedule: switching back doesn't turn it on by itself)
    if scheduled is not None:
        if scheduled and reviews.cadence(db, key) not in reviews.SLOTTED:
            raise RuleError("bad", "Only a nightly, weekly or monthly review has a schedule to turn on.")
        if scheduled and not row.scheduled:
            row.scheduled_at = now()  # (from now: a slot before it isn't caught up, issue 183)
        row.scheduled = scheduled
    db.flush()
    _event(db, actor, "review_set", "reviewset", row.id, review=key, cadence=row.cadence, scheduled=row.scheduled)
    return row



# ------------------------------------------------------------------ Usage Limit Awareness (Roadmap item 34)
# Claude reads its own plan usage (the 5-hour window, the week, extra usage: the usage card) before each piece of work
# and each pull request and reports it here; askdnd says go, wait or stop against the limits Brett sets. Over one, a
# new claim is refused (api.py `claim`), so Claude finishes or parks what's in hand and asks him in For you.

USAGE_LIMITS = "fft_usage_limits"  # (a ToolSetting: Brett's limits, with who set them and when)
USAGE_DEFAULTS = {"week": 85, "keep": 15, "game_day": None, "extra": 0.0, "window": "pause"}  # (scope v1's suggestions)
USAGE_FRESH = timedelta(minutes=30)  # (a reading older than this doesn't let new work start)
WINDOW_NEAR = 90  # (the 5-hour window at or past this is nearly full)
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def usage_limits(db: Session) -> dict:
    """Brett's limits: stop at `week` % of the week; keep `keep` % of it until game night (`game_day`, 0 Monday …;
    None: the usual night from the table's sessions); extra usage up to `extra` dollars (0: never); when the 5-hour window
    is nearly full, `window` "pause" (wait for it to reset, then go on) or "stop" (wait for him)."""
    from app.fft.host import ToolSetting, game_weekday

    row = db.get(ToolSetting, USAGE_LIMITS)
    try:
        got = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        got = {}
    out = USAGE_DEFAULTS | {k: v for k, v in got.items() if k in USAGE_DEFAULTS or k in ("by", "at")}
    out["game_day_said"] = out["game_day"] is not None  # (-1: no game night, Brett's pick; None: the table's usual night)
    if out["game_day"] is None:
        out["game_day"] = game_weekday(db)
    return out


def set_usage_limits(db: Session, actor: str, week: int, keep: int, game_day: int | None, extra: float, window: str) -> dict:
    """Brett sets the limits (Development's or For you's status bar, the Usage menu). Checked, kept, an event."""
    from app.fft.host import ToolSetting

    if not 1 <= week <= 100 or not 0 <= keep <= 50:
        raise RuleError("bad", "Stop at 1 to 100% of the week, and keep 0 to 50% for game night.")
    if game_day is not None and not -1 <= game_day <= 6:
        raise RuleError("bad", "Game night is a day of the week, or none.")
    if not 0 <= extra <= 1000:
        raise RuleError("bad", "Extra usage is 0 (never) to $1,000.")
    if window not in ("pause", "stop"):
        raise RuleError("bad", "Pause or stop.")
    value = {"week": week, "keep": keep, "game_day": game_day, "extra": round(float(extra), 2), "window": window,
             "by": actor[:80], "at": now().isoformat()}
    row = db.get(ToolSetting, USAGE_LIMITS) or ToolSetting(key=USAGE_LIMITS)
    row.value = json.dumps(value)
    db.merge(row)
    _event(db, actor, "usage_limits", "tool", 0, **{k: value[k] for k in USAGE_DEFAULTS})
    return value


def _game_ahead(limits: dict, week_resets_at: datetime | None, at: datetime) -> str:
    """The game night still ahead before the week resets (its day's name), or "" (none set, or already played)."""
    from app import config

    day = limits.get("game_day")
    if day is None or day < 0 or not limits.get("keep"):  # (-1: no game night)
        return ""
    today = at.astimezone(config.TABLE_TIME).date()
    game = today + timedelta(days=(day - today.weekday()) % 7)
    ends = (week_resets_at or at + timedelta(days=7)).astimezone(config.TABLE_TIME).date()
    return DAYS[day] if game < ends else ""


def usage_verdict(limits: dict, five_hour: int, week: int, extra_spent: float, five_resets_at: datetime | None,
                  week_resets_at: datetime | None, at: datetime | None = None) -> tuple[str, str, int]:
    """(go, wait or stop; why, in Brett's words; the week's limit now). Stop: the week at its limit (lower until game
    night, by what's kept for it), or extra usage past what he allows. Wait: the 5-hour window nearly full and his
    choice is to pause (stop, if he chose that)."""
    at = at or now()
    cap, game = limits["week"], _game_ahead(limits, week_resets_at, at)
    if game:
        cap = min(cap, 100 - limits["keep"])
    kept = f" ({limits['keep']}% kept for game night, {game})" if game and cap < limits["week"] else ""
    if extra_spent > limits["extra"] + 0.005:
        allowed = "none allowed" if not limits["extra"] else f"your limit ${limits['extra']:.2f}"
        return "stop", f"Extra usage is at ${extra_spent:.2f}: {allowed}.", cap
    if week >= cap:
        return "stop", f"The week is at {week}%: your limit is {cap}%{kept}.", cap
    if five_hour >= WINDOW_NEAR:
        from app import config

        resets = f", resetting at {five_resets_at.astimezone(config.TABLE_TIME):%-I:%M %p}" if five_resets_at else ""  # (the table's time)
        if limits["window"] == "pause":
            return "wait", f"The 5-hour window is at {five_hour}%{resets}: paused until it resets.", cap
        return "stop", f"The 5-hour window is at {five_hour}%{resets}: stopped until you say go on.", cap
    return "go", f"{cap - week}% of the week left before your limit{kept}.", cap


def report_usage(db: Session, actor: str, owner: str, five_hour: int, week: int, extra_spent: float = 0.0, extra_limit: float | None = None,
                 five_resets_at: datetime | None = None, week_resets_at: datetime | None = None, extra_on: bool = True) -> FftUsageReading:
    """Claude's reading, kept with the claim it holds now (what the use since the last reading went to) and askdnd's
    verdict. A verdict that changes from the last reading's is an event (Brett hears of a stop, not every reading).
    Extra usage counts only while it's on (Brett, Dec 2: "Count only when on"): turned off, nothing more can be spent,
    so what was spent earlier in the month counts as $0 and never stops work."""
    if not (0 <= five_hour <= 100 and 0 <= week <= 100 and extra_spent >= 0):
        raise RuleError("bad", "Percentages are 0 to 100, extra usage $0 or more.")
    if not extra_on:
        extra_spent = 0.0
    verdict, why, _ = usage_verdict(usage_limits(db), five_hour, week, extra_spent, five_resets_at, week_resets_at)
    held = db.scalar(select(FftArea).where(FftArea.lock_owner == owner[:60], FftArea.lock_until > now()))
    last = db.scalar(select(FftUsageReading).order_by(FftUsageReading.id.desc()).limit(1))
    r = FftUsageReading(five_hour=five_hour, week=week, extra_spent=round(extra_spent, 2), extra_limit=extra_limit,
                        five_resets_at=five_resets_at, week_resets_at=week_resets_at, owner=owner[:60],
                        area_id=held.id if held else None, item_id=held.item_id if held else None, verdict=verdict, why=why[:300])
    db.add(r)
    db.flush()
    if last is None or last.verdict != verdict:
        _event(db, actor, f"usage_{verdict}", "tool", 0, area_id=r.area_id, why=r.why, week=week, five_hour=five_hour)
    return r


def last_usage(db: Session) -> FftUsageReading | None:
    return db.scalar(select(FftUsageReading).order_by(FftUsageReading.id.desc()).limit(1))


def usage_lets_start(db: Session) -> tuple[bool, str]:
    """Whether new work may start: a reading in the last 30 minutes, and its verdict go (after a wait, once the 5-hour
    window has reset, a new reading)."""
    r = last_usage(db)
    if r is None or now() - r.created_at > USAGE_FRESH:
        return False, "Read your usage first (the usage card), then feedback.py usage report: no work starts on an old reading."
    if r.verdict == "wait" and r.five_resets_at and now() >= r.five_resets_at:
        return False, "The 5-hour window has reset since the last reading: read your usage again."
    if r.verdict != "go":
        return False, r.why
    return True, r.why


def usage_shares(db: Session) -> dict[int, float]:
    """Each Roadmap item's share of a week so far, in %: between two readings the week rose by so much (or reset and
    reached the newer reading's), and that went to the item claimed at the later of them (the reading before a claim is
    taken with nothing held, the one before its pull request with its claim: the work between is that item's; the review
    of Nov 27)."""
    out: dict[int, float] = {}
    prev = None
    for r in db.scalars(select(FftUsageReading).order_by(FftUsageReading.id)):
        if prev is not None and r.item_id is not None:
            reset = prev.week_resets_at is not None and r.created_at >= prev.week_resets_at
            out[r.item_id] = out.get(r.item_id, 0.0) + (r.week if reset or r.week < prev.week else r.week - prev.week)
        prev = r
    return out


def usage_estimate(db: Session, size: str) -> tuple[float, int] | None:
    """(the average share of a week a shipped item of this size took, how many it's from), or None before any."""
    shares = usage_shares(db)
    took = [shares[it.id] for it in db.scalars(select(FftItem).where(FftItem.section == "shipped", FftItem.size == size))
            if it.id in shares]
    return (sum(took) / len(took), len(took)) if took else None
