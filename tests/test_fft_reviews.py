"""Workshop's reviews (Roadmap item 46, Brett's picks on docs/mockups/review-catalog/, version 6): the catalog of ten in
six buckets; each run asked, then Starting, Running, Waiting on you, and Done with the same few numbers, Stopped or
Skipped; one at a time and never while Deploys is Paused; a scheduled one asked once for its latest slot within 7 days;
Run… asks only what that review needs."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import config
from app.db import get_db
from app.fft import reviews, rules, views
from app.fft.models import FftEvent, FftReviewRun
from app.main import app

CLAUDE = "c" * 40
RESULT = {"summary": "Wild Shape checked against the books and Cole's sheet.", "covered": "A laptop", "missed": "A phone",
          "findings": [{"what": "Temporary Hit Points not shown", "became": "Issue 94", "ref": "i94"}],
          "numbers": {"found": 6, "fixed": 2, "picks": 1, "open": 4}}
DIG = {"feature": "hp", "issues": [92], "words": "Cole can't pick Elemental forms", "against": ["books", "sheet"],
       "characters": ["Cole"], "device": "phone", "depth": "deep"}


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_KEY", CLAUDE)
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


H = {"X-Fft-Key": CLAUDE}


def test_the_catalog_is_twelve_reviews_in_six_buckets_as_picked():  # (ten picked Nov 25, Go over the day Nov 27, Tidy up Nov 30)
    cat = reviews.catalog()
    assert [b["key"] for b in cat["buckets"]] == ["experience", "correctness", "code", "trust", "running", "how"]
    assert len(cat["reviews"]) == 12
    assert len(set(reviews.keys())) == 12
    for r in cat["reviews"]:
        assert r["bucket"] in {b["key"] for b in cat["buckets"]}
        assert r["cadence"] in reviews.CADENCES
        assert r["launch"] in ("now", "polish", "dig")
        assert r["title"] and r["gets"] and r["does"] and r["limit"] > 0
    picked = {r["key"]: r["cadence"] for r in cat["reviews"]}
    assert picked["dig_feature"] == picked["polish_area"] == "on_demand"
    assert picked["the_week"] == "weekly"
    assert picked["rethink_build"] == picked["who_sees"] == "phase"


def test_slots_weekly_on_monday_morning_and_monthly_on_the_first():
    t = datetime(2026, 11, 25, 20, 0, tzinfo=UTC)  # (a Wednesday, noon at the table)
    wk = reviews.slot_before("weekly", t)
    assert (wk.weekday(), wk.hour, wk.day) == (0, 6, 23)
    assert reviews.slot_after("weekly", t).day == 30
    mo = reviews.slot_before("monthly", t)
    assert (mo.day, mo.hour, mo.month) == (1, 4, 11)
    assert (reviews.slot_after("monthly", t).day, reviews.slot_after("monthly", t).month) == (1, 12)
    early = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)  # (the 1st at 2:00 at the table: before its slot)
    assert reviews.slot_before("monthly", early).month == 11
    assert reviews.slot_before("phase", t) is None and reviews.slot_after("on_demand", t) is None


def test_a_scheduled_review_is_asked_once_for_its_latest_slot_within_seven_days(db):
    now = rules.now()
    rules.set_review(db, "claude", "the_week", scheduled=True).scheduled_at = now - timedelta(days=30)  # (on well before its slot)
    assert reviews.due(db, now) == ["the_week"]
    rules.ask_review(db, "claude", "the_week", how="scheduled")
    assert reviews.due(db, now) == []  # (asked: not again for the same slot)
    rules.set_review(db, "claude", "every_number", scheduled=True)
    late = reviews.slot_before("monthly", now) + reviews.CATCH_UP + timedelta(hours=1)
    assert "every_number" not in reviews.due(db, late)  # (a slot older than a week is skipped)


def test_only_a_review_with_slots_has_a_schedule(db):
    with pytest.raises(rules.RuleError):
        rules.set_review(db, "claude", "dig_feature", scheduled=True)
    with pytest.raises(rules.RuleError):
        rules.ask_review(db, "claude", "dig_feature", DIG, how="scheduled")
    with pytest.raises(rules.RuleError):
        rules.set_review(db, "claude", "the_week", cadence="daily")


def test_run_asks_only_what_that_review_needs(db):
    with pytest.raises(rules.RuleError, match="feature"):
        rules.ask_review(db, "claude", "dig_feature", {})
    with pytest.raises(rules.RuleError, match="against"):
        rules.ask_review(db, "claude", "dig_feature", {**DIG, "against": ["rumours"]})
    with pytest.raises(rules.RuleError, match="area"):
        rules.ask_review(db, "claude", "polish_area", {"area": "nowhere"})
    run = rules.ask_review(db, "claude", "dig_feature", DIG)
    assert run.inputs["feature"] == "hp" and run.inputs["against"] == ["books", "sheet"]
    polish = rules.ask_review(db, "claude", "polish_area", {"area": "battle", "devices": ["laptop", "phone"]})
    assert polish.inputs == {"area": "battle", "focus": "", "devices": ["laptop", "phone"]}
    assert rules.ask_review(db, "claude", "every_number", {"anything": 1}).inputs == {}  # (Run now asks nothing)
    with pytest.raises(rules.RuleError, match="waiting its turn"):
        rules.ask_review(db, "claude", "every_number")


def test_one_at_a_time_and_never_while_deploys_is_paused(db):
    a = rules.ask_review(db, "claude", "every_number")
    b = rules.ask_review(db, "claude", "test_tests")
    rules.set_freeze(db, "claude", True, by="Brett", why="Game night")
    assert rules.start_review(db, "claude") is None
    rules.set_freeze(db, "claude", False)
    assert rules.start_review(db, "claude") is a and a.state == "starting"
    assert rules.start_review(db, "claude") is None  # (b waits its turn)
    rules.review_on(db, "claude", a, "Battle's attacks for Cole")
    assert a.state == "running" and a.doing == "Battle's attacks for Cole"
    rules.finish_review(db, "claude", a, RESULT)
    assert rules.start_review(db, "claude") is b


def test_waiting_on_brett_carries_on_once_he_answers(db):
    run = rules.ask_review(db, "claude", "dig_feature", DIG)
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    rules.review_on(db, "claude", run, "Elemental forms")
    q = rules.ask(db, "claude", about="review", about_id=run.id, text="Which should askdnd follow at this table?",
                  choices=[{"label": "The house rule", "detail": ""}, {"label": "D&D Beyond", "detail": ""}])
    rules.review_waits(db, "claude", run, q)
    assert run.state == "waiting" and run.question_id == q.id
    rules.answer(db, "user:1", q, choice=0)
    assert run.state == "running"


def test_done_keeps_one_page_and_the_same_numbers_every_run(db):
    run = rules.ask_review(db, "claude", "every_number")
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    with pytest.raises(rules.RuleError, match="summary"):
        rules.finish_review(db, "claude", run, {"numbers": RESULT["numbers"]})
    with pytest.raises(rules.RuleError, match="numbers"):
        rules.finish_review(db, "claude", run, {**RESULT, "numbers": {"found": -1}})
    rules.finish_review(db, "claude", run, RESULT)
    assert run.state == "done" and run.ended_at is not None
    assert run.result["numbers"] == {"found": 6, "fixed": 2, "picks": 1, "open": 4}
    assert reviews.numbers_over_time(db, "every_number")[0]["found"] == 6
    assert reviews.quiet_streak(db, "every_number") == 0
    with pytest.raises(rules.RuleError, match="can't be"):
        rules.stop_review(db, "claude", run)  # (done is done)


def test_stopped_and_skipped_say_why(db):
    a = rules.ask_review(db, "claude", "the_week")
    rules.skip_review(db, "claude", a, "No merged change since the last run")
    assert a.state == "skipped" and a.why.startswith("No merged")
    b = rules.ask_review(db, "claude", "the_week")
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    rules.stop_review(db, "user:1", b, "Not tonight")
    assert b.state == "stopped" and b.why == "Not tonight"
    kinds = [e.kind for e in db.scalars(select(FftEvent).where(FftEvent.thing == "review").order_by(FftEvent.id))]
    assert kinds == ["review_asked", "review_skipped", "review_asked", "review_starting", "review_stopped"]


def test_the_inbox_says_a_review_was_asked(db):
    run = rules.ask_review(db, "user:1", "dig_feature", DIG)
    ev = db.scalar(select(FftEvent).where(FftEvent.kind == "review_asked", FftEvent.thing_id == run.id))
    assert "Dig into a feature asked" in views.event_words(ev)


def test_the_api_runs_a_review_end_to_end(api, db):
    assert api.get("/api/fft/reviews").status_code == 404  # (no key, no API)
    got = api.post("/api/fft/reviews/dig_feature/ask", headers=H, json={"inputs": DIG})
    assert got.status_code == 200, got.text
    run_id = got.json()["run"]["id"]
    assert api.post("/api/fft/reviews/dig_feature/ask", headers=H, json={"inputs": {"feature": "nope"}}).status_code == 400
    nxt = api.post("/api/fft/reviews/next", headers=H, json={"session": True}).json()
    assert nxt["run"]["id"] == run_id and nxt["run"]["state"] == "starting"
    assert api.post("/api/fft/reviews/next", headers=H, json={"session": True}).json() == {"run": None, "why": "another review is running"}
    assert api.post(f"/api/fft/reviews/runs/{run_id}", headers=H, json={"do": "on", "words": "Wild Shape forms"}).json()["run"]["state"] == "running"
    assert api.post(f"/api/fft/reviews/runs/{run_id}", headers=H, json={"do": "fly"}).status_code == 400
    done = api.post(f"/api/fft/reviews/runs/{run_id}", headers=H, json={"do": "done", "result": RESULT})
    assert done.json()["run"]["state"] == "done"
    listed = api.get("/api/fft/reviews", headers=H).json()
    assert next(r for r in listed["reviews"] if r["key"] == "dig_feature")["last"]["state"] == "done"
    assert api.post("/api/fft/reviews/the_week/set", headers=H, json={"scheduled": True}).status_code == 200
    assert api.post("/api/fft/reviews/due", headers=H).json()["asked"] == []  # (switched on after its slot: issue 183)
    reviews.setting(db, "the_week").scheduled_at -= timedelta(days=8)  # (on since before it)
    assert api.post("/api/fft/reviews/due", headers=H).json()["asked"]
    assert db.scalar(select(FftReviewRun).where(FftReviewRun.review == "the_week")).how == "scheduled"


def test_a_word_where_a_word_is_asked(api):
    """The review of #534: a list where Run… expects a word is refused, never a 500."""
    for bad in ({**DIG, "feature": ["hp"]}, {**DIG, "device": {}}, {**DIG, "depth": 3}):
        assert api.post("/api/fft/reviews/dig_feature/ask", headers=H, json={"inputs": bad}).status_code == 400
    assert api.post("/api/fft/reviews/polish_area/ask", headers=H, json={"inputs": {"area": ["battle"]}}).status_code == 400


