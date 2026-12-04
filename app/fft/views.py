"""How a note reads to its sender (the v2 brief's words, docs/mockups/feedback-and-testing/): what they're told on Notes
you sent about where it stands (whose turn it is: the pill, and the one sentence under it), which lines of its
conversation they may read, and what's new for them. Where it stands is what Workshop Vibes wrote back
(app/fft/wv.py); nothing here changes anything."""

import re
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import states
from app.fft import host, rules
from app.fft.models import FftIdea, FftIssue, FftLine, FftNote, FftNoteIssue

KIND_SAID = {"problem": "A problem", "idea": "An idea", "question": "A question"}  # (in the window, nothing picked first)
KIND_ASK = {"problem": "What's wrong?", "idea": "What would be better?", "question": "What would you like to know?"}
CLOSED_WORD = states.words("closed")  # (each word and its colour: app/states.py, the one table)


def turn_pill(turn: str, name: str = "") -> tuple[str, str]:
    """(word, state key) for whose turn it is: the key's word and colour from app/states.py, a player's word their name's."""
    key = f"turn:{turn}" if turn in ("yours", "claude", "closed") else "turn:player"
    return (f"{name}'s" if name and key == "turn:player" else states.word(key)), key


def title_of(text: str, most: int = 90) -> str:
    """A note's title: its first sentence (or line), cut at a word to about one line (Notes you sent)."""
    first = re.split(r"(?<=[.!?])\s|\n", (text or "").strip(), maxsplit=1)[0].strip() or "A note"
    if len(first) <= most:
        return first
    cut = first[:most].rsplit(" ", 1)[0] if " " in first[:most] else first[:most - 1]
    return cut.rstrip(" ,;:") + "…"


def local_href(url: str) -> str:
    """A note's page as a link that stays on askdnd: its path and query, or nothing (a note's address is the sender's
    browser's, never trusted to point elsewhere; the code review, Nov 16): one /, never //, a backslash (browsers read
    /\\ as //) or a control character."""
    u = urlparse(url or "")
    path = (u.path or "") + (f"?{u.query}" if u.query else "")
    local = path.startswith("/") and not path.startswith("//") and "\\" not in path and not any(ord(ch) < 32 or ord(ch) == 127 for ch in path)
    return path if local else ""


# ------------------------------------------------------------------ a note, as its sender sees it


_FETCH = object()  # (not given: sender_says looks it up itself)


def sender_says(db: Session, note: FftNote, me_id: int | None, issue=_FETCH, idea=_FETCH, parts=_FETCH) -> dict:
    """What a note's sender reads on Notes you sent: {turn, word, state, sentence, open} (state: its key in app/states.py). Never another sender's words,
    the issue's title or anything only an admin sees (R2). `issue` and `idea` may be given, already read (`markers`, for
    many notes at once). A line to them is a new reply, never "asked you something": a line isn't marked a question,
    and its words don't decide (Brett's round, Nov 18, issue 32 on askdnd.ai)."""
    def out(turn, sentence, open_=True, word=None):
        w, key = turn_pill(turn)
        return {"turn": turn, "word": word or w, "state": key, "sentence": sentence, "open": open_}

    if note.state == "waiting":
        return out("player", "An admin reads it first, then Claude.", word="With an admin")
    if note.state == "declined":
        return out("closed", "Not taken up: the admin's words are below.", open_=False)
    if note.filed_as == "answered":
        return out("closed", "Answered: below.", open_=False, word="Answered")
    if note.filed_as == "question":  # (sent for Claude to answer, waiting: issue 27)
        return out("claude", "A question for Claude: the answer comes here.")
    if note.filed_as == "idea":
        idea = (db.get(FftIdea, note.idea_id) if note.idea_id else None) if idea is _FETCH else idea
        st = idea.state if idea else "new"
        if st == "shipped":
            return out("closed", "Built: it's in askdnd now.", open_=False, word="Built")
        if st == "declined":
            return out("closed", "Not taken up as an idea" + (f": {idea.reason}" if idea and idea.reason else "."), open_=False)
        if st == "roadmap":  # (its own word, so the note's marker changes and Notes you sent marks it new: R10's slice 5)
            return out("claude", "Taken up as an idea, and on the Roadmap now: it's built in its turn.", word="On the Roadmap")
        return out("claude", "Taken up as an idea: it waits its turn.", word="An idea")
    issue = (db.get(FftIssue, note.issue_id) if note.issue_id else None) if issue is _FETCH else issue
    if issue is None:
        return out("closed", "Closed.", open_=False)
    if parts is _FETCH:
        parts = [db.get(FftIssue, x) for x in rules.issues_of_note(db, note)[1:]]
    if parts:  # (Split… into several issues, issue 22: how each part turns out, in order, never their titles: R2)
        each = [_one_issue(x, me_id) for x in [issue, *parts]]
        mine = next((x for x in each if x[0] == "yours"), None)
        left = sum(1 for x in each if x[3])
        if mine:
            said = out(*mine[:2])
        elif left:
            said = out("claude", f"Split into {len(each)} parts: {len(each) - left} done, {left} being fixed.")
        else:
            said = out("closed", f"Split into {len(each)} parts, all closed.", open_=False)
        return said | {"parts": [{"word": w or turn_pill(t)[0], "state": turn_pill(t)[1], "sentence": s, "open": o} for t, s, w, o in each]}
    turn, sentence, word, open_ = _one_issue(issue, me_id)
    return out(turn, sentence, open_, word)


