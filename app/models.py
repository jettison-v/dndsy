"""Campaign data model. See docs/ARCHITECTURE.md ("Data").

Privacy: there is deliberately no table for transcripts. Only the extracted
story (recaps, events, entities) is stored.
"""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
    func,
)
from sqlalchemy import (
    text as sql,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app import books as _books
from app.db import Base


def _enum(cls):
    return Enum(cls, native_enum=False, length=20, values_callable=lambda e: [m.value for m in e])


class Role(StrEnum):
    """A person's role in one campaign (app/access.py)."""

    DM = "dm"  # includes Reviewer; never sees the notes of the campaign's characters
    REVIEWER = "reviewer"
    PLAYER = "player"


class EntityKind(StrEnum):
    PC = "pc"  # player character (details in `characters`)
    NPC = "npc"
    PLACE = "place"
    FACTION = "faction"
    QUEST = "quest"
    ITEM = "item"
    CREATURE = "creature"
    OTHER = "other"


class Status(StrEnum):
    DRAFT = "draft"  # AI output, not yet reviewed
    PUBLISHED = "published"  # reviewed by Brett, visible to the table


class EventKind(StrEnum):
    EVENT = "event"
    REVEAL = "reveal"  # new lore or information learned
    DECISION = "decision"
    LOOT = "loot"
    THEORY = "theory"  # speculation; recaps list these as open threads, not facts


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(Timestamped, Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)  # stored lowercase
    name: Mapped[str] = mapped_column(String(200))
    # Their tool role, set on Backstage › People: member | admin, or "removed" (can't sign in). None = not set in the
    # app (people imported but never invited); the Railway lists decide. Roles at a table are in campaign_members.
    access: Mapped[str | None] = mapped_column(String(20))
    # The campaign they last opened (the switcher in the menu bar, or a /c/<campaign>/ address); see app/access.py
    current_campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dice: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # their dice: set, material, by_type (app/dice.py)
    # Can send feedback for Claude with \ though not an admin (Brett's test accounts; app/fft/sending.py), set on Accounts
    feedback: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Email (app/digest.py): {"inbox": {campaign id: on/off, a person's own choice}, "at": {campaign id: when the last
    # digest went out}, "checked": {campaign id: the table's date it was last looked at}}
    emails: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class Campaign(Timestamped, Base):
    __tablename__ = "campaigns"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    dm_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    ddb_campaign_id: Mapped[str | None] = mapped_column(String(40))  # the matching campaign on D&D Beyond, if known
    # Its art style for pictures drawn from a description (app/drawing.py; Brett, 2026-11-04): {"words": "...",
    # "refs": [picture ids to match, up to 4], "off": true when its DM switched Describe it off}
    art_style: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # Features and Labs switched on here (app/vtt.py: feature keys and "labs"); a test campaign switches nothing on by itself
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    vtt_pieces: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # Its books (app/books.py): which private rules books its lookups use, set on Backstage › Settings › Books
    books: Mapped[list] = mapped_column(JSONB, default=lambda: list(_books.DEFAULT),
                                        server_default=sql(f"'{_books.DEFAULT_JSON}'::jsonb"))
    # The fight running in its D&D Beyond VTT, as askdnd last heard it (app/fight.py): the order, the round, whose turn
    fight: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # (no fight: NULL, not JSON null)
    fight_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When a DM's browser with any D&D Beyond page open was last heard (app/ddb_bridge.py `carried`): while it's recent,
    # that browser makes the changes of a character whose own sheet is closed (DM Backup, Brett 2026-11-02)
    backup_heard_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the DM's open D&D Beyond VTT page last asked for initiative numbers to set (app/initiative.py), kept apart
    # from the fight so asking every few seconds doesn't redraw every page
    vtt_heard_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # askdnd's table (docs/plans/2026-11-06-table-build-plan.md): the place the players see (its map, tokens and fog),
    # and the DM's battle settings ({"enemy_hp": "status" | "numbers" | "none", "group": "once" | "each", "new": "seen" |
    # "hidden"}; app/table_fight.py SETTINGS)
    shown_place_id: Mapped[int | None] = mapped_column(ForeignKey("places.id", ondelete="SET NULL", use_alter=True, name="campaigns_shown_place_id_fkey"), nullable=True)
    table_settings: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # A recording's speaker names matched to people (Session Story): {name: user id, or 0 for no one at the table}
    speakers: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    members: Mapped[list[CampaignMember]] = relationship(back_populates="campaign")


class ToolSetting(Base):
    """A setting for the whole tool, e.g. the monthly Claude spending limit (one Anthropic account pays for every
    campaign, so it isn't a campaign's)."""

    __tablename__ = "tool_settings"
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="", server_default="")


class CampaignMember(Base):
    """A person's role in one campaign (the DM of one campaign may play in another). Leaving keeps the row with
    left_on set, so who was at the table stays answerable; one current row per person and campaign."""

    __tablename__ = "campaign_members"
    __table_args__ = (
        Index("campaign_members_one_current", "campaign_id", "user_id", unique=True, postgresql_where=sql("left_on IS NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[Role] = mapped_column(_enum(Role))
    joined_on: Mapped[date] = mapped_column(Date, server_default=func.current_date())
    left_on: Mapped[date | None] = mapped_column(Date)
    campaign: Mapped[Campaign] = relationship(back_populates="members")
    user: Mapped[User] = relationship()


class Entity(Timestamped, Base):
    """Anything with a name in the story: PCs, NPCs, places, factions, quests, items."""

    __tablename__ = "entities"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    kind: Mapped[EntityKind] = mapped_column(_enum(EntityKind))
    name: Mapped[str] = mapped_column(String(200))  # current canonical name
    # A person's race and class ({"race": "Owlin", "class": "Wizard"}; class is what they do when they have none), from a
    # draft or the DM: on their entry, and the start of Describe it's words (Brett, Nov 7)
    traits: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    summary: Mapped[str] = mapped_column(Text, default="")
    quest_open: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # quests only
    status: Mapped[Status] = mapped_column(_enum(Status), default=Status.DRAFT)
    # "Regenerate description": Claude's proposed rewrite awaiting a reviewer, and
    # the summary it replaced once accepted (for Undo).
    draft_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    draft_fact_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True)  # facts Claude worked into draft_summary
    # Who wrote the description last: "claude", a person's name, or "" (not known). A person's words are kept: Claude's
    # later updates arrive as marked-up edits of them (content workflows step 3).
    summary_by: Mapped[str] = mapped_column(String(200), default="", server_default="")
    aliases: Mapped[list[EntityAlias]] = relationship(cascade="all, delete-orphan")

    @property
    def written_by_person(self) -> str:
        """The person who wrote the description last ("" when Claude did, or it isn't known)."""
        return "" if self.summary_by in ("", "claude") else self.summary_by

    @property
    def display_aliases(self) -> list[EntityAlias]:
        """Real other names only (nicknames, former names); misspellings hidden."""
        return [a for a in self.aliases if not a.misspelling]


class StoredFile(Base):
    """One file in askdnd's file storage (app/files.py): S3 under v2/files/ on beta, a folder locally.

    Its key is "<campaign id>/<sha256 of the bytes>.<ext>", so what a key holds never changes. Rows that use a file
    point here with a foreign key (named *_key). Nightly, after the backup, files.sweep() notes which files nothing
    uses and deletes them once no kept backup could need them; this table is the backup's list of files."""

    __tablename__ = "stored_files"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"), index=True, nullable=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    unused_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EntityPicture(Timestamped, Base):
    """A picture in askdnd (app/pictures.py; Brett, 2026-11-04, docs/mockups/pictures/: one kind of picture, one place):
    a World entry's (portrait, map, banner) or one of a character's creatures' (`character_id` and `creature`: a
    familiar's is "familiar", one picture across its forms; another creature's its D&D Beyond id). Uploaded or drawn
    from a description, its files are in file storage (app/files.py), resized; D&D Beyond's art is only a `link`."""

    __tablename__ = "entity_pictures"
    __table_args__ = (UniqueConstraint("character_id", "creature", name="uq_entity_pictures_creature"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int | None] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), unique=True, nullable=True)
    character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True, nullable=True)
    creature: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # A rule book's cover (issue 117): the book's key, one cover each, seen only on Rule books (admins)
    book: Mapped[str | None] = mapped_column(String(20), unique=True, nullable=True)
    content_type: Mapped[str] = mapped_column(String(100), default="image/webp", server_default="image/webp")
    file_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), index=True, nullable=True)  # up to 1200 px
    thumb_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), index=True, nullable=True)  # 320 px square crop
    source: Mapped[str] = mapped_column(String(20), default="upload", server_default="upload")  # upload | drawn | ddb
    words: Mapped[str] = mapped_column(Text, default="", server_default="")  # drawn: what it was asked to draw
    style: Mapped[str] = mapped_column(Text, default="", server_default="")  # drawn: the campaign's art style then
    link: Mapped[str] = mapped_column(String(500), default="", server_default="")  # ddb: D&D Beyond's art, never copied
    added_by: Mapped[str] = mapped_column(String(320), default="", server_default="")
    # Framed (feedback 12, docs/mockups/picture-framing.html A): {"x", "y"} its middle as fractions of the picture, "zoom"
    # (1 = the square as big as the picture's short side). None: askdnd's guess by what it's of (pictures.FRAMES)
    frame: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class EntityAlias(Base):
    """Other names: renames (Sarkas -> No Name), nicknames, common mis-transcriptions."""

    __tablename__ = "entity_aliases"
    __table_args__ = (UniqueConstraint("entity_id", "alias"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), index=True)
    alias: Mapped[str] = mapped_column(String(200))
    note: Mapped[str] = mapped_column(String(300), default="")  # e.g. "former name"
    # A misspelling (e.g. how a transcript mishears a name) is used for matching
    # and linking but never shown as "also known as".
    misspelling: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class Fact(Timestamped, Base):
    """Something anyone at the table adds to an entity page. A reviewer merges it
    (shown on the page as written; the summary is not rewritten) or rejects it."""

    __tablename__ = "facts"
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(Text)
    author_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    author_email: Mapped[str] = mapped_column(String(320), default="", server_default="")
    # pending | merged | rejected | done (worked into the description, or marked Done by the DM or an editor)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    # "addition" (something new) or "correction" (something on the page is wrong)
    kind: Mapped[str] = mapped_column(String(20), default="addition", server_default="addition")
    seen: Mapped[str] = mapped_column(String(40), default="", server_default="")  # the status its author last saw (Your notes' badge)
    reply: Mapped[str] = mapped_column(Text, default="", server_default="")  # the DM's word to its author when deciding it (optional)
    told: Mapped[str] = mapped_column(String(40), default="", server_default="")  # the status its author last had a card about

    @property
    def labeled_text(self) -> str:
        return f"Correction: {self.text}" if self.kind == "correction" else self.text


