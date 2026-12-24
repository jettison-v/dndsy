"""Draft a session's story with Claude: recap, events, entity and glossary
suggestions. Everything lands as a draft (or pending proposal) for Brett.

Sources: a session's section of the synced campaign notes, a written account, or a cleaned transcript (kept in
file storage since Nov 7, app/session_story.py). A transcript is drafted in two passes (Session Story, Brett Nov 7):
the first read asks and suggests (STEP "ask"); once Brett has answered and settled the World entries, Draft the recap
writes the story (STEP "tell": the recap, the full tale, key moments, awards). Notes and accounts do both at once ("full").
"""

import base64
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import anthropic
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from app import files, spending
from app.characters import campaign_characters
from app.models import (
    Campaign,
    Correction,
    Entity,
    EntityKind,
    EventKind,
    ExtractionRun,
    Fact,
    GameSession,
    GlossaryTerm,
    NoteImage,
    NoteSnapshot,
    NoteSource,
    Proposal,
    Recap,
    Status,
    StoryEvent,
)
from app.relations import TYPES as REL_TYPES
from app.relations import find as find_relation
from app.traits import clean_traits, has_traits, traits_line

MODEL = "claude-opus-5-5"
EFFORT = "high"
MAX_TOKENS = 32000
# Prices per million tokens (input, output, cache write for 5 minutes and for an hour, cache read), by the model that
# answered: Opus 5.5, or what a declined call falls back to (`fallbacks="default"`: Opus 5, Opus 4.8). A model not
# here is priced as the dearest, so the spending limit never undercounts (the outside review's A5).
PRICES = {
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_write_1h": 8.00, "cache_read": 0.20},
    "claude-opus-5": {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50},
    "claude-opus-4-8": {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50},
}


def prices(model: str | None) -> dict:
    """The prices for the model that answered: its own, or the dearest known."""
    return PRICES.get(model or "") or max(PRICES.values(), key=lambda p: (p["output"], p["input"]))
MAX_IMAGES = 12

SYSTEM_PROMPT = """\
You keep the campaign record for one Dungeons & Dragons (2024 rules) table: \
four players and a Dungeon Master who play over Zoom. From one session's \
source material you draft what happened, for the players to read before the \
next session. A human (Brett, one of the players) reviews everything before \
the table sees it.

Write for the whole table:
- Neutral, third person, past tense. Name characters ("Cole learned...") \
instead of "I", "my" or "we" — the notes are written from Cole's point of view.
- Use character names, not player names, for in-game actions.
- Spell names exactly as in the glossary and known names list, even when the \
source misspells them or a transcript mishears them.
- Keep facts and speculation apart. Notes mark speculation with "←" or words \
like "I think", "maybe", "could be". Those are theories, never facts.
- Don't invent anything. If the source is unclear, say so in to_check rather \
than guessing.
- Describe what happened and what the party learned. Don't give advice or \
tell players what they should do next; listing open threads is fine.

The recap: 150-400 words of Markdown, a few short paragraphs, most important \
developments first, ending with where the party is and what is unresolved. \
No headings.

Events: the session's key moments in order, each one or two sentences. Kinds: \
event (something happened), reveal (lore or information learned), decision \
(the party chose something), loot (items or rewards gained, lost or used up), \
theory (speculation from the notes or the table). List the names of the \
people, places, factions, items and quests each event involves. Mark at most \
8 events major: the ones that matter most to the story, what a player would \
most want to remember before the next session. Keep every event; the rest \
are still listed, behind "Show all".

Entities: only ones this session adds information about. Use the existing \
name when it is already known (match aliases and misspellings); give a full \
updated summary of 1-3 sentences that merges what was known with what's new. \
For new ones, pick the kind and write a summary. For a person or creature, \
the summary also says what they look like whenever the source says or shows \
it: race or species, rough age, and visible features (build, hair, clothing, \
marks); pictures of them are drawn from it. Never invent a look. For a person \
(npc), also give their race and their class (their D&D class, or what they do \
when they have none: "librarian", "dockhand") as the source says or shows \
them, else empty; when a new person's race isn't clear, ask in to_check. A \
known person's race and class are in the known world: give them again only \
to correct or complete them. Add aliases \
only for real alternative names or spellings. A summary marked "written by" a person is their \
words: keep its wording and order, and change only what this session adds or \
corrects (add a sentence, fix a detail); never rephrase what's still true, and \
it may stay longer than 3 sentences.

Relationships: lasting links between people, factions and places that this \
session reveals or changes and that aren't in the known relationships yet. \
Types: parent_of, married_to, sibling_of, member_of (a person in a faction), \
serves (a person serving another person or a faction), ally_of, enemy_of, \
gave (a person or faction who gave the party a quest; "to" is the quest). \
Use exact known names (or the names of new entities you list). Only state \
what the source says, not guesses.

The full tale: the whole session told as a story, for someone with time to \
read: 1,200-2,500 words of Markdown in chapters, one per scene (a scene \
changes with the place, the time or what the party is doing). Each chapter has \
a short evocative title (2-5 words, no numbering), its kind (fight: a fight \
ran; story: talking, roleplay, learning, deciding; exploring: travel, \
searching, puzzles, traps; rest: resting, shopping, downtime), when it started \
("H:MM:SS" from the transcript's timestamps; empty when the source has no \
times) and its text: vivid but faithful, past tense, third person, using the \
characters' own words where the source has them. The recap's rules apply: \
nothing invented, no advice, no headings inside a chapter.

Awards: give 2-6 of these, only where the session clearly earned one. Each \
award has exactly 3 nominees for the reviewer to choose from, your strongest \
first: three different characters where the session allows, else different \
moments; each a player character by their exact name, and the awards' first \
choices never all the same character: Most \
Strategic (the plan that shaped a scene or fight), Best Decision (a choice \
that changed where the story went), Line of the Night (an in-character line, \
quoted exactly in "quote"), Clutch Moment (an action or roll when it counted \
most), Unsung Hero (quiet help that made someone else's moment), Most Kills \
(the character who finished off the most enemies that night, by your reading of \
the recording; the "why" says how many and which; nothing counts these, so it is \
shown as your guess), Biggest \
Blunder (a plan, a choice or an attempt outside a fight that went memorably \
wrong: good-humored, about what the character did), Best Item Received (the \
best thing a character was given or found that night, an item, a reward or a \
boon; the "why" names it and how they got it), and DM \
Shining Moment (the Dungeon Master's best moment of the night: a scene, a \
voice, a reveal or a twist that landed; its nominees are different moments, \
each "character" "The DM"). A nominee's "why" is one sentence saying what they \
did; "at" is when ("H:MM:SS", or empty). The \
players' awards are about what characters did, never how well someone played. \
Hardest Luck and Damage King come from the dice, not from you.

Glossary: proper nouns that a transcription might mangle and that aren't \
already in the glossary.

to_check: short questions for Brett about anything ambiguous, contradictory, \
or possibly wrong (including apparent rules mistakes in the notes). Brett can \
answer them, and his answers come back to you as clarifications. Don't ask \
again about something a clarification already settles.

Time: the known world describes the campaign as it stands NOW, which may be \
well after the session you're drafting. Describe only what happened in this \
session and what the party knew by its end; never mention later events (for \
example a character's later death) in the recap or events. Don't flag the \
known world being ahead of this session — that's expected."""