def _one_issue(issue, me_id: int | None) -> tuple[str, str, str | None, bool]:
    """One issue as a sender reads it: (turn, sentence, word, open)."""
    if issue.state == "closed":
        word = CLOSED_WORD.get(issue.close_reason or "", "Closed")
        return ("closed", {"works": "It works now.", "wont": "Not changing it: why is below.", "same": "It's being fixed with another note like it.",
                           "cant_repro": "Claude couldn't make it happen: why is below.", "withdrawn": "Withdrawn."}.get(issue.close_reason or "", "Closed."),
                word if issue.close_reason != "same" else "Closed", False)
    if issue.state == "ready":
        if issue.confirm_by and issue.confirm_by == me_id:
            return ("yours", "Fixed and live: does it work now?", None, True)
        return ("claude", "Fixed and live: being tried.", "Fixed", True)
    return ("claude", "Claude is fixing it.", None, True)


def _their_lines(note: FftNote):
    """The lines a sender may read: on their note, and those to every sender on its issue, or on each part it was split
    into (R2, issue 22)."""
    cond = FftLine.note_id == note.id
    if note.issue_id:
        on = FftLine.issue_id.in_(select(FftNoteIssue.issue_id).where(FftNoteIssue.note_id == note.id)) | (FftLine.issue_id == note.issue_id)
        cond = cond | (on & (FftLine.to == "sender"))
    return cond


def sender_lines(db: Session, note: FftNote) -> list[FftLine]:
    """A note's conversation as its sender reads it: their own lines (approved or not: they wrote them) and the
    lines meant for them; never another sender's, never Brett and Claude's to each other."""
    rows = db.scalars(select(FftLine).where(_their_lines(note)).order_by(FftLine.id))
    return [x for x in rows if x.who == "sender" or (x.to == "sender" and x.approved)]  # (Claude's question waits for Brett's Send)


def marker(db: Session, note: FftNote, me_id: int | None) -> str:
    """Where a note stands for its sender and the last line they can read: when it differs from `seen`, it's new."""
    return markers(db, [note], me_id)[note.id]


def markers(db: Session, notes: list[FftNote], me_id: int | None) -> dict[int, str]:
    """`marker` for many notes in four reads, not several per note (Notes you sent's badge runs on every page)."""
    if not notes:
        return {}
    split: dict[int, list[int]] = {}  # (a note's split parts, issue 22)
    for nid, iid in db.execute(select(FftNoteIssue.note_id, FftNoteIssue.issue_id).where(FftNoteIssue.note_id.in_([n.id for n in notes])).order_by(FftNoteIssue.issue_id)):
        split.setdefault(nid, []).append(iid)
    issue_ids = {n.issue_id for n in notes if n.issue_id} | {i for ids in split.values() for i in ids}
    idea_ids = {n.idea_id for n in notes if n.idea_id}
    issues = {i.id: i for i in db.scalars(select(FftIssue).where(FftIssue.id.in_(issue_ids)))} if issue_ids else {}
    ideas = {i.id: i for i in db.scalars(select(FftIdea).where(FftIdea.id.in_(idea_ids)))} if idea_ids else {}
    cond = FftLine.note_id.in_([n.id for n in notes])
    if issue_ids:
        cond = cond | (FftLine.issue_id.in_(issue_ids) & (FftLine.to == "sender"))
    lines = list(db.scalars(select(FftLine).where(cond).order_by(FftLine.id)))
    out = {}
    for n in notes:
        on = {n.issue_id, *split.get(n.id, [])} if n.issue_id else set()
        mine = [x for x in lines if (x.note_id == n.id or (x.issue_id in on and x.to == "sender"))
                and (x.who == "sender" or (x.to == "sender" and x.approved))]  # (a question not yet sent isn't theirs: ask back)
        parts = [issues[i] for i in split.get(n.id, []) if i in issues] if n.issue_id else []
        said = sender_says(db, n, me_id, issue=issues.get(n.issue_id), idea=ideas.get(n.idea_id), parts=parts)
        word = said["word"] + (f"/{sum(1 for p in said['parts'] if p['open'])}of{len(said['parts'])}" if said.get("parts") else "")  # (short: the marker keeps 40 characters)
        out[n.id] = f"{word}:{max((x.id for x in mine if x.who != 'sender'), default=0)}"[:40]
    return out


def notes_of(db: Session, user_id: int | None) -> list[FftNote]:
    if not user_id:
        return []
    return list(db.scalars(select(FftNote).where(FftNote.user_id == user_id).order_by(FftNote.id.desc()).limit(200)))


# ------------------------------------------------------------------ who's sending, and whether Claude's listening


def person(db: Session, user: dict | None) -> dict | None:
    """The person a note is from: their row, first name and role here (T2: no email leaves this)."""
    if not user:
        return None
    first_name = host.first_name
    email = (user.get("email") or "").lower()
    row = host.account(db, user)
    admin = host.level(email) == host.ADMIN
    role = "admin" if admin else (host.role(email) or "member")
    name = first_name(row.name if row else "") or first_name(user.get("name") or "")  # (askdnd's name first, issue 276; T2: never an email, never a full name)
    return {"row": row, "id": row.id if row else None, "email": email, "first_name": name or "Someone", "role": role, "admin": admin}


def send_line(sent: bool = False, owner: bool = False) -> str:
    """The truthful line beside Send (screen 9), or once it's sent (`sent`): the same truth, said as done. In Workshop
    Vibes the owner's own notes go straight in, everyone else's wait for an admin there."""
    if owner:
        return "Sent: it goes straight to Claude." if sent else "It goes straight to Claude."
    return "Sent: an admin reads it first, then Claude." if sent else "An admin reads it first, then Claude."
