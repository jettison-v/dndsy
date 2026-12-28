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


def _joins(db, s, email, name, role="player"):
    from app.models import CampaignMember, Role, User

    u = User(email=email, name=name)
    db.add(u)
    db.flush()
    db.add(CampaignMember(campaign_id=s.campaign_id, user_id=u.id, role=Role(role)))
    db.commit()
    return u


def _account(db, email):
    from app.models import User

    return db.scalar(select(User).where(User.email == email))


def _asks(db, s, person, question=QUESTIONS[0]):
    row = review.ask_question(db, s, question, person, "", "Brett")
    db.commit()
    return row


def _waits(db, *people):
    """How many questions wait on each of them."""
    return [len(review.questions_for(db, {"email": u.email, "name": u.name})) for u in people]


def _plays(admin, ch, u):
    admin.post(f"/manage/table/characters/{ch.id}", data={"user_id": str(u.id) if u else ""})


def _grumm(db):
    return db.scalar(select(Character).where(Character.name == "Grumm"))


def test_ask_options_name_each_person_at_the_table(db):
    s = drafted(db)
    assert review.ask_options(db, s.campaign_id) == [
        ("Robin Smith", "Dungeon Master"), ("Pat Doe", "plays Thessa"), ("Sam", "plays Grumm, no account yet")]


def test_a_name_two_people_could_answer_to_reaches_nobody(db):
    """A standing rule (who sees what; issue 316): a question may quote the session. "Sam" could be Grumm's player, whom
    askdnd has only as Sam, or Sam Jones: it reaches neither, and Ask… tells them apart."""
    s = drafted(db)
    jones = _joins(db, s, "jones@example.com", "Sam Jones")
    assert _asks(db, s, "Sam").asked_user_id is None and _waits(db, jones) == [0]
    assert ("Sam (plays Grumm)", "plays Grumm, no account yet") in review.ask_options(db, s.campaign_id)
    assert _asks(db, s, "sam  jones").asked_of == "Sam Jones" and _waits(db, jones) == [1]
    pat = _account(db, "player@example.com")
    _asks(db, s, "Pat", QUESTIONS[1])
    assert _waits(db, pat) == [1]  # (the only Pat here)
    lee = _joins(db, s, "lee@example.com", "Pat Lee")
    assert _waits(db, pat, lee) == [1, 0]  # (still theirs)
    _asks(db, s, "Pat", QUESTIONS[1])
    assert _waits(db, pat, lee) == [0, 0]  # (asked now, two could be meant)
    _asks(db, s, "LEE@example.com", QUESTIONS[1])
    assert _waits(db, pat, lee) == [0, 1]


def test_a_name_the_table_calls_someone_never_means_another(admin, db):
    """The fourth review: Thessa's page says Jo plays it (Pat Doe's account), the DM is listed as Robin (Alex Kay), and a
    Jo Smith and a Robin Lee sit at the table: typed, either name could mean two people."""
    s = drafted(db)
    pat, dm = _account(db, "player@example.com"), _account(db, "dm@example.com")
    dm.name = "Alex Kay"
    smith, lee = _joins(db, s, "smith@example.com", "Jo Smith"), _joins(db, s, "lee@example.com", "Robin Lee")
    for name in ("Jo", "Robin"):
        assert _asks(db, s, name).asked_user_id is None
    assert _waits(db, pat, dm, smith, lee) == [0, 0, 0, 0]
    for u in (pat, dm, smith, lee):
        assert _asks(db, s, u.name).asked_user_id == u.id


def test_two_people_nothing_tells_apart_are_reached_only_by_email(admin, db):
    """Two DMs with one name, and two players with no name whose characters have none either: a pick reaches neither."""
    s = drafted(db)
    _joins(db, s, "robin2@example.com", "Robin Smith", role="dm")
    for n in (1, 2):
        admin.post("/manage/table/add", data={"email": f"new{n}@example.com", "role": "player"})
    people = review.at_table(db, s.campaign_id)
    assert not any("@" in p.label for p in people)
    alike = {p.label for p in people if [o.label for o in people].count(p.label) > 1}
    assert len(alike) == 2
    for p in people:
        assert review.who_is(db, s.campaign_id, p.label)[1] == (None if p.label in alike else p.user_id)
        assert p.user_id is None or review.who_is(db, s.campaign_id, p.email)[1] == p.user_id


def test_two_people_with_one_name_are_told_apart_by_what_they_play(admin, db):
    s = drafted(db)
    first, second = _joins(db, s, "one@example.com", "Sam Jones"), _joins(db, s, "two@example.com", "Sam Jones")
    _plays(admin, _grumm(db), second)
    assert _asks(db, s, "Sam Jones").asked_user_id is None
    assert _asks(db, s, "Sam Jones (plays Grumm)").asked_user_id == second.id and _waits(db, first, second) == [0, 1]


