"""What askdnd keeps of Found, Fixed, Tried's tables (`fft_`) since its Workshop became Workshop Vibes' (Dec 3,
Roadmap item 64): the note path (notes, their lines and pictures, the issues and ideas their replies write back, the
events that refresh Notes you sent) and the keys /api/fft still checks. The 23 tables only the Workshop's own pages read
went in its step 2 (a copy kept 90 days beside the nightly backups, app/backup.py `workshop_copy`); these go once
notes have askdnd tables of their own (step 3). Words people write live in their own rows (notes, lines), so they can
be erased without breaking the record (T7)."""

from datetime import datetime
from typing import ClassVar

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, false, func
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class _Stamped:
    workspace_id: Mapped[int] = mapped_column(Integer, default=1, server_default="1", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FftItem(_Stamped, Base):
    """A Roadmap item: the one order of all work is the items' order, then each item's areas (R15). "Fixes and polish"
    is the standing item that holds bug batches with no feature of their own."""

    __tablename__ = "fft_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    place: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    section: Mapped[str] = mapped_column(String(10), default="next", server_default="next")  # now, next, later, shipped, not_doing
    standing: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # (Brett's review started on it: piece 2)
    next_step: Mapped[str] = mapped_column(String(200), default="", server_default="")
    next_whose: Mapped[str] = mapped_column(String(10), default="", server_default="")  # "brett" (skipped by R15), "claude", ""
    # The Roadmap in askdnd (Brett's picks, Nov 20): why it matters, its size (S, M, L), a status line saying where it
    # stands in a few words, and when it shipped. Server defaults only, read when used (the carry-over migration writes
    # items through today's models before these columns exist: as fft_areas' lanes)
    __mapper_args__: ClassVar[dict] = {"eager_defaults": False}
    # (deferred: read only when a page asks, together, so a query by today's model works on a database before them)
    why: Mapped[str] = mapped_column(Text, server_default="", deferred=True, deferred_group="roadmap")
    size: Mapped[str] = mapped_column(String(2), server_default="", deferred=True, deferred_group="roadmap")
    status: Mapped[str] = mapped_column(String(200), server_default="", deferred=True, deferred_group="roadmap")
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, server_default=sa_text("NULL"), deferred=True, deferred_group="roadmap")
    # Development's one queue (issue 62, Brett's picks Nov 20): a Roadmap build's place among the builds and the Product Area
    # batches (his drag; none yet: after those placed, in the order they had), and held below the line
    queue_place: Mapped[int | None] = mapped_column(Integer, nullable=True, server_default=sa_text("NULL"), deferred=True, deferred_group="roadmap")
    held: Mapped[bool] = mapped_column(Boolean, server_default=false(), deferred=True, deferred_group="roadmap")
    # What it changed, with its numbers (Brett, Nov 20): its first line the headline, each line after it one result
    result: Mapped[str] = mapped_column(Text, server_default="", deferred=True, deferred_group="roadmap")
    # The item's page (issues 60, 61, Brett's picks Nov 21, docs/mockups/roadmap-item-page/): the decisions behind its why, a
    # quiet line under it (the why itself: its first line the headline, each line after it a point); and Scope it, when
    # Brett asked for its scope (first in Claude's queue until its first version is written, or he says Not now)
    why_from: Mapped[str] = mapped_column(Text, server_default="", deferred=True, deferred_group="roadmap")
    scope_asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, server_default=sa_text("NULL"), deferred=True, deferred_group="roadmap")


