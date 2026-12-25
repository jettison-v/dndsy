"""Session review rules: answering Claude's questions, deciding suggestions
(with undo), editing the recap and key moments, publishing.

Routes live in admin_sessions.py; this module holds the behavior so it can be
tested on its own.
"""

from typing import NamedTuple

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app import extraction, relations, web
from app.characters import campaign_characters
from app.models import (
    NON_DRAFTING_SOURCES,
    Correction,
    Entity,
    EntityAlias,
    EntityKind,
    EntityRelation,
    EventKind,
    ExtractionRun,
    GameSession,
    GlossaryTerm,
    Proposal,
    Recap,
    Status,
    StoryEvent,
)


class ReviewError(ValueError):
    pass


# --- Questions ---------------------------------------------------------------


def _question_row(db: Session, session: GameSession, question: str) -> Correction | None:
    return db.scalar(
        select(Correction).where(
            Correction.session_id == session.id,
            Correction.kind.in_(QUESTION_KINDS),
            Correction.before == question,
        )
    )


QUESTION_KINDS = ("answer", "skip", "ask")


def answer_question(
    db: Session, session: GameSession, question: str, answer: str, remember: bool, answered_by: str = ""
) -> None:
    answer = answer.strip()
    if not answer:
        raise ReviewError("Type an answer, or use Skip.")
    row = _question_row(db, session, question) or Correction(
        campaign_id=session.campaign_id, session_id=session.id, before=question
    )
    row.kind, row.after, row.standing_instruction, row.note = "answer", answer, remember, ""
    row.answered_by = answered_by.strip()[:200]
    db.add(row)


def ask_question(db: Session, session: GameSession, question: str, person: str, note: str, asked_by: str) -> None:
    """Defer a question to someone at the table; it waits until they (or a reviewer) answer."""
    person = " ".join(person.split())
    if not person:
        raise ReviewError("Choose who to ask.")
    row = _question_row(db, session, question) or Correction(
        campaign_id=session.campaign_id, session_id=session.id, before=question
    )
    row.kind, row.after, row.standing_instruction = "ask", "", False
    row.asked_of, row.asked_by, row.note, row.answered_by = person[:200], asked_by[:200], note.strip(), ""
    row.asked_key = asked_key(db, session.campaign_id, person)
    db.add(row)


def ask_options(db: Session, campaign_id: int) -> list[tuple[str, str]]:
    """People a question can be sent to: (name, hint) for the DM and each player. A name that doesn't say which of two
    people is meant is offered as the account's own (issue 450)."""
    from app.models import Campaign

    campaign = db.get(Campaign, campaign_id)
    options: dict[str, str] = {}
    if campaign and campaign.dm_name:
        options[campaign.dm_name] = "Dungeon Master"
    table = _table(db, campaign_id)
    for ch in campaign_characters(db, campaign_id):
        player = ch.player or (ch.owner.name if ch.owner else ch.player_name)
        if ch.owner and _reached(_tidy(player), *table) != {_tidy(ch.owner.email)}:
            player = ch.owner.name if _reached(_tidy(ch.owner.name), *table) == {_tidy(ch.owner.email)} else ch.owner.email
        if player and player not in options:
            options[player] = f"plays {ch.name}"
    return list(options.items())


class Names(NamedTuple):
    """What a question asked in a campaign may call someone (casefolded)."""

    own: set[str]  # theirs alone: their email, their Google name and askdnd's in full
    listed: set[str]  # what Ask… lists them as: the player name of a character of theirs, the DM's name if they run it
    first: set[str]  # their first names
    dm: str = ""  # the DM's name, when they run it (every DM of a campaign is listed under its one name)


def _tidy(words: str | None) -> str:
    return " ".join((words or "").split()).casefold()


def names_for(db: Session, user: dict, campaign_id: int | None) -> Names:
    """This signed-in person's names in this campaign."""
    from app.models import Campaign, CampaignMember, Role, User

    email = _tidy(user.get("email"))
    account = db.scalar(select(User).where(User.email == email)) if email else None
    whole = {_tidy(user.get("name")), _tidy(account.name if account else "")} - {""}  # (askdnd's own name, Rename's: issue 276)
    listed, dm = set(), ""
    if account and campaign_id:
        listed = {_tidy(ch.player or account.name) for ch in campaign_characters(db, campaign_id) if ch.owner_id == account.id}
        if db.scalar(select(CampaignMember.id).where(CampaignMember.campaign_id == campaign_id, CampaignMember.user_id == account.id,
                                                     CampaignMember.role == Role.DM, CampaignMember.left_on.is_(None))):
            dm = _tidy(db.get(Campaign, campaign_id).dm_name)
    return Names(({email} | {n for n in whole if " " in n}) - {""}, (listed | {dm}) - {""}, {n.split()[0] for n in whole}, dm)


