from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app import characters, history
from app.importer import BundleError, import_bundle
from app.models import Character, Entity, EntityAlias, EntityRelation, GameSession, GlossaryTerm, Revision, User

BUNDLE = {
    "campaign": {"slug": "test-campaign", "name": "Test Campaign"},
    "members": [
        {"email": "Owner@Example.com", "name": "Owner", "role": "player", "is_admin": True},
        {"email": "dm@example.com", "name": "DM", "role": "dm"},
    ],
    "entities": [
        {
            "kind": "pc",
            "name": "No Name",
            "aliases": [{"alias": "Sarkas", "note": "former name"}],
            "character": {"owner_email": "owner@example.com", "ddb_id": 123},
        },
        {"kind": "npc", "name": "Lillippi Lemon", "summary": "Tiefling bard.", "aliases": ["LL"]},
        {"kind": "quest", "name": "Find the library", "quest_open": True},
    ],
    "glossary": [{"term": "Lillippi", "misheard_as": ["Lollipy"]}],
    "sessions": [{"number": 17, "title": "Grove"}, {"played_on": "2026-08-29", "source": "transcript"}],
}


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def test_import_creates_everything(db):
    counts = import_bundle(db, BUNDLE)
    assert counts["entities created"] == 3
    assert counts["sessions created"] == 2
    ch = db.scalar(select(Character))
    assert ch.ddb_id == "123"
    assert ch.owner.email == "owner@example.com"
    assert db.scalar(select(User).where(User.email == "owner@example.com")).name == "Owner"


def test_import_twice_does_not_duplicate(db):
    import_bundle(db, BUNDLE)
    again = dict(BUNDLE, glossary=[{"term": "Lillippi", "misheard_as": ["Lollipy", "Lilipy"]}])
    counts = import_bundle(db, again)
    assert counts["entities created"] == 0 and counts["sessions created"] == 0
    assert count(db, Entity) == 3
    assert count(db, EntityAlias) == 2
    assert db.scalar(select(GlossaryTerm)).misheard_as == ["Lollipy", "Lilipy"]
    assert count(db, GameSession) == 2


def test_entity_names_match_ignoring_case_and_spacing(db):
    import_bundle(db, BUNDLE)
    import_bundle(db, {"campaign": BUNDLE["campaign"], "entities": [{"kind": "npc", "name": "lillippi  lemon", "summary": "Bard."}]})
    assert count(db, Entity) == 3
    assert db.scalar(select(Entity).where(Entity.name == "Lillippi Lemon")).summary == "Bard."


def test_bad_bundles_rejected(db):
    with pytest.raises(BundleError):
        import_bundle(db, {"members": []})
    with pytest.raises(BundleError):
        import_bundle(db, {"campaign": {"slug": "x", "name": "X"}, "entities": [{"kind": "npc", "name": "A", "character": {}}]})
    with pytest.raises(BundleError):
        import_bundle(db, {"campaign": {"slug": "x", "name": "X"}, "sessions": [{"title": "no date"}]})


def test_alias_matching_existing_name_renames_it(db):
    import_bundle(db, {"campaign": BUNDLE["campaign"], "entities": [{"kind": "npc", "name": "Kiera", "summary": "Sailor."}]})
    kiera = db.scalar(select(Entity).where(Entity.name == "Kiera"))
    counts = import_bundle(db, {"campaign": BUNDLE["campaign"], "entities": [
        {"kind": "npc", "name": "Kieran", "aliases": ["Kiera"], "summary": "Sailor, now Kieran."}]})
    assert counts["entities renamed"] == 1 and counts["entities created"] == 0
    db.refresh(kiera)
    assert kiera.name == "Kieran" and kiera.summary == "Sailor, now Kieran."
    assert [(a.alias, a.note) for a in kiera.aliases] == [("Kiera", "former name")]
    again = import_bundle(db, {"campaign": BUNDLE["campaign"], "entities": [{"kind": "npc", "name": "Kieran", "aliases": ["Kiera"]}]})
    assert again["entities renamed"] == 0 and count(db, Entity) == 1 and count(db, EntityAlias) == 1
    # A place called Kiera is a different kind, so it's not a rename.
    import_bundle(db, {"campaign": BUNDLE["campaign"], "entities": [{"kind": "place", "name": "Kiera's Rest", "aliases": ["Kieran"]}]})
    assert count(db, Entity) == 2