class FftArea(_Stamped, Base):
    """A batch of Claude's work under one item, tried together in rounds: a Product Area's fixes under Fixes and polish
    (`key` names it in app/data/taxonomy.json; Brett, Nov 18), or a Roadmap build's own (no key). One is Claude's at a
    time: the lock has an owner and lapses (R11)."""

    __tablename__ = "fft_areas"
    __mapper_args__: ClassVar[dict] = {"eager_defaults": False}  # (the lane columns' defaults are read when used, never fetched on insert:
    # the carry-over migration writes areas before they exist)
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("fft_items.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(20), default="", server_default="", index=True)
    title: Mapped[str] = mapped_column(String(80))
    place: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    round_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    lock_owner: Mapped[str] = mapped_column(String(60), default="", server_default="")
    lock_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The lane its plan takes (the work flow's slice 3, Brett's picks Nov 19): ship (no test from Brett), look (merged,
    # Brett tries the batch after), careful (his round first). Picked by rules (app/fft/lanes.py), moved up by anyone,
    # down only by an admin, with who and why; an incident keeps it at careful until `careful_until` (30 days). No
    # Python default: a row the carry-over migration (0c3e5a7b9d14) writes through this model never names them.
    lane: Mapped[str] = mapped_column(String(10), server_default="")
    lane_by: Mapped[str] = mapped_column(String(80), server_default="")
    lane_why: Mapped[str] = mapped_column(String(300), server_default="")
    careful_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, server_default=sa_text("NULL"))
    # Claude's run on the Mac Mini's test seats, owed before its pull request merges (issue 199, Brett's pick 3A: a lane
    # rule asks for it, as the bridge and the extension's does, since they can't be tried on his Mac or staging): asked
    # when a pull request touches such a rule's files, kept when Claude records the run (rules.want_mini, mini_ran).
    mini_wanted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, server_default=sa_text("NULL"))
    mini_why: Mapped[str] = mapped_column(String(300), server_default="")
    mini_ran_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, server_default=sa_text("NULL"))
    # Below Work's cut line (Brett's picks on The Work Pages, Nov 20): Claude takes only the plans above it
    held: Mapped[bool] = mapped_column(Boolean, server_default=false())
    # A Product Area batch's place in Development's one queue (issue 62), beside the Roadmap builds
    queue_place: Mapped[int | None] = mapped_column(Integer, nullable=True, server_default=sa_text("NULL"))


class FftIdea(_Stamped, Base):
    """An idea or enhancement on its own list: notes join it ("me too"); accepted onto an item, shipped, or declined
    with why."""

    __tablename__ = "fft_ideas"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    state: Mapped[str] = mapped_column(String(12), default="new", server_default="new")  # new, roadmap, shipped, declined
    item_id: Mapped[int | None] = mapped_column(ForeignKey("fft_items.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="", server_default="")


class FftIssue(_Stamped, Base):
    """The work: a problem to fix, made from notes (R1, R2) or from a failed try (R3). Its state says whose turn it is
    (rules.ISSUE_TURN); closed issues carry their reason."""

    __tablename__ = "fft_issues"
    __mapper_args__: ClassVar[dict] = {"eager_defaults": False}  # (`kind`'s default is read when used, never fetched on insert:
    # the carry-over migration writes issues before that column exists, as fft_areas' lanes)
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int | None] = mapped_column(ForeignKey("fft_areas.id", ondelete="SET NULL"), nullable=True, index=True)
    feature: Mapped[str] = mapped_column(String(20), default="", server_default="", index=True)  # what it's about (app/fft/taxonomy.py)
    kind: Mapped[str] = mapped_column(String(12), server_default="fix")  # fix or improvement (rules.ISSUE_KINDS; Nov 20). No
    # Python default: written only for an improvement, so the carry-over (migration 0c3e5a7b9d14, through today's models)
    # never writes a column its database doesn't have yet
    title: Mapped[str] = mapped_column(String(120))
    # to_fix (queued), fixing (in hand), asks (Claude asks Brett), merge_ok (a player-prompted fix waits for Brett's OK,
    # R17), ready (fixed and live: ready to try), closed
    state: Mapped[str] = mapped_column(String(10), default="to_fix", server_default="to_fix", index=True)
    close_reason: Mapped[str] = mapped_column(String(12), default="", server_default="")  # works, wont, same, cant_repro, withdrawn
    close_words: Mapped[str] = mapped_column(Text, default="", server_default="")  # what its senders read
    same_as_id: Mapped[int | None] = mapped_column(ForeignKey("fft_issues.id", ondelete="SET NULL"), nullable=True)
    reopened: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # times it came back after closing
    pr: Mapped[str] = mapped_column(String(300), default="", server_default="")
    fixed_in: Mapped[str] = mapped_column(String(40), default="", server_default="")  # the commit that fixed it
    from_player: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # a player's words prompted it (R17)
    # where it came from (rules.SOURCES: note, check, sentry, speed, live_test, iphone, review, claude; R10's slice 5); ""
    # on issues made before it, whose source rules.source_of works out. No Python default, as `kind`: written only when
    # known, so the carry-over migration never writes a column its database doesn't have yet
    source: Mapped[str] = mapped_column(String(16), server_default="")
    origin_try_id: Mapped[int | None] = mapped_column(ForeignKey("fft_tries.id", ondelete="SET NULL", use_alter=True, name="fft_issues_origin_try_fkey"), nullable=True)
    confirm_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)  # a player confirms it (R5)
    confirm_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # three days, then Brett's