def _table(db: Session, campaign_id: int | None) -> tuple[dict[str, Names], set[str]]:
    """Everyone at this table with an account, by email, and the names of those askdnd only has a name for (a player, or
    the DM, who never signed in)."""
    from app.models import Campaign, CampaignMember, Role, User

    characters = campaign_characters(db, campaign_id) if campaign_id else []
    members = db.execute(select(User, CampaignMember.role).join(CampaignMember, CampaignMember.user_id == User.id).where(
        CampaignMember.campaign_id == campaign_id, CampaignMember.left_on.is_(None))).all()
    owners = db.scalars(select(User).where(User.id.in_({ch.owner_id for ch in characters if ch.owner_id})))
    people = {u.email: u for u in [*(u for u, _ in members), *owners]}
    unknown = {_tidy(ch.player_name) for ch in characters if ch.owner_id is None}
    if campaign_id and not any(role == Role.DM for _, role in members):
        unknown.add(_tidy(db.get(Campaign, campaign_id).dm_name))
    return {email: names_for(db, {"email": email, "name": u.name}, campaign_id) for email, u in people.items()}, unknown - {""}


def _asked(asked: str, names: Names, others: list[Names], unknown: set[str]) -> bool:
    """Whether a question asked of `asked` waits on the person with these names. A name theirs alone settles it. The one
    Ask… lists them under does when nobody else is listed under it, and a first name only when nobody else at the table
    could be meant by it: another Sam, or a player askdnd has only as "Sam", means it reaches neither, and a reviewer
    answers for them (issue 316)."""
    if asked in names.own:
        return True
    if not asked or asked in unknown:
        return False
    if asked in names.listed:
        if asked != names.dm and asked not in names.first and any(asked in o.own | o.first for o in others):
            return False  # (a name left from whoever played their character before, and that person is here: issue 450)
        return not any(asked in o.listed and not names.dm == o.dm == asked for o in others)  # (a second DM is the DM too)
    return asked in names.first and not any(asked in o.listed | o.first for o in others)


def _reached(asked: str, people: dict[str, Names], unknown: set[str]) -> set[str]:
    """Everyone at the table a question asked of `asked` would wait on, by email."""
    return {who for who, names in people.items() if _asked(asked, names, [n for o, n in people.items() if o != who], unknown)}


DM, UNCLEAR, EMAIL = "dm", "unclear", "email"


def asked_key(db: Session, campaign_id: int, name: str) -> str:
    """Who a question asked of `name` is for, kept with it (Correction.asked_key): names change hands, and a question may
    quote the session, so whoever a name fits later is never who it was asked of (issue 450).
    - an account's id: the one person at the table the name means, or anyone's whose email it is;
    - DM: the name the campaign's DM is listed by, for whoever runs it;
    - "ch:" and a character's id: its player, who has no account yet (`_is_for`);
    - EMAIL: an email with no account yet; UNCLEAR: two people, or nobody askdnd knows. A reviewer answers for them."""
    from app.models import Campaign, User

    asked = _tidy(name)
    if "@" in asked:
        user_id = db.scalar(select(User.id).where(func.lower(User.email) == asked))
        return str(user_id) if user_id else EMAIL
    if asked and asked == _tidy(db.get(Campaign, campaign_id).dm_name):
        return DM
    people, unknown = _table(db, campaign_id)
    who = _reached(asked, people, unknown)
    if len(who) == 1:
        return str(db.scalar(select(User.id).where(User.email == next(iter(who)))))
    theirs = [ch.id for ch in campaign_characters(db, campaign_id) if ch.owner_id is None and asked and _tidy(ch.player_name) == asked]
    return f"ch:{theirs[0]}" if len(theirs) == 1 else UNCLEAR


def settle_asks(db: Session, campaign_id: int) -> None:
    """Before anything that changes who is at a table, who plays whom or a name there: a question still waiting there from
    before `asked_key` was kept gets its own, while its name still means who it was asked of, and one for a character's
    player who had no account then (`ch:`) is theirs once they have, whatever they play next."""
    from app.models import User

    people = None
    for c in db.scalars(select(Correction).where(Correction.kind == "ask", Correction.campaign_id == campaign_id,
                                                 or_(Correction.asked_key.is_(None), Correction.asked_key.startswith("ch:")))):
        if c.asked_key is None:
            c.asked_key = asked_key(db, campaign_id, c.asked_of)
        else:
            people = people or _table(db, campaign_id)[0]
            theirs = next((email for email in people if _is_for(db, c, email, people)), None)
            c.asked_key = str(db.scalar(select(User.id).where(User.email == theirs))) if theirs else c.asked_key