def test_a_run_that_ends_while_it_waits_withdraws_its_question(db):
    """Nothing superseded waits on Brett: Stop (or done) on a run waiting on him takes its question out of For you."""
    run = rules.ask_review(db, "claude", "dig_feature", DIG)
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    rules.review_on(db, "claude", run, "Elemental forms")
    q = rules.ask(db, "claude", about="review", about_id=run.id, text="Which should askdnd follow?")
    rules.review_waits(db, "claude", run, q)
    rules.stop_review(db, "user:1", run, "Not now")
    assert run.state == "stopped" and q.answered_at is not None and q.answer_text.startswith("Withdrawn")


def test_a_run_that_carried_on_past_its_question_withdraws_it_when_done(db):
    """Run 1's review: a run carries on with the rest while it waits (review_on moves it back to running); done from
    running took the question out of For you only when it ended straight from waiting."""
    run = rules.ask_review(db, "claude", "dig_feature", DIG)
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    rules.review_on(db, "claude", run, "Elemental forms")
    q = rules.ask(db, "claude", about="review", about_id=run.id, text="Which should askdnd follow?")
    rules.review_waits(db, "claude", run, q)
    rules.review_on(db, "claude", run, "The rest of the feature")
    assert run.state == "running"
    rules.finish_review(db, "claude", run, {"summary": "s", "covered": "c", "missed": "", "findings": [], "numbers": {}})
    assert run.state == "done" and q.answered_at is not None and q.answer_text.startswith("Withdrawn")