class FftNote(_Stamped, Base):
    """What anyone sent from a page. A player's waits for an admin (R1): none of it reaches Claude until approved,
    when it's filed as an issue (or joined to one), an idea, an answered question, or declined with why."""

    __tablename__ = "fft_notes"
    id: Mapped[int] = mapped_column(primary_key=True)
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
    filed_as: Mapped[str] = mapped_column(String(10), default="", server_default="")  # issue, idea, answered
    issue_id: Mapped[int | None] = mapped_column(ForeignKey("fft_issues.id", ondelete="SET NULL"), nullable=True, index=True)
    idea_id: Mapped[int | None] = mapped_column(ForeignKey("fft_ideas.id", ondelete="SET NULL"), nullable=True)
    try_id: Mapped[int | None] = mapped_column(ForeignKey("fft_tries.id", ondelete="SET NULL", use_alter=True, name="fft_notes_try_fkey"), nullable=True)
    # What its sender last saw and last had a corner card about, as "<where it stands>:<last line to them>" (web.marker):
    # different from now is "new" on Notes you sent and the menu's count (seen), and one card (told)
    seen: Mapped[str] = mapped_column(String(40), default="", server_default="")
    told: Mapped[str] = mapped_column(String(40), default="", server_default="")
    staging: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # relayed from staging: always waits (T6)