def _is_for(db: Session, c: Correction, email: str, people: dict[str, Names]) -> bool:
    """Whether a question with its `asked_key` waits on this person: at that table, unless asked by their email."""
    from app.models import User

    asked, names, user_id = _tidy(c.asked_of), people.get(email), db.scalar(select(User.id).where(User.email == email))
    if "@" in asked:
        return asked == email or c.asked_key == str(user_id)
    if names is None or user_id is None:
        return False
    if c.asked_key == DM:
        return bool(names.dm)
    if c.asked_key.startswith("ch:"):  # (theirs once they're signed up, by a name that's their own: another may have taken over)
        ch = next((ch for ch in campaign_characters(db, c.campaign_id) if f"ch:{ch.id}" == c.asked_key), None)
        return ch is not None and ch.owner_id == user_id and asked in names.own | names.first
    return c.asked_key == str(user_id)


def _waiting_on(db: Session, asks: list[Correction], user: dict) -> list[Correction]:
    email, out, tables = _tidy(user.get("email")), [], {}
    for c in asks:
        if c.campaign_id not in tables:  # (each table's names read once, however many questions wait there)
            people, unknown = _table(db, c.campaign_id)
            mine = names_for(db, user, c.campaign_id)
            tables[c.campaign_id] = (mine if email in people else Names({email} - {""}, set(), set()),  # (not at this table: only by their email)
                                     [names for who, names in people.items() if who != email], unknown, people)
        *table, people = tables[c.campaign_id]
        if _asked(_tidy(c.asked_of), *table) if c.asked_key is None else _is_for(db, c, email, people):
            out.append(c)
    return out


def questions_for(db: Session, user: dict) -> list[Correction]:
    """Questions waiting on this person, oldest first."""
    return _waiting_on(db, list(db.scalars(select(Correction).where(Correction.kind == "ask").order_by(Correction.id))), user)


def answer_as_askee(db: Session, correction: Correction, user: dict, answer: str, remember: bool) -> GameSession:
    """The asked person answers from Previously on…; it counts like a reviewer's answer."""
    if correction.kind != "ask" or not _waiting_on(db, [correction], user):
        raise ReviewError("That question isn't waiting on you any more.")
    session = db.get(GameSession, correction.session_id)
    answer_question(db, session, correction.before, answer, remember, answered_by=web.person_name(user))
    return session


def skip_question(db: Session, session: GameSession, question: str) -> None:
    row = _question_row(db, session, question) or Correction(
        campaign_id=session.campaign_id, session_id=session.id, before=question
    )
    row.kind, row.after, row.standing_instruction = "skip", "", False
    db.add(row)


def reopen_question(db: Session, session: GameSession, question: str) -> None:
    """Remove an answer or a skip so the question is open again."""
    row = _question_row(db, session, question)
    if row:
        db.delete(row)


ASKING = ("notes", "account", "transcript")  # runs that ask questions (a transcript's first read, since Nov 7, asks only)
TELLING = ("notes", "account", "recap")  # runs that write the story ("recap": Draft the recap, a transcript's second pass)


def _last_draft_run(db: Session, session: GameSession, status: str | None = "done", sources=None) -> ExtractionRun | None:
    """Most recent drafting run (conversation checks and entity runs don't count); `sources`: only those."""
    q = select(ExtractionRun).where(ExtractionRun.session_id == session.id, ExtractionRun.source.notin_(NON_DRAFTING_SOURCES))
    if sources:
        q = q.where(ExtractionRun.source.in_(sources))
    if status:
        q = q.where(ExtractionRun.status == status)
    return db.scalar(q.order_by(ExtractionRun.id.desc()))


def latest_questions(db: Session, session: GameSession) -> list[str]:
    run = _last_draft_run(db, session, sources=ASKING)
    return list(run.to_check) if run else []


def last_told(db: Session, session: GameSession) -> ExtractionRun | None:
    """The run that wrote the latest story: Draft the recap's, a notes or account draft's, or (a transcript drafted in
    one go before Nov 7) the transcript run itself."""
    return _last_draft_run(db, session, sources=TELLING) or (_last_draft_run(db, session, sources=("transcript",)) if session.recaps else None)


def unused_answer_count(db: Session, session: GameSession) -> int:
    """Answers saved after the latest story was drafted (so a redraft would use them)."""
    run = last_told(db, session)
    if run is None:
        return 0
    return (
        db.scalar(
            select(func.count())
            .select_from(Correction)
            .where(
                Correction.session_id == session.id,
                Correction.kind == "answer",
                Correction.updated_at >= run.updated_at,
            )
        )
        or 0
    )


def questions_left(db: Session, session: GameSession) -> int:
    """Claude's questions with no answer, skip or ask yet."""
    handled = set(db.scalars(select(Correction.before).where(Correction.session_id == session.id, Correction.kind.in_(QUESTION_KINDS))))
    return sum(1 for q in latest_questions(db, session) if q not in handled)


