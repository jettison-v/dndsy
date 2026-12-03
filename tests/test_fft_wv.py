"""askdnd's Workshop moves to Workshop Vibes behind one setting (Roadmap item 14, step 7; app/fft/host.py `home`,
app/fft/wv.py). WORKSHOP unset is askdnd: nothing changes (the rest of the suite runs that way). `moving`: the Workshop's
pages are read-only with a Moved band, Claude's writes answer 409, notes are held. `wv`: notes are saved here and
forwarded, the pause is Workshop Vibes', the deploy and the Mac Mini's and GitHub's job reports go there. A stand-in
Workshop Vibes answers (tests never reach the internet)."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import config, jobs
from app.db import get_db
from app.fft import host, rules, wv
from app.fft.models import FftIssue, FftNote
from app.main import app

CLAUDE, MINI, GITHUB_KEY = "c" * 40, "m" * 40, "g" * 40
WV = "https://wv.test"


class StandIn:
    """Workshop Vibes as askdnd sees it: each request kept; answers by path; `down` answers nothing."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict | None, str]] = []
        self.down = False
        self.number = 300
        self.answers: dict[str, tuple[int, dict]] = {}

    def __call__(self, method, url, body, key):
        if self.down:
            raise wv.Unreachable("no answer")
        self.calls.append((method, url, body, key))
        path = url.removeprefix(WV).split("?")[0]
        if path in self.answers:
            return self.answers[path]
        if path.endswith("/notes"):
            self.number += 1
            return 200, {"number": self.number, "waits": True}
        return 200, {}

    def sent(self, end: str) -> list[dict]:
        return [b for _, u, b, _ in self.calls if u.split("?")[0].endswith(end)]


@pytest.fixture
def stand_in(monkeypatch):
    s = StandIn()
    monkeypatch.setattr(wv, "SEND", s)
    monkeypatch.setattr(wv, "_last", {"at": 0.0, "got": None})  # (the pause is asked once a while per process: each test asks afresh)
    monkeypatch.setattr(wv, "_told", {})
    for k, v in (("WV_URL", WV), ("WV_PRODUCT_KEY", "wv_product"), ("WV_GITHUB_KEY", "wv_github"), ("WV_RUNNER_KEY", "wv_runner")):
        monkeypatch.setenv(k, v)
    return s