class Suggestion(Timestamped, Base):
    """A correction or addition from someone at the table about a session or the
    glossary (entity suggestions are Facts). Reviewers act on these from Review."""

    __tablename__ = "suggestions"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    target_type: Mapped[str] = mapped_column(String(20))  # "session" or "glossary"
    target_id: Mapped[int | None] = mapped_column(Integer)  # session or glossary term id; None = new glossary term
    kind: Mapped[str] = mapped_column(String(20), default="correction")  # correction | addition
    text: Mapped[str] = mapped_column(Text)
    author_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    author_email: Mapped[str] = mapped_column(String(320), default="", server_default="")
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")  # pending | used | done | dismissed
    # From the DM: skipped review, went straight into the session's answers, and shows
    # under the recap until the session is redrafted and published again.
    from_dm: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    seen: Mapped[str] = mapped_column(String(40), default="", server_default="")  # the status its author last saw (Your notes' badge)
    reply: Mapped[str] = mapped_column(Text, default="", server_default="")  # the DM's word to its author when deciding it (optional)
    told: Mapped[str] = mapped_column(String(40), default="", server_default="")  # the status its author last had a card about


class EntityRelation(Timestamped, Base):
    """A typed link between two entities: "Aldric parent_of Kieran". Types and
    their wording (incl. inverses) are in app/relations.py."""

    __tablename__ = "relationships"
    __table_args__ = (UniqueConstraint("from_entity_id", "type", "to_entity_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    from_entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(30))
    to_entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), index=True)
    note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    from_entity: Mapped[Entity] = relationship(foreign_keys=[from_entity_id])
    to_entity: Mapped[Entity] = relationship(foreign_keys=[to_entity_id])


NEW_CHARACTER = "New character"  # the name until the sheet can be read (Brett, 2026-10-30: it stuck when a sheet was private)