def world_changes(db: Session, session: GameSession) -> int:
    """Suggestions accepted since the latest story was drafted (an update would use their names and links)."""
    run = last_told(db, session)
    if run is None:
        return 0
    return db.scalar(select(func.count()).select_from(Proposal).where(
        Proposal.session_id == session.id, Proposal.status == "accepted", Proposal.updated_at >= run.updated_at)) or 0


SUGGESTING = ASKING + ("revise",)  # runs that wrote the waiting suggestions (revise: your answers put into them, Nov 9)


def answers_since_suggestions(db: Session, session: GameSession) -> int:
    """Answers given since the waiting suggestions were written, which Update the suggestions would put into them."""
    run = _last_draft_run(db, session, sources=SUGGESTING)
    if run is None:
        return 0
    return db.scalar(select(func.count()).select_from(Correction).where(
        Correction.session_id == session.id, Correction.kind == "answer", Correction.updated_at >= run.created_at)) or 0


# --- Suggestions (proposals) -------------------------------------------------


def accept_proposal(db: Session, p: Proposal, summary: str | None = None, by: str = "", name: str = "", kind: str = "",
                    race: str | None = None, class_: str | None = None) -> None:
    """Apply a suggestion and remember what it replaced, so Undo can restore it. `summary` is the reviewer's edit
    of the proposed description (which makes it theirs: `by`); `name` their spelling of the name (Brett, Nov 7: a new
    one's is often misheard; Claude's spelling is kept as a misspelling, an existing entry's old name as another name)
    and `kind` a new entry's kind."""
    if p.status != "pending":
        raise ReviewError("That suggestion was already decided.")
    name = " ".join((name or "").split())[:200]
    if p.kind == "entity" and name and name != p.payload.get("name"):
        heard = p.payload["name"]
        if p.payload.get("entity_id"):
            p.payload = {**p.payload, "rename": name}
        else:
            p.payload = {**p.payload, "name": name, "new_aliases": [*p.payload.get("new_aliases", []), heard], "misheard": heard}
    if p.kind == "entity" and kind and not p.payload.get("entity_id") and kind in {k.value for k in EntityKind} and kind != "pc":
        p.payload = {**p.payload, "kind": kind}
    if p.kind == "entity" and race is not None:  # (the reviewer's race and class: Brett, Nov 7)
        from app.traits import clean_traits

        p.payload = {**p.payload, "traits": clean_traits(race, class_ or "")}
    from app.history import mark

    mark("recap")  # version history: these changes came from a recap's suggestions
    session = db.get(GameSession, p.session_id)
    data = dict(p.payload)
    if p.kind == "glossary":
        term = db.scalar(
            select(GlossaryTerm).where(GlossaryTerm.campaign_id == session.campaign_id, GlossaryTerm.term == data["term"])
        )
        if term is None:
            term = GlossaryTerm(
                campaign_id=session.campaign_id,
                term=data["term"],
                description=data.get("description", ""),
                misheard_as=data.get("misheard_as", []),
            )
            db.add(term)
            db.flush()
            data["undo"] = {"created_term_id": term.id}
        else:
            data["undo"] = {}
    elif p.kind == "relationship":
        ends = []
        for side in ("from", "to"):
            entity = _resolve_entity(db, session.campaign_id, data.get(f"{side}_id"), data[f"{side}_name"])
            if entity is None:
                raise ReviewError(f"Accept {data[f'{side}_name']} first; askdnd doesn't know them yet.")
            ends.append(entity)
        try:
            rel, created = relations.add(db, ends[0], data["type"], ends[1], data.get("note", ""))
        except relations.RelationError as e:
            raise ReviewError(str(e)) from e
        data["from_id"], data["to_id"] = ends[0].id, ends[1].id
        data["undo"] = {"created_relation_id": rel.id} if created else {}
    else:
        edited = summary is not None and bool(summary.strip()) and summary.strip() != data["summary"].strip()
        if summary is not None and summary.strip():
            data["summary"] = summary.strip()
        entity = db.get(Entity, data["entity_id"]) if data.get("entity_id") else None
        # Protect what's there now: the draft was a marked-up edit of the description at drafting time. If someone has
        # changed it since, accepting would undo their change, so combine the two by hand.
        if entity is not None and not edited and (entity.summary or "").strip() != (data.get("old_summary") or "").strip():
            raise ReviewError(f"{entity.name}'s description changed since this draft. Use Edit to combine the two.")
        # A "new" entry that exists by now (another session's suggestion was accepted first, or the DM added it):
        # add to it instead of making a duplicate, and keep its description; this draft's version becomes a fact.
        late = entity is None and _resolve_entity(db, session.campaign_id, None, data["name"])
        if late:
            entity = late
        if entity is None:
            entity = Entity(campaign_id=session.campaign_id, kind=EntityKind(data["kind"]), name=data["name"])
            db.add(entity)
            db.flush()
            undo = {"created_entity_id": entity.id}
        else:
            undo = {
                "entity_id": entity.id,
                "summary": entity.summary,
                "quest_open": entity.quest_open,
                "status": entity.status.value,
                "summary_by": entity.summary_by,
            }
        if late and (entity.summary or "").strip() and data["summary"].strip() != entity.summary.strip():
            from app.models import Fact

            fact = Fact(entity_id=entity.id, kind="addition", text=data["summary"].strip(), status="merged",
                        author_name=f"{session_label_short(session)} draft", author_email="")
            db.add(fact)
            db.flush()
            undo["created_fact_id"] = fact.id
        else:
            entity.summary = data["summary"]
            entity.summary_by = by[:200] if edited and by else "claude"
        if data.get("quest_open") is not None:
            entity.quest_open = data["quest_open"]
        from app.traits import has_traits

        if has_traits(entity.kind) and data.get("traits") is not None and data["traits"] != (entity.traits or {}):
            undo["traits"] = dict(entity.traits or {})
            entity.traits = dict(data["traits"])
        if data.get("rename") and data["rename"] != entity.name:
            from app.entities import rename

            undo["renamed_from"] = entity.name
            rename(entity, data["rename"])
        have = {a.alias.casefold() for a in entity.aliases}
        added = []
        for alias in data.get("new_aliases", []):
            if alias.casefold() not in have and alias.casefold() != entity.name.casefold():
                entity.aliases.append(EntityAlias(alias=alias, misspelling=alias == data.get("misheard")))
                have.add(alias.casefold())
                added.append(alias)
        entity.status = Status.PUBLISHED
        undo["added_aliases"] = added
        if entity.kind != EntityKind.QUEST:
            undo["linked_events"] = link_moments(db, session, entity)
        data["undo"] = undo
        data["applied_entity_id"] = entity.id
    p.payload = data
    p.status = "accepted"