def test_a_cadence_with_no_slots_turns_its_schedule_off(db):
    rules.set_review(db, "claude", "the_week", scheduled=True)
    row = rules.set_review(db, "claude", "the_week", cadence="on_demand")
    assert row.scheduled is False
    assert rules.set_review(db, "claude", "the_week", cadence="weekly").scheduled is False  # (back to weekly: off until turned on)


# ------------------------------------------------------------------ Development › Scheduled (step 2)


def test_scheduled_lists_each_review_by_bucket_with_how_often_and_next(admin, db):
    sched = admin.get("/manage/work?tab=scheduled").text
    assert sched.count("data-review=") == 12 and sched.count('data-bucket="') == 6
    assert "data-jobs" in sched  # (the jobs stay, under the reviews)
    assert 'data-review="dig_feature"' in sched
    rules.set_review(db, "claude", "the_week", scheduled=True)
    rules.ask_review(db, "user:1", "every_number")
    db.flush()
    sched = admin.get("/manage/work?tab=scheduled").text
    row = sched[sched.index('data-review="every_number"'):][:1500]
    assert 'data-run-state="asked"' in row and 'data-do="review-stop"' in row


def test_run_now_asks_it_and_says_when_it_starts(admin, db):
    win = admin.get("/manage/work/reviews/every_number/run").text
    assert 'data-review-run="every_number"' in win and "data-steps" not in win and 'data-covers="all"' in win
    r = admin.post("/manage/work/reviews/every_number/run", data={}, follow_redirects=False)
    assert r.status_code == 303
    run = db.scalar(select(FftReviewRun).where(FftReviewRun.review == "every_number"))
    assert run.state == "asked" and run.asked_by.startswith("user:")
    again = admin.post("/manage/work/reviews/every_number/run", data={}, follow_redirects=False)  # (already waiting its turn)
    assert again.status_code == 303 and db.scalar(select(func.count()).select_from(FftReviewRun)) == 1