class Character(Timestamped, Base):
    """A player character. It belongs to its player, not to a campaign: its D&D Beyond copy, notes, pins and
    reminders travel with it. Which campaign it's in (and its story page there) is a CampaignCharacter."""

    __tablename__ = "characters"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="", server_default="")  # one name, shown in every campaign
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    ddb_id: Mapped[str | None] = mapped_column(String(40))  # D&D Beyond character id
    ddb_campaign_id: Mapped[str | None] = mapped_column(String(40))  # the D&D Beyond campaign its sheet says it's in
    player_name: Mapped[str] = mapped_column(String(200), default="", server_default="")  # who plays it, before they have an account
    # A test copy (VTT 0.1): the same D&D Beyond sheet as this character, with its own play state, in a test campaign
    copy_of_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="SET NULL"))
    wild_shape: Mapped[str | None] = mapped_column(String(200), nullable=True)  # the form they're in on Battle (app/wild_shape.py), set by their player
    # What they're concentrating on (app/spellbook.py), set by their player: {"spell", "key", "level", "round", "rounds"}
    concentration: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Readied (app/readying.py; feedback 14, docs/mockups/hide-ready.html): {"key", "name", "kind", "trigger", "level"}, what
    # the character will do with its Reaction and when, from the Ready action until it's used or its next turn starts
    readied: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Your turn's bar on askdnd's table (app/turn_bar.py): {"moved": feet, "dash": n, "used": ["action", "bonus",
    # "reaction"]}, cleared when its next turn begins (app/fight.py heard)
    turn: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    level_up: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # what's new since it last leveled, until read (app/level_up.py)
    conditions: Mapped[list | None] = mapped_column(JSONB, nullable=True)  # [{"name": "Invisible", "source": "Ring of Invisibility"}] (app/conditions.py)
    # Where each of its familiars is, by its D&D Beyond creature id (app/creatures.py, Brett 2026-11-04: a familiar exists
    # only once cast): {"<id>": {"state": "here" | "away" | "gone", "kind": "Celestial", "why": "0 Hit Points"}}
    companions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # Its familiar's and steed's stories, for their World entries (app/companion_story.py): {"familiar": {"entity": 12,
    # "log": [{"on": "2026-11-05", "what": "cast", "form": "Owl", "kind": "Celestial"}]}}
    creature_story: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # When its player's askdnd extension last heard its D&D Beyond sheet (app/ddb_bridge.py): the sheet can be reached
    sheet_heard_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When it was last heard, kept after the sheet closes (sheet_heard_at is cleared then): a connection that got worse
    # tonight says so loudly (app/live.py `dropped`, _conn_band.html; Brett, Nov 13)
    sheet_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    owner: Mapped[User | None] = relationship()
    snapshot: Mapped[CharacterSnapshot | None] = relationship(back_populates="character", uselist=False, passive_deletes=True)
    memberships: Mapped[list[CampaignCharacter]] = relationship(
        back_populates="character", order_by="CampaignCharacter.id", cascade="all, delete-orphan", passive_deletes=True,
        lazy="selectin")

    @property
    def membership(self) -> CampaignCharacter | None:
        """The campaign it's in now (at most one, like on D&D Beyond)."""
        return next((m for m in self.memberships if m.left_on is None), None)

    @property
    def campaign_id(self) -> int | None:
        m = self.membership
        return m.campaign_id if m else None

    @property
    def entity(self) -> Entity | None:
        """Its story page in the campaign it's in now."""
        m = self.membership
        return m.entity if m else None

    @property
    def wild_shape_keep(self) -> list | None:
        """What its current campaign's DM lets it keep in Wild Shape (a ruling, so per campaign)."""
        m = self.membership
        return m.wild_shape_keep if m else None

    @wild_shape_keep.setter
    def wild_shape_keep(self, value: list | None) -> None:
        if (m := self.membership) is not None:
            m.wild_shape_keep = value

    @property
    def item_choices(self) -> dict:
        """{inventory id: which kind of an item this copy is} (a Dragon-Touched Focus's family: conditions.item_options)."""
        m = self.membership
        return (m.item_choices if m else None) or {}

    @item_choices.setter
    def item_choices(self, value: dict) -> None:
        if (m := self.membership) is not None:
            m.item_choices = value or None

    @property
    def player(self) -> str:
        """Who plays it, as a page says it: the name the table wrote, else their account's (an email isn't a name)."""
        return next((n for n in (self.player_name, self.owner.name if self.owner else "") if n and "@" not in n), "")


class CampaignCharacter(Base):
    """A character in a campaign: its story page there, when it joined and left. Leaving keeps the row (and the
    story page, events and recaps), so who was at the table in a session stays answerable."""

    __tablename__ = "campaign_characters"
    __table_args__ = (
        Index("campaign_characters_one_current", "character_id", unique=True, postgresql_where=sql("left_on IS NULL")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), index=True)  # its story page (again if it rejoins)
    joined_on: Mapped[date] = mapped_column(Date, server_default=func.current_date())
    left_on: Mapped[date | None] = mapped_column(Date)
    # What the DM lets it keep in Wild Shape (item and feature keys from the sheet's form_options), set by its player
    wild_shape_keep: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Which kind of an item this copy is, marked by its player; moves to askdnd's own inventory when that exists
    item_choices: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    character: Mapped[Character] = relationship(back_populates="memberships")
    entity: Mapped[Entity] = relationship()


class CharacterSnapshot(Timestamped, Base):
    """The last good copy of a character from D&D Beyond (unofficial data; see app/ddb.py).

    A failed refresh only updates status/error/attempted_at: raw, summary and
    fetched_at always hold the last copy that worked, so the app keeps working
    when D&D Beyond is down or changes its format. Player notes are stripped
    before storing (ddb.sanitize).
    """

    __tablename__ = "character_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), unique=True)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # when the good copy was fetched
    # The whole sheet (about half a megabyte) loads only when it's read: most pages need the summary alone, and on Railway
    # every sheet loaded is sent across its network (Nov 20: the party page took 2 s loading twelve of them).
    raw: Mapped[dict | None] = mapped_column(JSONB, deferred=True)
    summary: Mapped[dict | None] = mapped_column(JSONB)  # ddb.parse_character(raw)
    status: Mapped[str] = mapped_column(String(20), default="ok", server_default="ok")  # result of the latest attempt
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # when the copy kept was last read from the sheet itself (the extension's, `characters.Read.sheet`): a public read
    # within characters.PUBLIC_TRAILS of it can be behind, so it never takes its place
    sheet_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    character: Mapped[Character] = relationship(back_populates="snapshot")


class CharacterPick(Timestamped, Base):
    """A player's own marks on their character: a pin (kind "star": show it on Battle),
    the shortlist ("fav"), a reminder ("remind") or their one note on a thing ("note").
    Only the character's player can set them; like character notes, the DM never sees
    them (app/picks.py)."""

    __tablename__ = "character_picks"
    __table_args__ = (UniqueConstraint("character_id", "kind", "ref"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # "star" (pin) | "remind" | "fav" (shortlist) | "note" | "order"
    ref: Mapped[str] = mapped_column(String(300))  # a key from the parsed sheet, e.g. "spell:Moonbeam"
    label: Mapped[str] = mapped_column(String(500), default="", server_default="")  # shown if the thing disappears from the sheet
    note: Mapped[str] = mapped_column(Text, default="", server_default="")  # on "note" rows: the player's note on the thing


class ToolCorrection(Timestamped, Base):
    """An admin's correction to how askdnd reads D&D Beyond, e.g. "Fleet of Foot is always on" or "hide
    Circle Magic from Battle". A parser mistake is wrong for everyone, so it applies to every character in every
    campaign (a campaign's own rulings are HouseRules), and is kept as feedback for improving the parser."""

    __tablename__ = "tool_corrections"
    __table_args__ = (UniqueConstraint("ref", "field"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    ref: Mapped[str] = mapped_column(String(300))  # e.g. "feature:Fleet of Foot", "spell:Moonbeam", a Situational key
    field: Mapped[str] = mapped_column(String(30))  # "feature_group" | "situ_group" | "battle"
    value: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str] = mapped_column(String(300), default="", server_default="")  # why, in a few words
    set_by: Mapped[str] = mapped_column(String(320), default="", server_default="")


class HouseRule(Timestamped, Base):
    """A DM's ruling for one campaign that changes how askdnd treats something it knows ("Magic Missile: one roll
    for all darts"). It points at the tool's knowledge and never edits it: removing the row brings the tool's value
    back (app/house_rules.py works out the effective value)."""

    __tablename__ = "house_rules"
    __table_args__ = (UniqueConstraint("campaign_id", "target_kind", "target_key", "field"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    target_kind: Mapped[str] = mapped_column(String(20))  # "spell" (a roll recipe); later sheet items and rules terms
    target_key: Mapped[str] = mapped_column(String(200))  # the recipe's name, e.g. "Magic Missile"
    field: Mapped[str] = mapped_column(String(30))  # what it changes (house_rules.FIELDS)
    value: Mapped[str] = mapped_column(Text, default="", server_default="")
    reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    set_by: Mapped[str] = mapped_column(String(200), default="", server_default="")  # the DM's (or an admin's) name


class CampaignContent(Timestamped, Base):
    """A campaign's own monster, spell or magic item (app/rules_data.py): the DM's creation, or one copied in from
    a book the DM owns, kept here and never in the public repo. It's read together with the SRD (rules_data.catalog);
    one with an SRD entry's key replaces that entry for this campaign. `data` is the entry in its kind's shape
    (rules_data.CAMPAIGN_KINDS) without key, name and source, which are columns. Who may see one is for the page
    showing it to decide (what players see of monsters is VTT 2.6); no page shows them yet."""

    __tablename__ = "campaign_content"
    __table_args__ = (UniqueConstraint("campaign_id", "kind", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # "monster" | "spell" | "magic_item"
    key: Mapped[str] = mapped_column(String(120))  # "goblin-boss"; an SRD key replaces that SRD entry
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(200), default="Homebrew", server_default="Homebrew")  # or a book's title
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    def entry(self) -> dict:
        return {**(self.data or {}), "key": self.key, "name": self.name, "source": self.source}


class BookEntry(Timestamped, Base):
    """One entry from a private rules book (app/books.py): a monster from the 2024 Monster Manual, say, copied in by
    scripts/book_load.py from the offline copy. Kept only here, never in the public repo; a campaign's lookups use it
    when that book is on for the campaign (Campaign.books). `data` is the entry in its kind's shape
    (rules_data.CAMPAIGN_KINDS) without key, name and source; `page` is where the book prints it and `image` a link to
    D&D Beyond's art (a link, never the picture)."""

    __tablename__ = "book_entries"
    __table_args__ = (UniqueConstraint("book", "kind", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    book: Mapped[str] = mapped_column(String(40), index=True)  # app/books.py BOOKS: "mm-2024"
    kind: Mapped[str] = mapped_column(String(20))  # "monster" | "spell" | "magic_item"
    key: Mapped[str] = mapped_column(String(120))  # "giant-squid"; the same key as an SRD entry replaces it
    name: Mapped[str] = mapped_column(String(200))
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    image: Mapped[str] = mapped_column(String(500), default="", server_default="")
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")


class PlayerNote(Timestamped, Base):
    """A player's own structured note on their character (app/player_notes.py): a battle
    combo, a leveling strategy, a personal quest or a general note. Replaces syncing
    character Google Docs. Only the character's player writes them; every player can
    read them; the DM never sees them."""

    __tablename__ = "player_notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(12))  # "combo" | "leveling" | "quest" | "general"
    # Personal quests belong to the campaign they were written in; combos, leveling plans and notes travel with the character
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="", server_default="")
    status: Mapped[str] = mapped_column(String(12), default="", server_default="")  # quests: open | done | abandoned
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # the kind's fields (see player_notes.KINDS)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class CharacterItemNote(Timestamped, Base):
    """A player's note on an item on D&D Beyond ("Filled with holy water from Oakhurst").
    Everyone at the table can read these, the DM included. They're kept apart from the
    D&D Beyond copy so that copy (and the test fixtures made from it, which are in git)
    never holds a player's writing. Replaced on every successful refresh, so a note
    deleted on D&D Beyond goes too."""

    __tablename__ = "character_item_notes"
    __table_args__ = (UniqueConstraint("character_id", "item_ref"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    item_ref: Mapped[str] = mapped_column(String(80))  # the item's key on the sheet: "item:<id>" or "custom:<id>"
    item_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    note: Mapped[str] = mapped_column(Text)


class GameSession(Timestamped, Base):
    """One night of play."""

    __tablename__ = "game_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    number: Mapped[int | None] = mapped_column(Integer)  # unknown for sessions in the gap
    played_on: Mapped[date | None] = mapped_column(Date)
    title: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(20))  # "notes", "transcript" or "account" (Add Session)
    # The cleaned transcript the Processor sent (game talk only; Brett, Nov 7): in file storage, read only by Claude when
    # drafting, shown on no page; an admin can let it go (the nightly sweep deletes it once no backup needs it)
    transcript_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), nullable=True)
    # Who talked (app/session_story.py): {"speakers": {recording's name: seconds}, "length": seconds}, counted on Brett's Mac
    talk: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # Children are deleted with the session (the database cascades; passive_deletes lets it).
    recaps: Mapped[list[Recap]] = relationship(
        back_populates="session", order_by="Recap.version", cascade="all, delete-orphan", passive_deletes=True
    )
    events: Mapped[list[StoryEvent]] = relationship(
        back_populates="session", order_by="StoryEvent.position", cascade="all, delete-orphan", passive_deletes=True
    )
    messages: Mapped[list[SessionMessage]] = relationship(
        order_by="SessionMessage.id", cascade="all, delete-orphan", passive_deletes=True
    )


class Recap(Timestamped, Base):
    """A recap version. The AI draft is kept so Brett's edits can be learned from."""

    __tablename__ = "recaps"
    __table_args__ = (UniqueConstraint("session_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("game_sessions.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)  # Markdown
    author: Mapped[str] = mapped_column(String(20))  # "ai" (Claude) or "brett" (a person: see author_name)
    author_name: Mapped[str] = mapped_column(String(200), default="", server_default="")  # who, when a person wrote it
    status: Mapped[Status] = mapped_column(_enum(Status), default=Status.DRAFT)
    # Its narration (Listen, app/narration.py): the voice reading it, in file storage, made the first time it's asked for
    narration_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), nullable=True)
    narration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)  # how long it plays (Brett, Nov 9)
    # The full tale (Session Story, Nov 7): chapters, one per scene, [{"title", "at" (seconds into the recording, or
    # None), "kind" (fight | story | exploring | rest), "text" (Markdown)}]; and the awards Claude gave,
    # [{"award", "character", "why", "quote", "at"}] (app/session_story.py); the tale's own narration
    tale: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    awards: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    tale_narration_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), nullable=True)
    tale_narration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    session: Mapped[GameSession] = relationship(back_populates="recaps")


class StoryEvent(Timestamped, Base):
    __tablename__ = "story_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("game_sessions.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[EventKind] = mapped_column(_enum(EventKind))
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[Status] = mapped_column(_enum(Status), default=Status.DRAFT)
    # One that matters most (at most extraction.MAJOR_MOST a draft): Story shows these, the rest behind Show all (feedback 40, Nov 7);
    # None on moments drafted before, which show their first few instead
    major: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Written or edited by a person (the review page, an entry's Add a moment, brought back from history), not Claude:
    # Claude drafting the session again replaces only its own moments, and a person's stay (app/review.py `upcoming`;
    # Nov 16, a redraft's moments had doubled the published ones)
    by_hand: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # One of Claude's published moments that Claude drafted the session again over: still what the table reads, until
    # the redraft is published and it goes (set by extraction._store_story, the one mark of a redraft: review.redrafted)
    superseded: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    session: Mapped[GameSession] = relationship(back_populates="events")
    # (read for every moment shown, entities.shown: loaded with the moments in one query, not one per moment)
    entities: Mapped[list[Entity]] = relationship(secondary="event_entities", lazy="selectin")


class EventEntity(Base):
    __tablename__ = "event_entities"
    event_id: Mapped[int] = mapped_column(ForeignKey("story_events.id", ondelete="CASCADE"), primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)


class GlossaryTerm(Timestamped, Base):
    """Correct spellings fed to every extraction (fantasy names get mangled)."""

    __tablename__ = "glossary_terms"
    __table_args__ = (UniqueConstraint("campaign_id", "term"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    term: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    misheard_as: Mapped[list[str]] = mapped_column(ARRAY(String(200)), default=list)


class Correction(Timestamped, Base):
    """What the AI got wrong, or Brett's answer to a question it flagged.
    Ones marked standing_instruction are fed into every future draft."""

    __tablename__ = "corrections"
    id: Mapped[int] = mapped_column(primary_key=True)
    # "edit": Brett changed the recap (before/after); "answer": before=question, after=answer;
    # "skip": question skipped; "ask": question waiting on someone (asked_of), note = what the asker added
    kind: Mapped[str] = mapped_column(String(20), default="edit", server_default="edit")
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("game_sessions.id", ondelete="SET NULL"))
    before: Mapped[str] = mapped_column(Text, default="")
    after: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    standing_instruction: Mapped[bool] = mapped_column(Boolean, default=False)
    # Deferred questions ("Ask…"): who was asked, who asked, who answered.
    asked_of: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # The account it was asked of (review.who_is), the one thing that says who sees it: a name can change hands (issue 450).
    # None: askdnd couldn't tell, or they have no account, and a reviewer records their answer
    asked_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    asked_by: Mapped[str] = mapped_column(String(200), default="", server_default="")
    answered_by: Mapped[str] = mapped_column(String(200), default="", server_default="")


class SpeakerLabel(Base):
    """Maps a MacWhisper speaker label to a person, once per campaign."""

    __tablename__ = "speaker_labels"
    __table_args__ = (UniqueConstraint("campaign_id", "label"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(200))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class NoteSource(Timestamped, Base):
    """A Google Doc of notes that the admin syncs into the app."""

    __tablename__ = "note_sources"
    __table_args__ = (UniqueConstraint("campaign_id", "google_doc_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    google_doc_id: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(300), default="")
    # Character notes are hidden from the DM; campaign notes are not.
    character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="SET NULL"))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    character: Mapped[Character | None] = relationship()
    snapshots: Mapped[list[NoteSnapshot]] = relationship(
        back_populates="source", order_by="NoteSnapshot.id", cascade="all, delete-orphan"
    )


class NoteSnapshot(Timestamped, Base):
    """The doc's text and images at one sync. A new one is stored only when content changes."""

    __tablename__ = "note_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("note_sources.id", ondelete="CASCADE"), index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)  # Markdown-ish; images appear as [image: name]
    source: Mapped[NoteSource] = relationship(back_populates="snapshots")
    images: Mapped[list[NoteImage]] = relationship(cascade="all, delete-orphan")


class NoteImage(Base):
    __tablename__ = "note_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("note_snapshots.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    content_type: Mapped[str] = mapped_column(String(100))
    file_key: Mapped[str] = mapped_column(ForeignKey("stored_files.key"), index=True)  # in file storage (app/files.py)


# ExtractionRun sources that are not session drafts (they never hold Claude's questions).
NON_DRAFTING_SOURCES = ("conversation", "entity", "narration")  # (narration: Listen, app/narration.py)


class ExtractionRun(Timestamped, Base):
    """One call to Claude. Keeps cost visible on the Usage page."""

    __tablename__ = "extraction_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    # Set for session work; entity runs ("Regenerate description") set entity_id instead.
    session_id: Mapped[int | None] = mapped_column(ForeignKey("game_sessions.id", ondelete="CASCADE"), index=True, nullable=True)
    entity_id: Mapped[int | None] = mapped_column(ForeignKey("entities.id", ondelete="SET NULL"), nullable=True)
    # "notes", "transcript", "account" (drafts); "conversation" (Add Session check); "entity"
    source: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | done | error
    error: Mapped[str] = mapped_column(Text, default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
    to_check: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)  # things Brett should verify


class JobRun(Base):
    """One run of a background job (the nightly backup), so the Manage overview can
    say when it last worked and flag a failure or a missed night."""

    __tablename__ = "job_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40), index=True)  # "backup"
    status: Mapped[str] = mapped_column(String(10))  # "ok" | "error"
    detail: Mapped[str] = mapped_column(Text, default="", server_default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    """One piece of background work, waiting, running or done, that a worker takes one at a time (app/jobs.py; Roadmap
    item 43, Brett's pick LB1, Nov 25). Its payload holds ids only, never what people wrote."""

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claim", "queue", sql("priority DESC"), "run_at", "id", postgresql_where=sql("state = 'queued'")),
        Index("ix_jobs_dedup", "dedup_key", unique=True, postgresql_where=sql("state IN ('queued', 'running')")),
        Index("ix_jobs_running", "heartbeat_at", postgresql_where=sql("state = 'running'")),
        Index("ix_jobs_campaign", "campaign_id", sql("created_at DESC")),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    queue: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(12), default="queued", server_default="queued")  # queued | running | done | failed | cancelled
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    dedup_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True)
    label: Mapped[str] = mapped_column(String(200), default="", server_default="")
    requested_by: Mapped[str] = mapped_column(String(200), default="", server_default="")
    priority: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_by: Mapped[str] = mapped_column(String(80), default="", server_default="")
    version: Mapped[str] = mapped_column(String(40), default="", server_default="")
    error: Mapped[str] = mapped_column(Text, default="", server_default="")
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Its story (the Sync page, Roadmap item 44): each try as it ended {at, n, ended: done|again|failed|stopped, took,
    # error}, and each Retry or Cancel {at, did, by}, oldest first (app/jobs.py `_told`)
    story: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # Asked again while it ran (issue 153): the newer request's payload, run once this one finishes, so a resent
    # transcript or Start over during an update isn't folded into the run already under way and lost
    rerun: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


@event.listens_for(Session, "loaded_as_persistent")
def _keep(session: Session, instance) -> None:
    """A campaign or person read once is kept for the rest of its session (a request's), so the next `db.get` finds it
    there. A session holds what it read only weakly: nothing held on to a campaign asked for just to see whether a
    Feature is on, so Party read its campaign nine times and Battle its person five (issue 77)."""
    if isinstance(instance, Campaign | User):
        session.info.setdefault("kept", {})[(type(instance), instance.id)] = instance


class Revision(Base):
    """One change to a tracked field, kept so nothing edited in place is lost
    (app/history.py). Stored in the app's Postgres database on Railway. Holds
    the old and new value, who changed it and how (edit, import, Claude rewrite,
    recap, restore). A deleted player note keeps its whole content here."""

    __tablename__ = "revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    table: Mapped[str] = mapped_column(String(40), index=True)
    row_id: Mapped[int] = mapped_column(Integer, index=True)
    label: Mapped[str] = mapped_column(String(300), default="", server_default="")  # e.g. "Star Mounts (Place)"
    field: Mapped[str] = mapped_column(String(40))  # a column, or "deleted" with the row's content in old
    old: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    new: Mapped[object | None] = mapped_column(JSONB, nullable=True)
    actor: Mapped[str] = mapped_column(String(320), default="", server_default="")  # email, or "" for the system
    source: Mapped[str] = mapped_column(String(40), default="edit", server_default="edit")
    batch: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)  # one import, for Undo
    character_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # set for players' notes (privacy)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class Proposal(Timestamped, Base):
    """A suggested change from extraction (entity or glossary) awaiting Brett's OK."""

    __tablename__ = "proposals"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("game_sessions.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # "entity" or "glossary"
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | accepted | rejected


class CreditTopUp(Timestamped, Base):
    """Anthropic credit Brett bought, for the balance estimate on the Usage page."""

    __tablename__ = "credit_topups"
    id: Mapped[int] = mapped_column(primary_key=True)
    amount_usd: Mapped[float] = mapped_column()
    added_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(String(200), default="", server_default="")


class SessionMessage(Timestamped, Base):
    """The Add Session conversation: the reviewer's written account and replies,
    and Claude's questions. Written by people at the table, not a transcript."""

    __tablename__ = "session_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("game_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))  # "reviewer" or "claude"
    author: Mapped[str] = mapped_column(String(200), default="", server_default="")  # reviewer's name
    body: Mapped[str] = mapped_column(Text)
    ready: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # Claude: enough to draft


class TableRoll(Base):
    """A dice roll made on the server (app/table_rolls.py): who rolled
    what, and who may see it. "table": everyone; "dm": the roller and the DM see the number,
    everyone else only that a roll happened; "self": the roller only."""

    __tablename__ = "table_rolls"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # A follow-up (damage, reroll, bonus) points at the roll it belongs to, and shares its audience
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("table_rolls.id", ondelete="CASCADE"), index=True)
    # Shown when there's no character ("DM"); with one, the Wild Shape form it rolled in ("Polar Bear": "Cole (Polar Bear)")
    who: Mapped[str] = mapped_column(String(80), default="", server_default="")
    label: Mapped[str] = mapped_column(String(120))  # "Wis save", "Initiative", "Rend"; a reroll's reason
    # save | check | attack | death | damage | heal | dice; follow-ups: damage | reroll | bonus
    kind: Mapped[str] = mapped_column(String(10))
    formula: Mapped[str] = mapped_column(String(40))  # what was rolled: "d20+7", "4d6+3"
    dice: Mapped[list] = mapped_column(JSONB)  # every die, in order: [14, 6] on Advantage
    kept: Mapped[int | None] = mapped_column(Integer)  # the d20 that counted (d20 rolls only)
    modifier: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(10), default="normal")  # normal | adv | dis
    visibility: Mapped[str] = mapped_column(String(10), default="table")  # table | dm | self
    damage: Mapped[str] = mapped_column(String(40), default="", server_default="")  # an attack's damage dice, rolled next
    crit: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # damage doubled for a critical hit
    # Situational bonuses, each rolled: [{"label": "Bless", "formula": "+1d4", "dice": [3], "total": 3}]
    extras: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # Each part or instance on its own line: [{"label": "Dart 2", "kind": "force", "formula": "1d4+1", "dice": [3], "total": 4}];
    # for several rays, each ray's attack roll
    parts: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    spec: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # an attack's damage to roll next: {"parts": [...], "each": "ray"}
    # What else the roll card or window knew, kept with it (Brett's round 2 note, Nov 10: every roll keeps its flavor as
    # data): {"level": the slot it was cast at, "why": [Advantage's or Disadvantage's reasons], "riders": [what the attack
    # carries], "hidden": it ended Hidden, "outcome": "hit" | "miss", "via": card | window | search}
    detail: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # Rolled on D&D Beyond's own sheet and heard by the bridge (app/ddb_bridge.py): that roll's id there; askdnd's own have none
    ddb_roll_id: Mapped[str | None] = mapped_column(String(60), unique=True, index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    character: Mapped[Character | None] = relationship()


class Gift(Timestamped, Base):
    """Something given to a character that changes its D&D Beyond sheet (app/gifts.py; Roadmap item 19): Aid's +5 to its
    Hit Point maximum (kind "aid"), a homebrew item from DM Tools (kind "item"). Another player's character is changed
    only by its own player (the standing rule), so a gift waits for them as a corner card ("waiting") until taken
    ("on": on the sheet, and for Aid, what it added, `data.amount`, taken off again exactly), then "ended" (Aid's 8 hours,
    a Long Rest, ended by hand; an item taken back) or "withdrawn" (undone before it was taken, or the cast undone)."""

    __tablename__ = "gifts"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)  # for whom
    kind: Mapped[str] = mapped_column(String(20))  # aid | item
    state: Mapped[str] = mapped_column(String(12), default="waiting", server_default="waiting", index=True)
    # Who gave it: the caster (its character) or the DM, as the card says it ("Cole", "The DM")
    from_character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="SET NULL"))
    from_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # aid: {"amount", "level", "spell"}; item: {"key", "name"}; then what ended it ({"why"})
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # (Aid: 8 hours from the cast)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    character: Mapped[Character] = relationship(foreign_keys=[character_id])


# Record changes to tracked fields as Revisions on every flush (app/history.py).
class BridgeIntent(Timestamped, Base):
    """The D&D Beyond bridge (app/ddb_bridge.py): something a person did that D&D Beyond should hold
    ("drank a Potion of Healing, rolled 7"), kept until D&D Beyond has it. `data` is the intent, never totals: those are
    worked out from D&D Beyond's numbers when it's sent. state: waiting, sending, live, not_yet, dismissed."""

    __tablename__ = "bridge_intents"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # drink | hp | temp | item | …
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    label: Mapped[str] = mapped_column(String(300))
    state: Mapped[str] = mapped_column(String(20), default="waiting", server_default="waiting", index=True)
    error: Mapped[str] = mapped_column(String(400), default="", server_default="")


class BridgeBatch(Timestamped, Base):
    """One character's waiting intents as the D&D Beyond requests that make them (end state only), with what D&D
    Beyond held when it was built (`before`) and what it should hold after (`target`), so the read-back can tell made,
    dropped and someone else's change apart. state: sending, ready (to send again), done, replanned, stopped."""

    __tablename__ = "bridge_batches"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    intents: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    ops: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    before: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    target: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    names: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    state: Mapped[str] = mapped_column(String(20), default="sending", server_default="sending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    sent_at: Mapped[float] = mapped_column(Float, default=0, server_default="0")  # epoch seconds
    next_at: Mapped[float] = mapped_column(Float, default=0, server_default="0")
    check: Mapped[str] = mapped_column(String(10), default="", server_default="")  # the round trip's "out" or "back"
    error: Mapped[str] = mapped_column(String(400), default="", server_default="")
    # How old askdnd's copy of the sheet was when this was built, in seconds (None: read fresh for it), for Manage's log
    copy_age: Mapped[float | None] = mapped_column(Float, nullable=True)
    # When D&D Beyond answered this try's writes as saved (extension 0.15.0's word, epoch seconds; None until then, and
    # again each time it's sent): its marks clear then, while the read-back still decides it (ddb_bridge `written`)
    written_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class BridgeLog(Base):
    """What changed, per character: made by askdnd (live) or seen changed on D&D Beyond itself (seen)."""

    __tablename__ = "bridge_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(String(400))
    state: Mapped[str] = mapped_column(String(10))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BridgeKey(Timestamped, Base):
    """The extension's key to askdnd, given by an askdnd page the person is signed in to; only its hash is kept."""

    __tablename__ = "bridge_keys"
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)


class Feedback(Timestamped, Base):
    """The old tool's (replaced by Found, Fixed, Tried, app/fft/; kept unread until a later change drops it, its open rows
    carried over by app/fft/carry.py). A note for Claude, sent from any askdnd page by an admin or an account that can
    send feedback (the old app/feedback.py;
    Brett, 2026-11-03, docs/mockups/feedback-queue/), with what the page was at that moment: where and when, the screen,
    the browser and the extension's version (`context`), the page as drawn (`html`), its picture and a pasted one. It
    waits in Backstage › Global › Feedback until Claude works through the queue: new → question (Claude asked, in
    `thread`) → planned → done (with its PR), or deleted. Its `kind` says what it is: something broken, an idea or a
    question."""

    __tablename__ = "feedback"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    sender: Mapped[str] = mapped_column(String(300), default="", server_default="")  # who and as what: "Cathartic (player)"
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="new", server_default="new", index=True)
    # what it is, picked when it's sent (feedback.KINDS; Brett, Nov 16): broken (fixed next round), idea (onto the
    # Roadmap's Ideas from feedback), question (answered in its thread); "" for a note sent before Nov 16 not yet sorted
    kind: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # a short title Claude writes when it takes the note up (`feedback.py title`; Brett, Nov 16); "" until then, when
    # its first sentence stands in (your_notes.title_of)
    title: Mapped[str] = mapped_column(String(120), default="", server_default="")
    url: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    context: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    html: Mapped[str] = mapped_column(Text, default="", server_default="")
    shot_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), nullable=True)
    pasted_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), nullable=True)
    # [{"who": "claude"|"you"|"sender", "text", "at"}]; "to": "sender" marks a reply its sender sees (Your notes)
    thread: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    pr: Mapped[str] = mapped_column(String(300), default="", server_default="")
    told: Mapped[str] = mapped_column(String(40), default="", server_default="")  # what its sender last had a card about (feedback.marker)
    area_id: Mapped[int | None] = mapped_column(ForeignKey("areas.id", ondelete="SET NULL"), nullable=True, index=True)  # its area (Testing)
    # the check it was sent from (Failed… or + Add an issue on a check; several per check, Brett's 2A, Nov 17)
    check_id: Mapped[int | None] = mapped_column(ForeignKey("checks.id", ondelete="SET NULL", use_alter=True, name="feedback_check_id_fkey"), nullable=True, index=True)
    seen: Mapped[str] = mapped_column(String(40), default="", server_default="")  # what its sender last saw on Your notes (the badge)


