import pytest
from sqlalchemy import select

from app import review
from app.extraction import store_result
from app.importer import import_bundle
from app.models import Character, Correction, ExtractionRun, GameSession
from tests.test_entities import HX, admin, login, player

BUNDLE = {
    "campaign": {"slug": "main", "name": "Main", "dm_name": "Robin"},
    "members": [
        {"email": "player@example.com", "name": "Pat Doe", "role": "player"},
        {"email": "dm@example.com", "name": "Robin Smith", "role": "dm"},
    ],
    "entities": [
        {"kind": "pc", "name": "Thessa", "character": {"owner_email": "player@example.com", "player_name": "Jo"}},
        {"kind": "pc", "name": "Grumm", "character": {"player_name": "Sam"}},
    ],
    "sessions": [{"number": 7, "played_on": "2026-03-01"}],
}
QUESTIONS = ["Who paid the ferryman?", "Was the idol cursed?"]


def drafted(db):
    import_bundle(db, BUNDLE)
    s = db.scalar(select(GameSession))
    run = ExtractionRun(session_id=s.id, source="notes", status="done")
    db.add(run)
    db.flush()
    store_result(db, s, run, {"title": "", "recap": "R.", "events": [], "entities": [], "glossary": [], "to_check": QUESTIONS})
    db.flush()
    return s


def test_ask_options_and_names(db):
    drafted(db)
    s = db.scalar(select(GameSession))
    assert review.ask_options(db, s.campaign_id) == [("Robin", "Dungeon Master"), ("Sam", "plays Grumm"), ("Jo", "plays Thessa")]
    names = review.names_for(db, {"email": "player@example.com", "name": "Pat Doe"}, s.campaign_id)
    assert names == ({"player@example.com", "pat doe"}, {"jo"}, {"pat"}, "")
    assert "robin" in review.names_for(db, {"email": "dm@example.com", "name": "Robin Smith"}, s.campaign_id).listed


def test_a_first_name_someone_else_could_answer_to_reaches_nobody(db):
    """Issue 316: a question asked of "Sam", the player askdnd has only as Sam, reached anyone whose name starts with it."""
    from app.models import CampaignMember, Role, User

    s = drafted(db)
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    db.flush()

    def joins(email, name):
        u = User(email=email, name=name)
        db.add(u)
        db.flush()
        db.add(CampaignMember(campaign_id=s.campaign_id, user_id=u.id, role=Role.PLAYER))
        db.flush()
        return {"email": email, "name": name}

    def waits(who):
        return [c.before for c in review.questions_for(db, who)]

    jones = joins("jones@example.com", "Sam Jones")
    assert waits(jones) == []  # (Grumm's player is Sam, with no account yet)
    db.scalar(select(Character).where(Character.player_name == "Sam")).owner_id = db.scalar(select(User.id).where(User.email == "jones@example.com"))
    db.flush()
    assert waits(jones) == [QUESTIONS[0]]  # (Grumm is theirs now)
    assert waits({"email": "smith@example.com", "name": "Sam Smith"}) == []  # (signed in, but not at this table)
    smith = joins("smith@example.com", "Sam Smith")
    assert waits(smith) == [] and waits(jones) == [QUESTIONS[0]]
    review.ask_question(db, s, QUESTIONS[1], "Pat", "", "Brett")
    db.flush()
    assert waits({"email": "player@example.com", "name": "Pat Doe"}) == [QUESTIONS[1]]  # (the only Pat here)
    joins("lee@example.com", "Pat Lee")
    assert waits({"email": "player@example.com", "name": "Pat Doe"}) == [QUESTIONS[1]]  # (asked while they were the only Pat)
    review.ask_question(db, s, QUESTIONS[1], "Pat", "", "Brett")
    db.flush()
    assert waits({"email": "player@example.com", "name": "Pat Doe"}) == []  # (asked now, two could be meant)
    # both Sams listed as "Sam", each playing a character: Ask… shows one Sam, so nobody can tell which (review of the fix)
    jo = db.scalar(select(Character).where(Character.player_name == "Jo"))
    jo.player_name, jo.owner_id = "Sam", db.scalar(select(User.id).where(User.email == "smith@example.com"))
    db.flush()
    assert waits(smith) == [] and waits(jones) == [QUESTIONS[0]]  # (asked of Grumm's player, before there were two)
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    db.flush()
    assert waits(smith) == waits(jones) == []
    review.ask_question(db, s, QUESTIONS[0], "Sam Smith", "", "Brett")
    db.flush()
    assert waits(smith) == [QUESTIONS[0]] and waits(jones) == []  # (a full name settles it)


