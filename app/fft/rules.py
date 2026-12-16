"""Every change on the note path goes through here: a note sent (R1), a line added to it, and its sender's Does it work
now? (R5), each writing its event in the same transaction (`_event`: the live refresh, app/fft/live.py, hears it).
Callers commit; a refused change raises `RuleError`.

The Workshop itself (filing, fixing, checks, the Roadmap) is Workshop Vibes' since Dec 3: a note is kept here as
askdnd's outbox and forwarded there (app/fft/wv.py), and what Workshop Vibes does with it is written back onto it.

Words: an actor is "user:<id>", "claude" or "askdnd" (askdnd by itself)."""

from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.fft.models import NoteEvent, NoteIssue, NoteIssuePart, NoteLine, SentNote

KINDS = ("problem", "idea", "question")
ROLES = ("admin", "dm", "player", "member")


class RuleError(ValueError):
    """A change a rule refuses: `code` for the caller (409 for a stale page, 400 otherwise), `words` for a person."""

    def __init__(self, code: str, words: str):
        super().__init__(words)
        self.code, self.words = code, words


def now() -> datetime:
    return datetime.now(UTC)


def _event(db: Session, actor: str, kind: str, note_id: int, **data) -> NoteEvent:
    ev = NoteEvent(actor=actor, kind=kind, note_id=note_id, data=data)
    db.add(ev)
    return ev


OWN_CONTEXT = ("app",)  # (keys only askdnd sets: `app` on its own reports, app/fft/wv.py `app_note`)
OWN_PREFIX = "wv_"  # (and every key of Workshop Vibes' bookkeeping on a note: wv.OUTBOX, NUMBER, REFUSED, TRYING)


def from_client(ctx) -> dict:
    """A note's context as a client sent it (Send a note, staging's relay): string keys only, and none of askdnd's own
    (issue 396): a note can't call itself askdnd's report and skip an admin's Approve, nor carry a number in Workshop
    Vibes that would keep it from being sent and put its sender's lines on someone else's note."""
    if not isinstance(ctx, dict):
        return {}
    return {k: v for k, v in ctx.items() if isinstance(k, str) and k not in OWN_CONTEXT and not k.startswith(OWN_PREFIX)}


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
              page: str = "", context: dict | None = None, html: str = "", staging: bool = False) -> SentNote:
    """R1: a note is kept here, askdnd's outbox, and forwarded to Workshop Vibes (app/fft/wv.py `hold`), where a
    player's waits for an admin and the owner's goes straight in. A note relayed from staging names its sender but
    can't prove it (T6)."""
    from app.fft import wv

    if kind not in KINDS:
        raise RuleError("bad", "Say what it is: a problem, an idea or a question.")
    if not (text or "").strip():
        raise RuleError("bad", "Write what it's about.")
    if role not in ROLES:
        role = "member"
    first_name = "" if "@" in (first_name or "") else (first_name or "").split(" ")[0]
    note = SentNote(user_id=user_id, first_name=(first_name or "Someone")[:60], role=role, kind=kind,
                   text=text.strip(), url=url[:1000], page=page[:120], context=_clean_context(context or {}),
                   html=html or "", staging=staging)
    db.add(note)
    db.flush()
    _event(db, f"user:{user_id}" if user_id else "askdnd", "note_sent", note.id, note_kind=kind, role=role, staging=staging)
    wv.hold(db, note)
    return note


def on_issue(issue_id: int):
    """The notes on an issue: filed as it, or the evidence of a part it was split into (issue 22). Every reader of an
    issue's notes asks this, never `SentNote.issue_id` alone."""
    return or_(SentNote.issue_id == issue_id, SentNote.id.in_(select(NoteIssuePart.note_id).where(NoteIssuePart.issue_id == issue_id)))


def issues_of_note(db: Session, note: SentNote) -> list[int]:
    """Every issue a note is on, the one it was filed as first, then its split parts in order."""
    if not note.issue_id:
        return []
    return [note.issue_id] + list(db.scalars(select(NoteIssuePart.issue_id).where(NoteIssuePart.note_id == note.id).order_by(NoteIssuePart.issue_id)))


def add_line(db: Session, actor: str, text: str, *, note: SentNote, to: str = "", approved: bool = True,
             works: bool | None = None) -> NoteLine:
    """A line of its sender's on their note (more words, a picture, Does it work now?, `works`): kept here and
    forwarded to Workshop Vibes (app/fft/wv.py `hold_line`)."""
    from app.fft import wv

    if not (text or "").strip():
        raise RuleError("bad", "Write something first.")
    line = NoteLine(note_id=note.id, who="sender", to=to, text=text.strip(), approved=approved)
    db.add(line)
    db.flush()
    _event(db, actor, "line_added", note.id, line=line.id, to=to, approved=approved)
    wv.hold_line(db, line, works=works)
    return line


def player_confirms(db: Session, actor: str, issue: NoteIssue, works: bool, words: str = "", user_id: int | None = None) -> None:
    """Does it work now? (R5): the player whose note prompted a fix says. Their answer goes to Workshop Vibes as a line
    of theirs (`works` with it), where the issue moves; here it's theirs no longer, and the replies leave it be until
    their answer is there (wv.has_unsent)."""
    if issue.state != "ready" or issue.confirm_by != user_id:
        raise RuleError("stale", "It isn't yours to confirm now.")
    note = db.scalar(select(SentNote).where(on_issue(issue.id), SentNote.user_id == user_id))
    if note is not None:
        said = "It works now." if works else ("Still broken. " + words).strip()
        add_line(db, actor, said, note=note, to="claude", works=works)
    issue.state, issue.confirm_by, issue.confirm_since = ("closed" if works else "to_fix"), None, None
    if works:
        issue.close_reason = "works"