class FeedbackPicture(Timestamped, Base):
    """A screenshot added to a note after it was sent (Add to it, by its sender or an admin; feedback 64, Nov 16). The
    thread entry it came with names it (`"pics": [id]`); a row here keeps the file in use for the nightly sweep."""

    __tablename__ = "feedback_pictures"
    id: Mapped[int] = mapped_column(primary_key=True)
    feedback_id: Mapped[int] = mapped_column(ForeignKey("feedback.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(200), ForeignKey("stored_files.key"))



class Check(Timestamped, Base):
    """The old tool's (replaced by app/fft/; kept unread until dropped, its open rows carried over). A check for an admin
    to try in askdnd (Testing, the old app/testing.py; Brett's idea and picks, Nov 16,
    docs/mockups/testing/): what to do and what to expect, on which page and through whose eyes, why it exists (the
    note it came from, the change that made it), and where it stands. Claude writes them (`feedback.py check`); an admin
    marks them in Backstage › Global › Testing or on the page itself during a round."""

    __tablename__ = "checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    area: Mapped[str] = mapped_column(String(80), default="", server_default="")  # where on askdnd: "Sheet", "DM Tools"
    # what it needs open (testing.SETUPS): "laptop", "view_as", "iphone", "mac", "player", "claude"
    setup: Mapped[str] = mapped_column(String(20), default="laptop", server_default="laptop")
    as_who: Mapped[str] = mapped_column(String(120), default="", server_default="")  # through whose eyes, said: "Cole's player"; "" is you
    # the character whose player it's seen through: Go turns on View as for their player (looked up then; no email kept)
    as_character: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="SET NULL"), nullable=True)
    path: Mapped[str] = mapped_column(String(500), default="", server_default="")  # the page Go opens ("/characters/1?tab=items")
    do: Mapped[str] = mapped_column(Text, default="", server_default="")  # the steps, a line each
    expect: Mapped[str] = mapped_column(Text, default="", server_default="")
    minutes: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    place: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # order within its setup
    # ready → passed | failed (a feedback note) | skipped; failed → fixed (its PR on its way) → again (live: try it again)
    # → passed…; claude: Claude ran it
    status: Mapped[str] = mapped_column(String(20), default="ready", server_default="ready", index=True)
    feedback_id: Mapped[int | None] = mapped_column(ForeignKey("feedback.id", ondelete="SET NULL"), nullable=True)  # the note it came from
    makes: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # it makes something: runs in a test campaign
    pr: Mapped[str] = mapped_column(String(300), default="", server_default="")  # the change it checks
    said: Mapped[str] = mapped_column(Text, default="", server_default="")  # Claude's word on it (a run's outcome, what was fixed)
    history: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")  # [{"at", "what", "who"}]
    # when it came back to be tried (Try again): a player's three days and the fix-to-try email count from it
    asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    area_id: Mapped[int | None] = mapped_column(ForeignKey("areas.id", ondelete="SET NULL"), nullable=True, index=True)  # its area


