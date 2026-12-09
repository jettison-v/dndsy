"""The note path's own tables (Roadmap item 64, step 3, Brett's yes Dec 4): what anyone sent with \\ (`SentNote`, askdnd's
outbox to Workshop Vibes), its conversation (`NoteLine`) and pictures (`NotePicture`), the issues Workshop Vibes filed
notes as, mirrored under its numbers so Notes you sent says where each stands (`NoteIssue`, `NoteIssuePart`), the
events that refresh open pages (`NoteEvent`) and the keys /api/fft still checks (`ApiKey`). Their rows were copied from
Found, Fixed, Tried's old fft_* tables (dropped Dec 8, migration b97ac5387765) with their ids kept: every number a person or Workshop Vibes
knows still names the same thing. Words people write live in their own rows (notes, lines), so they can be erased
without breaking the record (T7). Only what a note's sender may read is kept here: never an issue's title, nor a line
between the team and Claude (R2)."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# Where the numbering starts for the tables whose rows were copied from the old ones (migration 09e1f7f7de7c): above
# every copied row and the old tables' moved range, so a row written since never shares a number with one from before.
# Kept on each such table (`info`), so a restore never sets the numbering back below it (app/backup.py `load`; issue 334)
NUMBER_FROM = 2_000_000


def numbered_from() -> dict:
    return {"info": {"number_from": NUMBER_FROM}}


class NoteIssue(Base):
    """An issue Workshop Vibes filed a note as, kept under its number there (no sequence of askdnd's: the number is
    Workshop Vibes'), with only what its senders read: where it stands, how it closed and the words they're told, and
    whose it is to confirm (R5). Its title is the team's and never kept here (R2)."""

    __tablename__ = "note_issues"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # to_fix, fixing, asks, merge_ok, ready (fixed and live: ready to try), closed (app/fft/wv.py ISSUE_STATES)
    state: Mapped[str] = mapped_column(String(10), default="to_fix", server_default="to_fix")
    close_reason: Mapped[str] = mapped_column(String(12), default="", server_default="")  # works, wont, same, cant_repro, withdrawn
    close_words: Mapped[str] = mapped_column(Text, default="", server_default="")  # what its senders read
    confirm_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)  # a player confirms it (R5)
    confirm_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SentNote(Base):
    """What anyone sent from a page: kept here, askdnd's outbox, and forwarded to Workshop Vibes (app/fft/wv.py), where
    a player's waits for an admin (R1). What Workshop Vibes did with it is written back: where it stands, what it was
    filed as, the issue it became and, for one taken up as an idea, how that idea stands."""

    __tablename__ = "sent_notes"
    __table_args__ = numbered_from()
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    first_name: Mapped[str] = mapped_column(String(60), default="", server_default="")  # who, as Claude may know them (T2)
    role: Mapped[str] = mapped_column(String(12), default="", server_default="")  # admin, dm, player, member
    kind: Mapped[str] = mapped_column(String(10), default="", server_default="")  # problem, idea, question
    text: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    page: Mapped[str] = mapped_column(String(120), default="", server_default="")
    context: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # never an email (T2)
    html: Mapped[str] = mapped_column(Text, default="", server_default="")  # the page as drawn: only on request (T4)
    state: Mapped[str] = mapped_column(String(10), default="waiting", server_default="waiting", index=True)  # waiting, filed, declined
    filed_as: Mapped[str] = mapped_column(String(10), default="", server_default="")  # issue, idea, question, answered
    issue_id: Mapped[int | None] = mapped_column(ForeignKey("note_issues.id", ondelete="SET NULL"), nullable=True, index=True)
    # The idea it joined, as its sender reads it (new, roadmap, shipped, declined, and why): "" when it joined none. Written
    # back only onto a note that has one (carried from the old ideas' table), as before the move
    idea_state: Mapped[str] = mapped_column(String(12), default="", server_default="")
    idea_reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    # What its sender last saw and last had a corner card about, as "<where it stands>:<last line to them>" (web.marker):
    # different from now is "new" on Notes you sent and the menu's count (seen), and one card (told)
    seen: Mapped[str] = mapped_column(String(40), default="", server_default="")
    told: Mapped[str] = mapped_column(String(40), default="", server_default="")
    staging: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # relayed from staging: always waits (T6)


class NoteIssuePart(Base):
    """A note's other issues, after its issue was Split… into several (issue 22, Brett's pick 2A, Nov 21): the note is the
    evidence of each, and its sender hears how each one turns out. The issue it was filed as stays `SentNote.issue_id`."""

    __tablename__ = "note_issue_parts"
    note_id: Mapped[int] = mapped_column(ForeignKey("sent_notes.id", ondelete="CASCADE"), primary_key=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("note_issues.id", ondelete="CASCADE"), primary_key=True, index=True)


class NoteLine(Base):
    """One line of a note's conversation its sender may read: their own (more words, Does it work now?), or one meant
    for them, on their note or to every sender on its issue (`to` "sender"). Never a rewritten list: a row each. A
    player's line waits for approval like a note (T1)."""

    __tablename__ = "sent_note_lines"
    __table_args__ = numbered_from()
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    note_id: Mapped[int | None] = mapped_column(ForeignKey("sent_notes.id", ondelete="CASCADE"), nullable=True, index=True)
    issue_id: Mapped[int | None] = mapped_column(ForeignKey("note_issues.id", ondelete="CASCADE"), nullable=True, index=True)
    who: Mapped[str] = mapped_column(String(10))  # sender, admin, claude, askdnd
    to: Mapped[str] = mapped_column(String(10), default="", server_default="")  # sender(s) (they see it), claude
    text: Mapped[str] = mapped_column(Text)
    approved: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Its way to and from Workshop Vibes: a sender's line held, sent or refused with why, and Does it work now?'s answer;
    # a line written back, Workshop Vibes' name for it ("on:number:place"). Never their words
    context: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class NotePicture(Base):
    """A picture with a note or a line: the full one (only its sender) and the safe copy (a player's character notes
    blurred at capture; what anyone viewing as them and Workshop Vibes see, T5)."""

    __tablename__ = "sent_note_pictures"
    __table_args__ = numbered_from()
    id: Mapped[int] = mapped_column(primary_key=True)
    note_id: Mapped[int | None] = mapped_column(ForeignKey("sent_notes.id", ondelete="CASCADE"), nullable=True, index=True)
    line_id: Mapped[int | None] = mapped_column(ForeignKey("sent_note_lines.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(10), default="page", server_default="page")  # page, added
    key: Mapped[str] = mapped_column(String(200), ForeignKey("stored_files.key"))
    safe_key: Mapped[str | None] = mapped_column(String(200), ForeignKey("stored_files.key"), nullable=True)


class NoteEvent(Base):
    """Every change to a note: who, what, which note. Append-only (T7); what people wrote isn't copied here, only
    referred to. Each one written tells every open page (app/fft/live.py)."""

    __tablename__ = "note_events"
    __table_args__ = numbered_from()
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), index=True)  # (when written, not the transaction's start)
    actor: Mapped[str] = mapped_column(String(40))  # "user:3", "claude", "askdnd"
    kind: Mapped[str] = mapped_column(String(30), index=True)  # note_sent, line_added
    note_id: Mapped[int] = mapped_column(Integer, index=True)  # (a number, not a link: the record outlives what it names)
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class ApiKey(Base):
    """A key for an actor in one place, with what it may do (T6; app/fft/keys.py): only its hash is kept."""

    __tablename__ = "api_keys"
    __table_args__ = numbered_from()
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    actor: Mapped[str] = mapped_column(String(20))  # claude, relay, mini, github
    scopes: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