_ENTITY_KINDS = [k.value for k in EntityKind]
_EVENT_KINDS = [k.value for k in EventKind]
MAJOR_MOST = 8  # key moments marked major in a draft: what Story shows first (feedback 40, Nov 7)
_REL_TYPES = list(REL_TYPES)

CHAPTER_KINDS = ["fight", "story", "exploring", "rest"]
AWARDS = ["Most Strategic", "Best Decision", "Line of the Night", "Clutch Moment", "Unsung Hero", "Most Kills", "Biggest Blunder",
          "Best Item Received", "DM Shining Moment"]  # Brett's list, Nov 7; the three before DM Shining Moment from a player's note (issue 373, Dec 16)
GUESSED = frozenset({"Most Kills"})  # (awards askdnd has no count for: shown as Claude's guess, Brett on question 92, Dec 16)
DM_AWARD = "DM Shining Moment"  # (the DM's: its "character" is "The DM")
_PROPS = {
    "title": {"type": "string", "description": "Short session title, 2-6 words"},
    "recap": {"type": "string"},
    "tale": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["title", "kind", "starts_at", "text"],
            "properties": {
                "title": {"type": "string"},
                "kind": {"type": "string", "enum": CHAPTER_KINDS},
                "starts_at": {"type": "string", "description": "H:MM:SS from the transcript, or empty"},
                "text": {"type": "string"},
            },
        },
    },
    "events": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind", "text", "entities", "major"],
            "properties": {
                "kind": {"type": "string", "enum": _EVENT_KINDS},
                "major": {"type": "boolean"},
                "text": {"type": "string"},
                "entities": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    "awards": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["award", "nominees"],
            "properties": {
                "award": {"type": "string", "enum": AWARDS},
                "nominees": {
                    "type": "array",
                    "description": "Exactly 3, your strongest first",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["character", "why", "quote", "at"],
                        "properties": {
                            "character": {"type": "string"},
                            "why": {"type": "string"},
                            "quote": {"type": "string", "description": "Line of the Night's line; empty otherwise"},
                            "at": {"type": "string", "description": "H:MM:SS, or empty"},
                        },
                    },
                },
            },
        },
    },
    "entities": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "kind", "summary", "aliases", "quest_status", "race", "class"],
            "properties": {
                "name": {"type": "string"},
                "kind": {"type": "string", "enum": _ENTITY_KINDS},
                "summary": {"type": "string"},
                "race": {"type": "string", "description": "A person's race (npc only); empty when unknown"},
                "class": {"type": "string", "description": "A person's class, or what they do when they have none; empty when unknown"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "quest_status": {"type": "string", "enum": ["open", "done", "not_a_quest"]},
            },
        },
    },
    "relationships": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["from", "type", "to", "note"],
            "properties": {
                "from": {"type": "string"},
                "type": {"type": "string", "enum": _REL_TYPES},
                "to": {"type": "string"},
                "note": {"type": "string", "description": "Optional short detail, e.g. 'adopted'; empty if none"},
            },
        },
    },
    "glossary": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["term", "description", "misheard_as"],
            "properties": {
                "term": {"type": "string"},
                "description": {"type": "string"},
                "misheard_as": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    "to_check": {"type": "array", "items": {"type": "string"}},
}
# What each pass writes: the first read of a transcript asks and suggests, Draft the recap tells the story, and notes
# and accounts do both at once (Session Story, Brett Nov 7)
STEPS = {
    "ask": ["title", "entities", "relationships", "glossary", "to_check"],
    "tell": ["title", "recap", "tale", "events", "awards"],
    "full": ["title", "recap", "tale", "events", "awards", "entities", "relationships", "glossary", "to_check"],
    "revise": ["entities", "relationships", "glossary"],  # the suggestions again, with Brett's answers (Nov 9)
}