def test_run_dig_into_a_feature_asks_four_steps_and_keeps_what_was_picked(admin, db):
    win = admin.get("/manage/work/reviews/dig_feature/run").text
    assert "data-steps" in win and win.count('role="tab"') == 4 and 'name="feature"' in win and 'name="characters"' in win
    admin.post("/manage/work/reviews/dig_feature/run", data={"feature": ""})
    assert db.scalar(select(FftReviewRun)) is None  # (refused: said in a corner card)
    r = admin.post("/manage/work/reviews/dig_feature/run", data={"feature": "hp", "against": ["books", "house"], "characters": ["Cole"],
                                                                 "device": "phone", "depth": "quick", "words": "It's off by one"},
                   follow_redirects=False)
    assert r.status_code == 303
    run = db.scalar(select(FftReviewRun).where(FftReviewRun.review == "dig_feature"))
    assert run.inputs["against"] == ["books", "house"] and run.inputs["device"] == "phone" and run.inputs["characters"] == ["Cole"]


def test_run_polish_an_area_asks_two_steps(admin, db):
    win = admin.get("/manage/work/reviews/polish_area/run").text
    assert win.count('role="tab"') == 2 and 'name="area"' in win and 'name="devices"' in win
    admin.post("/manage/work/reviews/polish_area/run", data={"area": "battle", "devices": ["laptop", "phone"]})
    assert db.scalar(select(FftReviewRun).where(FftReviewRun.review == "polish_area")).inputs["devices"] == ["laptop", "phone"]


def test_stop_and_the_one_page_result_and_the_panel(admin, db):
    run = rules.ask_review(db, "user:1", "dig_feature", DIG)
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    db.flush()
    assert admin.post(f"/manage/work/reviews/runs/{run.id}/stop", follow_redirects=False).status_code == 303
    assert run.state == "stopped"
    done = rules.ask_review(db, "claude", "dig_feature", DIG)
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    rules.finish_review(db, "claude", done, RESULT)
    db.flush()
    page = admin.get(f"/manage/work/reviews/runs/{done.id}").text
    assert f'data-review-result="{done.id}"' in page and 'data-found="6"' in page and page.count("<tr>") >= 1
    assert 'href="/manage/item/i94"' in page
    panel = admin.get("/manage/work/reviews/dig_feature").text
    assert 'data-review-panel="dig_feature"' in panel and 'data-found="6"' in panel and 'data-run-state="stopped"' in panel
    assert "Is what askdnd says right?" in panel  # (the words are the point: the product's name, filled in)


def test_reviews_are_admins_only(player, db):
    """A standing rule (Workshop is admins only: Brett, Nov 17): a player can't see, run or stop a review."""
    run = rules.ask_review(db, "claude", "every_number")
    db.flush()
    for url in ("/manage/work/reviews/every_number", "/manage/work/reviews/every_number/run", f"/manage/work/reviews/runs/{run.id}"):
        assert "data-review" not in player.get(url).text
    player.post("/manage/work/reviews/the_week/run", data={})
    player.post(f"/manage/work/reviews/runs/{run.id}/stop")
    assert db.scalar(select(FftReviewRun).where(FftReviewRun.review == "the_week")) is None and run.state == "asked"


# ------------------------------------------------------------------ mutation testing's survivors (the review of #534)


def _pt(*a):
    from app.config import TABLE_TIME

    return datetime(*a, tzinfo=TABLE_TIME)


def test_slots_to_the_minute_on_each_side_of_their_hour():
    assert reviews.slot_before("weekly", _pt(2026, 11, 25, 12, 34, 56, 789)) == _pt(2026, 11, 23, 6, 0)
    assert reviews.slot_before("weekly", _pt(2026, 11, 23, 6, 0)) == _pt(2026, 11, 23, 6, 0)  # (at its slot: that one)
    assert reviews.slot_before("weekly", _pt(2026, 11, 23, 5, 59)) == _pt(2026, 11, 16, 6, 0)  # (Monday before 6: last week's)
    assert reviews.slot_after("weekly", _pt(2026, 11, 23, 5, 59)) == _pt(2026, 11, 23, 6, 0)
    assert reviews.slot_after("weekly", _pt(2026, 11, 23, 6, 0)) == _pt(2026, 11, 30, 6, 0)  # (at its slot: the next one)
    assert reviews.slot_after("weekly", _pt(2026, 11, 25, 9, 30, 15)) == _pt(2026, 11, 30, 6, 0)
    assert reviews.slot_before("monthly", _pt(2026, 11, 25, 9, 30, 15, 1)) == _pt(2026, 11, 1, 4, 0)
    assert reviews.slot_before("monthly", _pt(2026, 12, 1, 4, 0)) == _pt(2026, 12, 1, 4, 0)
    assert reviews.slot_before("monthly", _pt(2026, 12, 1, 3, 59)) == _pt(2026, 11, 1, 4, 0)
    assert reviews.slot_after("monthly", _pt(2026, 12, 1, 3, 59)) == _pt(2026, 12, 1, 4, 0)
    assert reviews.slot_after("monthly", _pt(2026, 12, 1, 4, 0)) == _pt(2027, 1, 1, 4, 0)
    assert reviews.slot_after("monthly", _pt(2026, 1, 31, 23, 0)) == _pt(2026, 2, 1, 4, 0)
    for how in ("phase", "on_demand", "off"):
        assert reviews.slot_before(how, _pt(2026, 11, 25, 12, 0)) is None and reviews.slot_after(how, _pt(2026, 11, 25, 12, 0)) is None