@pytest.fixture
def signer(monkeypatch):
    """Workshop Vibes' Deploys signing key, its public half where askdnd keeps it: sign(frozen, goes, merged, …)."""
    import base64
    from datetime import UTC, datetime, timedelta

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
    monkeypatch.setenv("WV_DEPLOYS_PUBLIC_KEY", b64(key.public_key().public_bytes_raw()))

    def sign(frozen=False, goes=True, merged="", at=None, company="team", product="askdnd", other=None):
        at = at or datetime.now(UTC).replace(microsecond=0)
        body = {"v": 1, "company": company, "product": product, "frozen": frozen, "goes": goes, "merged": merged,
                "issued_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "expires_at": (at + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        raw = json.dumps(body, sort_keys=True).encode()
        return {"frozen": frozen, "goes": goes, "signed": b64(raw), "signature": b64((other or key).sign(raw))}

    return sign


def at(monkeypatch, where: str | None):
    if where is None:
        monkeypatch.delenv("WORKSHOP", raising=False)
    else:
        monkeypatch.setenv("WORKSHOP", where)


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_KEY", CLAUDE)
    monkeypatch.setenv("FFT_MINI_KEY", MINI)
    from app.fft import keys

    raw = keys.make(db, "GitHub", "github")
    db.flush()
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.github = raw
    yield c
    app.dependency_overrides.pop(get_db, None)


def _as(key):
    return {"X-Fft-Key": key}


def _note(db, **kw) -> FftNote:
    return rules.send_note(db, **({"user_id": None, "first_name": "Cole Player", "role": "player", "kind": "problem", "text": "The coins",
                                   "url": "/characters/1", "page": "Cole · Battle", "context": {"page": "Cole · Battle"}} | kw))


# ------------------------------------------------------------------ the setting


def test_the_setting_is_askdnd_unless_it_says_otherwise(monkeypatch):
    for v, want in ((None, "askdnd"), ("", "askdnd"), ("wv", "wv"), (" Moving ", "moving"), ("elsewhere", "askdnd")):
        at(monkeypatch, v)
        assert host.home() == want
    at(monkeypatch, None)
    assert not host.moved()


def test_only_host_reads_the_setting():
    """The one setting is read in one place (host.py `home`); everything else asks it."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    readers = [p.relative_to(root).as_posix() for p in (root / "app").rglob("*.py") if '"WORKSHOP"' in p.read_text()]
    assert readers == ["app/fft/host.py"]


def test_each_workshop_page_has_its_page_in_workshop_vibes(monkeypatch):
    monkeypatch.setenv("WV_URL", WV + "/")
    assert host.wv_page("/manage/for-you") == WV + "/for-you"
    assert host.wv_page("/manage/testing/round") == WV + "/for-you"
    assert host.wv_page("/manage/feedback") == WV + "/p/askdnd/feedback"
    assert host.wv_page("/c/main/manage/work/12") == WV + "/p/askdnd/development/plans/12"
    assert host.wv_page("/manage/work") == WV + "/p/askdnd/development"
    assert host.wv_page("/manage/roadmap/14") == WV + "/p/askdnd/roadmap/14"
    assert host.wv_page("/manage/item/i7") == WV + "/p/askdnd/item/i7"
    assert host.wv_page("/manage/documents") == WV + "/p/askdnd/documents"
    assert host.wv_page("/manage/documents/mockups-checkout") == WV + "/p/askdnd/documents/mockups-checkout"
    assert host.wv_page("/manage/documents/f/abc/index.html") is None  # (the sealed frame's files aren't pages)
    assert host.wv_page("/manage/accounts") is None and host.wv_page("/manage/workspace") is None


# ------------------------------------------------------------------ moving: read-only, held


def test_moving_makes_the_workshop_pages_read_only_with_the_band(admin, db, monkeypatch):
    at(monkeypatch, None)
    assert 'data-needs="moved"' not in admin.get("/manage/feedback").text
    at(monkeypatch, "moving")
    page = admin.get("/manage/feedback").text
    assert 'data-needs="moved"' in page and 'data-state="workshop:moving"' in page
    for path in ("/manage/for-you", "/manage/work", "/manage/roadmap", "/manage/product-areas"):
        assert 'data-needs="moved"' in admin.get(path).text, path
    assert 'data-needs="moved"' not in admin.get("/manage/accounts").text  # (only the Workshop's pages)
    r = admin.post("/manage/roadmap", data={"do": "new", "title": "Moved?"})
    assert r.status_code == 409 and "Workshop Vibes" in r.text
    assert admin.post("/manage/for-you/mode", data={"mode": "frozen"}).status_code == 409


def test_in_workshop_vibes_each_workshop_page_opens_there(admin, monkeypatch):
    """Once the Workshop is in Workshop Vibes, askdnd's frozen copy isn't shown: each of its pages, Documents too, sends
    the admin to the same page there (Brett, Dec 3: the old pages confused him)."""
    at(monkeypatch, "wv")
    monkeypatch.setenv("WV_URL", WV)
    for path, there in (("/manage/for-you", "/for-you"), ("/manage/feedback", "/p/askdnd/feedback"),
                        ("/manage/product-areas", "/p/askdnd/feedback"), ("/manage/work", "/p/askdnd/development"),
                        ("/manage/work/12", "/p/askdnd/development/plans/12"), ("/manage/roadmap", "/p/askdnd/roadmap"),
                        ("/manage/roadmap/14", "/p/askdnd/roadmap/14"), ("/manage/item/i7", "/p/askdnd/item/i7"),
                        ("/manage/documents", "/p/askdnd/documents"),
                        ("/manage/documents/artifacts-recording-to-recap", "/p/askdnd/documents/artifacts-recording-to-recap")):
        r = admin.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == WV + there, (path, r.status_code)
    r = admin.get("/manage/documents/mockups-x?page=two.html&part=1", follow_redirects=False)  # (a document's page goes with it)
    assert r.headers["location"] == WV + "/p/askdnd/documents/mockups-x?page=two.html"
    r = admin.get("/manage/feedback", headers={"HX-Request": "true"}, follow_redirects=False)  # (a part fetched in place)
    assert r.status_code == 204 and r.headers["hx-redirect"] == WV + "/p/askdnd/feedback"
    assert admin.get("/manage/accounts", follow_redirects=False).status_code == 200  # (only the Workshop's pages)
    for piece in ("/manage/for-you/count", "/manage/testing/card?at=/", "/manage/feedback/pictures/1", "/manage/for-you/usage"):
        r = admin.get(piece, headers={"HX-Request": "true"}, follow_redirects=False)  # (what other pages fetch stays here)
        assert r.status_code not in (204, 303) and "hx-redirect" not in r.headers and "location" not in r.headers, (piece, r.status_code)


def test_in_workshop_vibes_with_no_address_the_page_stays_with_its_band(admin, monkeypatch):
    """With WV_URL missing there's nowhere to send anyone: the frozen page shows, saying where the Workshop is."""
    at(monkeypatch, "wv")
    monkeypatch.delenv("WV_URL", raising=False)
    r = admin.get("/manage/work", follow_redirects=False)
    assert r.status_code == 200 and 'data-state="workshop:moved"' in r.text
    assert 'data-do="open-in-wv"' not in r.text and "/p/askdnd/" not in r.text  # (no link to askdnd's own /p/…)
    assert host.wv_page("/manage/work") is None


def test_a_round_left_open_when_the_workshop_moved_shows_no_check_card(monkeypatch):
    """A test round open in someone's session when the Workshop moved would put the frozen check card on every page
    (base.html asks `fft_round`): once moved, no page asks for it."""
    from types import SimpleNamespace

    from app.fft import testing_page

    holding = SimpleNamespace(session={testing_page.ROUND: {"id": 1, "checks": [1], "i": 0}})
    shown = testing_page.templates.env.globals["fft_round"]
    at(monkeypatch, None)
    assert shown(holding) is True and shown(SimpleNamespace(session={})) is False
    at(monkeypatch, "wv")
    assert shown(holding) is False


def test_signed_out_a_workshop_page_goes_to_workshop_vibes_which_asks_for_sign_in(api, monkeypatch):
    """Signed out, a Workshop page sends the person on to Workshop Vibes, which asks them to sign in itself: askdnd
    says nothing but the page's address there."""
    at(monkeypatch, "wv")
    monkeypatch.setenv("WV_URL", WV)
    r = api.get("/manage/roadmap", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == WV + "/p/askdnd/roadmap"


def test_moving_answers_claudes_reads_and_refuses_its_writes(api, db, monkeypatch):
    at(monkeypatch, "moving")
    assert api.get("/api/fft/issues", headers=_as(CLAUDE)).status_code == 200
    r = api.post("/api/fft/issues", headers=_as(CLAUDE), json={"title": "x", "feature": "feedback"})
    assert r.status_code == 409 and r.json()["detail"].startswith("moved")
    assert api.post("/api/fft/issues", headers=_as("x" * 40), json={"title": "x"}).status_code == 404  # (a stranger learns nothing)
    assert api.post("/api/fft/jobs/nightly", headers=_as(MINI), json={"result": "ok", "words": "fine"}).status_code == 200  # (kept here)
    got = api.post("/api/fft/github/pulls", headers=_as(api.github), json={"pulls": [{"number": 9, "title": "x"}]})
    assert got.status_code == 200 and got.json()["dropped"] is True
    assert db.execute(text("SELECT count(*) FROM fft_pulls")).scalar() == 0


def test_a_note_sent_while_moving_is_held_and_never_filed_here(db, monkeypatch, stand_in):
    at(monkeypatch, "moving")
    mine = _note(db, role="admin", first_name="Brett")
    assert mine.state == "waiting" and mine.issue_id is None  # (an admin's own waits too: decision 6)
    assert mine.context[wv.OUTBOX] is True and not stand_in.calls  # (held: nothing goes while moving)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_note'")).scalar() == 0
    assert wv.sweep(db) == 0
    at(monkeypatch, "wv")
    assert wv.sweep(db) == 1  # (once home is Workshop Vibes, the held note goes)


# ------------------------------------------------------------------ wv: notes forwarded


def test_in_workshop_vibes_claudes_api_has_moved_but_for_its_exceptions(api, db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    assert api.get("/api/fft/inbox", headers=_as(CLAUDE)).status_code == 409
    assert api.post("/api/fft/chat", headers=_as(CLAUDE), json={"words": "hi"}).status_code == 409
    home = api.get("/api/fft/home", headers=_as(CLAUDE)).json()
    assert home == {"home": "wv", "wv_url": WV, "product": "askdnd", "problems": [
        "WV_DEPLOYS_PUBLIC_KEY isn't set: no pause answer can be checked, so deploys never pause"]}
    assert api.get("/api/fft/home").status_code == 404  # (no key: no API)
    assert api.post("/api/fft/jobs/nightly", headers=_as(CLAUDE), json={"result": "ok"}).status_code == 409  # (Claude's own: through wv)


def test_unset_says_askdnd_and_nothing_else_changes(api, db, monkeypatch):
    at(monkeypatch, None)
    assert api.get("/api/fft/home", headers=_as(CLAUDE)).json() == {"home": "askdnd", "wv_url": "", "product": "", "problems": []}
    assert api.get("/api/fft/inbox", headers=_as(CLAUDE)).status_code == 200
    n = _note(db, role="admin", first_name="Brett")
    assert n.state == "filed" and n.issue_id and wv.OUTBOX not in n.context


def test_a_note_is_saved_here_and_forwarded_with_workshop_vibes_number(db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    n = _note(db)
    db.commit()
    job = db.execute(text("SELECT payload FROM jobs WHERE kind = 'wv_note' AND dedup_key = :k"), {"k": f"wv:note:{n.id}"}).scalar()
    assert job == {"note": n.id}
    assert jobs.KINDS[wv.KIND].run(db, job) == {"number": 301}
    db.refresh(n)
    assert n.context[wv.NUMBER] == 301 and n.state == "waiting"  # (askdnd keeps it, as the outbox)
    sent = stand_in.sent("/v1/products/askdnd/notes")[0]
    assert sent["person"] == {"external_id": f"askdnd:note-{n.id}", "first_name": "Cole"} and sent["kind"] == "problem"
    assert sent["context"]["askdnd_note"] == n.id and sent["context"]["pictures"] == 0 and "environment" not in sent
    assert stand_in.calls[0][3] == "wv_product"  # (the product key)
    assert jobs.KINDS[wv.KIND].run(db, job) == {"number": 301} and len(stand_in.sent("/notes")) == 1  # (never twice)
    assert wv.outbox(db) == []


def test_workshop_vibes_down_keeps_the_note_and_the_sweep_sends_it_later(db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    n = _note(db)
    db.commit()
    stand_in.down = True
    with pytest.raises(jobs.Expected):
        wv._run(db, {"note": n.id})
    assert wv.outbox(db) == [n.id]
    stand_in.down = False
    db.execute(text("UPDATE jobs SET state = 'failed' WHERE kind = 'wv_note'"))  # (its tries used up)
    assert wv.sweep(db) == 1
    jid = db.execute(text("SELECT payload FROM jobs WHERE kind = 'wv_note' AND state = 'queued'")).scalar()
    wv._run(db, jid)
    assert wv.outbox(db) == [] and len(stand_in.sent("/notes")) == 1


def test_a_note_workshop_vibes_refuses_is_kept_with_why_reported_counted_and_requeued(db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    stand_in.answers["/v1/products/askdnd/notes"] = (422, {"message": "environment: none by that name"})
    n = _note(db)
    db.commit()
    assert "refused" in wv._run(db, {"note": n.id})
    assert "422" in n.context[wv.REFUSED] and wv.outbox(db) == [] and reported == [f"refused note {n.id}"]
    assert wv.refused(db) == 1
    del stand_in.answers["/v1/products/askdnd/notes"]
    assert wv.requeue(db) == 1 and wv.refused(db) == 0
    wv._run(db, {"note": n.id})
    assert n.context[wv.NUMBER] and wv.outbox(db) == []


def test_a_refusal_that_may_pass_later_is_tried_again(db, monkeypatch, stand_in):
    """401, 403, 408, 409, 425 and 429 (a key not set up yet, busy, too soon) are no answer: the job tries again, the
    note stays in the outbox, nothing is marked refused."""
    at(monkeypatch, "wv")
    n = _note(db)
    db.commit()
    for status in (401, 403, 409, 429):
        stand_in.answers["/v1/products/askdnd/notes"] = (status, {"message": "not yet"})
        with pytest.raises(jobs.Expected):
            wv._run(db, {"note": n.id})
        assert wv.REFUSED not in n.context and wv.outbox(db) == [n.id]


def test_sending_from_a_page_saves_it_and_queues_it(admin, player, db, monkeypatch, stand_in):
    """The owner's own note goes straight in there (trusted, Brett's pick), and says so; a player's still waits for an
    admin. Both are saved here and held for Workshop Vibes, filed as nothing here."""
    from app import access
    from tests.roles import set_role

    at(monkeypatch, "wv")
    body = {"text": "Rest wraps", "kind": "problem", "url": "/party", "html": "<main></main>", "context": {"page": "Party"}, "pictures": []}
    r = admin.post("/feedback", json=body)
    assert r.status_code == 200 and r.json()["said"] == "Sent: it goes straight to Claude."  # (the owner's own)
    n = db.get(FftNote, r.json()["id"])
    assert n.state == "waiting" and db.scalar(select(FftIssue)) is None  # (filed there, never here)
    set_role(db, "player@example.com", "player")
    admin.post("/manage/accounts/feedback", data={"email": "player@example.com", "on": "1"})
    access.invalidate()
    r = player.post("/feedback", json=body)
    assert r.status_code == 200 and r.json()["waits"] is True and r.json()["said"] == "Sent: an admin reads it first, then Claude."
    assert wv.outbox(db) == [n.id, r.json()["id"]]


def test_staging_sends_straight_to_workshop_vibes_never_through_the_relay(admin, db, monkeypatch, stand_in):
    """A standing rule (the audit, Nov 17; T6): staging's notes always wait for an admin. With its Workshop in Workshop
    Vibes, staging sends there itself, with its own key, as environment staging; never through askdnd.ai's relay."""
    from app.fft import sending

    at(monkeypatch, "wv")
    monkeypatch.setattr(config, "STAGING", True)
    relayed = []
    monkeypatch.setattr(sending, "SEND", lambda *a: relayed.append(a) or {"id": 1})
    r = admin.post("/feedback", json={"text": "From staging", "kind": "problem", "url": "/party", "context": {}, "pictures": []})
    n = db.get(FftNote, r.json()["id"])
    assert not relayed and n.staging and n.state == "waiting"
    wv._run(db, {"note": n.id})
    assert stand_in.sent("/notes")[0]["environment"] == "staging"


def test_the_relay_still_takes_a_note_and_forwards_it(api, db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    monkeypatch.setenv("FFT_RELAY_KEY", "r" * 40)
    r = api.post("/api/fft/relay", headers=_as("r" * 40), json={"first_name": "Cole", "role": "player", "kind": "problem", "text": "Hi"})
    assert r.status_code == 200 and r.json()["waits"] is True
    assert wv.outbox(db) == [r.json()["id"]]


def test_no_email_ever_goes_to_workshop_vibes(db, monkeypatch, stand_in):
    """A standing rule (step 7, the plan's People; T2): Workshop Vibes is sent askdnd's id for a person and a first name,
    never an email or a full name, wherever one might hide (the context, a viewing-as, the page as drawn)."""
    from app.fft import views
    from app.models import User

    at(monkeypatch, "wv")
    u = User(email="cole.player@example.com", name="Cole Player")
    db.add(u)
    db.flush()
    me = views.person(db, {"email": u.email, "name": u.name})
    n = rules.send_note(db, user_id=me["id"], first_name=me["first_name"] or "cole.player@example.com", role="player", kind="problem",
                        text="It broke", url="/party", page="Party",
                        context={"page": "Party", "who": "cole.player@example.com", "viewing_as": "Cole Player", "signed_in_as": "x@example.com",
                                 "deep": {"owner_email": "dm@example.com", "list": ["dm@example.com", "ok"]}},
                        html='<main><a href="mailto:cole.player@example.com">cole.player@example.com</a></main>')
    db.commit()
    wv._run(db, {"note": n.id})
    sent = stand_in.sent("/notes")[0]
    assert sent["person"] == {"external_id": str(u.id), "first_name": "Cole"}
    blob = json.dumps(sent)
    assert "@" not in blob and "Player" not in blob.replace("player", "")  # (not the email, not the full name)


# ------------------------------------------------------------------ wv: the pause, jobs, the deploy


def test_the_pause_is_workshop_vibes_signed_answer_kept_and_not_paused_with_none(api, db, monkeypatch, stand_in, signer):
    """Brett's pick: the last signed answer while Workshop Vibes can't be reached; with none, not paused."""
    at(monkeypatch, "wv")
    stand_in.answers["/v1/products/askdnd/deploys"] = (200, signer(frozen=True, goes=False))
    assert api.get("/api/fft/freeze").json() == {"frozen": True}
    assert stand_in.calls[-1][3] == "wv_github"  # (askdnd asks with its GitHub key)
    assert api.get("/api/fft/freeze").json() == {"frozen": True} and len(stand_in.calls) == 1  # (asked once a while)
    wv._last.update(at=0.0, got=None)
    stand_in.down = True
    assert api.get("/api/fft/freeze?merged=2026-12-04T07:00:00Z").json() == {"frozen": True, "goes": False}  # (the kept answer)
    db.execute(text("DELETE FROM tool_settings WHERE key = :k"), {"k": wv.KEPT})
    db.expire_all()
    wv._last.update(at=0.0, got=None)
    assert api.get("/api/fft/freeze").json() == {"frozen": False}  # (none kept: not paused)


def test_a_bad_or_expired_answer_is_none_and_a_refusal_holds_nothing(db, monkeypatch, stand_in, signer):
    from datetime import UTC, datetime, timedelta

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    at(monkeypatch, "wv")
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    for bad in (signer(frozen=True, other=Ed25519PrivateKey.generate()),  # (another key's signature)
                signer(frozen=True, at=datetime.now(UTC) - timedelta(hours=2)),  # (expired)
                signer(frozen=True, company="another"), signer(frozen=True, product="other"),
                {"frozen": True, "goes": False, "signed": "e30", "signature": "sig"}):  # (no signature at all)
        stand_in.answers["/v1/products/askdnd/deploys"] = (200, bad)
        assert wv._answer(wv._fetch(db, ""), "") == {"frozen": False, "goes": True, "from": "none"}
    assert len(reported) == 1  # (said once an hour, not at every ask)
    stand_in.answers["/v1/products/askdnd/deploys"] = (200, signer(frozen=True, goes=False))
    wv._answer(wv._fetch(db, ""), "")  # (a valid one, kept)
    stand_in.answers["/v1/products/askdnd/deploys"] = (403, {"message": "This key can't do that"})
    assert wv._answer(wv._fetch(db, ""), "") == {"frozen": False, "goes": True, "from": "refused"}  # (a refusal is an answer: never the kept one)
    stand_in.answers["/v1/products/askdnd/deploys"] = (503, {"error": "not_set_up"})
    assert wv._answer(wv._fetch(db, ""), "")["frozen"] is True  # (not set up there: paused, as its spec says)
    stand_in.down = True
    assert wv._answer(wv._fetch(db, ""), "")["from"] == "kept"
    monkeypatch.setattr(wv, "_now", lambda: datetime.now(UTC) + timedelta(hours=1))
    assert wv._answer(wv._fetch(db, ""), "") == {"frozen": False, "goes": True, "from": "none"}  # (the kept one expired: none)


def test_the_mac_minis_and_githubs_jobs_go_on_with_their_own_keys(api, db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    r = api.post("/api/fft/jobs/nightly", headers=_as(MINI), json={"result": "failed", "words": "Seat 2 stuck"})
    assert r.status_code == 200
    method, url, body, key = stand_in.calls[-1]
    assert url == WV + "/v1/products/askdnd/jobs/nightly" and key == "wv_runner" and body == {"result": "failed", "words": "Seat 2 stuck"}
    api.post("/api/fft/jobs/drift", headers=_as(api.github), json={"result": "ok"})
    assert stand_in.calls[-1][3] == "wv_github"
    assert api.post("/api/fft/jobs/drift", headers=_as(MINI), json={"result": "ok"}).status_code == 403  # (still only its own)
    assert db.execute(text("SELECT count(*) FROM fft_events WHERE kind = 'job_ran'")).scalar() == 0
    stand_in.down = True
    assert api.post("/api/fft/jobs/nightly", headers=_as(MINI), json={"result": "ok"}).status_code == 502


def test_the_deploy_posts_its_commit_to_workshop_vibes_as_a_job(db, monkeypatch, stand_in):
    from app import main

    at(monkeypatch, "wv")
    monkeypatch.setattr(config, "running_version", lambda: "abc123")
    monkeypatch.setattr(main, "SessionLocal", lambda: _Same(db))
    main.release_now()
    main.release_now()  # (once per commit)
    job = db.execute(text("SELECT payload FROM jobs WHERE kind = 'wv_deploy'")).scalars().all()
    assert job == [{"commit": "abc123"}]
    stand_in.down = True
    with pytest.raises(jobs.Expected):  # (tried again)
        wv._deploy_run(db, job[0])
    stand_in.down = False
    wv._deploy_run(db, job[0])
    assert stand_in.sent("/v1/products/askdnd/deploy") == [{"commit": "abc123"}]  # (the commit alone: Workshop Vibes refuses more from a product key)


class _Same:
    """The test's own session where the code opens one (with SessionLocal() as db)."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *a):
        return False


# ------------------------------------------------------------------ askdnd's own findings, tool corrections, readers


def test_sentry_and_the_speed_review_send_notes_rather_than_issues(db, monkeypatch, stand_in):
    from app import speed
    from app.fft import sentry_in

    at(monkeypatch, "wv")
    monkeypatch.setattr(sentry_in, "FETCH", lambda: [{"id": "9", "title": "KeyError", "count": 3, "permalink": "https://s/9"}])
    made = sentry_in.run(db)
    n = db.get(FftNote, made[0])
    assert n.context["app"] == "sentry" and "KeyError" in n.text and db.scalar(select(FftIssue)) is None
    monkeypatch.setattr(speed, "week", lambda db: [{"method": "GET", "route": "/party", "p90_ms": 1500, "avg_ms": 400, "count": 90}])
    got = speed.review(db)
    note = db.get(FftNote, got["notes"][0])
    assert note.context["app"] == "speed" and "/party" in note.text and got["issues"] == []
    wv._run(db, {"note": note.id})
    assert stand_in.sent("/notes")[-1]["person"] == {"external_id": "app:speed", "first_name": "askdnd"}
    at(monkeypatch, "moving")
    assert not sentry_in.enabled()


def test_the_dms_tool_corrections_go_as_a_note(admin, db, monkeypatch, stand_in):
    """The DM's tool corrections (Backstage › Tool corrections) are one note, forwarded; an admin files it in Workshop
    Vibes, and the page says it went, until a correction changes."""
    from app.models import ToolCorrection

    at(monkeypatch, "wv")
    db.add(ToolCorrection(ref="spell:Healing Word", field="cost", value="Action", reason="A bonus action on the sheet"))
    db.flush()
    monkeypatch.setattr("app.tool_corrections_pages._split", lambda db, overrides, sheets: {"open": overrides})
    assert admin.post("/manage/tool-corrections/send", follow_redirects=False).status_code == 303
    note = db.scalar(select(FftNote).where(FftNote.url == "/manage/tool-corrections"))
    assert note.issue_id is None and note.state == "waiting" and wv.outbox(db) == [note.id]
    admin.post("/manage/tool-corrections/send")  # (a second press sends nothing more)
    assert len(list(db.scalars(select(FftNote.id).where(FftNote.url == "/manage/tool-corrections")))) == 1


def test_badges_digest_and_documents_leave_the_workshop_to_workshop_vibes(admin, db, monkeypatch):
    from app import documents
    from app.importer import import_bundle

    import_bundle(db, {"campaign": {"slug": "main", "name": "The Lost Mine"}})

    _note(db)
    db.commit()
    at(monkeypatch, None)
    assert "feedback" in admin.get("/c/main/manage/counts").json()
    at(monkeypatch, "wv")
    assert "feedback" not in admin.get("/c/main/manage/counts").json() and "for-you" not in admin.get("/c/main/manage/counts").json()
    assert "In Workshop Vibes" in admin.get("/manage/askdnd").text
    assert documents.sent_from(db) == {"docs": {}, "files": {}}


def test_the_sweep_is_quiet_unless_home_is_workshop_vibes(db, monkeypatch, stand_in):
    at(monkeypatch, "moving")
    _note(db)
    assert not wv.enabled() and wv.sweep(db) == 0
    at(monkeypatch, "wv")
    assert wv.enabled()
    db.execute(text("UPDATE fft_notes SET created_at = created_at - interval '1 day'"))
    assert rules.now() - timedelta(days=2) < rules.now()  # (no clock: the sweep takes every held note, whenever sent)
    assert wv.sweep(db) == 1


# ------------------------------------------------------------------ pictures go with a note; replies come back


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _picture(db, note_id=None, line_id=None, safe=True):
    from app import files
    from app.fft.models import FftPicture

    full = files.put(db, None, PNG + b"full", "image/png")
    safe_key = files.put(db, None, PNG + b"safe", "image/png") if safe else full
    pic = FftPicture(note_id=note_id, line_id=line_id, kind="page", key=full, safe_key=safe_key)
    db.add(pic)
    db.flush()
    return pic


def test_a_forwarded_note_carries_its_pictures(db, monkeypatch, stand_in):
    import base64

    at(monkeypatch, "wv")
    n = _note(db)
    _picture(db, note_id=n.id)
    db.commit()
    wv._run(db, {"note": n.id})
    sent = stand_in.sent("/notes")[0]
    (pic,) = sent["pictures"]
    assert pic["kind"] == "page" and pic["type"] == "image/png" and sent["context"]["pictures"] == 1
    assert base64.b64decode(pic["data"]) == PNG + b"safe" and base64.b64decode(pic["safe"]["data"]) == PNG + b"safe"  # (the safe copy only:
    assert b"full" not in json.dumps(sent).encode() and base64.b64encode(PNG + b"full").decode() not in json.dumps(sent)  # the full one is its sender's)
    plain = _picture(db, note_id=n.id, safe=False)  # (nothing covered: the one copy as itself, never marked covered)
    assert "safe" not in wv.picture(plain) and base64.b64decode(wv.picture(plain)["data"]) == PNG + b"full"


def test_the_pictures_file_for_the_copy(db):
    """Workshop Vibes' docs/move-askdnd.md › The pictures file: every file the backup's fft_pictures name, from askdnd's
    storage, as {"format": "askdnd-pictures/1", "backup_made_at", "files": {key: {"type", "data"}}}."""
    import base64

    from scripts import wv_pictures

    n = _note(db)
    pic = _picture(db, note_id=n.id)
    backup = {"made_at": "2026-12-04T08:35:00+00:00", "tables": {"fft_pictures": [
        {"id": pic.id, "note_id": n.id, "key": pic.key, "safe_key": pic.safe_key},
        {"id": 99, "note_id": n.id, "key": "tool/gone.png", "safe_key": "tool/gone.png"}]}}
    from app import files

    data, missing = wv_pictures.files_of(backup, files.read)
    assert data["format"] == "askdnd-pictures/1" and data["backup_made_at"] == "2026-12-04T08:35:00+00:00"
    assert set(data["files"]) == {pic.key, pic.safe_key} and missing == ["tool/gone.png"]
    assert base64.b64decode(data["files"][pic.key]["data"]) == PNG + b"full" and data["files"][pic.key]["type"] == "image/png"


def test_a_reply_round_trip(db, monkeypatch, stand_in):
    """A player's note goes to Workshop Vibes; there an admin files it as an issue and Claude asks its sender a question;
    askdnd brings both back onto the note (Notes you sent shows them), the player answers, and the answer goes forward
    onto the note there. Then the fix is ready: Does it work now? asks them, and their yes goes forward too."""
    from app.fft import views
    from app.fft.models import FftLine
    from app.models import User

    at(monkeypatch, "wv")
    u = User(email="cole@example.com", name="Cole Player")
    db.add(u)
    db.flush()
    n = _note(db, user_id=u.id)
    db.commit()
    wv._run(db, {"note": n.id})
    number = n.context[wv.NUMBER]
    # (as wv/replies.py answers: only what its sender may read)
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 41, "notes": [{
        "number": number, "askdnd_note": n.id, "person": str(u.id), "state": "filed", "filed_as": "issue", "idea": None,
        "issues": [{"number": 7000, "state": "fixing", "close_reason": "", "close_words": "", "yours": False}],
        "lines": [{"on": "note", "number": number, "place": 1, "who": "claude", "text": "Which coins?", "at": "2026-12-04T10:00:00+00:00"},
                  {"on": "issue", "number": 7000, "place": 1, "who": "admin", "text": "We're on it.", "at": "2026-12-04T10:01:00+00:00"}]}]})
    assert wv._replies_run(db, {}) == {"notes": 1, "lines": 2, "unknown": 0, "skipped": 0, "pending": 0}
    db.refresh(n)
    assert n.state == "filed" and n.issue_id == 7000 and db.get(FftIssue, 7000).state == "fixing"
    assert db.get(FftIssue, 7000).title == "The coins"  # (the team's title never reaches its sender: R2)
    assert sorted(x.text for x in views.sender_lines(db, n)) == ["We're on it.", "Which coins?"]
    assert wv._replies_run(db, {})["lines"] == 0  # (the same lines again: nothing twice)
    assert stand_in.calls[-1][1].endswith("?since=41")
    # the player answers on Notes you sent: it goes forward onto the note in Workshop Vibes
    line = rules.add_line(db, f"user:{u.id}", "The gold ones", note=n, who="sender", user_id=u.id, approved=True)
    db.commit()
    assert wv.lines_out(db) == [line.id]
    wv._line_run(db, {"line": line.id})
    body = stand_in.sent(f"/notes/{number}/lines")[0]
    assert body["text"] == "The gold ones" and body["person"] == {"external_id": str(u.id), "first_name": "Cole"} and "works" not in body
    assert body["askdnd_line"] == line.id  # (what Workshop Vibes de-duplicates on)
    assert wv.lines_out(db) == [] and wv._line_run(db, {"line": line.id}) == {"skipped": True}  # (once)
    # the same words again from Claude are a new line at a new place: they reach the player too
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 43, "notes": [{"number": number, "askdnd_note": n.id, "person": str(u.id),
        "state": "filed", "filed_as": "issue", "issues": [{"number": 7000, "state": "fixing"}],
        "lines": [{"on": "note", "number": number, "place": 3, "who": "claude", "text": "Which coins?"}]}]})
    assert wv._replies_run(db, {})["lines"] == 1
    # the fix is ready for them to try; their yes goes forward
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 45, "notes": [{"number": number, "askdnd_note": n.id, "state": "filed",
        "filed_as": "issue", "issues": [{"number": 7000, "state": "ready", "yours": True, "trying": {"steps": ["Open it."], "expect": "It adds up."}}],
        "lines": []}]})
    wv._replies_run(db, {})
    issue = db.get(FftIssue, 7000)
    assert issue.state == "ready" and issue.confirm_by == u.id
    from app import your_notes

    shown = your_notes.fft_note(db, db.get(FftNote, n.id), u.id)["trying"]  # (Notes you sent: what to try, from the reply)
    assert shown == {"issue": 7000, "steps": ["Open it."], "expect": "It adds up."}
    wv._replies_run(db, {})  # (asked again: confirm_by stays theirs)
    assert db.get(FftIssue, 7000).confirm_by == u.id
    rules.player_confirms(db, f"user:{u.id}", issue, True, user_id=u.id)
    db.commit()
    assert issue.state == "closed" and issue.confirm_by is None  # (theirs no longer, here at once)
    assert wv._replies_run(db, {})["pending"] == 1 and db.get(FftIssue, 7000).state == "closed"  # (an older reply doesn't undo it)
    said = db.scalar(select(FftLine).where(FftLine.note_id == n.id, FftLine.who == "sender").order_by(FftLine.id.desc()))
    wv._line_run(db, {"line": said.id})
    assert stand_in.sent(f"/notes/{number}/lines")[-1]["works"] is True
    assert db.execute(text("SELECT nextval(pg_get_serial_sequence('fft_issues', 'id'))")).scalar() > 7000


def test_replies_about_a_note_from_before_the_move_find_it_by_its_own_number(db, monkeypatch, stand_in):
    at(monkeypatch, None)
    old = _note(db)
    db.commit()
    at(monkeypatch, "wv")
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 3, "notes": [{"number": old.id, "askdnd_note": None, "state": "declined",
        "lines": [{"on": "note", "number": old.id, "place": 1, "who": "admin", "text": "We won't change that."}]},
        {"number": 99999, "askdnd_note": None, "state": "filed", "lines": []}]})
    assert wv._replies_run(db, {}) == {"notes": 1, "lines": 1, "unknown": 1, "skipped": 0, "pending": 0}
    db.refresh(old)
    assert old.state == "declined"


def test_a_reply_that_doesnt_fit_is_skipped_and_reported_and_the_rest_go_on(db, monkeypatch, stand_in):
    at(monkeypatch, None)
    a, b, c = _note(db, user_id=None), _note(db, user_id=None), _note(db, user_id=None)
    db.commit()
    at(monkeypatch, "wv")
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 9, "notes": [
        {"number": a.id, "state": "filed", "filed_as": "a pyramid", "lines": []},  # (a value askdnd can't hold)
        {"number": b.id, "person": "999", "state": "declined", "lines": []},  # (another person's)
        {"number": c.id, "state": "filed", "filed_as": "issue", "issues": [{"number": 7100, "state": "fixing", "close_reason": "x" * 40}], "lines": []},
        {"number": a.id, "state": "declined", "lines": []}]})
    got = wv._replies_run(db, {})
    assert got["skipped"] == 3 and got["notes"] == 1 and len(reported) == 3
    db.refresh(a)
    assert a.state == "declined" and db.get(FftNote, b.id).state == "waiting" and db.get(FftIssue, 7100) is None


def test_a_line_waits_until_its_note_is_in_workshop_vibes(db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    stand_in.down = True
    n = _note(db, user_id=None)
    line = rules.add_line(db, "askdnd", "More words", note=n, who="sender")
    db.commit()
    assert wv._line_run(db, {"line": line.id}) == {"waits": "its note isn't in Workshop Vibes yet"}
    assert wv.lines_out(db) == [line.id]


def test_a_refused_line_is_never_marked_sent_and_keeps_why(db, monkeypatch, stand_in):
    at(monkeypatch, None)
    n = _note(db, user_id=None)
    db.commit()
    at(monkeypatch, "wv")
    line = rules.add_line(db, "askdnd", "More words", note=n, who="sender")
    db.commit()
    stand_in.answers[f"/v1/products/askdnd/notes/{n.id}/lines"] = (422, {"message": "text: needed"})
    assert "422" in wv._line_run(db, {"line": line.id})["refused"]
    assert wv.SENT not in line.context and "422" in line.context[wv.REFUSED] and wv.lines_out(db) == [] and wv.refused(db) == 1


def test_a_staging_sender_is_a_person_of_their_own(db, monkeypatch):
    at(monkeypatch, "wv")
    monkeypatch.setattr(config, "STAGING", True)
    n = _note(db, user_id=None, first_name="Cole")
    m = _note(db, user_id=None, first_name="Cole")
    assert wv.person(n)["external_id"] != wv.person(m)["external_id"]  # (never merged by a first name)
    from app.models import User

    u = User(email="x@example.com", name="Ann")
    db.add(u)
    db.flush()
    assert wv.person(_note(db, user_id=u.id))["external_id"] == f"staging:{u.id}"  # (apart from askdnd.ai's people)


def test_url_and_page_carry_no_email(db, monkeypatch, stand_in):
    at(monkeypatch, "wv")
    n = _note(db, url="/x?who=cole@example.com", page="Cole cole@example.com")
    assert "@" not in wv.payload(db, n)["url"] and "@" not in wv.payload(db, n)["page"]


def test_replies_are_asked_only_in_workshop_vibes(db, monkeypatch, stand_in):
    at(monkeypatch, "moving")
    assert wv._replies_run(db, {}) == {"skipped": True}
    wv.tick(db, 1)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_replies'")).scalar() == 0
    at(monkeypatch, "wv")
    wv.tick(db, 1)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_replies'")).scalar() == 1


@pytest.mark.parametrize("where", ["moving", "wv"])
def test_every_press_on_the_workshop_pages_answers_409_once_moved(admin, db, monkeypatch, where):
    """Every route that changes something on the Workshop's five page routers (feedback, For you and its checks,
    Development, the Roadmap, the item window) answers 409 while the Workshop has moved, and the database is as it was."""
    from app.fft import feedback_page, item_page, roadmap_page, testing_page, work_page

    at(monkeypatch, where)
    paths = sorted({(m, r.path) for mod in (feedback_page, testing_page, work_page, roadmap_page, item_page)
                    for r in mod.router.routes for m in getattr(r, "methods", ()) if m not in ("GET", "HEAD")})
    assert len(paths) > 30
    before = db.execute(text("SELECT count(*) FROM fft_events")).scalar()
    for method, path in paths:
        url = path.replace("{key}", "i1")
        for part in ("note_id", "issue_id", "idea_id", "line_id", "area_id", "item_id", "check_id", "try_id", "question_id", "comment_id", "run_id"):
            url = url.replace("{" + part + ":int}", "1").replace("{" + part + "}", "1")
        r = admin.request(method, url, data={"do": "x"})
        assert r.status_code == 409, (method, path, r.status_code)
    assert db.execute(text("SELECT count(*) FROM fft_events")).scalar() == before


def test_while_moving_brett_s_words_in_chat_are_still_saved(api, db, monkeypatch):
    at(monkeypatch, "moving")
    r = api.post("/api/fft/chat", headers=_as(CLAUDE), json={"words": "Keep going", "session": "s1"})
    assert r.status_code == 200 and r.json()["id"]
    assert api.post(f"/api/fft/chat/{r.json()['id']}", headers=_as(CLAUDE), json={"as": "chat"}).status_code == 409
    assert api.get("/api/fft/inbox", headers=_as(CLAUDE)).status_code == 200  # (read marks keep working)
    at(monkeypatch, "wv")
    assert api.post("/api/fft/chat", headers=_as(CLAUDE), json={"words": "x"}).status_code == 409


def test_the_owner_s_own_note_says_it_goes_straight_in(db, monkeypatch):
    from app.fft import views

    at(monkeypatch, "wv")
    assert views.send_line(db, True, sent=True, owner=True) == "Sent: it goes straight to Claude."
    assert views.send_line(db, True, sent=True) == "Sent: an admin reads it first, then Claude."


def test_nothing_but_askdnd_s_own_addresses_there_is_ever_asked(db, monkeypatch, stand_in, signer):
    """The pause is asked by anyone, signed out: what they send never reaches Workshop Vibes but as a time, and every
    address askdnd asks there is one of its own, at WV_URL's host alone."""
    at(monkeypatch, "wv")
    import time

    stand_in.answers["/v1/products/askdnd/deploys"] = (200, signer(frozen=True, goes=False))
    assert wv.freeze(db, "1764700000")["frozen"] is True  # (its answer, keyed on nothing)
    assert wv.freeze(db, "1764700001")["goes"] is False and len(stand_in.calls) == 1  # (another commit: worked out here, not asked)
    wv._last["at"] = time.monotonic() - wv.OWN_GAP - 1
    wv.freeze(db, "1764700002")  # (while paused, a commit's own question, now and then: issue 110)
    wv._last["at"] = time.monotonic() - wv.OWN_GAP - 1
    wv.freeze(db, "../../other?x=1#")  # (not a time: no question of its own)
    assert [u for _, u, _, _ in stand_in.calls] == [WV + "/v1/products/askdnd/deploys", WV + "/v1/products/askdnd/deploys?merged=1764700002"]
    for bad in ("/v1/products/other/notes", "/v1/products/askdnd/notes/../../x", "/v1/products/askdnd/jobs/A%2F"):
        with pytest.raises(ValueError):
            wv.request("GET", bad)
    with pytest.raises(wv.Refused):
        wv.job("mini", "../notes", {})



def test_a_missing_key_is_said_where_the_runbook_looks(api, db, monkeypatch, stand_in):
    """Without WV_DEPLOYS_PUBLIC_KEY no pause answer can be checked, so deploys never pause (Brett's pick stands): `GET
    home` says so, Backstage's Overview says so, and Sentry hears it once an hour."""
    at(monkeypatch, "wv")
    monkeypatch.delenv("WV_DEPLOYS_PUBLIC_KEY", raising=False)
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    problems = api.get("/api/fft/home", headers=_as(CLAUDE)).json()["problems"]
    assert any("WV_DEPLOYS_PUBLIC_KEY" in p for p in problems)
    assert wv.freeze(db) == {"frozen": False, "goes": True, "from": "none"} and len(reported) == 1 and not stand_in.calls
    wv._last.update(at=0.0, got=None)
    wv.freeze(db)
    assert len(reported) == 1  # (once an hour)
    at(monkeypatch, None)
    assert api.get("/api/fft/home", headers=_as(CLAUDE)).json()["problems"] == []


def test_overview_says_what_is_missing(admin, db, monkeypatch):
    at(monkeypatch, "wv")
    monkeypatch.delenv("WV_DEPLOYS_PUBLIC_KEY", raising=False)
    assert "WV_DEPLOYS_PUBLIC_KEY" in admin.get("/manage/askdnd").text


def test_a_deploy_while_moving_waits_for_workshop_vibes(db, monkeypatch, stand_in):
    from app import main

    at(monkeypatch, "moving")
    monkeypatch.setattr(config, "running_version", lambda: "def456")
    monkeypatch.setattr(main, "SessionLocal", lambda: _Same(db))
    released = []
    monkeypatch.setattr("app.fft.rules.release_live", lambda *a, **k: released.append(a) or {"live": []})
    main.release_now()
    assert not released and not stand_in.calls  # (never released here: it would come after the copy's backup)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_deploy'")).scalar() == 0
    at(monkeypatch, "wv")
    wv.tick(db, 1)
    assert db.execute(text("SELECT payload FROM jobs WHERE kind = 'wv_deploy'")).scalars().all() == [{"commit": "def456"}]
    wv.tick(db, 2)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_deploy'")).scalar() == 1  # (once)


@pytest.mark.parametrize("status", [409, 403])
def test_a_line_workshop_vibes_refuses_for_good_is_never_sent_again(db, monkeypatch, stand_in, status):
    """On a sender's line, 409 (the note was declined, or no fix of theirs to confirm) and 403 (not its sender) are
    Workshop Vibes' answer, not a busy moment: kept on the line with why and counted, never swept again. 429 still waits."""
    at(monkeypatch, None)
    n = _note(db, user_id=None)
    db.commit()
    at(monkeypatch, "wv")
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    line = rules.add_line(db, "askdnd", "It works now.", note=n, who="sender")
    db.commit()
    stand_in.answers[f"/v1/products/askdnd/notes/{n.id}/lines"] = (429, {"message": "slow down"})
    with pytest.raises(jobs.Expected):
        wv._line_run(db, {"line": line.id})
    assert wv.lines_out(db) == [line.id]
    stand_in.answers[f"/v1/products/askdnd/notes/{n.id}/lines"] = (status, {"error": "not_sender" if status == 403 else "stale"})
    assert str(status) in wv._line_run(db, {"line": line.id})["refused"]
    assert wv.lines_out(db) == [] and wv.refused(db) == 1 and reported == [f"refused line {line.id}"]
    assert wv.sweep(db) == 0 and db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_line' AND state = 'queued'")).scalar() <= 1