def schema(step: str = "full") -> dict:
    keys = STEPS[step]
    return {"type": "object", "additionalProperties": False, "required": keys, "properties": {k: _PROPS[k] for k in keys}}


SCHEMA = schema("full")


class ExtractionError(RuntimeError):
    pass


# --- Notes: split the synced campaign notes into per-session sections ---

HEADING = re.compile(r"^(#+)\s+(.*)$")
SESSION_HEADING = re.compile(r"^session\s+(\d+)\b", re.IGNORECASE)


def split_notes(text: str) -> tuple[str, dict[int, str]]:
    """(background, {session number: section}). A session section runs until
    the next session heading or a heading higher up the outline."""
    background: list[str] = []
    sections: dict[int, list[str]] = {}
    current: int | None = None
    level = 0
    for line in text.splitlines():
        m = HEADING.match(line)
        if m:
            depth, title = len(m.group(1)), m.group(2).strip()
            s = SESSION_HEADING.match(title)
            if s:
                current, level = int(s.group(1)), depth
                sections.setdefault(current, []).append(line)
                continue
            if current is not None and depth < level:
                current = None
        (sections[current] if current is not None else background).append(line)
    return "\n".join(background).strip(), {n: "\n".join(lines).strip() for n, lines in sections.items()}


IMAGE_REF = re.compile(r"\[image: ([^\]]+)\]")


def latest_campaign_notes(db: Session, campaign_id: int) -> NoteSnapshot | None:
    """Most recent snapshot of the campaign (not character) notes."""
    return db.scalar(
        select(NoteSnapshot)
        .join(NoteSource)
        .where(NoteSource.campaign_id == campaign_id, NoteSource.character_id.is_(None))
        .order_by(NoteSnapshot.id.desc())
    )


# --- Building the request ---


@dataclass
class Source:
    kind: str  # "notes" or "transcript"
    text: str
    images: list[NoteImage] = field(default_factory=list)


def _image_block(img: NoteImage, label: str) -> list[dict]:
    return [
        {"type": "text", "text": f"Image {label}:"},
        {
            "type": "image",
            "source": {"type": "base64", "media_type": img.content_type,
                       "data": base64.b64encode(files.read(img.file_key)).decode()},
        },
    ]


def _alias_text(e: Entity) -> str:
    """" Also: X. Often misspelled: Y." (misspellings: use the name, never these)."""
    names = [a.alias for a in e.aliases if not a.misspelling]
    wrong = [a.alias for a in e.aliases if a.misspelling]
    return (f" Also: {', '.join(names)}." if names else "") + (f" Often misspelled: {', '.join(wrong)}." if wrong else "")


def first_name(name: str | None) -> str:
    """A person's first name only: all Claude needs to match a transcript's speaker to a character (the outside
    review's A4: the one piece of personal data that went out on every call). An email address gives nothing."""
    name = (name or "").strip()
    return "" if "@" in name else name.split(" ")[0]


def _known_world(db: Session, campaign: Campaign, players: bool = True) -> str:
    """The campaign as Claude is given it. `players`: who plays each character and who runs the game, first names
    only, for the passes that read what was said (a transcript, notes, the reviewer's account); a pass that reads none
    (revise) gets the characters alone."""
    lines = [f"Campaign: {campaign.name}"]
    if players and first_name(campaign.dm_name):
        lines.append(f"Dungeon Master: {first_name(campaign.dm_name)}")
    lines.append("\nPlayer characters (character — player):" if players else "\nPlayer characters:")
    for ch in campaign_characters(db, campaign.id):
        player = first_name(ch.player_name or (ch.owner.name if ch.owner else "")) or "unknown"
        lines.append(f"- {ch.name}" + (f" — {player}" if players else "") + _alias_text(ch.entity))
    lines.append("\nKnown people, places and things (name [kind]: summary; aliases):")
    # A hidden entry is as if it didn't exist until the DM shows it (Brett, Nov 6): never in what Claude is given, nor
    # its facts or relationships, so no recap, question or suggestion can come from it
    for e in db.scalars(
        select(Entity).where(Entity.campaign_id == campaign.id, Entity.kind != EntityKind.PC, Entity.status == Status.PUBLISHED)
        .order_by(Entity.kind, Entity.name)
    ):
        quest = "" if e.quest_open is None else (" (open)" if e.quest_open else " (done)")
        who = f" (written by {e.written_by_person}: keep their wording)" if e.written_by_person else ""
        traits = f" ({traits_line(e, ', ')})" if traits_line(e) else ""
        lines.append(f"- {e.name} [{e.kind.value}]{traits}{quest}{who}: {e.summary}{_alias_text(e)}")
    facts: dict[int, list[str]] = {}
    for f in db.scalars(
        select(Fact).join(Entity).where(Entity.campaign_id == campaign.id, Entity.status == Status.PUBLISHED, Fact.status == "merged")
        .order_by(Fact.id)
    ):
        facts.setdefault(f.entity_id, []).append(f.labeled_text)
    if facts:
        names = {e.id: e.name for e in db.scalars(select(Entity).where(Entity.id.in_(facts)))}
        lines.append("\nFacts added by people at the table (true; not yet in the summaries above):")
        for eid, texts in sorted(facts.items(), key=lambda kv: names[kv[0]].casefold()):
            lines.extend(f"- {names[eid]}: {t}" for t in texts)
    from app.relations import describe

    rels = describe(db, campaign.id, shown_only=True)
    if rels:
        lines.append("\nKnown relationships:")
        lines.extend(f"- {r}" for r in rels)
    lines.append("\nGlossary (correct spelling: description; often misheard as):")
    for g in db.scalars(select(GlossaryTerm).where(GlossaryTerm.campaign_id == campaign.id).order_by(GlossaryTerm.term)):
        heard = f"; misheard as {', '.join(g.misheard_as)}" if g.misheard_as else ""
        lines.append(f"- {g.term}: {g.description}{heard}")
    rules = list(
        db.scalars(
            select(Correction).where(Correction.campaign_id == campaign.id, Correction.standing_instruction.is_(True))
        )
    )
    if rules:
        lines.append("\nStanding instructions and facts from Brett's past reviews:")
        for c in rules:
            if c.kind == "answer":
                lines.append(f"- Q: {c.before} A: {c.after}")
            elif c.note:
                lines.append(f"- {c.note}")
    return "\n".join(lines)