def test_due_needs_a_schedule_and_no_run_since_its_latest_slot(db):
    now = _pt(2026, 12, 3, 12, 0)  # (two days after the 1st's slot)
    slot = _pt(2026, 12, 1, 4, 0)
    assert reviews.due(db, now) == []  # (none scheduled)
    rules.set_review(db, "claude", "every_number", scheduled=True).scheduled_at = slot - timedelta(days=30)  # (on well before)
    rules.set_review(db, "claude", "test_tests", scheduled=False)
    assert reviews.due(db, now) == ["every_number"]
    early = rules.ask_review(db, "claude", "every_number", how="scheduled")
    early.created_at = slot - timedelta(minutes=1)  # (a run from before the slot doesn't count for it)
    rules.skip_review(db, "claude", early, "Nothing changed")
    db.flush()
    assert reviews.due(db, now) == ["every_number"]
    since = rules.ask_review(db, "claude", "every_number", how="scheduled")
    since.created_at = slot  # (asked at its slot: done for that slot)
    db.flush()
    assert reviews.due(db, now) == []
    rules.set_review(db, "claude", "test_tests", scheduled=True).scheduled_at = slot - timedelta(days=30)
    assert "test_tests" in reviews.due(db, slot + reviews.CATCH_UP)  # (a week late to the second: still caught up)
    assert "test_tests" not in reviews.due(db, slot + reviews.CATCH_UP + timedelta(seconds=1))  # (later: skipped till the next)


def test_a_workspace_cadence_overrides_the_catalog(db):
    assert reviews.cadence(db, "every_number") == "monthly"
    rules.set_review(db, "claude", "every_number", cadence="weekly")
    assert reviews.cadence(db, "every_number") == "weekly"
    assert reviews.cadence(db, "test_tests") == "monthly"  # (another review keeps its own)
    rules.set_review(db, "claude", "test_tests", scheduled=False)
    assert reviews.cadence(db, "test_tests") == "monthly"  # (a row with no cadence of its own: the catalog's)
    assert reviews.review("every_number")["title"] == "Check every number" and reviews.review("nope") is None


def _done(db, key, found, **more):
    run = rules.ask_review(db, "claude", key)
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    rules.finish_review(db, "claude", run, {"summary": "Checked.", "numbers": {"found": found, "fixed": more.get("fixed", 0),
                                                                              "picks": more.get("picks", 0), "open": more.get("open", 0)}})
    db.flush()
    return run


def test_numbers_over_time_newest_first_with_every_number(db):
    a = _done(db, "every_number", 3, fixed=1, picks=2, open=2)
    b = _done(db, "every_number", 0)
    _done(db, "test_tests", 9)
    rows = reviews.numbers_over_time(db, "every_number")
    assert [r["id"] for r in rows] == [b.id, a.id]
    assert rows[1] == {"id": a.id, "at": a.ended_at, "found": 3, "fixed": 1, "picks": 2, "open": 2}
    assert len(reviews.numbers_over_time(db, "every_number", 1)) == 1
    stopped = rules.ask_review(db, "claude", "every_number")
    rules.stop_review(db, "claude", stopped)
    assert len(reviews.numbers_over_time(db, "every_number")) == 2  # (only finished runs count)
    assert [r.id for r in reviews.runs(db, "every_number")][:1] == [stopped.id]
    assert len(reviews.runs(db, None, 2)) == 2 and len(reviews.runs(db, "test_tests")) == 1


def test_three_quiet_runs_in_a_row_count_from_the_newest(db):
    _done(db, "every_number", 2)
    for _ in range(3):
        _done(db, "every_number", 0)
    assert reviews.quiet_streak(db, "every_number") == 3
    _done(db, "every_number", 1)
    assert reviews.quiet_streak(db, "every_number") == 0
    for _ in range(11):
        _done(db, "test_tests", 0)
    assert reviews.quiet_streak(db, "test_tests") == 10  # (it reads the latest ten)
    assert reviews.quiet_streak(db, "runs_well") == 0


def test_the_live_run_is_the_oldest_that_holds_the_others(db):
    assert reviews.live_run(db) is None
    a = rules.ask_review(db, "claude", "every_number")
    assert reviews.live_run(db) is None  # (asked isn't live)
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    assert reviews.live_run(db) is a