def _joins(db, s, email, name):
    from app.models import CampaignMember, Role, User

    u = User(email=email, name=name)
    db.add(u)
    db.flush()
    db.add(CampaignMember(campaign_id=s.campaign_id, user_id=u.id, role=Role.PLAYER))
    db.commit()
    return u


def _waits(db, u):
    return [c.before for c in review.questions_for(db, {"email": u.email, "name": u.name})]


def _plays(admin, ch, u):
    admin.post(f"/manage/table/characters/{ch.id}", data={"user_id": str(u.id) if u else ""})


def test_a_question_stays_with_its_person_when_their_character_changes_hands(admin, db):
    """A standing rule (who sees what; issue 450): Grumm goes from Sam to Lee on the Table page. A question asked of Sam,
    which may quote the session, never reaches Lee, and Sam still gets it."""
    s = drafted(db)
    grumm = db.scalar(select(Character).where(Character.player_name == "Sam"))
    sam, lee = _joins(db, s, "sam@example.com", "Sam Jones"), _joins(db, s, "lee@example.com", "Lee Park")
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    db.commit()
    _plays(admin, grumm, sam)
    assert grumm.player_name == "Sam" and (_waits(db, sam), _waits(db, lee)) == ([QUESTIONS[0]], [])
    _plays(admin, grumm, lee)
    assert grumm.player == "Lee Park" and (_waits(db, sam), _waits(db, lee)) == ([QUESTIONS[0]], [])
    assert ("Lee Park", "plays Grumm") in review.ask_options(db, s.campaign_id)
    _plays(admin, grumm, None)
    assert grumm.player == "" and _waits(db, sam) == [QUESTIONS[0]]


@pytest.mark.parametrize("leaves", [True, False], ids=["leaves", "hands-over"])
def test_a_question_never_moves_to_another_person_the_name_now_fits(admin, db, leaves):
    """The review of issue 450's fix: Sam Jones, listed as Sam, leaves the table or hands Grumm over, and the question
    waiting on him went to Sam Smith."""
    s = drafted(db)
    grumm = db.scalar(select(Character).where(Character.player_name == "Sam"))
    jones, smith, lee = (_joins(db, s, e, n) for e, n in (("jones@example.com", "Sam Jones"), ("smith@example.com", "Sam Smith"), ("lee@example.com", "Lee Park")))
    _plays(admin, grumm, jones)
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    db.commit()
    assert (_waits(db, jones), _waits(db, smith)) == ([QUESTIONS[0]], [])
    if leaves:
        admin.post("/manage/table/people", data={"email": jones.email, "role": ""})
    else:
        _plays(admin, grumm, lee)
    assert (_waits(db, jones), _waits(db, smith), _waits(db, lee)) == ([] if leaves else [QUESTIONS[0]], [], [])