def test_import_relationships(db):
    bundle = dict(BUNDLE, relationships=[
        {"from": "LL", "type": "member_of", "to": "Find the library"},
        {"from": "Sarkas", "type": "ally_of", "to": "Lillippi Lemon", "note": "since the grove"},
    ])
    counts = import_bundle(db, bundle)
    assert counts["relationships added"] == 2
    rels = {(r.from_entity.name, r.type, r.to_entity.name, r.note) for r in db.scalars(select(EntityRelation))}
    assert ("No Name", "ally_of", "Lillippi Lemon", "since the grove") in rels
    assert import_bundle(db, bundle)["relationships added"] == 0
    with pytest.raises(BundleError, match="no entity named"):
        import_bundle(db, dict(BUNDLE, relationships=[{"from": "Nobody", "type": "ally_of", "to": "LL"}]))
    with pytest.raises(BundleError, match="unknown relationship type"):
        import_bundle(db, dict(BUNDLE, relationships=[{"from": "LL", "type": "likes", "to": "Sarkas"}]))


def played(owner: str, name: str = "") -> dict:
    """The bundle again, with who plays No Name (and the name the table writes for them)."""
    pc = {"kind": "pc", "name": "No Name", "character": {"owner_email": owner} | ({"player_name": name} if name else {})}
    return {"campaign": BUNDLE["campaign"], "entities": [pc]}


@pytest.mark.parametrize("name", ["", "Kit"], ids=["no name", "a new name"])
def test_a_new_player_doesnt_keep_the_last_ones_name(db, name):
    """Claude and the sheet read the written name first: left behind, it said the old player still plays it (issue 461).
    The import's undo brings back both."""
    import_bundle(db, BUNDLE)
    import_bundle(db, played("owner@example.com", "Jo"))
    ch = db.scalar(select(Character))
    batch = history.new_batch()
    import_bundle(db, played("dm@example.com", name), batch=batch)
    assert (ch.owner.email, ch.player) == ("dm@example.com", name or "DM")
    done, skipped = history.undo_import(db, batch)
    assert (ch.owner.email, ch.player, skipped) == ("owner@example.com", "Jo", 0) and done == 2


def test_an_imports_undo_keeps_the_name_of_a_player_with_no_account(db):
    """Written before they had one: the import's account goes, the name stays (the independent review of #683)."""
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    characters.played_by(ch, None)
    ch.player_name = "Jo"
    db.flush()
    batch = history.new_batch()
    import_bundle(db, played("dm@example.com"), batch=batch)
    assert (ch.owner.email, ch.player) == ("dm@example.com", "Jo")
    owner = db.scalar(select(Revision).where(Revision.batch == batch, Revision.field == "owner_id"))
    assert history.undo_import(db, batch) == (1, 0) and (ch.owner_id, ch.player) == (None, "Jo")
    import_bundle(db, played("dm@example.com"))
    history.restore(db, owner)  # (the one line put back, the same)
    assert (ch.owner_id, ch.player) == (None, "Jo")
    for how in ("undo-import", "restore"):  # (and each is in Version history itself, to be put back in turn)
        rev = db.scalar(select(Revision).where(Revision.field == "owner_id", Revision.source == how))
        assert rev is not None and (rev.old, rev.new) == (owner.new, None)


@pytest.mark.parametrize("since", ["someone else plays it", "a name written for the new player", "the old player's account is gone"])
def test_an_imports_undo_brings_back_a_player_and_their_name_or_neither(db, since):
    import_bundle(db, BUNDLE)
    import_bundle(db, played("owner@example.com", "Jo"))
    ch = db.scalar(select(Character))
    first, zed = ch.owner, User(email="zed@example.com", name="Zed")
    db.add(zed)
    batch = history.new_batch()
    import_bundle(db, played("dm@example.com"), batch=batch)
    if since == "someone else plays it":
        characters.played_by(ch, zed)
    elif since == "a name written for the new player":
        ch.player_name = "Kit"
    else:
        db.delete(first)
    db.flush()
    history.undo_import(db, batch)
    assert (ch.owner.email, ch.player) == {"someone else plays it": ("zed@example.com", "Zed"), "a name written for the new player": ("owner@example.com", "Jo"),
                                           "the old player's account is gone": ("dm@example.com", "DM")}[since]


def test_played_by_isnt_put_back_to_someone_with_no_account(db):
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    first = ch.owner
    characters.played_by(ch, db.scalar(select(User).where(User.email == "dm@example.com")))
    db.flush()
    rev = db.scalar(select(Revision).where(Revision.field == "owner_id", Revision.source == "edit"))
    assert history.can_restore(db, rev)
    db.delete(first)
    db.flush()
    assert not history.can_restore(db, rev)