def test_a_refused_run_is_a_corner_card_and_polish_needs_its_area(admin, db):
    """The review of #535: a Run or Stop that's refused comes back to Scheduled with its words in a corner card, never
    a bare page; Polish an area's area is required before Next."""
    assert 'name="area" value="battle" required' in admin.get("/manage/work/reviews/polish_area/run").text
    r = admin.post("/manage/work/reviews/polish_area/run", data={"area": ""}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("tab=scheduled")
    assert db.scalar(select(FftReviewRun).where(FftReviewRun.review == "polish_area")) is None


def test_a_run_waiting_behind_its_own_live_one_can_be_stopped(admin, db):
    live = rules.ask_review(db, "user:1", "the_week")
    rules.start_review(db, "claude", session=True)  # (a session: it may take one that needs it)
    behind = rules.ask_review(db, "claude", "the_week", how="scheduled")
    db.flush()
    panel = admin.get("/manage/work/reviews/the_week").text
    assert f'data-run="{behind.id}"' in panel and live.state == "starting"
    admin.post(f"/manage/work/reviews/runs/{behind.id}/stop")
    assert behind.state == "stopped" and live.state == "starting"


def test_every_review_has_askdnds_playbook_and_next_prints_it(api, db):
    """Step 3: askdnd fills in how it runs each review (app/data/review_fills.json `how`); picking one up hands it over."""
    fills = reviews.fills()
    assert set(fills["how"]) == set(reviews.keys()) and all(len(v) >= 2 for v in fills["how"].values())
    rules.ask_review(db, "user:1", "every_number")
    db.flush()
    run = api.post("/api/fft/reviews/next", headers=H, json={"session": True}).json()["run"]
    assert run["how_to"] == fills["how"]["every_number"]


def test_go_over_the_day_is_nightly_at_eleven():
    """Brett, Nov 27 ("Both": a fresh review before each merge, and a nightly sweep of the day's merges)."""
    from datetime import datetime

    from app.config import TABLE_TIME

    r = next(x for x in reviews.catalog()["reviews"] if x["key"] == "the_day")
    assert r["cadence"] == "nightly" and r["skip_unchanged"]
    at = datetime(2026, 11, 27, 22, 0, tzinfo=TABLE_TIME)
    assert reviews.slot_after("nightly", at) == datetime(2026, 11, 27, 23, 0, tzinfo=TABLE_TIME)
    assert reviews.slot_before("nightly", at) == datetime(2026, 11, 26, 23, 0, tzinfo=TABLE_TIME)


# ------------------------------------------------------------------ the command line (scripts/feedback.py review)
def _cli(monkeypatch, answers):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("fb_reviews", Path(__file__).resolve().parent.parent / "scripts" / "feedback.py")
    fb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fb)
    sent = []
    monkeypatch.setattr(fb, "call", lambda base, path, body=None, **k: sent.append((path, body)) or answers[path])
    return fb, sent


def _args(*words, **kw):
    return type("A", (), {"words": list(words), "base": "", "input": [], "file": None, "json": None, "cadence": None, "schedule": None, "session": False, **kw})()


def test_a_reviews_key_shows_its_own_line(monkeypatch, capsys):
    """Issue 184: `review the_day` crashed (it took the key for a run number); a key shows that review's line."""
    rows = [{"key": k, "title": k.title(), "cadence": "nightly", "next": "", "scheduled": True, "last": None} for k in ("the_day", "the_week")]
    fb, _ = _cli(monkeypatch, {"/reviews": {"paused": False, "live": None, "reviews": rows}})
    fb.review(_args("the_day"))
    out = capsys.readouterr().out
    assert "the_day" in out and "the_week" not in out
    with pytest.raises(SystemExit, match="No review nope"):
        fb.review(_args("nope"))


def test_a_runs_result_goes_in_as_text(monkeypatch, capsys):
    """Brett, Nov 28: the hourly task stalled at prompts nobody was there to answer, and writing a result file would be
    another; `done --json` hands the result in as text."""
    fb, sent = _cli(monkeypatch, {"/reviews/runs/7": {"run": {"id": 7, "state": "done", "doing": ""}}})
    fb.review(_args("7", "done", json='{"summary": "Nothing merged", "numbers": {"found": 0}}'))
    assert sent == [("/reviews/runs/7", {"do": "done", "result": {"summary": "Nothing merged", "numbers": {"found": 0}}})]
    assert "Run 7: done" in capsys.readouterr().out


def test_the_hourly_tasks_commands_still_run(monkeypatch, capsys):
    """The review of #571: `review next` and `review due` aren't review keys (the key check had caught them)."""
    fb, sent = _cli(monkeypatch, {"/reviews/next": {"run": None, "why": "none asked"}, "/reviews/due": {"asked": []}})
    fb.review(_args("next"))
    fb.review(_args("due"))
    assert [p for p, _ in sent] == ["/reviews/next", "/reviews/due"]
    assert "Nothing to start: none asked." in capsys.readouterr().out


def test_a_slot_from_before_its_schedule_was_switched_on_isnt_caught_up(db):
    """Issue 183: Go over the day's schedule switched on at 1 AM caught up the 11 PM slot it was never on for."""
    slot = _pt(2026, 12, 1, 23, 0)
    row = rules.set_review(db, "claude", "the_day", scheduled=True)
    row.scheduled_at = slot + timedelta(hours=2)  # (switched on after the slot)
    assert "the_day" not in reviews.due(db, slot + timedelta(hours=3))
    row.scheduled_at = slot - timedelta(hours=1)  # (on before it)
    assert "the_day" in reviews.due(db, slot + timedelta(hours=3))
    rules.set_review(db, "claude", "the_day", scheduled=False)
    before = rules.now()
    assert rules.set_review(db, "claude", "the_day", scheduled=True).scheduled_at >= before  # (switching it on says when)