class FftLine(_Stamped, Base):
    """One line of a conversation, on a note (with its sender) or on an issue (Brett and Claude, or to every sender of
    its notes). Never a rewritten list: a row each. A player's line waits for approval like a note (T1)."""

    __tablename__ = "fft_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    note_id: Mapped[int | None] = mapped_column(ForeignKey("fft_notes.id", ondelete="CASCADE"), nullable=True, index=True)
    issue_id: Mapped[int | None] = mapped_column(ForeignKey("fft_issues.id", ondelete="CASCADE"), nullable=True, index=True)
    who: Mapped[str] = mapped_column(String(10))  # sender, admin, claude, askdnd
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    to: Mapped[str] = mapped_column(String(10), default="", server_default="")  # sender(s) (they see it), claude, "" (internal)
    text: Mapped[str] = mapped_column(Text)
    approved: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # (its way to and from Workshop Vibes, step 7: a sender's line held, sent or refused with why, and Does it work
    # now?'s answer; a line written back, Workshop Vibes' name for it: {"on", "number", "place"}. Never their words)
    # (deferred, the server's default never sent or read back with an insert: askdnd's old migrations still write and
    # read lines with this model before the column exists, tests/test_models.py's carry-over)
    context: Mapped[dict] = mapped_column(JSONB, server_default="{}", deferred=True)
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012 (SQLAlchemy's own mapping)


class FftPicture(_Stamped, Base):
    """A picture with a note or a line: the full one (only its sender and, if not kept from them, admins) and the
    safe copy (a player's character notes blurred at capture; what approvers and Claude see, T5)."""

    __tablename__ = "fft_pictures"
    id: Mapped[int] = mapped_column(primary_key=True)
    note_id: Mapped[int | None] = mapped_column(ForeignKey("fft_notes.id", ondelete="CASCADE"), nullable=True, index=True)
    line_id: Mapped[int | None] = mapped_column(ForeignKey("fft_lines.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(10), default="page", server_default="page")  # page, added
    key: Mapped[str] = mapped_column(String(200), ForeignKey("stored_files.key"))
    safe_key: Mapped[str | None] = mapped_column(String(200), ForeignKey("stored_files.key"), nullable=True)


class FftNoteIssue(Base):
    """A note's other issues, after its issue was Split… into several (issue 22, Brett's pick 2A, Nov 21): the note is the
    evidence of each, and its sender hears how each one turns out. The issue it was filed as stays `FftNote.issue_id`."""

    __tablename__ = "fft_note_issues"
    note_id: Mapped[int] = mapped_column(ForeignKey("fft_notes.id", ondelete="CASCADE"), primary_key=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("fft_issues.id", ondelete="CASCADE"), primary_key=True, index=True)


class FftTry(_Stamped, Base):
    """One go at a check: who, on what device, where, on which app version and check version, and how it went. Never
    edited: a correction is a new try that replaces it (R6)."""

    __tablename__ = "fft_tries"
    id: Mapped[int] = mapped_column(primary_key=True)
    check_id: Mapped[int] = mapped_column(Integer, index=True)  # (its check, kept as a number: the checks are Workshop Vibes' since Dec 3, their table gone; item 64)
    version: Mapped[int] = mapped_column(Integer)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor: Mapped[str] = mapped_column(String(10), default="person", server_default="person")  # person, mini
    device: Mapped[str] = mapped_column(String(12), default="laptop", server_default="laptop")  # laptop, iphone, ipad, mac_mini
    where: Mapped[str] = mapped_column(String(10), default="live", server_default="live")  # live, staging, local
    app_version: Mapped[str] = mapped_column(String(40), default="", server_default="")
    result: Mapped[str] = mapped_column(String(8))  # passed, failed, cant, untried (a correction back to To try)
    cant_kind: Mapped[str] = mapped_column(String(8), default="", server_default="")  # later, blocked, wrong
    blocked_by: Mapped[int | None] = mapped_column(ForeignKey("fft_issues.id", ondelete="SET NULL"), nullable=True)
    why: Mapped[str] = mapped_column(Text, default="", server_default="")
    replaces_id: Mapped[int | None] = mapped_column(ForeignKey("fft_tries.id", ondelete="SET NULL"), nullable=True)
    replaced: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    round_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # (its round, kept as a number: the rounds' table is gone; item 64)


class FftEvent(Base):
    """Every change: who, what, which thing, from and to. Append-only (T7); states are kept on the rows and must match
    a replay of these. What people wrote isn't copied here, only referred to."""

    __tablename__ = "fft_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(Integer, default=1, server_default="1", index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), index=True)  # (when written, not the transaction's start: T8's settle)
    actor: Mapped[str] = mapped_column(String(40))  # "user:3", "claude", "mini", "askdnd"
    kind: Mapped[str] = mapped_column(String(30), index=True)  # rules.EVENTS
    thing: Mapped[str] = mapped_column(String(10))  # note, issue, idea, check, try, area, item, question, round
    thing_id: Mapped[int] = mapped_column(Integer, index=True)
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # {"from": …, "to": …, …}
    area_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # for a listener that hears one area


class FftKey(_Stamped, Base):
    """A key for an actor in one place, with what it may do (T6): Claude on askdnd.ai, staging's relay, the Mac Mini.
    Only its hash is kept."""

    __tablename__ = "fft_keys"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    actor: Mapped[str] = mapped_column(String(20))  # claude, relay, mini, github
    scopes: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