def test_a_nickname_stays_when_its_player_gets_an_account(admin, db):
    """The same review: Grumm's player, written as Mikey, gets an account that has only an email yet. The name stays
    theirs until someone else takes over, and a question asked of them stays theirs after; no page shows an email."""
    s = drafted(db)
    grumm = db.scalar(select(Character).where(Character.player_name == "Sam"))
    grumm.player_name = "Mikey"
    michael, lee = _joins(db, s, "michael@example.com", "michael@example.com"), _joins(db, s, "lee@example.com", "lee@example.com")
    review.ask_question(db, s, QUESTIONS[0], "Mikey", "", "Brett")
    db.commit()
    _plays(admin, grumm, michael)
    assert grumm.player == "Mikey" and _waits(db, michael) == []  # (Mikey, or someone who took over? a reviewer answers)
    assert ("Mikey", "plays Grumm") in review.ask_options(db, s.campaign_id)
    review.ask_question(db, s, QUESTIONS[0], "Mikey", "", "Brett")  # (asked now, it's plain who)
    db.commit()
    assert _waits(db, michael) == [QUESTIONS[0]]
    _plays(admin, grumm, lee)
    assert grumm.player == "" and (_waits(db, michael), _waits(db, lee)) == ([QUESTIONS[0]], [])
    lee.name = "Lee Park"  # (their first sign-in brings their name)
    db.commit()
    assert grumm.player == "Lee Park"


def test_a_name_left_from_an_earlier_player_reaches_neither(db):
    """A character that changed hands before issue 450's fix: whose name it is can't be told, so a reviewer answers, and a
    full name still gets through, to someone at this table only."""
    from app.models import User

    s = drafted(db)
    grumm = db.scalar(select(Character).where(Character.player_name == "Sam"))
    sam, lee = _joins(db, s, "sam@example.com", "Sam Jones"), _joins(db, s, "lee@example.com", "Lee Park")
    grumm.owner_id = lee.id
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    db.commit()
    assert _waits(db, sam) == _waits(db, lee) == []
    review.ask_question(db, s, QUESTIONS[1], "Sam Jones", "", "Brett")
    db.commit()
    assert _waits(db, sam) == [QUESTIONS[1]] and _waits(db, User(email="other@example.com", name="Sam Jones")) == []


def test_a_question_two_people_fit_never_settles_on_the_one_who_stays(admin, db):
    """The second review: asked of "Sam" with two Sams listed so, it reached neither, then Sam Smith once Sam Jones left."""
    s = drafted(db)
    grumm, thessa = (db.scalar(select(Character).where(Character.player_name == n)) for n in ("Sam", "Jo"))
    jones, smith = _joins(db, s, "jones@example.com", "Sam Jones"), _joins(db, s, "smith@example.com", "Sam Smith")
    _plays(admin, grumm, jones)
    _plays(admin, thessa, smith)
    thessa.player_name = "Sam"
    db.commit()
    assert {n for n, _ in review.ask_options(db, s.campaign_id)} == {"Robin", "Sam Jones", "Sam Smith"}  # (offered in full)
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    db.commit()
    assert _waits(db, jones) == _waits(db, smith) == []
    admin.post("/manage/table/people", data={"email": jones.email, "role": ""})
    assert _waits(db, smith) == []


def test_a_question_for_a_player_with_no_account_waits_for_them_alone(admin, db):
    """The second review: Grumm's player is Sam, with no account, and Lee is given Grumm: Sam's question isn't Lee's.
    Nor another Sam's who joins; it's Sam's own once they're the one who plays Grumm."""
    s = drafted(db)
    grumm = db.scalar(select(Character).where(Character.player_name == "Sam"))
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    db.commit()
    lee, other, sam = (_joins(db, s, e, n) for e, n in (("lee@example.com", "Lee Park"), ("other@example.com", "Sam Smith"), ("sam@example.com", "Sam Jones")))
    _plays(admin, grumm, lee)
    assert _waits(db, lee) == _waits(db, other) == _waits(db, sam) == []
    _plays(admin, grumm, sam)
    assert _waits(db, sam) == [QUESTIONS[0]] and _waits(db, other) == []