def timeline(db: Session, campaign_id: int) -> list[GameSession]:
    """Sessions in story order. Dated sessions sort by date; an undated session
    (e.g. early notes without dates) takes the date of the next dated session
    with a higher number, and ties break by number."""
    sessions = list(db.scalars(select(GameSession).where(GameSession.campaign_id == campaign_id)
                               .options(selectinload(GameSession.recaps))))  # most callers show each session's recap
    dated_numbered = sorted((s for s in sessions if s.played_on and s.number is not None), key=lambda s: s.number)

    def effective(s: GameSession):
        if s.played_on:
            return s.played_on
        if s.number is not None:
            later = next((d for d in dated_numbered if d.number > s.number), None)
            if later:
                return later.played_on
        return date.max

    return sorted(sessions, key=lambda s: (effective(s), s.number if s.number is not None else 10**6, s.id))


def _story_so_far(db: Session, session: GameSession) -> str:
    """Latest recap of each earlier session (published if any, else draft)."""
    order = timeline(db, session.campaign_id)
    earlier = order[: order.index(session)]
    parts = []
    for s in earlier:
        recap = _best_recap(s)
        if recap:
            parts.append(f"### {session_label(s)}\n{recap.body}")
    return "\n\n".join(parts) or "(No earlier recaps yet.)"


def _story_after(db: Session, session: GameSession, count: int = 2) -> str:
    """Recaps of the next few sessions, for checking a gap from both sides."""
    order = timeline(db, session.campaign_id)
    parts = []
    for s in order[order.index(session) + 1 :]:
        recap = _best_recap(s)
        if recap:
            parts.append(f"### {session_label(s)}\n{recap.body}")
        if len(parts) == count:
            break
    return "\n\n".join(parts) or "(No later recaps yet.)"


def _best_recap(s: GameSession) -> Recap | None:
    published = [r for r in s.recaps if r.status == Status.PUBLISHED]
    if published:
        return published[-1]
    return s.recaps[-1] if s.recaps else None


def session_label(s: GameSession) -> str:
    bits = []
    if s.number is not None:
        bits.append(f"Session {s.number}")
    if s.played_on:
        bits.append(s.played_on.strftime("%b %-d, %Y"))
    return " · ".join(bits) or f"Session #{s.id}"  # (one way, as a key moment's: "Session 29 · Feb 7, 2026"; the UI review)


ASK_NOTE = ("This is the first read. Ask and suggest only: Brett answers your questions and settles the suggested World "
            "entries first, and the story (recap, full tale, key moments, awards) is written in a second pass once he has. "
            "Ask about anything that would change that story: who someone is, a name you can't make out, what was decided.")
UPDATE_NOTE = ("This session already has a draft (current_draft), which Brett has read. Update it rather than writing a new "
               "one: keep its wording, its chapters, its key moments and its awards, and change only what the clarifications "
               "(those marked new came after it was written) and the known world now show is wrong or missing: a name, who did "
               "what, a moment it missed. Use the known world's exact names so they link. Return the whole record with your "
               "changes made.")
REVISE_NOTE = ("These are your suggested World updates from the first read of this session (suggestions), made before Brett "
               "answered your questions; his answers are the clarifications. Return the suggestions again with his answers "
               "applied: use the names and spellings he gave (a misheard name becomes an alias of the right one), point a "
               "suggestion at a known entry when an answer says it's someone or something already known (use that entry's "
               "exact name), merge suggestions his answers show are the same, drop what his answers rule out, and add a "
               "suggestion only when an answer itself states something new for the World. Leave everything his answers don't "
               "touch exactly as it is. Never bring back a suggestion he rejected.")
TELL_NOTE = ("Brett has answered your questions (the clarifications) and settled the suggested World entries, which are "
             "now in the known world. Write the session's story: the recap, the full tale, key moments and awards. Use "
             "the known world's exact names so they link.")


def _told_at(db: Session, session: GameSession):
    """When the story was last drafted (a telling run), for marking the answers given since."""
    return db.scalar(select(ExtractionRun.updated_at).where(
        ExtractionRun.session_id == session.id, ExtractionRun.status == "done", ExtractionRun.source.in_(("notes", "account", "recap")),
    ).order_by(ExtractionRun.id.desc()))


def _clarifications(db: Session, session: GameSession) -> dict | None:
    answers = list(db.scalars(select(Correction).where(Correction.session_id == session.id, Correction.kind == "answer").order_by(Correction.id)))
    if not answers:
        return None
    since = _told_at(db, session)
    qa = "\n".join(f"- Q: {c.before}\n  A: {c.after}{' (new)' if since and c.updated_at >= since else ''}" for c in answers)
    return {"type": "text", "text": f"<clarifications_from_brett>\n{qa}\n</clarifications_from_brett>"}


