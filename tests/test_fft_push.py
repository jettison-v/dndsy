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


@pytest.fixture(autouse=True)
def pusher_is_admin(monkeypatch):
    from app.config import parse_allowlist

    monkeypatch.setattr(config, "ADMIN_EMAILS", parse_allowlist("admin@example.com,pusher@example.com"))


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
    assert data["url"] == f"/manage/for-you?open=q{q.id}"  # (it opens its card, on the phone's own askdnd)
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
    assert push.check(db) == "failed"  # (no phone took it: issue 205)
    assert db.scalar(select(func.count(FftPushSub.id))) == 0


def test_a_subscription_is_checked_kept_once_and_only_its_own_turned_off(db, pushed):
    me = _me(db)
    for bad in ("http://web.push.apple.com/x", "https://evil.example/x", "https://web.push.apple.com.evil.example/x"):
        with pytest.raises(rules.RuleError):  # (askdnd posts only to a phone's push service: the review of #578)
            push.subscribe(db, me, {"endpoint": bad, "keys": SUB["keys"]})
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
    assert sw.headers["service-worker-allowed"] == "/"
    for part in ("'push'", "'notificationclick'", "clients.claim()", "openWindow"):  # (it takes over open pages, and a tap opens its card)
        assert part in sw.text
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


def test_a_new_scope_version_and_a_new_step_push_though_the_row_was_there(db, pushed):
    """The review of #578: a Roadmap item's row keeps its key (r12) whether a scope waits or a step of his does; a new
    scope version or a new step is new all the same. And a row that leaves and comes back is new again."""
    item = rules.new_item(db, "claude", "A thing to scope", section="now")
    rules.write_scope(db, "claude", item, what="Version one", inside=["a"])
    push.subscribe(db, _me(db), SUB)
    assert push.check(db) == "first"
    rules.write_scope(db, "claude", item, what="Version two", inside=["a", "b"])
    db.flush()
    assert push.check(db) == "sent" and pushed[-1][1]["body"] == "A scope to OK"
    q = _question(db)
    assert push.check(db) == "sent"
    rules.answer(db, "user:1", q, choice=0, user_id=None)
    assert push.check(db) == "nothing"  # (answered: it left)


def test_turned_off_then_on_later_only_whats_new_after(db, pushed):
    """The review of #578: with no phone the seen rows are let go, so turning pushes on again isn't a burst of old news."""
    me = _me(db)
    push.subscribe(db, me, SUB)
    push.check(db)
    push.unsubscribe(db, me, SUB["endpoint"])
    _question(db, "Came while off")
    assert push.check(db) == "nobody"
    push.subscribe(db, me, SUB)
    assert push.check(db) == "first" and not pushed


def test_one_phone_failing_doesnt_stop_the_others_and_is_let_go_after_many(db, monkeypatch, pushed):
    me = _me(db)
    push.subscribe(db, me, SUB)
    other = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": SUB["keys"]}
    push.subscribe(db, me, other)
    push.check(db)
    went = []

    def post(sub, data):
        if sub.endpoint == other["endpoint"]:
            raise RuntimeError("the push service is down")
        went.append(sub.endpoint)

    monkeypatch.setattr(push, "POST", post)
    _question(db)
    assert push.check(db) == "sent" and went == [SUB["endpoint"]]
    bad = db.scalar(select(FftPushSub).where(FftPushSub.endpoint == other["endpoint"]))
    assert bad.fails == 1
    bad.fails = push.DROP_AFTER - 1
    _question(db, "Another")
    push.check(db)
    assert db.scalar(select(func.count(FftPushSub.id))) == 1  # (let go after many failures in a row)