def test_a_question_asked_before_the_person_was_kept_is_settled_before_names_change(admin, db):
    """One waiting since before issue 450's fix has only its name: it's read as it was, and settled as the table changes."""
    s = drafted(db)
    grumm = db.scalar(select(Character).where(Character.player_name == "Sam"))
    sam, lee = _joins(db, s, "sam@example.com", "Sam Jones"), _joins(db, s, "lee@example.com", "Lee Park")
    _plays(admin, grumm, sam)
    review.ask_question(db, s, QUESTIONS[0], "Sam", "", "Brett")
    row = db.scalar(select(Correction).where(Correction.kind == "ask"))
    row.asked_key = None
    db.commit()
    assert _waits(db, sam) == [QUESTIONS[0]]
    _plays(admin, grumm, lee)
    assert row.asked_key == str(sam.id) and (_waits(db, sam), _waits(db, lee)) == ([QUESTIONS[0]], [])


def test_the_dms_question_stays_the_dms_when_their_name_changes(admin, db):
    """The second review: the DM's listed name changed in Settings to a player's first name."""
    from app.models import CampaignMember, Role, User

    s = drafted(db)
    dm = db.scalar(select(User).join(CampaignMember, CampaignMember.user_id == User.id).where(CampaignMember.role == Role.DM))
    if dm is None:
        dm = User(email="dm2@example.com", name="Alex Doe")
        db.add(dm)
        db.flush()
        db.add(CampaignMember(campaign_id=s.campaign_id, user_id=dm.id, role=Role.DM))
    lee = _joins(db, s, "lee@example.com", "Robin Lee")
    review.ask_question(db, s, QUESTIONS[0], "Robin", "", "Brett")
    db.commit()
    assert (_waits(db, dm), _waits(db, lee)) == ([QUESTIONS[0]], [])
    admin.post("/manage/settings", data={"name": "Main", "dm_name": "Alex", "ddb_campaign_id": ""})
    assert (_waits(db, dm), _waits(db, lee)) == ([QUESTIONS[0]], [])


def test_who_plays_a_character_is_kept_in_version_history(admin, db):
    """The second review: a change of player left nothing in Version history."""
    from app.models import Revision

    s = drafted(db)
    grumm = db.scalar(select(Character).where(Character.player_name == "Sam"))
    sam = _joins(db, s, "sam@example.com", "Sam Jones")
    _plays(admin, grumm, sam)
    _plays(admin, grumm, None)
    kept = [r for r in db.scalars(select(Revision)) if "owner_id" in str(r.__dict__)]
    assert len(kept) >= 2


def test_a_question_for_a_dm_who_never_signed_in_reaches_no_player_sharing_the_name(db):
    """The review of issue 316: the DM, whom askdnd may have only a name for, counts as someone the name could mean."""
    from app.models import CampaignMember, Role, User

    s = drafted(db)
    review.ask_question(db, s, QUESTIONS[0], "Robin", "", "Brett")
    lee = User(email="lee@example.com", name="Robin Lee")
    db.add(lee)
    db.flush()
    db.add(CampaignMember(campaign_id=s.campaign_id, user_id=lee.id, role=Role.PLAYER))
    first_dm = db.scalar(select(User).join(CampaignMember, CampaignMember.user_id == User.id).where(CampaignMember.role == Role.DM))
    second = User(email="second@example.com", name="Morgan Hill")
    db.add(second)
    db.flush()
    db.add(CampaignMember(campaign_id=s.campaign_id, user_id=second.id, role=Role.DM))
    db.flush()
    for dm in (first_dm, second):  # (both are the DM: neither hides it from the other)
        assert dm is None or review.questions_for(db, {"email": dm.email, "name": dm.name})
    for m in db.scalars(select(CampaignMember).where(CampaignMember.role == Role.DM)):
        db.delete(m)
    db.flush()
    assert review.questions_for(db, {"email": "lee@example.com", "name": "Robin Lee"}) == []