def test_a_run_whose_session_stopped_never_holds_the_others(db):
    """Issue 185: run 6 sat at Starting, its session gone, and every review after it waited for good."""
    stuck = rules.ask_review(db, "claude", "every_number")
    assert rules.start_review(db, "claude") is stuck
    nxt = rules.ask_review(db, "claude", "test_tests")
    assert rules.start_review(db, "claude") is None  # (Starting, minutes ago: it holds the others)
    _aged(db, stuck, rules.REVIEW_STALE + timedelta(minutes=1))
    assert rules.start_review(db, "claude") is nxt and stuck.state == "stopped" and "stopped" in stuck.why
    rules.review_on(db, "claude", nxt, "Mutation testing")
    limit = timedelta(minutes=reviews.review("test_tests")["limit"])
    _aged(db, nxt, limit + timedelta(minutes=5))  # (past its limit, within the grace: still running)
    rules.ask_review(db, "claude", "every_number")
    assert rules.start_review(db, "claude") is None and nxt.state == "running"
    _aged(db, nxt, limit + rules.REVIEW_STALE + timedelta(minutes=1))
    assert rules.start_review(db, "claude").review == "every_number" and nxt.state == "stopped"


def test_a_review_that_needs_a_session_waits_for_one(db):
    """Issue 186: Play a game night needs a local server: the hourly task leaves it for a session and starts the next."""
    night = rules.ask_review(db, "claude", "game_night")
    other = rules.ask_review(db, "claude", "every_number")
    assert reviews.needs_session("game_night") and not reviews.needs_session("every_number")
    assert rules.start_review(db, "claude") is other and night.state == "asked"  # (the hourly task)
    rules.finish_review(db, "claude", other, RESULT)
    assert rules.start_review(db, "claude") is None
    assert rules.start_review(db, "claude", session=True) is night


def test_a_scheduled_go_over_the_day_with_nothing_merged_skips_itself(db):
    """Issue 187: skip_unchanged was in the catalog and nothing read it: a scheduled run with no pull request merged
    since its review's last finished run is skipped and says why; one asked by hand always runs."""
    from app.fft.models import FftPull

    first = rules.ask_review(db, "claude", "the_day", how="scheduled")
    db.add(FftPull(number=9001, title="A merged change", state="merged", closed_at=rules.now() - timedelta(days=2)))
    db.flush()
    assert rules.start_review(db, "claude") is first  # (its first: a merge ever counts)
    first.started_at = rules.now() - timedelta(days=1)
    rules.finish_review(db, "claude", first, RESULT)
    quiet = rules.ask_review(db, "claude", "the_day", how="scheduled")
    assert rules.start_review(db, "claude") is None and quiet.state == "skipped" and quiet.why
    by_hand = rules.ask_review(db, "claude", "the_day")
    assert rules.start_review(db, "claude") is by_hand
    rules.finish_review(db, "claude", by_hand, RESULT)
    by_hand.started_at = rules.now() - timedelta(hours=1)
    db.add(FftPull(number=9002, title="Another", state="merged", closed_at=rules.now()))
    db.flush()
    busy = rules.ask_review(db, "claude", "the_day", how="scheduled")
    assert rules.start_review(db, "claude") is busy


def _aged(db, run, ago):
    """As if everything this run did so far happened `ago`."""
    run.started_at = rules.now() - ago
    for ev in db.scalars(select(FftEvent).where(FftEvent.thing == "review", FftEvent.thing_id == run.id)):
        ev.at = rules.now() - ago
    db.flush()


def test_a_run_back_from_waiting_on_brett_starts_its_time_again(db):
    """The review of #574: a run that waited a night on Brett's answer, then carried on, was stopped as gone at the next
    pick-up (its time was counted from when it first started), and its result was lost."""
    run = rules.ask_review(db, "claude", "every_number")
    rules.start_review(db, "claude")
    rules.review_on(db, "claude", run, "Battle")
    rules._review_state(db, "claude", run, "waiting")  # (its question in For you)
    _aged(db, run, timedelta(days=1))
    rules.review_on(db, "claude", run, "Battle, after his answer")  # (back to running, now)
    rules.ask_review(db, "claude", "test_tests")
    assert rules.start_review(db, "claude") is None and run.state == "running"  # (not reaped: it moved a moment ago)