def test_played_by_put_back_doesnt_keep_the_last_ones_name(db):
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    characters.played_by(ch, db.scalar(select(User).where(User.email == "dm@example.com")))
    db.flush()
    ch.player_name = "Kit"
    db.flush()
    history.restore(db, db.scalar(select(Revision).where(Revision.field == "owner_id", Revision.source == "edit")))
    assert (ch.owner.email, ch.player) == ("owner@example.com", "Owner")


def changes(db, field: str, source: str = "edit") -> list:
    return list(db.scalars(select(Revision).where(Revision.table == "characters", Revision.field == field, Revision.source == source).order_by(Revision.id)))


def test_played_by_put_back_after_the_name_keeps_it(db):
    """The name put back first and Played by second: the name just put back was cleared (issue 498)."""
    import_bundle(db, BUNDLE)
    import_bundle(db, played("owner@example.com", "Jo"))
    ch = db.scalar(select(Character))
    db.flush()
    characters.played_by(ch, db.scalar(select(User).where(User.email == "dm@example.com")))
    db.flush()
    ch.player_name = "Kit"
    db.flush()
    history.restore(db, next(r for r in changes(db, "player_name") if r.old == "Jo"))
    history.restore(db, changes(db, "owner_id")[-1])
    assert (ch.owner.email, ch.player) == ("owner@example.com", "Jo")


def test_played_by_put_back_to_who_plays_it_already_changes_nothing(db):
    """Given back by hand, with a name written since, then put back from Version history too: the name went (issue 498)."""
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    first = ch.owner
    for who in (db.scalar(select(User).where(User.email == "dm@example.com")), first):
        characters.played_by(ch, who)
        db.flush()
    ch.player_name = "Jo"
    db.flush()
    history.restore(db, changes(db, "owner_id")[0])
    assert (ch.owner_id, ch.player) == (first.id, "Jo")


@pytest.mark.parametrize("had, left", [("Jo", "Joe"), ("", "")], ids=["a name before the account", "no name before it"])
def test_an_account_taken_away_again_leaves_a_corrected_name_but_not_the_accounts(db, had, left):
    """The name of a player with no account, corrected once they had one, stays theirs without it (issue 498); one first
    written for the account goes with it (issue 461)."""
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    characters.played_by(ch, None)
    ch.player_name = had
    db.flush()
    characters.played_by(ch, db.scalar(select(User).where(User.email == "dm@example.com")))
    db.flush()
    ch.player_name = "Joe"
    db.flush()
    history.restore(db, changes(db, "owner_id")[-1])
    assert (ch.owner_id, ch.player_name) == (None, left)


def test_played_by_put_back_clears_the_next_players_name_though_it_was_itself_put_back(db):
    """Kit was put back for the next player, not for the one who's back now (the independent review of #685)."""
    import_bundle(db, BUNDLE)
    import_bundle(db, played("owner@example.com", "Jo"))
    ch = db.scalar(select(Character))
    characters.played_by(ch, db.scalar(select(User).where(User.email == "dm@example.com")))
    for name in ("Kit", "Kat"):
        db.flush()
        ch.player_name = name
    db.flush()
    history.restore(db, next(r for r in changes(db, "player_name") if r.old == "Kit"))
    history.restore(db, changes(db, "owner_id")[-1])
    assert (ch.owner.email, ch.player_name) == ("owner@example.com", "")


def test_played_by_put_back_past_a_second_player_drops_their_name(db):
    """A character with a written name is given an account, then an import gives it to someone else with another name: put
    back to nobody, the second player's name isn't a correction of the first (issue 508)."""
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    characters.played_by(ch, None)
    ch.player_name = "Jo"
    db.flush()
    characters.played_by(ch, db.scalar(select(User).where(User.email == "owner@example.com")))
    db.flush()
    import_bundle(db, played("dm@example.com", "Kit"))
    db.flush()
    assert (ch.owner.email, ch.player_name) == ("dm@example.com", "Kit")
    history.restore(db, changes(db, "owner_id")[-1])
    assert (ch.owner_id, ch.player_name) == (None, "")