def test_many_questions_read_the_tables_names_once(db):
    from sqlalchemy import event

    s = drafted(db)
    who = {"email": "player@example.com", "name": "Pat Doe"}

    def reads(n):
        for i in range(n):
            review.ask_question(db, s, f"Question {n}.{i}?", "Pat", "", "Brett")
        db.flush()
        seen = []
        event.listen(db.get_bind(), "after_cursor_execute", count := lambda *a: seen.append(a[2]))
        try:
            review.questions_for(db, who)
        finally:
            event.remove(db.get_bind(), "after_cursor_execute", count)
        return len(seen)

    reads(1)  # (warm)
    assert reads(20) <= reads(1)


def test_ask_moves_question_to_waiting_and_publishing_still_works(admin, db):
    s = drafted(db)
    r = admin.post(f"/manage/sessions/{s.id}/questions/ask", data={"q": QUESTIONS[0], "person": " Jo ", "note": "You were there"}, headers=HX)
    assert "Waiting on Jo" in r.text and "You were there" in r.text and "1 waiting" in r.text
    ctx = review.review_context(db, s, drafting=False)
    assert ctx["open_questions"] == [QUESTIONS[1]] and ctx["done_questions"] == []
    assert [(p, [c.before for c in cs]) for p, cs in ctx["waiting"]] == [("Jo", [QUESTIONS[0]])]
    row = db.scalar(select(Correction).where(Correction.kind == "ask"))
    assert row.asked_by == "Brett" and row.asked_of == "Jo"
    assert "Choose who to ask" in admin.post(f"/manage/sessions/{s.id}/questions/ask", data={"q": QUESTIONS[1], "person": ""}, headers=HX).headers["HX-Trigger"]
    admin.post(f"/manage/sessions/{s.id}/publish", headers=HX)
    assert "R." in admin.get("/").text


def test_askee_answers_from_previously_on(monkeypatch, db):
    s = drafted(db)
    review.ask_question(db, s, QUESTIONS[0], "Jo", "You were there", "Brett")
    review.ask_question(db, s, QUESTIONS[1], "Sam", "", "Brett")
    db.commit()  # so the request's commit/rollback doesn't discard the setup
    pat = login(monkeypatch, db, "player@example.com", "Pat Doe")
    home = pat.get("/").text
    assert "Questions for you" in home and QUESTIONS[0] in home and "You were there" in home
    assert QUESTIONS[1] not in home  # asked of Sam, not Pat
    row = db.scalar(select(Correction).where(Correction.before == QUESTIONS[0]))
    other = db.scalar(select(Correction).where(Correction.before == QUESTIONS[1]))
    assert pat.post(f"/questions/{other.id}/answer", data={"answer": "Not mine"}, follow_redirects=False).status_code == 303
    db.refresh(other)
    assert other.kind == "ask"  # can't answer someone else's
    pat.post(f"/questions/{row.id}/answer", data={"answer": "Grumm paid him.", "remember": "1"})
    db.refresh(row)
    assert (row.kind, row.after, row.standing_instruction, row.answered_by) == ("answer", "Grumm paid him.", True, "Pat Doe")
    assert "Questions for you" not in pat.get("/").text
    assert review.unused_answer_count(db, s) == 1  # the redraft prompt counts it like a reviewer's answer


def test_reviewer_records_answer_on_behalf(admin, db):
    s = drafted(db)
    review.ask_question(db, s, QUESTIONS[0], "Robin", "", "Brett")
    db.flush()
    r = admin.post(f"/manage/sessions/{s.id}/questions/answer", data={"q": QUESTIONS[0], "answer": "Grumm did.", "on_behalf_of": "Robin"}, headers=HX)
    assert "Answered by Robin" in r.text
    row = db.scalar(select(Correction).where(Correction.before == QUESTIONS[0]))
    assert row.kind == "answer" and row.answered_by == "Robin" and row.asked_of == "Robin"
    admin.post(f"/manage/sessions/{s.id}/questions/reopen", data={"q": QUESTIONS[0]}, headers=HX)
    assert QUESTIONS[0] in review.review_context(db, s, drafting=False)["open_questions"]