def test_the_real_post_signs_with_a_key_vapid_keys_makes(db, monkeypatch):
    """askdnd's own sending (pywebpush) with a key pair from scripts/vapid_keys.py: the push service gets an encrypted
    body and a VAPID header; nothing reaches the network (requests is replaced)."""
    import importlib.util
    import io
    from contextlib import redirect_stdout
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("vapid_keys", Path(__file__).parents[1] / "scripts" / "vapid_keys.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = io.StringIO()
    with redirect_stdout(out):
        mod.main()
    keys = dict(line.split("=", 1) for line in out.getvalue().split())
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", keys["VAPID_PRIVATE_KEY"])
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    phone = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    sub = FftPushSub(endpoint=SUB["endpoint"], p256dh=mod.b64(phone), auth=mod.b64(b"0123456789abcdef"))
    sent = []

    class Answer:
        status_code, text, headers = 201, "", {}

    import requests

    monkeypatch.setattr(requests, "post", lambda url, **kw: sent.append((url, kw)) or Answer())
    push._post(sub, {"title": "askdnd · 1 new in For you"})
    (url, kw), = sent
    assert url == SUB["endpoint"] and kw["headers"]["content-encoding"] == "aes128gcm"
    assert kw["headers"]["authorization"].startswith("vapid t=") and b"For you" not in kw["data"]  # (encrypted)


def test_a_check_on_two_devices_is_one_push_and_nothing_is_seen_until_one_goes(db, pushed, monkeypatch):
    """Issue 205: a check to try on the laptop and the iPhone is one new row, and a push no phone took leaves it new."""
    push.subscribe(db, _me(db), SUB)
    assert push.check(db) == "first"
    c = rules.write_check(db, "claude", title="Both", steps=["Look."], expect="It shows.", devices=["laptop", "iphone"])
    rules.preflight(db, "claude", c, True)
    db.flush()

    def fails(sub, data):
        raise RuntimeError("the push service is away")
    monkeypatch.setattr(push, "POST", fails)
    assert push.check(db) == "failed"
    monkeypatch.setattr(push, "POST", lambda sub, data: pushed.append((sub.endpoint, data)))
    assert push.check(db) == "sent" and "1 new" in pushed[-1][1]["title"]


def test_a_standing_rule_a_phone_whose_owner_is_no_longer_an_admin_gets_nothing(db, pushed, monkeypatch):
    """A standing rule (Brett, Nov 7: Workshop is admins only; issue 249): a phone stays subscribed after its owner
    stops being an admin; askdnd pushes nothing to it."""
    from app.config import parse_allowlist

    push.subscribe(db, _me(db), SUB)
    monkeypatch.setattr(config, "ADMIN_EMAILS", parse_allowlist("admin@example.com"))
    assert push.check(db) == "nobody" and not pushed  # (kept, not deleted: an admin again gets them again)


def test_with_only_a_players_phone_left_what_piles_up_isnt_new_to_an_admin_who_subscribes_later(db, pushed, monkeypatch):
    """Issue 284: with only a non-admin's phone left, the seen list stayed as it was, so an admin's phone subscribed
    later was pushed everything that piled up meanwhile; now it starts fresh, as with no phone at all."""
    from app.config import parse_allowlist
    from app.fft.host import ToolSetting

    push.subscribe(db, _me(db), SUB)
    assert push.check(db) == "first"
    monkeypatch.setattr(config, "ADMIN_EMAILS", parse_allowlist("admin@example.com"))  # (the only phone's owner isn't an admin now)
    _question(db, "What piled up meanwhile")
    assert push.check(db) == "nobody" and db.get(ToolSetting, push.KEY) is None  # (the seen list goes, as with no phone)
    monkeypatch.setattr(config, "ADMIN_EMAILS", parse_allowlist("admin@example.com,pusher@example.com"))
    assert push.check(db) == "first" and not pushed  # (an admin's phone again: what came meanwhile isn't new)


def test_his_own_drafts_and_answers_never_push_a_roadmap_row(db):
    """A Roadmap row is new to his phone for a new scope version, a new step of his or a new decision, never for a draft he
    saved or a count that moved (the review of #613: the row's line holds his counts)."""
    from app.fft import push

    row = {"key": "r7", "kind": "scope", "item": 7, "version": 3, "step": None, "his_steps": 0, "asked": 12, "sub": "2 decisions · OK scope v3"}
    same = row | {"kind": "scope", "sub": "1 decision · OK scope v3 · 2 drafts unsent", "step": 41}
    assert push.sig(row) == push.sig(same) == push.sig(row | {"kind": "roadmap"})
    assert push.sig(row) != push.sig(row | {"version": 4})
    assert push.sig(row) != push.sig(row | {"asked": 13})
    assert push.sig(row) != push.sig(row | {"his_steps": 40})


def test_answering_the_newest_decision_agreeing_or_ticking_his_step_never_pushes(db, pushed):
    """The review of #613: the row's signature came from the highest open decision and a version set only while the scope
    waited, so his own answer to the newest decision, or his Scope looks right, changed it and pushed his phone. Only
    what Claude adds is news: a decision asked, a scope version written, a step of his added."""
    item = rules.new_item(db, "claude", "A thing to decide", section="now")
    rules.write_scope(db, "claude", item, what="Version one", inside=["a"])
    older = rules.ask(db, "claude", about="item", about_id=item.id, text="First thing?", item_id=item.id)
    newer = rules.ask(db, "claude", about="item", about_id=item.id, text="Second thing?", item_id=item.id)
    first = rules.add_step(db, "claude", item, "Look at the mockup", whose="brett")
    rules.add_step(db, "claude", item, "Then the next one", whose="brett")
    db.flush()
    push.subscribe(db, _me(db), SUB)
    assert push.check(db) == "first"
    rules.answer(db, "user:1", newer, choice=None, text="This way", user_id=None)  # (his answer to the newest)
    db.flush()
    assert push.check(db) == "nothing"
    rules.agree_scope(db, "user:1", item, user_id=None)  # (his OK)
    db.flush()
    assert push.check(db) == "nothing"
    rules.tick_step(db, "user:1", first)  # (his step done: the next one of his shows)
    db.flush()
    assert push.check(db) == "nothing" and not pushed
    rules.answer(db, "user:1", older, choice=None, text="That way", user_id=None)
    rules.ask(db, "claude", about="item", about_id=item.id, text="Third thing?", item_id=item.id)  # (Claude asks again)
    db.flush()
    assert push.check(db) == "sent" and len(pushed) == 1