def link_moments(db: Session, session: GameSession, entity: Entity) -> list[int]:
    """Link the session's key moments that name an entry accepted from its draft (Brett, Nov 6: Captain Barrel, new in
    a draft, got no dot from Last session: a draft links its moments only to entries that existed when it was drafted).
    By its proper names (app/mentions.py); returns the moments it linked, for Undo."""
    from app import mentions
    from app.models import EventEntity, StoryEvent

    find = mentions.finder((n, entity.id) for n in [entity.name] + [a.alias for a in entity.aliases])
    have = set(db.scalars(select(EventEntity.event_id).where(EventEntity.entity_id == entity.id)))
    linked = []
    for ev in db.scalars(select(StoryEvent).where(StoryEvent.session_id == session.id).order_by(StoryEvent.position)):
        if ev.id not in have and find(ev.text):
            db.add(EventEntity(event_id=ev.id, entity_id=entity.id))
            linked.append(ev.id)
    db.flush()
    return linked


def session_label_short(session: GameSession) -> str:
    return f"Session {session.number}" if session.number is not None else "A session's"


def _resolve_entity(db: Session, campaign_id: int, entity_id: int | None, name: str) -> Entity | None:
    """The entity a relationship suggestion names: by id, else by name or alias
    (it may have been created since, by accepting its own suggestion)."""
    from app.extraction import _entity_index, _norm

    entity = db.get(Entity, entity_id) if entity_id else None
    return entity or _entity_index(db, campaign_id).get(_norm(name))


def reject_proposal(db: Session, p: Proposal) -> None:
    if p.status != "pending":
        raise ReviewError("That suggestion was already decided.")
    p.status = "rejected"