@pytest.mark.parametrize("then", ["hands-over", "swaps-back", "renamed", "leaves", "leaves-and-returns"])
def test_a_question_only_ever_waits_on_the_person_it_was_asked_of(admin, db, then):
    """A standing rule (who sees what; issue 450): whatever happens to names, characters and seats after it's asked."""
    s = drafted(db)
    jones, smith, lee = (_joins(db, s, e, n) for e, n in (("jones@example.com", "Sam Jones"), ("smith@example.com", "Sam Smith"), ("lee@example.com", "Lee Park")))
    _plays(admin, _grumm(db), jones)
    _asks(db, s, "Sam Jones")
    assert _waits(db, jones, smith, lee) == [1, 0, 0]
    if then in ("hands-over", "swaps-back"):
        _plays(admin, _grumm(db), lee)
    if then == "swaps-back":
        _plays(admin, _grumm(db), jones)
    if then == "renamed":
        jones.name, smith.name = "Samuel J", "Sam Jones"
        db.commit()
    if then.startswith("leaves"):
        admin.post("/manage/table/people", data={"email": jones.email, "role": ""})
    if then == "leaves-and-returns":
        admin.post("/manage/table/people", data={"email": jones.email, "role": "player"})
    assert _waits(db, jones, smith, lee) == [0 if then == "leaves" else 1, 0, 0]
    db.expire_all()  # (the page's own request reads them afresh)
    assert ("data-unseen" in admin.get(f"/c/main/manage/sessions/{s.id}").text) == (then == "leaves")  # (the page says when nobody sees it)


def test_a_question_for_someone_with_no_account_never_reaches_who_comes_after(admin, db):
    """Grumm's player is Sam, with no account: whoever is given Grumm may be anyone, another Sam too, so a reviewer
    records the answer, and the page says so; asked again once Sam has an account, it's theirs."""
    s = drafted(db)
    _asks(db, s, "Sam")
    db.expire_all()  # (the page's own request reads them afresh)
    assert "data-unseen" in admin.get(f"/c/main/manage/sessions/{s.id}").text
    sam = _joins(db, s, "sam@example.com", "Sam Jones")
    _plays(admin, _grumm(db), sam)
    assert _waits(db, sam) == [0]
    _asks(db, s, "Sam")
    assert _waits(db, sam) == [1] and "data-unseen" not in admin.get(f"/c/main/manage/sessions/{s.id}").text


def test_the_dms_question_stays_with_the_dm_who_was_asked(admin, db):
    """The reviews of issue 450: the DM's listed name changed in Settings, or cleared, and someone else running it next."""
    from app.models import CampaignMember, Role

    s = drafted(db)
    robin, pat, lee = _account(db, "dm@example.com"), _account(db, "player@example.com"), _joins(db, s, "lee@example.com", "Robin Lee")
    _asks(db, s, "Robin Smith")
    for dm_name in ("Pat", ""):
        admin.post("/manage/settings", data={"name": "Main", "dm_name": dm_name, "ddb_campaign_id": ""})
        assert _waits(db, robin, pat, lee) == [1, 0, 0]
    for m in db.scalars(select(CampaignMember).where(CampaignMember.user_id.in_([robin.id, pat.id]))):
        m.role = Role.PLAYER if m.user_id == robin.id else Role.DM
    db.commit()
    assert _waits(db, robin, pat, lee) == [1, 0, 0]


def test_a_dm_with_no_account_is_offered_and_reaches_nobody(db):
    """The review of issue 316: the DM, whom askdnd may have only a name for, counts as someone the name could mean."""
    from app.models import CampaignMember, Role

    s = drafted(db)
    lee = _joins(db, s, "lee@example.com", "Robin Lee")
    for m in db.scalars(select(CampaignMember).where(CampaignMember.role == Role.DM)):
        db.delete(m)
    db.commit()
    assert ("Robin (Dungeon Master)", "Dungeon Master, no account yet") in review.ask_options(db, s.campaign_id)
    _asks(db, s, "Robin")
    assert _waits(db, lee) == [0]


def test_no_email_is_shown_where_a_name_belongs(admin, db):
    s = drafted(db)
    new = _joins(db, s, "new@example.com", "new@example.com")
    _plays(admin, _grumm(db), new)
    _plays(admin, _grumm(db), None)
    _plays(admin, _grumm(db), new)
    label = "No name yet (plays Grumm)"
    assert _grumm(db).player == "" and (label, "plays Grumm") in review.ask_options(db, s.campaign_id)
    assert _asks(db, s, new.email).asked_of == label and _waits(db, new) == [1]
    with pytest.raises(review.ReviewError):  # (nobody here has it: said at once, not saved)
        review.who_is(db, s.campaign_id, "ghost@example.com")
    row = _asks(db, s, new.email)
    row.asked_of = new.email  # (as one asked by email before was kept)
    db.commit()
    db.expire_all()  # (the page's own request reads them afresh)
    page = admin.get(f"/c/main/manage/sessions/{s.id}").text
    assert f"Waiting on {label}" in page and "data-unseen" not in page and 'name="on_behalf_of" value=""' in page


