"""The lane rules kept in askdnd (issue 199, Brett's picks A, A, A on docs/mockups/lane-rules/, Nov 29): edited by an
admin on Development › How we work, read by feedback.py from askdnd; an admin moves a plan down a lane after a warning
saying what it skips, with an optional reason; the bridge and the extension are Look plus Claude's Mac Mini run."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config
from app.db import get_db
from app.fft import lanes, rules, views
from app.fft.models import FftArea, FftEvent, FftItem
from app.importer import import_bundle
from app.main import app
from tests.table_setup import BUNDLE

CLAUDE = "c" * 40


@pytest.fixture(autouse=True)
def table(db):
    import_bundle(db, BUNDLE)
    db.flush()


def _plan(db, lane=""):
    item = FftItem(title="The Roadmap in askdnd", section="now", place=1)
    db.add(item)
    db.flush()
    a = rules.new_area(db, "claude", item, "The table")
    if lane:
        rules.set_lane(db, "claude", a, lane, "The bridge and the extension: app/ddb_bridge.py")
    c = rules.write_check(db, "claude", title="Rolls reach the Game Log", steps=["Roll.", "Look at the Game Log."], expect="It's there.",
                          path="/party", area_id=a.id)  # (something open, so Your order lists it)
    rules.preflight(db, "claude", c, True)
    db.flush()
    return a


def test_askdnd_starts_from_the_repos_rules_and_the_bridge_is_look_with_a_mini_run(db):
    kept = lanes.stored(db)
    assert kept == lanes.defaults()
    lane, why = lanes.pick(["extension/askdnd-bridge/vtt.js", "app/fft/rules.py"], rules=kept)
    assert lane == "look" and "Mac Mini" in why
    assert lanes.pick(["app/auth.py", "extension/askdnd-bridge/vtt.js"], rules=kept)[0] == "careful"  # (the higher rule wins)
    assert lanes.mini(lanes.hits(["app/gamelog.py"], rules=kept)) == ["The bridge and the extension"]


def test_an_admins_rule_changes_the_lane_picked_and_history_keeps_who_and_why(db):
    rule = lanes.save(db, "user:1", {"name": "The dice", "kind": "files", "lane": "careful", "match": "app/dice.py\n\n", "on": True}, why="It broke once")
    assert rule["key"] == "the-dice" and rule["match"] == ["app/dice.py"]
    assert lanes.pick(["app/dice.py"], rules=lanes.stored(db))[0] == "careful"
    lanes.save(db, "user:1", {**rule, "on": False}, key="the-dice")
    assert lanes.pick(["app/dice.py"], rules=lanes.stored(db))[0] == "ship"  # (off: it picks nothing)
    lanes.remove(db, "user:1", "the-dice")
    assert all(r["key"] != "the-dice" for r in lanes.stored(db))
    evs = list(db.scalars(select(FftEvent).where(FftEvent.kind == "lane_rule").order_by(FftEvent.id)))
    assert [e.data["did"] for e in evs] == ["added", "changed", "removed"]
    assert evs[0].data["why"] == "It broke once" and "The dice added" in views.event_words(evs[0])


def test_a_second_rule_with_the_same_name_gets_its_own_key(db):
    one = lanes.save(db, "user:1", {"name": "Pages", "kind": "files", "lane": "look", "match": ["a/*"]})
    two = lanes.save(db, "user:1", {"name": "Pages", "kind": "files", "lane": "look", "match": ["b/*"]})
    assert one["key"] != two["key"]


@pytest.mark.parametrize(("rule", "words"), [
    ({"name": "", "lane": "look", "match": ["x"]}, "name"),
    ({"name": "X", "lane": "ship", "match": ["x"]}, "Look or Careful"),
    ({"name": "X", "lane": "look", "match": "  \n"}, "which files"),
    ({"name": "X", "kind": "elsewhere", "lane": "look", "match": ["x"]}, "database"),
])
def test_a_rule_that_cant_pick_anything_is_refused_with_why(db, rule, words):
    with pytest.raises(lanes.RuleError) as e:
        lanes.save(db, "user:1", rule)
    assert words in e.value.words
    assert lanes.stored(db) == lanes.defaults()


def test_a_database_rule_reads_only_a_migrations_upgrade(db):
    f = "migrations/versions/2027_01_09-abc_x.py"
    kept = lanes.stored(db)
    assert lanes.pick([f], read=lambda _: "def upgrade():\n    op.execute(\"DELETE FROM x\")\n", rules=kept)[0] == "careful"
    assert lanes.pick([f], read=lambda _: "def upgrade():\n    op.add_column('x', y)\ndef downgrade():\n    op.drop_column('x', 'y')\n", rules=kept)[0] == "ship"


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_KEY", CLAUDE)
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def test_feedback_py_reads_the_rules_from_askdnd(db, api):
    assert api.get("/api/fft/lanes/rules").status_code == 404  # (no key: the API isn't there for it)
    lanes.save(db, "user:1", {"name": "The dice", "kind": "files", "lane": "careful", "match": ["app/dice.py"]})
    got = api.get("/api/fft/lanes/rules", headers={"X-Fft-Key": CLAUDE}).json()["rules"]
    assert any(r["key"] == "the-dice" for r in got)


def test_how_we_work_lists_the_rules_and_an_admin_edits_one(db, admin):
    how = admin.get("/manage/work?tab=how").text
    for r in lanes.defaults():
        assert f'data-lane-rule-row="{r["key"]}"' in how
    win = admin.get("/manage/work/lane-rules/bridge").text
    assert 'data-lane-rule="bridge"' in win and 'name="mini" value="1" checked' in win
    assert 'data-lane-rule="new"' in admin.get("/manage/work/lane-rules/new").text
    assert admin.get("/manage/work/lane-rules/nope").status_code == 404
    r = admin.post("/manage/work/lane-rules", data={"key": "bridge", "name": "The bridge and the extension", "kind": "files", "lane": "careful",
                                                    "match": "app/ddb_bridge.py\nextension/*", "on": "1", "why": "Game night next week"}, follow_redirects=False)
    assert r.status_code == 303
    bridge = next(x for x in lanes.stored(db) if x["key"] == "bridge")
    assert bridge["lane"] == "careful" and not bridge["mini"] and bridge["match"] == ["app/ddb_bridge.py", "extension/*"]
    assert "Game night next week" in admin.get("/manage/work/lane-rules/bridge").text  # (its changes, with why)
    r = admin.post("/manage/work/lane-rules", data={"key": "", "name": "", "kind": "files", "lane": "look", "match": "x"}, follow_redirects=False)
    assert r.status_code == 303 and len(lanes.stored(db)) == len(lanes.defaults())  # (refused, said in a corner card)
    admin.post("/manage/work/lane-rules", data={"key": "bridge", "do": "remove"})
    assert all(x["key"] != "bridge" for x in lanes.stored(db))


def test_a_standing_rule_only_admins_change_the_lane_rules(db, dm, player):
    """A standing rule (Brett, Nov 16: Development is admins'): the DM and a player neither see nor change the rules."""
    for who in (dm, player):
        assert "data-lane-rule" not in who.get("/manage/work/lane-rules/bridge").text
        who.post("/manage/work/lane-rules", data={"key": "bridge", "do": "remove"})
    assert lanes.stored(db) == lanes.defaults()


def test_moving_a_plan_down_warns_what_it_skips_and_keeps_the_reason(db, admin):
    a = _plan(db, "careful")
    queue = admin.get("/manage/work?tab=queue").text
    assert f'data-modal-url="/manage/work/{a.id}/lane-down?to=look"' in queue  # (down: the warning first)
    win = admin.get(f"/manage/work/{a.id}/lane-down?to=look").text
    assert "data-lane-warning" in win and "without your local try" in win and "app/ddb_bridge.py" in win
    assert admin.get(f"/manage/work/{a.id}/lane-down?to=careful").status_code == 400  # (not a move down)
    admin.post(f"/manage/testing/areas/{a.id}", data={"do": "lane", "lane": "look", "why": "Tried on the Mini", "back": "/manage/work?tab=queue"})
    db.refresh(a)
    assert a.lane == "look" and a.lane_why == "Tried on the Mini"
    admin.post(f"/manage/testing/areas/{a.id}", data={"do": "lane", "lane": "ship", "back": "/manage/work?tab=queue"})
    db.refresh(a)
    assert a.lane == "ship" and a.lane_why  # (no reason given: it still says an admin chose it)


def test_an_incident_still_holds_careful_whatever_an_admin_picks(db, admin):
    a = _plan(db, "careful")
    rules.incident(db, "user:1", a, "Broke at the table")
    db.flush()
    admin.post(f"/manage/testing/areas/{a.id}", data={"do": "lane", "lane": "look", "back": "/manage/work?tab=queue"})
    db.refresh(a)
    assert rules.lane_of(a) == "careful"
    assert db.scalar(select(FftArea.lane).where(FftArea.id == a.id)) == "careful"