def _hms(sec) -> str:
    return "" if sec is None else f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _current_draft(session: GameSession, latest: Recap) -> dict:
    """The draft as it stands (the recap, the full tale, key moments, awards), for an update or to keep a person's words."""
    who = "Claude" if latest.author == "ai" else (first_name(latest.author_name) or "someone at the table")
    tale = "\n\n".join(f"## {c.get('title', '')} ({c.get('kind', 'story')}{', starts ' + _hms(c['at']) if c.get('at') is not None else ''})\n{c.get('text', '')}"
                        for c in latest.tale or [])
    from app.review import upcoming

    claudes = [e for e in upcoming(session) if not e.by_hand and _for_claude(e)]  # (a person's go as kept_key_moments)
    moments = "\n".join(f"- [{e.kind.value}{', major' if e.major else ''}] {e.text}" for e in sorted(claudes, key=lambda e: e.position))
    awards = "\n".join(
        f"- {a['award']}: " + "; ".join(f"{n['character']}{' (picked)' if i == a.get('pick', 0) else ''}: {n.get('why', '')}"
                                        f"{' \u201c' + n['quote'] + '\u201d' if n.get('quote') else ''}{' at ' + _hms(n['at']) if n.get('at') is not None else ''}"
                                        for i, n in enumerate(a.get("nominees") or []))
        for a in latest.awards or [])
    return {"type": "text", "text": (f"<current_draft written_by=\"{who}\">\n<recap>\n{latest.body}\n</recap>\n<full_tale>\n{tale}\n</full_tale>\n"
                                     f"<key_moments>\n{moments}\n</key_moments>\n<awards>\n{awards}\n</awards>\n</current_draft>")}


def _for_claude(event: StoryEvent) -> bool:
    """A key moment that may go to Claude: one linked to a hidden entry never does, even one Claude drafted before the
    entry was hidden (CLAUDE.md › Hidden is as if it didn't exist; entities.shown's rule, for a draft too)."""
    return all(x.status == Status.PUBLISHED for x in event.entities)


KEPT_NOTE = ("People at the table wrote these key moments themselves (kept_key_moments), and they stay as written beside "
             "yours. Don't repeat them, or a version of them, in your key moments.")


def _kept_moments(session: GameSession) -> dict | None:
    """The session's key moments a person wrote or edited, which a draft leaves in place (`StoryEvent.by_hand`), so
    Claude doesn't write them again (not one naming a hidden entry: `_for_claude`)."""
    from app.review import upcoming

    kept = [e for e in upcoming(session) if e.by_hand and _for_claude(e)]
    if not kept:
        return None
    lines = "\n".join(f"- [{e.kind.value}] {e.text}" for e in sorted(kept, key=lambda e: (e.position, e.id)))
    return {"type": "text", "text": f"<kept_key_moments>\n{lines}\n</kept_key_moments>\n{KEPT_NOTE}"}


