"""Pushes to a phone (app/fft/push.py; Roadmap item 49, step 6, Brett's pick N3 on docs/mockups/workshop-phone/): an admin
turns them on in For you on a phone with askdnd on its home screen; when something new reaches For you askdnd pushes
counts and a link to its card, never anyone's words; none while Deploys is Paused; a phone the push service says is
gone is let go. No test reaches a push service (push.POST is replaced)."""

import pytest
from sqlalchemy import func, select

from app import config
from app.fft import push, rules
from app.fft.models import FftPushSub

SUB = {"endpoint": "https://web.push.apple.com/QW1v", "keys": {"p256dh": "BPk" + "a" * 84, "auth": "c2VjcmV0"}}


@pytest.fixture
def pushed(monkeypatch):
    out = []
    monkeypatch.setattr(push, "POST", lambda sub, data: out.append((sub.endpoint, data)))
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "BPub" + "x" * 83)
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "priv" + "y" * 39)
    return out


def _question(db, text="Which lane for the menus?"):
    q = rules.ask(db, "claude", about="area", about_id=None, text=text, choices=[{"label": "Look"}, {"label": "Careful"}])
    db.flush()
    return q


def _me(db):
    from app.models import User

    u = User(email="pusher@example.com", name="Brett Example")
    db.add(u)
    db.flush()
    return u.id


def test_something_new_in_for_you_is_one_push_with_counts_and_a_link(db, pushed):
    assert push.check(db) == "nobody" and not pushed  # (no phone gets pushes)
    push.subscribe(db, _me(db), SUB)
    _question(db, "What was there before")
    assert push.check(db) == "first" and not pushed  # (pushes just began: what's there isn't new)
    assert push.check(db) == "nothing"
    q = _question(db, "Which lane for the menus?")
    assert push.check(db) == "sent"
    (endpoint, data), = pushed
    assert endpoint == SUB["endpoint"] and data["title"] == "askdnd · 1 new in For you" and data["body"] == "A question"
    assert data["url"] == f"https://askdnd.ai/manage/for-you?open=q{q.id}"  # (it opens its card)
    assert "Which lane" not in str(data)  # (counts and a link: never anyone's words)
    assert push.check(db) == "nothing" and len(pushed) == 1  # (once)


def test_none_while_deploys_is_paused_then_what_came_meanwhile(db, pushed):
    push.subscribe(db, _me(db), SUB)
    push.check(db)
    rules.set_freeze(db, "claude", True, by="Brett", why="Game night")
    _question(db)
    assert push.check(db) == "paused" and not pushed
    rules.set_freeze(db, "claude", False)
    assert push.check(db) == "sent" and len(pushed) == 1


def test_a_phone_the_push_service_says_is_gone_is_let_go(db, monkeypatch, pushed):
    push.subscribe(db, _me(db), SUB)
    push.check(db)

    class Gone(Exception):
        response = type("R", (), {"status_code": 410})()

    monkeypatch.setattr(push, "POST", lambda sub, data: (_ for _ in ()).throw(Gone()))
    _question(db)
    assert push.check(db) == "sent"
    assert db.scalar(select(func.count(FftPushSub.id))) == 0


def test_a_subscription_is_checked_kept_once_and_only_its_own_turned_off(db, pushed):
    me = _me(db)
    with pytest.raises(rules.RuleError):
        push.subscribe(db, me, {"endpoint": "http://not-a-push-service", "keys": SUB["keys"]})
    with pytest.raises(rules.RuleError):
        push.subscribe(db, me, {"endpoint": SUB["endpoint"], "keys": {}})
    push.subscribe(db, me, SUB)
    push.subscribe(db, me, SUB)  # (the same phone again: kept once)
    assert db.scalar(select(func.count(FftPushSub.id))) == 1 and push.subscribed(db, me)
    assert not push.unsubscribe(db, me + 1, SUB["endpoint"])  # (never another person's)
    assert push.unsubscribe(db, me, SUB["endpoint"]) and not push.subscribed(db, me)


def test_a_pushs_words_count_each_kind():
    assert push.words(["question"]) == "a question"
    assert push.words(["check", "question", "check"]) == "2 checks to try and a question"
    assert push.words(["scope", "merge", "note"]) == "a scope to OK, a fix to OK and a note to approve"


def test_the_service_worker_and_the_manifest(db):
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)  # (signed out: a phone fetches it before anything else)
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["content-type"].startswith("text/javascript")
    assert sw.headers["service-worker-allowed"] == "/" and "notificationclick" in sw.text
    manifest = client.get("/static/icons/site.webmanifest").json()
    assert manifest["display"] == "standalone" and manifest["scope"] == "/" and manifest["start_url"] == "/"


def test_turning_pushes_on_and_off_is_an_admins_own(db, admin, player, pushed):
    """A standing rule (Brett, Nov 7: Workshop is admins only): a player can't turn pushes on; an admin's own phone only."""
    assert player.post("/manage/for-you/push", json={"subscription": SUB}).status_code in (302, 303, 403, 404)
    assert db.scalar(select(func.count(FftPushSub.id))) == 0
    r = admin.post("/manage/for-you/push", json={"subscription": SUB})
    assert r.status_code == 200 and r.json()["on"] is True
    assert admin.post("/manage/for-you/push", json={"subscription": {"endpoint": "x"}}).status_code == 400
    assert 'data-push data-key="' in admin.get("/manage/for-you").text
    assert admin.post("/manage/for-you/push/off", json={"endpoint": SUB["endpoint"]}).json()["on"] is False
    assert db.scalar(select(func.count(FftPushSub.id))) == 0


def test_no_keys_no_pushes(db, admin, monkeypatch):
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "")
    assert not push.enabled() and "data-push " not in admin.get("/manage/for-you").text
    assert admin.post("/manage/for-you/push", json={"subscription": SUB}).status_code == 409