def test_played_by_put_back_twice_keeps_a_corrected_name(db):
    """A name corrected while an account had the character, the account taken away in Version history, given back by hand and
    taken away again: the correction, saved just before the first time, isn't a next player's (the code review of #687)."""
    import_bundle(db, BUNDLE)
    ch, account = db.scalar(select(Character)), db.scalar(select(User).where(User.email == "dm@example.com"))
    characters.played_by(ch, None)
    ch.player_name = "Jo"
    db.flush()
    characters.played_by(ch, account)
    db.flush()
    ch.player_name = "Joe"
    db.flush()
    given = changes(db, "owner_id")[-1]
    changes(db, "player_name")[-1].created_at -= timedelta(minutes=5)  # (the tests' saves all carry one time)
    history.restore(db, given)
    assert (ch.owner_id, ch.player_name) == (None, "Joe")
    characters.played_by(ch, account)
    db.flush()
    history.restore(db, given)
    assert (ch.owner_id, ch.player_name) == (None, "Joe")


def test_played_by_put_back_takes_back_the_name_that_came_with_the_next_player(db):
    """One import changes the player and the written name together: Played by put back alone left the next player's name
    (issue 508)."""
    import_bundle(db, BUNDLE)
    import_bundle(db, played("owner@example.com", "Jo"))
    ch = db.scalar(select(Character))
    import_bundle(db, played("dm@example.com", "Kit"))
    db.flush()
    assert (ch.owner.email, ch.player_name) == ("dm@example.com", "Kit")
    history.restore(db, changes(db, "owner_id", "import")[-1])
    assert (ch.owner.email, ch.player_name) == ("owner@example.com", "Jo")


def test_played_by_put_back_takes_back_the_next_players_name_though_it_was_corrected(db):
    """The name that came with the next player was corrected while they had the character: with Played by put back to
    nobody, it read as a correction of the earlier name and stayed (issue 511)."""
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    characters.played_by(ch, None)
    ch.player_name = "Jo"
    db.flush()
    import_bundle(db, played("dm@example.com", "Kit"))
    db.flush()
    ch.player_name = "Kitt"
    db.flush()
    history.restore(db, changes(db, "owner_id", "import")[-1])
    assert (ch.owner_id, ch.player_name) == (None, "Jo")


def test_an_older_played_by_put_back_keeps_a_name_corrected_since(db):
    """Given to an account, put back, given to it again and the name corrected: the older of the two put back cleared the
    correction, as if someone else had played it in between (issue 511)."""
    import_bundle(db, BUNDLE)
    ch, account = db.scalar(select(Character)), db.scalar(select(User).where(User.email == "dm@example.com"))
    characters.played_by(ch, None)
    ch.player_name = "Jo"
    db.flush()
    characters.played_by(ch, account)
    db.flush()
    given = changes(db, "owner_id")[-1]
    history.restore(db, given)
    characters.played_by(ch, account)
    db.flush()
    ch.player_name = "Joe"
    db.flush()
    history.restore(db, given)
    assert (ch.owner_id, ch.player_name) == (None, "Joe")


def saved(db) -> None:
    """Each save at its own time, as in production (a test's saves all carry one)."""
    db.flush()
    for r in db.scalars(select(Revision)):
        r.created_at -= timedelta(minutes=5)
    db.flush()


def test_an_older_played_by_put_back_drops_a_name_that_came_with_the_account(db):
    """Given to an account, put back, then an import gives it to the same account with a name: the older entry put back kept
    that name on a character nobody plays (the independent review of issue 511's fix)."""
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    characters.played_by(ch, None)
    ch.player_name = "Jo"
    saved(db)
    characters.played_by(ch, db.scalar(select(User).where(User.email == "dm@example.com")))
    saved(db)
    given = changes(db, "owner_id")[-1]
    history.restore(db, given)
    saved(db)
    import_bundle(db, played("dm@example.com", "Kit"))
    saved(db)
    history.restore(db, given)
    assert (ch.owner_id, ch.player_name) == (None, "")


def test_two_players_put_back_newest_first_leave_neithers_name(db):
    """Two imports each give the character to someone with their name: put back one after the other, the first one's name
    stayed on a character nobody plays (the same review)."""
    import_bundle(db, BUNDLE)
    ch = db.scalar(select(Character))
    characters.played_by(ch, None)
    saved(db)
    for who, name in (("dm@example.com", "Kit"), ("owner@example.com", "Kat")):
        import_bundle(db, played(who, name))
        saved(db)
    first, second = changes(db, "owner_id", "import")[-2:]
    history.restore(db, second)
    saved(db)
    assert (ch.owner.email, ch.player_name) == ("dm@example.com", "Kit")
    history.restore(db, first)
    assert (ch.owner_id, ch.player_name) == (None, "")