def undo_proposal(db: Session, p: Proposal) -> None:
    """Put things back as they were and make the suggestion pending again."""
    if p.status == "rejected":
        p.status = "pending"
        return
    if p.status != "accepted":
        return
    data = dict(p.payload)
    undo = data.pop("undo", {}) or {}
    if p.kind == "relationship":
        rel = db.get(EntityRelation, undo["created_relation_id"]) if undo.get("created_relation_id") else None
        if rel:
            db.delete(rel)
    elif p.kind == "glossary":
        term = db.get(GlossaryTerm, undo["created_term_id"]) if undo.get("created_term_id") else None
        if term:
            db.delete(term)
    elif undo.get("created_entity_id"):
        entity = db.get(Entity, undo["created_entity_id"])
        if entity:
            db.delete(entity)
    elif undo.get("entity_id"):
        entity = db.get(Entity, undo["entity_id"])
        if undo.get("created_fact_id"):
            from app.models import Fact

            fact = db.get(Fact, undo["created_fact_id"])
            if fact:
                db.delete(fact)
        if undo.get("linked_events"):
            from app.models import EventEntity

            db.execute(delete(EventEntity).where(EventEntity.entity_id == undo["entity_id"], EventEntity.event_id.in_(undo["linked_events"])))
        if entity and undo.get("renamed_from"):
            gone = entity.name
            entity.name = undo["renamed_from"]
            for alias in list(entity.aliases):
                if alias.alias.casefold() in (entity.name.casefold(), gone.casefold()):
                    entity.aliases.remove(alias)
        if entity and "traits" in undo:
            entity.traits = undo["traits"]
        if entity:
            entity.summary = undo.get("summary", entity.summary)
            entity.summary_by = undo.get("summary_by", "")
            entity.quest_open = undo.get("quest_open")
            entity.status = Status(undo.get("status", entity.status.value))
            added = {a.casefold() for a in undo.get("added_aliases", [])}
            for alias in list(entity.aliases):
                if alias.alias.casefold() in added:
                    entity.aliases.remove(alias)
    data.pop("applied_entity_id", None)
    p.payload = data
    p.status = "pending"


def edit_accepted_proposal(db: Session, p: Proposal, summary: str, by: str = "") -> None:
    """Change the summary of an accepted suggestion (and the entity it updated)."""
    summary = summary.strip()
    if p.status != "accepted" or p.kind != "entity" or not summary:
        raise ReviewError("Only accepted people/place suggestions can be edited.")
    entity = db.get(Entity, p.payload.get("applied_entity_id"))
    if entity:
        entity.summary = summary
        entity.summary_by = by[:200]
    p.payload = {**p.payload, "summary": summary}


# --- Recap, key moments, publishing -------------------------------------------


def latest_recap(session: GameSession) -> Recap | None:
    return session.recaps[-1] if session.recaps else None


def published_recap(session: GameSession) -> Recap | None:
    return next((r for r in reversed(session.recaps) if r.status == Status.PUBLISHED), None)


def statuses(db: Session, campaign_id: int) -> dict[int, str]:
    """Every session's review_status (not drafting) in one query, without loading each session's recaps: by session
    id, and a session with no recap isn't listed ("no draft")."""
    rows = db.execute(select(Recap.session_id, func.max(Recap.version), func.max(Recap.version).filter(Recap.status == Status.PUBLISHED))
                      .join(GameSession, GameSession.id == Recap.session_id).where(GameSession.campaign_id == campaign_id)
                      .group_by(Recap.session_id))
    out = {sid: "draft" if published is None else "published" if latest == published else "edited" for sid, latest, published in rows}
    for sid in db.scalars(select(GameSession.id).where(GameSession.campaign_id == campaign_id, GameSession.transcript_key.is_not(None))):
        out.setdefault(sid, "read")  # (read, its recap not drafted yet)
    return out


def review_status(session: GameSession, drafting: bool) -> str:
    """drafting, no draft, read (a transcript read, its questions and suggestions waiting, the recap not drafted yet),
    draft, published or edited (since publishing)."""
    if drafting:
        return "drafting"
    latest, published = latest_recap(session), published_recap(session)
    if published is None:
        return "draft" if latest else "read" if session.transcript_key else "no draft"
    return "published" if latest.id == published.id else "edited"


def save_recap(db: Session, session: GameSession, body: str, note: str = "", standing: bool = False, by: str = "") -> Recap:
    body = body.replace("\r\n", "\n").strip()
    if not body:
        raise ReviewError("The recap can't be empty.")
    latest = latest_recap(session)
    if latest is None or latest.body.strip() != body:
        latest = _new_version(db, session, latest, body, by)
    ai_draft = next((r for r in reversed(session.recaps) if r.author == "ai"), None)
    if ai_draft and (note.strip() or ai_draft.body.strip() != body):
        existing = db.scalar(
            select(Correction).where(
                Correction.session_id == session.id, Correction.kind == "edit", Correction.before == ai_draft.body
            )
        )
        correction = existing or Correction(campaign_id=session.campaign_id, session_id=session.id, kind="edit", before=ai_draft.body)
        correction.after = body
        if note.strip():  # a later save without a note keeps the earlier note and choice
            correction.note = note.strip()
            correction.standing_instruction = standing
        db.add(correction)
    return latest


def _new_version(db: Session, session: GameSession, latest: Recap | None, body: str, by: str) -> Recap:
    """A person's new version of the recap: their words, the full tale and awards carried over from the latest."""
    version = (db.scalar(select(func.max(Recap.version)).where(Recap.session_id == session.id)) or 0) + 1
    new = Recap(session_id=session.id, version=version, body=body, author="brett", author_name=by[:200], status=Status.DRAFT,
                tale=[dict(c) for c in latest.tale] if latest else [], awards=[dict(a) for a in latest.awards] if latest else [],
                tale_narration_key=latest.tale_narration_key if latest else None)
    db.add(new)
    db.flush()
    db.refresh(session)
    return new