class Area(Timestamped, Base):
    """Notes and checks fixed and tried together (Working with Claude, Brett's picks Nov 17, docs/mockups/working-together/):
    Claude sorts what a round sent into areas; Brett sets their order (dragging them on Testing's Where it stands); one
    at a time is in Claude's hands (`fixing`), finished before the next. Where it is (found, questions, fixing, ready
    for you, done) is worked out from its notes and checks (testing.stage), never kept."""

    __tablename__ = "areas"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(80))
    place: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    fixing: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class InboxItem(Base):
    """The old tool's (replaced by app/fft/ events and read marks; kept unread until dropped). Something that happened in
    askdnd for Claude to read (app/for_claude.py): a note sent or added to, a check
    marked, an answer, the areas' order. Claude reads what's after its last read (`feedback.py inbox`), and waits for
    the next one (`feedback.py wait`), so nothing Brett does in askdnd needs telling in chat."""

    __tablename__ = "claude_inbox"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    what: Mapped[str] = mapped_column(String(30))  # for_claude.WHATS
    text: Mapped[str] = mapped_column(String(400), default="", server_default="")
    feedback_id: Mapped[int | None] = mapped_column(ForeignKey("feedback.id", ondelete="SET NULL"), nullable=True)
    check_id: Mapped[int | None] = mapped_column(ForeignKey("checks.id", ondelete="SET NULL"), nullable=True)
    area_id: Mapped[int | None] = mapped_column(ForeignKey("areas.id", ondelete="SET NULL"), nullable=True)