def test_a_run_waiting_on_brett_holds_the_others_two_hours_at_most(db):
    """Issue 245: waiting on Brett held every other review with no time limit; now two hours, then the next starts
    while it keeps waiting for his answer."""
    from app.fft import reviews

    run = rules.ask_review(db, "claude", "every_number")
    rules.start_review(db, "claude")
    rules.review_on(db, "claude", run, "Battle")
    q = rules.ask(db, "claude", about="review", about_id=run.id, text="Which way?", choices=[{"label": "A"}, {"label": "B"}])
    rules.review_waits(db, "claude", run, q)
    rules.ask_review(db, "claude", "test_tests")
    assert rules.start_review(db, "claude") is None  # (it began waiting a moment ago: it holds them)
    _aged(db, run, timedelta(hours=3))
    nxt = rules.start_review(db, "claude")
    assert nxt is not None and nxt.review == "test_tests" and run.state == "waiting"
    from app.fft import work_page

    shown = {x["r"]["key"]: x["run"] for b in work_page.review_rows(db) for x in b["rows"]}
    assert shown["every_number"] == run and shown["test_tests"] == nxt  # (Scheduled shows both: it waiting on you, the next running)
    rules.answer(db, "user:1", q, choice=0)
    assert run.state == "asked"  # (answered while another runs: it waits its turn again, never two at once)


def test_a_run_answered_while_another_runs_can_still_be_finished_by_its_own_session(db):
    """Issue 281: answered after another started, a run went back to waiting its turn, and the session still on it was
    refused on `review on` and `review done`: its result was lost and the run began again. Its own session may carry
    on and finish it; one whose session has gone starts again on its turn."""
    run = rules.ask_review(db, "claude", "every_number")
    rules.start_review(db, "claude")
    rules.review_on(db, "claude", run, "Battle")
    q = rules.ask(db, "claude", about="review", about_id=run.id, text="Which way?", choices=[{"label": "A"}, {"label": "B"}])
    rules.review_waits(db, "claude", run, q)
    rules.ask_review(db, "claude", "test_tests")
    _aged(db, run, timedelta(hours=3))
    assert rules.start_review(db, "claude").review == "test_tests"
    rules.answer(db, "user:1", q, choice=0)
    assert run.state == "asked"
    rules.review_on(db, "claude", run, "Sheet")  # (its session carries on)
    assert run.state == "running" and run.doing == "Sheet"
    rules.finish_review(db, "claude", run, RESULT)
    assert run.state == "done" and run.result["summary"] == RESULT["summary"]


def test_a_run_its_own_session_may_still_be_on_isnt_begun_again_while_it_works(db):
    """The review of #608: answered while another ran, a run waits its turn, but `review next` began it again as soon as
    the other ended, under the session still finishing it. It's begun again only once quiet as long as a run may run."""
    run = rules.ask_review(db, "claude", "every_number")
    rules.start_review(db, "claude")
    rules.review_on(db, "claude", run, "Battle")
    q = rules.ask(db, "claude", about="review", about_id=run.id, text="Which way?", choices=[{"label": "A"}, {"label": "B"}])
    rules.review_waits(db, "claude", run, q)
    rules.ask_review(db, "claude", "test_tests")
    _aged(db, run, timedelta(hours=3))
    other = rules.start_review(db, "claude")
    rules.answer(db, "user:1", q, choice=0)
    rules.finish_review(db, "claude", other, RESULT)
    assert run.state == "asked" and rules.start_review(db, "claude") is None  # (its session may still be on it)
    assert rules.finishing(db, run)
    _aged(db, run, timedelta(hours=3))
    assert rules.start_review(db, "claude") == run and run.state == "starting"  # (quiet past its time: begun again)


def test_a_run_never_begun_cant_skip_its_turn(db):
    """Issue 281's limit: only a run that already began may carry on from waiting its turn."""
    run = rules.ask_review(db, "claude", "every_number")
    with pytest.raises(rules.RuleError):
        rules.review_on(db, "claude", run, "Battle")
    with pytest.raises(rules.RuleError):
        rules.finish_review(db, "claude", run, RESULT)


def test_a_review_never_runs_twice_at_once(db):
    """The review of #594: a run asked behind its own one that waits on Brett doesn't start while that one waits."""
    run = rules.ask_review(db, "claude", "every_number")
    rules.start_review(db, "claude")
    rules.review_on(db, "claude", run, "Battle")
    q = rules.ask(db, "claude", about="review", about_id=run.id, text="Which way?", choices=[{"label": "A"}, {"label": "B"}])
    rules.review_waits(db, "claude", run, q)
    _aged(db, run, timedelta(hours=3))
    again = rules.ask_review(db, "claude", "every_number", how="scheduled")
    assert rules.start_review(db, "claude") is None and again.state == "asked"


def test_nothing_to_start_says_a_review_waits_for_a_session(api, db):
    rules.ask_review(db, "claude", "game_night")
    got = api.post("/api/fft/reviews/next", headers=H, json={}).json()
    assert got["run"] is None and "session" in got["why"]


def test_a_new_cadence_counts_its_slots_from_the_change(db):
    """The review of #574: weekly to nightly would have caught up last night's slot it was never on for."""
    row = rules.set_review(db, "claude", "the_week", scheduled=True)
    row.scheduled_at = rules.now() - timedelta(days=30)
    before = rules.now()
    rules.set_review(db, "claude", "the_week", cadence="nightly")
    assert row.scheduled_at >= before