def _working(db: Session, session: GameSession, by: str) -> Recap:
    """The version a change to the full tale or awards goes into: the latest while it's a draft, else a new one (the
    table keeps reading the published one until it's published again)."""
    latest = latest_recap(session)
    if latest is None:
        raise ReviewError("There's no recap yet.")
    return latest if latest.status != Status.PUBLISHED else _new_version(db, session, latest, latest.body, by)


def save_chapter(db: Session, session: GameSession, index: int, title: str, text: str, kind: str = "", by: str = "") -> None:
    """A reviewer's change to one chapter of the full tale: its title, words and kind (a fight, story…; Fights and
    story counts it); its time stays."""
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise ReviewError("A chapter can't be empty.")
    recap = _working(db, session, by)
    tale = [dict(c) for c in recap.tale]
    if not 0 <= index < len(tale):
        raise ReviewError("That chapter isn't there any more.")
    tale[index].update(title=" ".join(title.split())[:120], text=text)
    if kind in extraction.CHAPTER_KINDS:
        tale[index]["kind"] = kind
    recap.tale = tale
    recap.tale_narration_key = None  # (its words changed: Listen reads it again)


def save_award(db: Session, session: GameSession, index: int, character: str, why: str, quote: str, by: str = "") -> None:
    """A reviewer's change to one of Claude's awards: who it goes to and what it says."""
    recap = _working(db, session, by)
    awards = [dict(a) for a in recap.awards]
    if not 0 <= index < len(awards):
        raise ReviewError("That award isn't there any more.")
    if not character.strip():
        raise ReviewError("Say who it goes to.")
    from app.session_story import nominees_of, picked

    nominees = [dict(n) for n in nominees_of(awards[index])]
    pick = picked(awards[index])
    nominees[pick].update(character=" ".join(character.split())[:120], why=" ".join(why.split())[:400], quote=" ".join(quote.split())[:400])
    awards[index] = {"award": awards[index]["award"], "nominees": nominees, "pick": pick}
    recap.awards = awards


def pick_nominee(db: Session, session: GameSession, index: int, nominee: int, by: str = "") -> str:
    """The reviewer's pick of who an award goes to, from Claude's nominees."""
    from app.session_story import nominees_of

    latest = latest_recap(session)
    if latest is None or not 0 <= index < len(latest.awards) or not 0 <= nominee < len(nominees_of(latest.awards[index])):
        raise ReviewError("That nominee isn't there any more.")
    recap = _working(db, session, by)
    awards = [dict(a) for a in recap.awards]
    awards[index] = {"award": awards[index]["award"], "nominees": nominees_of(awards[index]), "pick": nominee}
    recap.awards = awards
    return nominees_of(awards[index])[nominee]["character"]


def drop_award(db: Session, session: GameSession, index: int, by: str = "") -> str:
    recap = _working(db, session, by)
    awards = [dict(a) for a in recap.awards]
    if not 0 <= index < len(awards):
        raise ReviewError("That award isn't there any more.")
    gone = awards.pop(index)
    recap.awards = awards
    return gone["award"]


def person_version(session: GameSession) -> Recap | None:
    """When Claude redrafted over a recap someone wrote: their latest version, to show Claude's draft as a marked-up
    edit of it and offer to keep theirs (content workflows step 3)."""
    latest = latest_recap(session)
    if latest is None or latest.author != "ai":
        return None
    return next((r for r in reversed(session.recaps) if r.author != "ai" and r.version < latest.version), None)


def keep_person_version(db: Session, session: GameSession) -> Recap:
    """Set Claude's redraft aside and make the person's version the latest again (the redraft stays in the versions)."""
    mine = person_version(session)
    if mine is None:
        raise ReviewError("There's no earlier version of yours to go back to.")
    return save_recap(db, session, mine.body, by=mine.author_name)


def redrafted(session: GameSession) -> bool:
    """Whether Claude drafted the session again since it was published: the redraft marked Claude's published moments
    `superseded` when it was stored (extraction._store_story), and publishing replaces them. Marked, never inferred from
    a time or from which drafts are left (Nov 16: playing a published recap's narration moved its updated_at past a
    redraft, and the redraft's moments were published beside the first draft's)."""
    return any(ev.superseded for ev in session.events)


def upcoming(session: GameSession) -> list[StoryEvent]:
    """The session's key moments as they'll stand once published: what the review page shows and Claude updates. Claude's
    published ones a waiting redraft replaces are left out; a person's always stay."""
    return [ev for ev in session.events if not ev.superseded]