class Place(Timestamped, Base):
    """A place on askdnd's table (app/places.py; docs/plans/2026-11-06-table-build-plan.md, D&D Beyond's Location): one map
    or none, its tokens, its own fog, and the DM's scenes pinned on it. A place can be a World place's (`entity_id`)."""

    __tablename__ = "places"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    entity_id: Mapped[int | None] = mapped_column(ForeignKey("entities.id", ondelete="SET NULL"), nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Its map: the picture in file storage, its size in pixels, and its grid ({"size": pixels per 5-ft square, "x", "y":
    # where the first square starts}); walls and doors from a Universal VTT file, in squares ([[x1, y1, x2, y2], …])
    map_key: Mapped[str | None] = mapped_column(ForeignKey("stored_files.key"), nullable=True)
    map_w: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    map_h: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    grid: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    walls: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # Its fog (app/fog.py): {"on": bool, "shown": ["x,y", …] squares the DM showed}; off, the whole map shows
    fog: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # Difficult Terrain the DM painted (app/measure.py), squares as "x,y"; and the spell areas on it now (app/areas.py):
    # [{"id", "shape", "feet", "wide", "x", "y", "angle", "label", "by", "by_name"}], shown to everyone at the table
    terrain: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    areas: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")


class ScenePin(Timestamped, Base):
    """One of the DM's scenes (app/scene_notes.py; her request, docs/plans/2026-11-06-dm-scene-notes.md): her notes in
    sections, pinned on a place's map or not. Only the campaign's DM reads them: not players, reviewers or admins, not
    View as, never sent to Claude."""

    __tablename__ = "scene_pins"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    place_id: Mapped[int | None] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    x: Mapped[float | None] = mapped_column(Float, nullable=True)  # where on the map, in squares
    y: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")  # {section key: text}


class Token(Timestamped, Base):
    """A token on a place's map (app/tokens.py): a character's, one of a character's creatures, or a creature the DM put
    there from the books or the SRD (`monster`: {"name", "source"}), with its own Hit Points and conditions. Hidden
    ones reach only the DM's page. Where it is is in squares, its top-left corner; `size` squares across."""

    __tablename__ = "tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    place_id: Mapped[int] = mapped_column(ForeignKey("places.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # "character" | "creature" | "monster"
    character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), nullable=True)
    creature: Mapped[str | None] = mapped_column(String(80), nullable=True)  # one of the character's creatures, by its id
    monster: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    name: Mapped[str] = mapped_column(String(200))
    x: Mapped[float] = mapped_column(Float, default=0)
    y: Mapped[float] = mapped_column(Float, default=0)
    size: Mapped[float] = mapped_column(Float, default=1)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    hp: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # a monster's: {"current", "max", "temp"}
    conditions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")  # a monster's: [{"name", "source"}]
    group: Mapped[str | None] = mapped_column(String(80), nullable=True)  # creatures added together roll one Initiative

from app import history  # noqa: F401


class CharacterDown(Base):
    """A character dropping to 0 Hit Points ("down") or reaching three failed death saves ("dead"), seen when askdnd
    reads its sheet (app/downs.py; Brett, Nov 10: recorded from then on, for Trophy Case). A test campaign's are left
    out when they're read."""

    __tablename__ = "character_downs"

    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # down | dead
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    character: Mapped[Character] = relationship()


class UsageEvent(Base):
    """Something someone did in askdnd: its feature and the page it was done on (app/usage.py; Brett, Nov 9: "doing
    something", tagged with the page, to see what's used and where UX can improve). Who's left out (admins, test
    accounts, test campaigns) is decided when it's read."""

    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_campaign_at", "campaign_id", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    feature: Mapped[str] = mapped_column(String(60))
    page: Mapped[str] = mapped_column(String(30), default="", server_default="")
    version: Mapped[str] = mapped_column(String(12), default="", server_default="")  # the deploy it happened on



class RequestTime(Base):
    """How long a route took on one day (the table's day): how many requests, their total and slowest time, and how
    many fell in each time band (app/speed.py `BANDS_MS`). The route as written, never an id (app/timing.py
    `route_of`). Kept KEEP_DAYS; read by the weekly look at the slowest pages (Performance: the whole tool, Nov 20)."""

    __tablename__ = "request_times"
    __table_args__ = (UniqueConstraint("day", "method", "route"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    method: Mapped[str] = mapped_column(String(10))
    route: Mapped[str] = mapped_column(String(200))
    count: Mapped[int] = mapped_column(Integer, default=0)
    total_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    max_ms: Mapped[int] = mapped_column(Integer, default=0)
    db_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")  # (their database reads' time, Nov 23)
    reads: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")  # (how many reads)
    before_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")  # (before the route: app/timing.py BEFORE)
    bands: Mapped[list] = mapped_column(JSONB, default=list)


# The note path (app/fft/): its own tables, registered here so the metadata and migrations see them (Found, Fixed,
# Tried's old fft_* tables went in Roadmap item 64, step 3's second pull request)
from app.fft import models as _fft_models  # noqa: F401