def test_the_tables_name_for_a_player_goes_when_someone_else_takes_over(admin, db):
    """Kept as they get an account, a nickname too; gone with a handover. Each change is in Version history."""
    from app.models import Revision

    s = drafted(db)
    michael, lee = _joins(db, s, "michael@example.com", "Michael Hill"), _joins(db, s, "lee@example.com", "Lee Park")
    grumm = _grumm(db)
    grumm.player_name = "Mikey"
    db.commit()
    _plays(admin, grumm, michael)
    assert grumm.player == "Mikey"
    _plays(admin, grumm, lee)
    assert grumm.player == "Lee Park"
    _plays(admin, grumm, None)
    assert grumm.player == ""
    kept = db.scalars(select(Revision).where(Revision.table == "characters", Revision.field == "owner_id").order_by(Revision.id))
    assert [(r.old, r.new) for r in kept][-3:] == [(None, michael.id), (michael.id, lee.id), (lee.id, None)]


def test_questions_waiting_before_the_account_was_kept_are_given_theirs_once(db):
    """The migration's own step: a name that means one account gets it; one that could mean two, or nobody, doesn't."""
    import importlib.util
    from pathlib import Path

    from sqlalchemy import text

    s = drafted(db)
    path = next(Path("migrations/versions").glob("*d9b4e7c2a610*"))
    spec = importlib.util.spec_from_file_location("asked_user", path)
    spec.loader.exec_module(step := importlib.util.module_from_spec(spec))
    _joins(db, s, "one@example.com", "Kim Ames")
    _joins(db, s, "two@example.com", "Kim  Bell")
    _joins(db, s, "sam@example.com", "Sam Jones")
    names = {"Pat": "player@example.com", "jo": None, "Robin": "dm@example.com", "Robin  smith": "dm@example.com",
             "Sam": None, "Sam Jones": "sam@example.com", "Kim": None, "Kim Bell": "two@example.com", "Nobody": None}
    for name in names:
        db.add(Correction(campaign_id=s.campaign_id, session_id=s.id, kind="ask", before=f"{name}?", asked_of=name))
    db.commit()
    db.execute(text(step.FILL))
    got = {c.asked_of: c.asked_user_id for c in db.scalars(select(Correction).where(Correction.kind == "ask").execution_options(populate_existing=True))}
    assert got == {name: _account(db, email).id if email else None for name, email in names.items()}
    # the DM leaves with a Robin Lee at the table, and a Jo Smith comes: neither is who Robin or Jo was
    from app.models import CampaignMember, Role

    for m in db.scalars(select(CampaignMember).where(CampaignMember.role == Role.DM)):
        db.delete(m)
    _joins(db, s, "lee@example.com", "Robin Lee")
    _joins(db, s, "smith@example.com", "Jo Smith")
    db.execute(text("UPDATE corrections SET asked_user_id = NULL"))
    db.execute(text(step.FILL))
    db.expire_all()
    assert not [c.asked_of for c in db.scalars(select(Correction)) if c.asked_user_id and c.asked_of in ("jo", "Robin", "Robin  smith")]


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
    r = admin.post(f"/manage/sessions/{s.id}/questions/ask", data={"q": QUESTIONS[0], "person": " pat ", "note": "You were there"}, headers=HX)
    assert "Waiting on Pat Doe" in r.text and "You were there" in r.text and "1 waiting" in r.text
    ctx = review.review_context(db, s, drafting=False)
    assert ctx["open_questions"] == [QUESTIONS[1]] and ctx["done_questions"] == []
    assert [(p, [c.before for c in cs]) for p, cs in ctx["waiting"]] == [("Pat Doe", [QUESTIONS[0]])]
    row = db.scalar(select(Correction).where(Correction.kind == "ask"))
    assert row.asked_by == "Brett" and row.asked_of == "Pat Doe"
    assert "Choose who to ask" in admin.post(f"/manage/sessions/{s.id}/questions/ask", data={"q": QUESTIONS[1], "person": ""}, headers=HX).headers["HX-Trigger"]
    admin.post(f"/manage/sessions/{s.id}/publish", headers=HX)
    assert "R." in admin.get("/").text


def test_askee_answers_from_previously_on(monkeypatch, db):
    s = drafted(db)
    review.ask_question(db, s, QUESTIONS[0], "Pat Doe", "You were there", "Brett")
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
    assert row.kind == "answer" and row.answered_by == "Robin" and row.asked_of == "Robin Smith"
    admin.post(f"/manage/sessions/{s.id}/questions/reopen", data={"q": QUESTIONS[0]}, headers=HX)
    assert QUESTIONS[0] in review.review_context(db, s, drafting=False)["open_questions"]
