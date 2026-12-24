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
    assert waits({"email": "player@example.com", "name": "Pat Doe"}) == []  # (two could be meant)
    # both Sams listed as "Sam", each playing a character: Ask… shows one Sam, so nobody can tell which (review of the fix)
    jo = db.scalar(select(Character).where(Character.player_name == "Jo"))
    jo.player_name, jo.owner_id = "Sam", db.scalar(select(User.id).where(User.email == "smith@example.com"))
    db.flush()
    assert waits(smith) == waits(jones) == []
    review.ask_question(db, s, QUESTIONS[0], "Sam Smith", "", "Brett")
    db.flush()
    assert waits(smith) == [QUESTIONS[0]] and waits(jones) == []  # (a full name settles it)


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