def build_messages(db: Session, session: GameSession, source: Source, background: str = "", background_images=(),
                   step: str = "full", update: bool = False) -> list[dict]:
    """One drafting request. `update` (Draft the recap again, Nov 9): Claude gets the current draft and changes only what
    the new answers and the World show, instead of writing a new one."""
    campaign = db.get(Campaign, session.campaign_id)
    known: list[dict] = [{"type": "text", "text": "<known_world>\n" + _known_world(db, campaign) + "\n</known_world>"}]
    if background:
        known.append({"type": "text", "text": "<background_notes>\n" + background + "\n</background_notes>"})
    for img in list(background_images)[:MAX_IMAGES]:
        known += _image_block(img, f"from background notes ({img.name})")

    if source.kind == "notes":
        intro = (
            "Below are Brett's notes for this session, written from Cole's point of view. "
            "Images referenced as [image: name] follow the notes."
        )
    elif source.kind == "account":
        intro = (
            "Below is a written account of this session by someone at the table (it has no notes "
            "or recording), followed by a clarifying conversation with you. Later messages override "
            "earlier ones; draft from the final version of events."
        )
    else:
        intro = (
            "Below is the filtered transcript of this session (table talk already removed). "
            "Speaker labels are unreliable: the DM's narration is often labeled as a player, "
            "and fantasy names are often misheard. The DM's narration carries the story; "
            "use player lines for decisions and plans."
        )
    told = {"type": "text", "text": f"<session>{session_label(session)}</session>\n{intro}\n<source>\n{source.text}\n</source>"}
    images = [b for img in source.images[:MAX_IMAGES] for b in _image_block(img, img.name)]
    so_far = {"type": "text", "text": "<story_so_far>\n" + _story_so_far(db, session) + "\n</story_so_far>"}
    if step == "tell":
        # The session's own words first, kept for an hour: Draft the recap and each update after it send the same ones,
        # so the later passes read them at a twentieth of the price (Nov 9). What changes between passes (the World,
        # the answers, the draft) comes after.
        told["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
        content = [told, *images, *known, so_far]
    else:
        known[-1]["cache_control"] = {"type": "ephemeral"}  # reused across sessions in a backfill
        content = [*known, so_far, told, *images]
    clar = _clarifications(db, session)
    if clar:
        content.append(clar)
    latest = session.recaps[-1] if session.recaps else None
    updating = update and latest is not None
    if latest is not None and (updating or latest.author != "ai"):
        content.append(_current_draft(session, latest))
        if latest.author != "ai":  # protect their words (content workflows step 3)
            who = latest.author_name or "someone at the table"
            content.append({"type": "text", "text": (
                f"{who} wrote or edited the current recap. Your recap must keep their wording, order and paragraphs: "
                "change only what the source or the clarifications show is wrong or missing. Don't rephrase anything "
                "that's still true.")})
    kept = _kept_moments(session) if "events" in STEPS[step] else None
    if kept:
        content.append(kept)
    content.append({"type": "text", "text": UPDATE_NOTE if updating else {"ask": ASK_NOTE, "tell": TELL_NOTE}.get(step, "Draft this session's record.")})
    return [{"role": "user", "content": content}]


def _pending_text(db: Session, session: GameSession) -> tuple[str, str]:
    """The waiting suggestions as Claude gave them, and the ones Brett rejected (never to come back)."""
    rows = list(db.scalars(select(Proposal).where(Proposal.session_id == session.id).order_by(Proposal.id)))
    out, rejected = {"entities": [], "relationships": [], "glossary": []}, []
    for p in rows:
        d = p.payload
        if p.kind == "entity":
            item = {"name": d.get("name", ""), "kind": d.get("kind", ""), "summary": d.get("summary", ""), "aliases": d.get("new_aliases") or [],
                    "quest_status": {True: "open", False: "done"}.get(d.get("quest_open"), "not_a_quest"),
                    "race": (d.get("traits") or {}).get("race", ""), "class": (d.get("traits") or {}).get("class", "")}
            if d.get("entity_id"):
                item["updates_known_entry"] = d.get("name", "")
            key, label = "entities", d.get("name", "")
        elif p.kind == "relationship":
            item = {"from": d.get("from_name", ""), "type": d.get("type", ""), "to": d.get("to_name", ""), "note": d.get("note", "")}
            key, label = "relationships", f"{item['from']} {item['type']} {item['to']}"
        else:
            item = {"term": d.get("term", ""), "description": d.get("description", ""), "misheard_as": d.get("misheard_as") or []}
            key, label = "glossary", d.get("term", "")
        if p.status == "pending":
            out[key].append(item)
        elif p.status == "rejected":
            rejected.append(f"- {key[:-1] if key != 'glossary' else 'glossary term'}: {label}")
    return json.dumps(out, ensure_ascii=False, indent=1), "\n".join(rejected)


def revise_messages(db: Session, session: GameSession) -> list[dict]:
    """Answers update the suggestions (Brett, Nov 9: a name he answered didn't reach them): the waiting suggestions, his
    answers and the World, without the transcript, so it costs cents."""
    campaign = db.get(Campaign, session.campaign_id)
    pending, rejected = _pending_text(db, session)
    content = [{"type": "text", "text": "<known_world>\n" + _known_world(db, campaign, players=False) + "\n</known_world>"},
               {"type": "text", "text": f"<session>{session_label(session)}</session>\n<suggestions>\n{pending}\n</suggestions>"}]
    if rejected:
        content.append({"type": "text", "text": f"<rejected_by_brett>\n{rejected}\n</rejected_by_brett>"})
    clar = _clarifications(db, session)
    if clar:
        content.append(clar)
    content.append({"type": "text", "text": REVISE_NOTE})
    return [{"role": "user", "content": content}]


def _cost(usage, model: str | None = MODEL) -> float:
    """What a call cost, priced by the model that answered (`response.model`)."""
    p = prices(model)

    def g(name):
        return getattr(usage, name, 0) or 0

    hour = getattr(getattr(usage, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0  # (an hour's write costs twice the input)
    return round(
        (
            g("input_tokens") * p["input"]
            + g("output_tokens") * p["output"]
            + (g("cache_creation_input_tokens") - hour) * p["cache_write"]
            + hour * p["cache_write_1h"]
            + g("cache_read_input_tokens") * p["cache_read"]
        )
        / 1_000_000,
        4,
    )


def call_claude(client: anthropic.Anthropic, messages: list[dict], step: str = "full") -> tuple[dict, object]:
    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=SYSTEM_PROMPT,
        messages=messages,
        output_config={"effort": "medium" if step == "revise" else EFFORT, "format": {"type": "json_schema", "schema": schema(step)}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    ) as stream:
        response = stream.get_final_message()
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        raise ExtractionError(f"Claude declined this request ({getattr(details, 'category', None) or 'no category'}).")
    if response.stop_reason == "max_tokens":
        raise ExtractionError("The response was cut off (too long). Try a shorter source.")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise ExtractionError("Claude returned no text.")
    return json.loads(text), response


# --- Storing the result ---


def _norm(s: str) -> str:
    return " ".join(s.split()).casefold()


def _entity_index(db: Session, campaign_id: int) -> dict[str, Entity]:
    """Names and aliases -> entity. A lone first name ("Lillippi") also matches
    when exactly one multi-word name starts with it."""
    index: dict[str, Entity] = {}
    first_words: dict[str, set[int]] = {}
    entities = list(db.scalars(select(Entity).where(Entity.campaign_id == campaign_id, Entity.status == Status.PUBLISHED)))  # (hidden: as if not there)
    for e in entities:
        index[_norm(e.name)] = e
        for a in e.aliases:
            index.setdefault(_norm(a.alias), e)
        words = _norm(e.name).removeprefix("the ").split()
        if len(words) > 1:
            first_words.setdefault(words[0], set()).add(e.id)
    by_id = {e.id: e for e in entities}
    for word, ids in first_words.items():
        if len(ids) == 1:
            index.setdefault(word, by_id[next(iter(ids))])
    return index


def seconds(stamp: str) -> int | None:
    """ "1:02:03" (or "2:03") as seconds; None for anything else."""
    parts = (stamp or "").strip().split(":")
    if not 2 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return None
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total


def _chapters(data: dict) -> list[dict]:
    out = []
    for c in data.get("tale") or []:
        text = (c.get("text") or "").strip()
        if text:
            out.append({"title": (c.get("title") or "").strip()[:120], "kind": c.get("kind") if c.get("kind") in CHAPTER_KINDS else "story",
                        "at": seconds(c.get("starts_at", "")), "text": text})
    return out


NOMINEES_MOST = 3


def _nominee(n: dict) -> dict:
    return {"character": n["character"].strip()[:120], "why": (n.get("why") or "").strip()[:400],
            "quote": (n.get("quote") or "").strip()[:400], "at": seconds(n.get("at", ""))}


def _awards(data: dict) -> list[dict]:
    """Each award Claude gave with its nominees (the reviewer picks one; the first until they do: `pick`)."""
    out = []
    for a in data.get("awards") or []:
        nominees = [_nominee(n) for n in a.get("nominees") or [] if (n.get("character") or "").strip()][:NOMINEES_MOST]
        if a.get("award") in AWARDS and nominees:
            out.append({"award": a["award"], "nominees": nominees, "pick": 0})
    return out


def store_result(db: Session, session: GameSession, run: ExtractionRun, data: dict) -> None:
    """Save Claude's draft. The story ("recap" in it: a new recap version with its full tale and awards, draft key
    moments) and the questions and suggestions ("to_check" or "entities" in it: pending proposals), whichever came."""
    if data.get("title") and not session.title:
        session.title = data["title"].strip()
    if "recap" in data:
        _store_story(db, session, data)
    if "to_check" in data or "entities" in data:
        _store_suggestions(db, session, run, data)


def revise_suggestions(db: Session, session: GameSession,
                       client_factory: Callable[[], anthropic.Anthropic] = anthropic.Anthropic) -> ExtractionRun:
    """Update the waiting suggestions with Brett's answers (run source "revise"). Commits; never raises for API errors."""
    run = ExtractionRun(session_id=session.id, source="revise", model=MODEL, status="running")
    db.add(run)
    db.commit()
    try:
        spending.check(db)
        data, response = call_claude(client_factory(), revise_messages(db, session), step="revise")
        _usage(run, response)
        db.commit()  # (as extract_session's)
        _store_suggestions(db, session, run, data)
        run.status = "done"
    except (ExtractionError, anthropic.APIError, json.JSONDecodeError, KeyError, ValueError) as e:
        db.rollback()
        run = db.merge(run)
        run.status, run.error = "error", (str(e) or type(e).__name__)[:2000]
    db.commit()
    return run


def _usage(run: ExtractionRun, response) -> None:
    run.input_tokens = (response.usage.input_tokens or 0) + (response.usage.cache_read_input_tokens or 0) + (
        response.usage.cache_creation_input_tokens or 0
    )
    run.output_tokens = response.usage.output_tokens or 0
    run.model = getattr(response, "model", MODEL) or MODEL
    run.cost_usd = _cost(response.usage, run.model)


def _keep_picks(awards: list[dict], before: Recap | None) -> list[dict]:
    """A nominee the reviewer picked stays picked through an update, when it's still among the nominees."""
    picked = {a["award"]: _norm(a["nominees"][a.get("pick", 0)]["character"]) for a in (before.awards or []) if before and a.get("nominees")
              and 0 <= a.get("pick", 0) < len(a["nominees"])} if before else {}
    for a in awards:
        names = [_norm(n["character"]) for n in a["nominees"]]
        if picked.get(a["award"]) in names:
            a["pick"] = names.index(picked[a["award"]])
    return awards


def _store_story(db: Session, session: GameSession, data: dict) -> None:
    version = (db.scalar(select(func.max(Recap.version)).where(Recap.session_id == session.id)) or 0) + 1
    before = session.recaps[-1] if session.recaps else None
    db.add(Recap(session_id=session.id, version=version, body=data["recap"].strip(), author="ai", status=Status.DRAFT,
                 tale=_chapters(data), awards=_keep_picks(_awards(data), before)))

    index = _entity_index(db, session.campaign_id)
    shown = list(db.scalars(select(StoryEvent).where(StoryEvent.session_id == session.id, StoryEvent.superseded.is_(False))
                            .order_by(StoryEvent.position, StoryEvent.id)))  # (the moments as they stood: review.upcoming)
    slots, claudes = [], 0  # each of a person's moments, and how many of Claude's came before it
    for old in shown:
        if old.by_hand:
            slots.append((old, claudes))
            continue
        claudes += 1
        if old.status == Status.PUBLISHED:
            old.superseded = True  # the table reads it until this redraft is published, which replaces it (review.publish)
        else:
            db.delete(old)  # one at a time, so version history keeps the replaced draft moments
    majors, new = 0, []
    for ev in data.get("events", []):
        major = bool(ev.get("major")) and majors < MAJOR_MOST  # (at most MAJOR_MOST, whatever comes back)
        majors += major
        event = StoryEvent(session_id=session.id, position=0, kind=EventKind(ev["kind"]), text=ev["text"].strip(), major=major)
        linked = {index[_norm(n)].id: index[_norm(n)] for n in ev.get("entities", []) if _norm(n) in index}
        event.entities = list(linked.values())
        db.add(event)
        new.append(event)
    _place(new, slots, claudes)


def _place(new: list[StoryEvent], slots: list[tuple[StoryEvent, int]], claudes: int) -> None:
    """Claude's new moments in order around a person's, each of theirs after as many of Claude's as came before it (one
    after all of Claude's stays after all of them), and in the place it had: its position stays unless Claude's before
    it need the room (Nov 16 review: a person's moment moved to the end with every redraft, and a published one moved on
    Story before the redraft was published)."""
    order, i = [], 0
    for ev, before in slots:
        if claudes and before == claudes:
            before = len(new)
        order += new[i:max(i, before)]
        i = max(i, before)
        order.append(ev)
    order += new[i:]
    person = {id(ev) for ev, _ in slots}
    last = 0
    for ev in order:
        ev.position = max(last + 1, ev.position) if id(ev) in person else last + 1
        last = ev.position


def _store_suggestions(db: Session, session: GameSession, run: ExtractionRun, data: dict) -> None:
    index = _entity_index(db, session.campaign_id)
    db.execute(delete(Proposal).where(Proposal.session_id == session.id, Proposal.status == "pending"))
    for item in data.get("entities", []):
        existing = index.get(_norm(item["name"])) or next(
            (index[_norm(a)] for a in item.get("aliases", []) if _norm(a) in index), None
        )
        known_aliases = {_norm(a.alias) for a in existing.aliases} | {_norm(existing.name)} if existing else set()
        new_aliases = [a for a in item.get("aliases", []) if _norm(a) not in known_aliases]
        quest_open = {"open": True, "done": False}.get(item.get("quest_status"))
        kind = existing.kind.value if existing else item["kind"]
        traits = clean_traits(item.get("race", ""), item.get("class", "")) if has_traits(kind) else {}
        new_traits = {k: v for k, v in traits.items() if not existing or (existing.traits or {}).get(k) != v}
        if existing and existing.summary.strip() == item["summary"].strip() and not new_aliases and not new_traits and (
            quest_open is None or quest_open == existing.quest_open
        ):
            continue  # nothing new
        db.add(
            Proposal(
                session_id=session.id,
                kind="entity",
                payload={
                    "entity_id": existing.id if existing else None,
                    "name": existing.name if existing else item["name"].strip(),
                    "kind": existing.kind.value if existing else item["kind"],
                    "old_summary": existing.summary if existing else "",
                    "written_by": existing.written_by_person if existing else "",  # shown as a marked-up edit of theirs
                    "summary": item["summary"].strip(),
                    "new_aliases": new_aliases,
                    "quest_open": quest_open,
                    "traits": {**((existing.traits or {}) if existing else {}), **traits},  # (a person's race and class)
                },
            )
        )
    seen_rels = set()
    for rel in data.get("relationships", []):
        type_ = rel.get("type")
        if type_ not in REL_TYPES or not rel.get("from", "").strip() or not rel.get("to", "").strip():
            continue
        a, b = index.get(_norm(rel["from"])), index.get(_norm(rel["to"]))
        if a and b and (a.id == b.id or find_relation(db, a.id, type_, b.id)):
            continue  # already known
        key = (_norm(a.name if a else rel["from"]), type_, _norm(b.name if b else rel["to"]))
        if key in seen_rels or (REL_TYPES[type_].symmetric and (key[2], type_, key[0]) in seen_rels):
            continue
        seen_rels.add(key)
        db.add(
            Proposal(
                session_id=session.id,
                kind="relationship",
                payload={
                    "from_id": a.id if a else None,
                    "from_name": a.name if a else rel["from"].strip(),
                    "type": type_,
                    "to_id": b.id if b else None,
                    "to_name": b.name if b else rel["to"].strip(),
                    "note": (rel.get("note") or "").strip()[:300],
                },
            )
        )
    known_terms = {
        _norm(t) for t in db.scalars(select(GlossaryTerm.term).where(GlossaryTerm.campaign_id == session.campaign_id))
    }
    for g in data.get("glossary", []):
        if _norm(g["term"]) not in known_terms:
            db.add(Proposal(session_id=session.id, kind="glossary", payload=g))
    run.to_check = [t for t in data.get("to_check", []) if t.strip()]


def extract_session(
    db: Session,
    session: GameSession,
    source: Source,
    client_factory: Callable[[], anthropic.Anthropic] = anthropic.Anthropic,
    background: str = "",
    background_images=(),
    step: str = "full",
    update: bool = False,
) -> ExtractionRun:
    """Run one extraction and store the drafts. Commits; never raises for API errors
    (they're recorded on the run so the admin page can show them). `step`: "full", or a transcript's two passes,
    "ask" (its run's source is "transcript") and "tell" (Draft the recap: source "recap")."""
    run = ExtractionRun(session_id=session.id, source="recap" if step == "tell" else source.kind, model=MODEL, status="running")
    db.add(run)
    db.commit()
    try:
        spending.check(db)  # the monthly limit set on Backstage › Usage
        messages = build_messages(db, session, source, background, background_images, step=step, update=update)
        data, response = call_claude(client_factory(), messages, step=step)
        _usage(run, response)
        db.commit()  # (what it cost counts, even if saving its draft then fails)
        store_result(db, session, run, data)
        run.status = "done"
    except (ExtractionError, anthropic.APIError, json.JSONDecodeError, KeyError, ValueError) as e:
        db.rollback()
        run = db.merge(run)
        run.status, run.error = "error", (str(e) or type(e).__name__)[:2000]
    db.commit()
    return run


def notes_source_for(db: Session, session: GameSession) -> tuple[Source, str, list[NoteImage]]:
    """This session's section of the latest campaign notes, plus background."""
    snap = latest_campaign_notes(db, session.campaign_id)
    if snap is None:
        raise ExtractionError("No synced campaign notes yet. Sync them on the Notes page first.")
    background, sections = split_notes(snap.text)
    if session.number is None or session.number not in sections:
        raise ExtractionError(f"The campaign notes have no section for {session_label(session)}.")
    images = {img.name: img for img in snap.images}
    section = sections[session.number]
    section_images = [images[n] for n in IMAGE_REF.findall(section) if n in images]
    background_images = [images[n] for n in IMAGE_REF.findall(background) if n in images]
    return Source("notes", section, section_images), background, background_images