def publish(db: Session, session: GameSession) -> None:
    latest = latest_recap(session)
    if latest is None:
        raise ReviewError("There's no recap to publish yet.")
    for r in session.recaps:
        if r.status == Status.PUBLISHED and r.id != latest.id:
            r.status = Status.DRAFT
    latest.status = Status.PUBLISHED
    for ev in list(session.events):
        if ev.superseded:
            db.delete(ev)  # a redraft's key moments replace Claude's published before (kept in version history)
        else:
            ev.status = Status.PUBLISHED


def save_event(db: Session, session: GameSession, event_id: int | None, kind: str, text: str) -> None:
    text = text.strip()
    if not text:
        raise ReviewError("A key moment needs some text.")
    if kind not in {k.value for k in EventKind}:
        raise ReviewError("Unknown type.")
    if event_id is None:
        position = max((e.position for e in session.events), default=0) + 1
        db.add(StoryEvent(session_id=session.id, position=position, kind=EventKind(kind), text=text, by_hand=True))
        return
    ev = db.get(StoryEvent, event_id)
    if ev is None or ev.session_id != session.id:
        raise ReviewError("That key moment no longer exists.")
    if (ev.kind, ev.text) != (EventKind(kind), text):
        ev.kind, ev.text, ev.by_hand, ev.superseded = EventKind(kind), text, True, False  # (a person's words now: a redraft leaves it)


def toggle_major(db: Session, session: GameSession, event_id: int) -> bool:
    """A key moment major or not (Story shows the major ones first); returns what it is now."""
    ev = db.get(StoryEvent, event_id)
    if ev is None or ev.session_id != session.id:
        raise ReviewError("That key moment no longer exists.")
    ev.major = not ev.major
    return ev.major


def delete_event(db: Session, session: GameSession, event_id: int) -> None:
    ev = db.get(StoryEvent, event_id)
    if ev is not None and ev.session_id == session.id:
        db.delete(ev)  # one at a time, so version history keeps it


# --- Everything the review page needs ------------------------------------------


def review_context(db: Session, session: GameSession, drafting: bool) -> dict:
    questions = latest_questions(db, session)
    rows = {
        c.before: c
        for c in db.scalars(
            select(Correction).where(Correction.session_id == session.id, Correction.kind.in_(QUESTION_KINDS))
        )
    }
    open_questions = [q for q in questions if q not in rows]
    handled = [rows[q] for q in questions if q in rows] + [c for q, c in rows.items() if q not in questions]
    waiting: dict[str, list[Correction]] = {}
    for c in handled:
        if c.kind == "ask":
            waiting.setdefault(c.asked_of, []).append(c)
    done_questions = [c for c in handled if c.kind != "ask"]
    proposals = list(db.scalars(select(Proposal).where(Proposal.session_id == session.id).order_by(Proposal.id)))
    open_proposals = [p for p in proposals if p.status == "pending"]
    done_proposals = sorted((p for p in proposals if p.status != "pending"), key=lambda p: p.updated_at, reverse=True)
    last_run = _last_draft_run(db, session, status=None)
    last_done = _last_draft_run(db, session)
    return {
        "status": review_status(session, drafting),
        "latest": latest_recap(session),
        "published": published_recap(session),
        "person_version": person_version(session),
        "current": {e.id: e for e in db.scalars(select(Entity).where(Entity.id.in_(
            {p.payload.get("entity_id") for p in open_proposals if p.kind == "entity" and p.payload.get("entity_id")})))},
        "events": upcoming(session),
        "event_kinds": [k.value for k in EventKind],
        "open_questions": open_questions,
        "done_questions": done_questions,
        "waiting": sorted(waiting.items(), key=lambda kv: kv[0].casefold()),
        "waiting_count": sum(len(v) for v in waiting.values()),
        "ask_options": ask_options(db, session.campaign_id),
        "unused_answers": unused_answer_count(db, session),
        "world_changes": world_changes(db, session),
        "open_proposals": open_proposals,
        "done_proposals": done_proposals,
        "accepted_count": sum(1 for p in done_proposals if p.status == "accepted"),
        # The entries this session's suggestions added to the World: for a picture of each, here (Brett, Nov 7)
        "new_entries": [e for e in (db.get(Entity, p.payload["undo"]["created_entity_id"]) for p in done_proposals
                                    if p.status == "accepted" and p.kind == "entity" and (p.payload.get("undo") or {}).get("created_entity_id")) if e],
        "rejected_count": sum(1 for p in done_proposals if p.status == "rejected"),
        "last_run": last_run,
        "last_done": last_done,
        "working": last_run.source if drafting and last_run and last_run.status == "running" else "",
        "answers_for_suggestions": answers_since_suggestions(db, session) if open_proposals else 0,
        "drafting": drafting,
    }
