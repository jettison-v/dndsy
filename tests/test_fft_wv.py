"""askdnd's Workshop lives in Workshop Vibes (Roadmap item 14, step 7; item 64: the only home; app/fft/host.py,
app/fft/wv.py): the old Workshop pages open the same page there; notes are saved here and forwarded, replies come back,
the pause is Workshop Vibes', the deploy and the Mac Mini's and GitHub's job reports go there. Nothing is forwarded
while WV_URL isn't set (the rest of the suite runs that way). A stand-in Workshop Vibes answers (tests never reach the
internet)."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import config, jobs
from app.db import get_db
from app.fft import host, rules, wv
from app.fft.models import NoteIssue, SentNote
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
            got = self.answers[path]
            return got(url) if callable(got) else got  # (an answer worked out from what was asked)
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
    for k, v in (("WV_URL", WV), ("WV_PRODUCT_KEY", "wv_product"), ("WV_GITHUB_KEY", "wv_github"), ("WV_RUNNER_KEY", "wv_runner"),
                 ("RAILWAY_GIT_COMMIT_SHA", "abc123")):  # (askdnd.ai: deployed, so it talks to Workshop Vibes)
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


def _note(db, **kw) -> SentNote:
    return rules.send_note(db, **({"user_id": None, "first_name": "Cole Player", "role": "player", "kind": "problem", "text": "The coins",
                                   "url": "/characters/1", "page": "Cole · Battle", "context": {"page": "Cole · Battle"}} | kw))


def _old_note(db, **kw) -> SentNote:
    """A note from before the move: copied into Workshop Vibes under its own number, never in the outbox."""
    n = _note(db, **kw)
    n.context = {k: v for k, v in n.context.items() if k != wv.OUTBOX}
    db.flush()
    return n


# ------------------------------------------------------------------ the setting


def test_nothing_reads_the_old_setting():
    """WORKSHOP's other choices are gone (Roadmap item 64): Workshop Vibes is the only home, and nothing reads it."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    assert [p.name for p in (root / "app").rglob("*.py") if '"WORKSHOP"' in p.read_text()] == []
    assert not hasattr(host, "home") and not hasattr(host, "moved")


def test_each_workshop_page_has_its_page_in_workshop_vibes(monkeypatch):
    monkeypatch.setenv("WV_URL", WV + "/")
    assert host.wv_page("/manage/for-you") == WV + "/p/askdnd/for-you"
    assert host.wv_page("/manage/workshop") == WV + "/p/askdnd/for-you"  # (Backstage's one link, Dec 4)
    assert host.wv_page("/manage/testing/round") == WV + "/p/askdnd/for-you"
    assert host.wv_page("/manage/feedback") == WV + "/p/askdnd/feedback"
    assert host.wv_page("/c/main/manage/work/12") == WV + "/p/askdnd/development/plans/12"
    assert host.wv_page("/manage/work") == WV + "/p/askdnd/development"
    assert host.wv_page("/manage/roadmap/14") == WV + "/p/askdnd/roadmap/14"
    assert host.wv_page("/manage/item/i7") == WV + "/p/askdnd/item/i7"
    assert host.wv_page("/manage/documents") == WV + "/p/askdnd/documents"
    assert host.wv_page("/manage/documents/mockups-checkout") == WV + "/p/askdnd/documents/mockups-checkout"
    assert host.wv_page("/manage/documents/f/abc/index.html") is None  # (the sealed frame's files aren't pages)
    assert host.wv_page("/manage/accounts") is None and host.wv_page("/manage/workspace") is None


# ------------------------------------------------------------------ held while there is nowhere to send it


def test_in_workshop_vibes_each_workshop_page_opens_there(admin, db, monkeypatch):
    """askdnd's old Workshop pages are gone: each address, Documents too, sends the admin to the same page in Workshop
    Vibes (Brett, Dec 3: the old pages confused him), under a campaign's address too."""
    monkeypatch.setenv("WV_URL", WV)
    for path, there in (("/manage/for-you", "/p/askdnd/for-you"), ("/manage/workshop", "/p/askdnd/for-you"), ("/manage/feedback", "/p/askdnd/feedback"),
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
    from app.importer import import_bundle

    import_bundle(db, {"campaign": {"slug": "main", "name": "The Lost Mine"}})
    db.flush()
    r = admin.get("/c/main/manage/work/12", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == WV + "/p/askdnd/development/plans/12"
    for piece in ("/manage/for-you/count", "/manage/testing/card?at=/", "/manage/feedback/pictures/1", "/manage/for-you/usage", "/manage/item/zz"):
        r = admin.get(piece, headers={"HX-Request": "true"}, follow_redirects=False)  # (what other pages fetched is gone, never forwarded)
        assert r.status_code == 404 and "hx-redirect" not in r.headers and "location" not in r.headers, (piece, r.status_code)
    assert admin.post("/manage/roadmap", data={"do": "new", "title": "x"}).status_code == 405  # (nothing to change here)


def test_with_no_address_an_old_workshop_page_is_not_found(admin, monkeypatch):
    """With WV_URL missing there's nowhere to send anyone (your own computer, the tests): the old pages are Not found,
    saying why, never a link to askdnd's own /p/…; Documents still opens the repo's copies."""
    monkeypatch.delenv("WV_URL", raising=False)
    r = admin.get("/manage/work", follow_redirects=False)
    assert r.status_code == 404 and "WV_URL" in r.text and "/p/askdnd/" not in r.text
    assert host.wv_page("/manage/work") is None
    assert admin.get("/manage/documents", follow_redirects=False).status_code == 200


def test_signed_out_a_workshop_page_goes_to_workshop_vibes_which_asks_for_sign_in(api, monkeypatch):
    """Signed out, a Workshop page sends the person on to Workshop Vibes, which asks them to sign in itself: askdnd
    says nothing but the page's address there."""
    monkeypatch.setenv("WV_URL", WV)
    r = api.get("/manage/roadmap", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == WV + "/p/askdnd/roadmap"


def test_a_note_sent_with_no_address_is_held_and_never_filed_here(db, monkeypatch, stand_in):
    monkeypatch.delenv("WV_URL")
    mine = _note(db, role="admin", first_name="Brett")
    assert mine.state == "waiting" and mine.issue_id is None  # (an admin's own waits too: decision 6)
    assert mine.context[wv.OUTBOX] is True and not stand_in.calls  # (held: nowhere to send it)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_note'")).scalar() == 0
    assert not wv.enabled() and wv.sweep(db) == 0
    monkeypatch.setenv("WV_URL", WV)
    assert wv.enabled() and wv.sweep(db) == 1  # (once there's an address, the held note goes)
    monkeypatch.setattr(config, "STAGING", True)
    assert not wv.enabled()  # (staging never sends there itself: its notes go through askdnd.ai's relay)


# ------------------------------------------------------------------ wv: notes forwarded


def test_claudes_api_is_in_workshop_vibes_but_for_its_exceptions(api, db, monkeypatch, stand_in):
    assert api.get("/api/fft/inbox", headers=_as(CLAUDE)).status_code == 404
    assert api.post("/api/fft/chat", headers=_as(CLAUDE), json={"words": "hi"}).status_code == 404
    home = api.get("/api/fft/home", headers=_as(CLAUDE)).json()
    assert home == {"home": "wv", "wv_url": WV, "product": "askdnd", "problems": [
        "WV_DEPLOYS_PUBLIC_KEY isn't set: no pause answer can be checked, so deploys never pause"]}
    assert api.get("/api/fft/home").status_code == 404  # (no key: no API)
    assert api.post("/api/fft/jobs/nightly", headers=_as(CLAUDE), json={"result": "ok"}).status_code == 409  # (Claude's own: through wv)


def test_a_note_is_saved_here_and_forwarded_with_workshop_vibes_number(db, monkeypatch, stand_in):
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


def test_a_note_taken_without_a_number_is_tried_again_its_lines_waiting(db, stand_in):
    """The review of #640: an answer with no number was kept as the note's number (None), so its lines counted as
    ready, and each sweep queued them again for good. It's taken as no answer: tried again, its lines waiting."""
    n = _note(db, user_id=None)
    db.commit()
    stand_in.answers["/v1/products/askdnd/notes"] = (201, {"ok": True})
    with pytest.raises(jobs.Expected):
        wv._run(db, {"note": n.id})
    db.rollback()
    line = rules.add_line(db, "askdnd", "More words", note=n)
    db.commit()
    db.refresh(n)
    assert wv.NUMBER not in n.context and wv.lines_out(db, n.id) == [] and line.id


def test_workshop_vibes_down_keeps_the_note_and_the_sweep_sends_it_later(db, monkeypatch, stand_in):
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

    body = {"text": "Rest wraps", "kind": "problem", "url": "/party", "html": "<main></main>", "context": {"page": "Party"}, "pictures": []}
    r = admin.post("/feedback", json=body)
    assert r.status_code == 200 and r.json()["said"] == "Sent: it goes straight to Claude."  # (the owner's own)
    n = db.get(SentNote, r.json()["id"])
    assert n.state == "waiting" and db.scalar(select(NoteIssue)) is None  # (filed there, never here)
    set_role(db, "player@example.com", "player")
    admin.post("/manage/accounts/feedback", data={"email": "player@example.com", "on": "1"})
    access.invalidate()
    r = player.post("/feedback", json=body)
    assert r.status_code == 200 and r.json()["waits"] is True and r.json()["said"] == "Sent: an admin reads it first, then Claude."
    assert wv.outbox(db) == [n.id, r.json()["id"]]


def test_the_relay_still_takes_a_note_and_forwards_it(api, db, monkeypatch, stand_in):
    monkeypatch.setenv("FFT_RELAY_KEY", "r" * 40)
    r = api.post("/api/fft/relay", headers=_as("r" * 40), json={"first_name": "Cole", "role": "player", "kind": "problem", "text": "Hi"})
    assert r.status_code == 200 and r.json()["waits"] is True
    assert wv.outbox(db) == [r.json()["id"]]


def test_no_email_ever_goes_to_workshop_vibes(db, monkeypatch, stand_in):
    """A standing rule (step 7, the plan's People; T2): Workshop Vibes is sent askdnd's id for a person and a first name,
    never an email or a full name, wherever one might hide (the context, a viewing-as, the page as drawn)."""
    from app.fft import views
    from app.models import User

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
    r = api.post("/api/fft/jobs/nightly", headers=_as(MINI), json={"result": "failed", "words": "Seat 2 stuck"})
    assert r.status_code == 200
    method, url, body, key = stand_in.calls[-1]
    assert url == WV + "/v1/products/askdnd/jobs/nightly" and key == "wv_runner" and body == {"result": "failed", "words": "Seat 2 stuck"}
    api.post("/api/fft/jobs/drift", headers=_as(api.github), json={"result": "ok"})
    assert stand_in.calls[-1][3] == "wv_github"
    assert api.post("/api/fft/jobs/drift", headers=_as(MINI), json={"result": "ok"}).status_code == 403  # (still only its own)
    assert db.execute(text("SELECT count(*) FROM note_events WHERE kind = 'job_ran'")).scalar() == 0
    stand_in.down = True
    assert api.post("/api/fft/jobs/nightly", headers=_as(MINI), json={"result": "ok"}).status_code == 502


def test_the_mac_minis_try_at_a_check_goes_on_with_the_runner_key(api, stand_in):
    """WV issue 250 (Dec 16): the Mini reports its go at a runner check through askdnd, as its job reports, so it needs
    no Workshop Vibes key of its own."""
    r = api.post("/api/fft/runner/tries", headers=_as(MINI), json={"check": 163, "result": "passed", "words": "9 of 9", "app_version": "0.15.0"})
    assert r.status_code == 200, r.text
    method, url, body, key = stand_in.calls[-1]
    assert (method, url, key) == ("POST", WV + "/v1/products/askdnd/runner/tries", "wv_runner")
    assert body == {"check": 163, "result": "passed", "words": "9 of 9", "app_version": "0.15.0"}
    assert api.post("/api/fft/runner/tries", headers=_as(CLAUDE), json={"check": 163, "result": "passed"}).status_code == 403
    assert api.post("/api/fft/runner/tries", headers=_as(api.github), json={"check": 163, "result": "passed"}).status_code == 403
    assert api.post("/api/fft/runner/tries", json={"check": 163, "result": "passed"}).status_code == 404
    for bad in ({"check": "163", "result": "passed"}, {"check": 163, "result": "ok"}, {"check": True, "result": "passed"}, {"check": 0, "result": "cant"}, {"check": 10**9, "result": "passed"}):
        r = api.post("/api/fft/runner/tries", headers=_as(MINI), json=bad)
        assert r.status_code == 422 and "Workshop Vibes" not in r.json()["detail"]  # (askdnd's own refusal)
    for status in (403, 409):  # (its answer about this check, never read as an outage: issue 408)
        stand_in.answers["/v1/products/askdnd/runner/tries"] = (status, {"error": {"code": "no", "message": "That check isn't for a runner."}})
        r = api.post("/api/fft/runner/tries", headers=_as(MINI), json={"check": 163, "result": "passed"})
        assert r.status_code == status and "refused it" in r.json()["detail"]
    stand_in.down = True
    assert api.post("/api/fft/runner/tries", headers=_as(MINI), json={"check": 163, "result": "passed"}).status_code == 502


def test_the_deploy_posts_its_commit_to_workshop_vibes_as_a_job(db, monkeypatch, stand_in):
    from app import main

    monkeypatch.setattr(config, "running_version", lambda: "abc123")
    monkeypatch.setattr(main, "SessionLocal", lambda: _Same(db))
    main.release_to_wv()
    main.release_to_wv()  # (once per commit)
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

    monkeypatch.setattr(sentry_in, "FETCH", lambda: [{"id": "9", "title": "KeyError", "count": 3, "permalink": "https://s/9"}])
    made = sentry_in.run(db)
    n = db.get(SentNote, made[0])
    assert n.context["app"] == "sentry" and "KeyError" in n.text and db.scalar(select(NoteIssue)) is None
    monkeypatch.setattr(speed, "week", lambda db: [{"method": "GET", "route": "/party", "p90_ms": 1500, "avg_ms": 400, "count": 90}])
    got = speed.review(db)
    note = db.get(SentNote, got["notes"][0])
    assert note.context["app"] == "speed" and "/party" in note.text and "issues" not in got
    wv._run(db, {"note": note.id})
    assert stand_in.sent("/notes")[-1]["person"] == {"external_id": "app:speed", "first_name": "askdnd"}


def test_the_dms_tool_corrections_go_as_a_note(admin, db, monkeypatch, stand_in):
    """The DM's tool corrections (Backstage › Tool corrections) are one note, forwarded; an admin files it in Workshop
    Vibes, and the page says it went, until a correction changes."""
    from app.models import ToolCorrection

    db.add(ToolCorrection(ref="spell:Healing Word", field="cost", value="Action", reason="A bonus action on the sheet"))
    db.flush()
    monkeypatch.setattr("app.tool_corrections_pages._split", lambda db, overrides, sheets: {"open": overrides})
    assert admin.post("/manage/tool-corrections/send", follow_redirects=False).status_code == 303
    note = db.scalar(select(SentNote).where(SentNote.url == "/manage/tool-corrections"))
    assert note.issue_id is None and note.state == "waiting" and wv.outbox(db) == [note.id]
    admin.post("/manage/tool-corrections/send")  # (a second press sends nothing more)
    assert len(list(db.scalars(select(SentNote.id).where(SentNote.url == "/manage/tool-corrections")))) == 1


def test_badges_digest_and_documents_leave_the_workshop_to_workshop_vibes(admin, db, monkeypatch):
    from app.importer import import_bundle

    import_bundle(db, {"campaign": {"slug": "main", "name": "The Lost Mine"}})

    _note(db)
    db.commit()
    assert "feedback" not in admin.get("/c/main/manage/counts").json() and "for-you" not in admin.get("/c/main/manage/counts").json()
    monkeypatch.setenv("WV_URL", WV)  # (Overview's Workshop Vibes card shows where askdnd knows its address)
    assert "In Workshop Vibes" in admin.get("/manage/askdnd").text


def test_the_sweep_is_quiet_unless_wv_url_is_set(db, monkeypatch, stand_in):
    monkeypatch.delenv("WV_URL")
    _note(db)
    assert not wv.enabled() and wv.sweep(db) == 0
    monkeypatch.setenv("WV_URL", WV)
    assert wv.enabled()
    db.execute(text("UPDATE sent_notes SET created_at = created_at - interval '1 day'"))
    assert rules.now() - timedelta(days=2) < rules.now()  # (no clock: the sweep takes every held note, whenever sent)
    assert wv.sweep(db) == 1


# ------------------------------------------------------------------ pictures go with a note; replies come back


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _picture(db, note_id=None, line_id=None, safe=True):
    from app import files
    from app.fft.models import NotePicture

    full = files.put(db, None, PNG + b"full", "image/png")
    safe_key = files.put(db, None, PNG + b"safe", "image/png") if safe else full
    pic = NotePicture(note_id=note_id, line_id=line_id, kind="page", key=full, safe_key=safe_key)
    db.add(pic)
    db.flush()
    return pic


def test_a_forwarded_note_carries_its_pictures(db, monkeypatch, stand_in):
    import base64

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


def test_a_reply_round_trip(db, monkeypatch, stand_in):
    """A player's note goes to Workshop Vibes; there an admin files it as an issue and Claude asks its sender a question;
    askdnd brings both back onto the note (Notes you sent shows them), the player answers, and the answer goes forward
    onto the note there. Then the fix is ready: Does it work now? asks them, and their yes goes forward too."""
    from app.fft import views
    from app.fft.models import NoteLine
    from app.models import User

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
    assert n.state == "filed" and n.issue_id == 7000 and db.get(NoteIssue, 7000).state == "fixing"
    assert not hasattr(db.get(NoteIssue, 7000), "title")  # (the team's title is never kept here: R2)
    assert sorted(x.text for x in views.sender_lines(db, n)) == ["We're on it.", "Which coins?"]
    assert wv._replies_run(db, {})["lines"] == 0  # (the same lines again: nothing twice)
    assert stand_in.calls[-1][1].endswith("?since=41")
    # the player answers on Notes you sent: it goes forward onto the note in Workshop Vibes
    line = rules.add_line(db, f"user:{u.id}", "The gold ones", note=n, approved=True)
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
    issue = db.get(NoteIssue, 7000)
    assert issue.state == "ready" and issue.confirm_by == u.id
    from app import your_notes

    shown = your_notes.fft_note(db, db.get(SentNote, n.id), u.id)["trying"]  # (Notes you sent: what to try, from the reply)
    assert shown == {"issue": 7000, "steps": ["Open it."], "expect": "It adds up."}
    wv._replies_run(db, {})  # (asked again: confirm_by stays theirs)
    assert db.get(NoteIssue, 7000).confirm_by == u.id
    rules.player_confirms(db, f"user:{u.id}", issue, True, user_id=u.id)
    db.commit()
    assert issue.state == "closed" and issue.confirm_by is None  # (theirs no longer, here at once)
    assert wv._replies_run(db, {})["pending"] == 1 and db.get(NoteIssue, 7000).state == "closed"  # (an older reply doesn't undo it)
    said = db.scalar(select(NoteLine).where(NoteLine.note_id == n.id, NoteLine.who == "sender").order_by(NoteLine.id.desc()))
    wv._line_run(db, {"line": said.id})
    assert stand_in.sent(f"/notes/{number}/lines")[-1]["works"] is True
    assert db.execute(text("SELECT pg_get_serial_sequence('note_issues', 'id')")).scalar() is None  # (Workshop Vibes' numbers: none of askdnd's)


def test_replies_about_a_note_from_before_the_move_find_it_by_its_own_number(db, monkeypatch, stand_in):
    old = _old_note(db)
    db.commit()
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 3, "notes": [{"number": old.id, "askdnd_note": None, "state": "declined",
        "lines": [{"on": "note", "number": old.id, "place": 1, "who": "admin", "text": "We won't change that."}]},
        {"number": 99999, "askdnd_note": None, "state": "filed", "lines": []}]})
    assert wv._replies_run(db, {}) == {"notes": 1, "lines": 1, "unknown": 1, "skipped": 0, "pending": 0}
    db.refresh(old)
    assert old.state == "declined"


def test_two_notes_on_one_issue_both_read_its_lines_to_senders(db, monkeypatch, stand_in):
    """Two senders' notes filed as one issue in Workshop Vibes: a line on the issue meant for its senders reaches both,
    once (Notes you sent), and the issue is mirrored once, under Workshop Vibes' number."""
    from app.fft import views
    from app.models import User

    cole, lee = User(email="cole@example.com", name="Cole"), User(email="lee@example.com", name="Lee")
    db.add_all([cole, lee])
    db.flush()
    a, b = _old_note(db, user_id=cole.id), _old_note(db, user_id=lee.id, text="The gold coins")
    db.commit()
    said = [{"on": "issue", "number": 7300, "place": 1, "who": "claude", "text": "Fixing both of yours."}]
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 5, "notes": [
        {"number": n.id, "state": "filed", "filed_as": "issue", "issues": [{"number": 7300, "state": "fixing"}], "lines": said} for n in (a, b)]})
    assert wv._replies_run(db, {})["lines"] == 1  # (one line on the issue, not one per note)
    assert [x.text for x in views.sender_lines(db, a)] == [x.text for x in views.sender_lines(db, b)] == ["Fixing both of yours."]
    assert db.scalar(select(SentNote.issue_id).where(SentNote.id == b.id)) == 7300 and db.get(NoteIssue, 7300).state == "fixing"


def test_a_reply_that_doesnt_fit_is_skipped_and_reported_and_the_rest_go_on(db, monkeypatch, stand_in):
    a, b, c = _old_note(db, user_id=None), _old_note(db, user_id=None), _old_note(db, user_id=None)
    db.commit()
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
    assert a.state == "declined" and db.get(SentNote, b.id).state == "waiting" and db.get(NoteIssue, 7100) is None


def _line_jobs(db, line_id: int) -> int:
    return db.execute(text("SELECT count(*) FROM jobs WHERE dedup_key = :k"), {"k": f"wv:line:{line_id}"}).scalar()


def test_a_line_waits_until_its_note_is_in_workshop_vibes(db, monkeypatch, stand_in):
    """Issue 344: a line on a note not yet in Workshop Vibes isn't queued (each sweep queued it again, its job finding
    nothing to do); it goes as soon as its note has its number there."""
    stand_in.down = True
    n = _note(db, user_id=None)
    line = rules.add_line(db, "askdnd", "More words", note=n)
    db.commit()
    assert wv._line_run(db, {"line": line.id}) == {"waits": "its note isn't in Workshop Vibes yet"}
    assert wv.lines_out(db) == [] and wv.has_unsent(db, n.id)
    wv.sweep(db)
    assert _line_jobs(db, line.id) == 0
    stand_in.down = False
    assert "number" in wv._run(db, {"note": n.id})
    assert wv.lines_out(db) == [line.id] and _line_jobs(db, line.id) == 1  # (queued with its note's sending)
    assert wv._line_run(db, {"line": line.id}) == {"note": n.context[wv.NUMBER]} and wv.lines_out(db) == []


def test_a_refused_notes_lines_wait_with_it_and_its_refusal_is_said_once(db, monkeypatch, stand_in):
    """Issue 344: a refused note's lines were queued every 5 minutes for good. They wait with it (counted on Overview
    with the note), its refusal is reported once, and once it's put right and sent again, they go too."""
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    n = _note(db, user_id=None)
    db.commit()
    stand_in.answers["/v1/products/askdnd/notes"] = (422, {"message": "text: too long"})
    assert "422" in wv._run(db, {"note": n.id})["refused"]
    line = rules.add_line(db, "askdnd", "More words", note=n)
    db.commit()
    for _ in range(3):  # (sweep after sweep: nothing queued, nothing said again)
        assert wv.sweep(db) == 0
    assert _line_jobs(db, line.id) == 0 and reported == [f"refused note {n.id}"] and wv.refused(db) == 1
    del stand_in.answers["/v1/products/askdnd/notes"]
    assert wv.requeue(db) == 1
    assert "number" in wv._run(db, {"note": n.id}) and _line_jobs(db, line.id) == 1 and wv.refused(db) == 0


def test_a_refused_replies_question_is_said_once_kept_and_asked_hourly(admin, db, monkeypatch, stand_in):
    """Issue 344: a 4xx on the replies' question went to Sentry every minute. It's reported once (again only when the
    refusal changes), kept where Overview and the live report say it, asked again hourly, and forgotten once answered."""
    from datetime import UTC, datetime, timedelta

    from app import report

    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    monkeypatch.setattr(wv, "problems", list)
    asked = lambda: db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_replies'")).scalar()
    stand_in.answers["/v1/products/askdnd/notes"] = (404, {"error": "no_such_product"})
    assert "404" in wv._replies_run(db, {})["refused"]
    assert "404" in wv._replies_run(db, {})["refused"]
    assert reported == ["refused the replies' question"]  # (once)
    got = wv.replies_refused(db)
    assert got["status"] == 404 and got["since"]
    card = admin.get("/manage/askdnd").text.split('data-card="workshop"')[1].split("</a>")[0]
    assert 'data-state="trouble"' in card and "replies" in card
    assert any("refused since" in x and "(404)" in x for x in report.lines(db))
    wv.tick(db, 1)
    assert asked() == 0  # (asked a moment ago: not again this minute)
    clock = datetime.now(UTC) + timedelta(seconds=wv.REFUSED_ASK_SECONDS + 1)
    monkeypatch.setattr(wv, "_now", lambda: clock)
    wv.tick(db, 1)
    assert asked() == 1  # (an hour on: asked again)
    stand_in.down = True  # (no answer this time: still hourly, not each minute after)
    with pytest.raises(jobs.Expected):
        wv._replies_run(db, {})
    stand_in.down = False
    db.execute(text("UPDATE jobs SET state = 'failed' WHERE kind = 'wv_replies'"))
    wv.tick(db, 1)
    assert asked() == 1
    stand_in.answers["/v1/products/askdnd/notes"] = (422, {"error": "bad cursor"})  # (another refusal: said again)
    wv._replies_run(db, {})
    assert reported == ["refused the replies' question"] * 2 and wv.replies_refused(db)["status"] == 422
    stand_in.answers["/v1/products/askdnd/notes"] = (200, {"cursor": 5, "notes": []})
    wv._replies_run(db, {})
    assert wv.replies_refused(db) is None  # (answered: back to each minute)
    db.execute(text("UPDATE jobs SET state = 'done' WHERE kind = 'wv_replies'"))
    wv.tick(db, 1)
    assert asked() == 2


def test_a_refused_line_is_never_marked_sent_and_keeps_why(db, monkeypatch, stand_in):
    n = _old_note(db, user_id=None)
    db.commit()
    line = rules.add_line(db, "askdnd", "More words", note=n)
    db.commit()
    stand_in.answers[f"/v1/products/askdnd/notes/{n.id}/lines"] = (422, {"message": "text: needed"})
    assert "422" in wv._line_run(db, {"line": line.id})["refused"]
    assert wv.SENT not in line.context and "422" in line.context[wv.REFUSED] and wv.lines_out(db) == [] and wv.refused(db) == 1


def test_a_staging_sender_is_a_person_of_their_own(db, monkeypatch):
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
    n = _note(db, url="/x?who=cole@example.com", page="Cole cole@example.com")
    assert "@" not in wv.payload(db, n)["url"] and "@" not in wv.payload(db, n)["page"]


def test_replies_are_asked_only_while_wv_url_is_set(db, monkeypatch, stand_in):
    monkeypatch.delenv("WV_URL")
    wv.tick(db, 1)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_replies'")).scalar() == 0
    monkeypatch.setenv("WV_URL", WV)
    wv.tick(db, 1)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_replies'")).scalar() == 1


def test_the_owner_s_own_note_says_it_goes_straight_in(db, monkeypatch):
    from app.fft import views

    assert views.send_line(sent=True, owner=True) == "Sent: it goes straight to Claude."
    assert views.send_line(sent=True) == "Sent: an admin reads it first, then Claude."


def test_nothing_but_askdnd_s_own_addresses_there_is_ever_asked(db, monkeypatch, stand_in, signer):
    """The pause is asked by anyone, signed out: what they send never reaches Workshop Vibes but as a time, and every
    address askdnd asks there is one of its own, at WV_URL's host alone."""
    stand_in.answers["/v1/products/askdnd/deploys"] = (200, signer(frozen=True, goes=False))
    assert wv.freeze(db)["frozen"] is True  # (its answer, keyed on nothing)
    assert wv.freeze(db, "../../other?x=1#")["goes"] is False and len(stand_in.calls) == 1  # (not a time: no question of its own)
    mine = _recent()
    stand_in.answers["/v1/products/askdnd/deploys"] = (200, signer(frozen=True, goes=True, merged=mine))
    assert wv.freeze(db, mine)["goes"] is True  # (while paused, a commit's own question: issue 110)
    assert [u for _, u, _, _ in stand_in.calls] == [WV + "/v1/products/askdnd/deploys", WV + f"/v1/products/askdnd/deploys?merged={mine}"]
    for bad in ("/v1/products/other/notes", "/v1/products/askdnd/notes/../../x", "/v1/products/askdnd/jobs/A%2F"):
        with pytest.raises(ValueError):
            wv.request("GET", bad)
    with pytest.raises(wv.Refused):
        wv.job("mini", "../notes", {})



def test_a_missing_key_is_said_where_the_runbook_looks(api, db, monkeypatch, stand_in):
    """Without WV_DEPLOYS_PUBLIC_KEY no pause answer can be checked, so deploys never pause (Brett's pick stands): `GET
    home` says so, Backstage's Overview says so, and Sentry hears it once an hour."""
    monkeypatch.delenv("WV_DEPLOYS_PUBLIC_KEY", raising=False)
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    problems = api.get("/api/fft/home", headers=_as(CLAUDE)).json()["problems"]
    assert any("WV_DEPLOYS_PUBLIC_KEY" in p for p in problems)
    assert wv.freeze(db) == {"frozen": False, "goes": True, "from": "none"} and len(reported) == 1 and not stand_in.calls
    wv._last.update(at=0.0, got=None)
    wv.freeze(db)
    assert len(reported) == 1  # (once an hour)
    monkeypatch.setenv("WV_DEPLOYS_PUBLIC_KEY", "k")
    assert api.get("/api/fft/home", headers=_as(CLAUDE)).json()["problems"] == []
    monkeypatch.delenv("WV_URL")
    assert "WV_URL isn't set" in wv.problems()  # (askdnd.ai without it is trouble)
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA")
    assert wv.problems() == []  # (your own computer: it isn't meant to talk to Workshop Vibes)
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "abc123")
    monkeypatch.setattr(config, "STAGING", True)
    assert wv.problems() == []  # (staging never talks to Workshop Vibes: nothing missing there)
    monkeypatch.delenv("WV_DEPLOYS_PUBLIC_KEY")
    wv._told.clear()
    wv._last.update(at=0.0, got=None)
    assert wv.freeze(db)["frozen"] is False and len(reported) == 1  # (nor does Sentry hear of it from there: issue 459)


def test_overview_says_what_is_missing(admin, db, monkeypatch):
    """askdnd.ai says what it lacks on Overview; your own computer, which never talks to Workshop Vibes (even with
    WV_URL in its .env), says nothing."""
    monkeypatch.delenv("WV_DEPLOYS_PUBLIC_KEY", raising=False)
    monkeypatch.setenv("WV_URL", WV)  # (as your own computer's .env may have it, for the shim)
    assert "WV_DEPLOYS_PUBLIC_KEY" not in admin.get("/manage/askdnd").text
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "abc123")
    assert "WV_DEPLOYS_PUBLIC_KEY" in admin.get("/manage/askdnd").text


@pytest.mark.parametrize("status", [409, 403])
def test_a_line_workshop_vibes_refuses_for_good_is_never_sent_again(db, monkeypatch, stand_in, status):
    """On a sender's line, 409 (the note was declined, or no fix of theirs to confirm) and 403 (not its sender) are
    Workshop Vibes' answer, not a busy moment: kept on the line with why and counted, never swept again. 429 still waits."""
    n = _old_note(db, user_id=None)
    db.commit()
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    line = rules.add_line(db, "askdnd", "It works now.", note=n)
    db.commit()
    stand_in.answers[f"/v1/products/askdnd/notes/{n.id}/lines"] = (429, {"message": "slow down"})
    with pytest.raises(jobs.Expected):
        wv._line_run(db, {"line": line.id})
    assert wv.lines_out(db) == [line.id]
    stand_in.answers[f"/v1/products/askdnd/notes/{n.id}/lines"] = (status, {"error": "not_sender" if status == 403 else "stale"})
    assert str(status) in wv._line_run(db, {"line": line.id})["refused"]
    assert wv.lines_out(db) == [] and wv.refused(db) == 1 and reported == [f"refused line {line.id}"]
    assert wv.sweep(db) == 0 and db.execute(text("SELECT count(*) FROM jobs WHERE kind = 'wv_line' AND state = 'queued'")).scalar() <= 1


def test_your_own_computer_never_talks_to_workshop_vibes_even_with_its_address(db, monkeypatch, stand_in):
    """A standing rule (the review of #620): a local copy of beta has real players' ids; with WV_URL in its .env (the
    shim's) it still keeps every note in its outbox, asks for no replies and reports no deploy. Only askdnd.ai,
    deployed, talks to Workshop Vibes."""
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA")
    note = _note(db, role="player", first_name="Lee")
    assert note.context[wv.OUTBOX] is True and not wv.enabled() and wv.sweep(db) == 0
    wv.tick(db, 5)
    assert db.execute(text("SELECT count(*) FROM jobs WHERE queue = 'wv'")).scalar() == 0 and not stand_in.calls


def test_overviews_one_workshop_vibes_card_turns_red_on_a_refusal(admin, db, monkeypatch, stand_in):
    """Overview's one Workshop Vibes card (Dec 4, in place of four): a note or line Workshop Vibes refused turns it red,
    with how many (the independent review of #626)."""
    monkeypatch.setenv("WV_URL", WV)
    monkeypatch.setattr(wv, "problems", list)  # (nothing missing: only the refusal can turn it red)
    card = admin.get("/manage/askdnd").text.split('data-card="workshop"')[1].split("</a>")[0]
    assert "data-state" not in card.split(">")[0] and "it refused" not in card
    n = _old_note(db, user_id=None)
    db.commit()
    line = rules.add_line(db, "askdnd", "More words", note=n)
    db.commit()
    stand_in.answers[f"/v1/products/askdnd/notes/{n.id}/lines"] = (422, {"message": "text: needed"})
    wv._line_run(db, {"line": line.id})
    db.commit()
    card = admin.get("/manage/askdnd").text.split('data-card="workshop"')[1].split("</a>")[0]
    assert 'data-state="trouble"' in card and "1 note or line it refused" in card


def test_a_commits_own_question_waits_its_turn_while_another_is_asked(db, stand_in, signer):
    """While paused, a commit's own question (did it merge before the pause?) waits for another question in flight and
    then asks its own, never taking that other answer as its own (issue 327: it could get No though it goes)."""
    import threading

    stand_in.answers[DEPLOYS] = (200, signer(frozen=True, goes=False))
    assert wv.freeze(db)["frozen"] is True
    mine = _recent()
    stand_in.answers[DEPLOYS] = (200, signer(frozen=True, goes=True, merged=mine))  # (its own answer)
    _in_flight()
    threading.Timer(0.3, _answered).start()  # (another question in flight, a moment)
    assert wv.freeze(db, mine)["goes"] is True
    assert stand_in.calls[-1][1].endswith(f"?merged={mine}")


DEPLOYS = "/v1/products/askdnd/deploys"


def _recent(ago: int = 60) -> str:
    """When a commit reached main `ago` seconds ago, as the freeze job sends it (epoch seconds)."""
    import time

    return str(int(time.time()) - ago)


def _in_flight():
    """Another question to Workshop Vibes on its way."""
    with wv._turn:
        wv._last["asking"] = True


def _answered():
    with wv._turn:
        wv._last["asking"] = False
        wv._turn.notify_all()


def _still_clock(monkeypatch):
    """askdnd's clock stands still: a question that waited for time to pass (OWN_GAP, its deadline) would wait for ever,
    so a test that ends shows none did (real gaps, never shortened to pass)."""
    monkeypatch.setattr(wv.time, "monotonic", lambda: 1000.0)


def _paused_since(signer, since: int, calls: list):
    """Workshop Vibes while paused since `since` (epoch seconds): main's commit goes only if it reached main by then."""
    import urllib.parse

    def answer(url):
        merged = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("merged", [""])[0]
        calls.append(merged)
        return 200, signer(frozen=True, goes=bool(merged) and int(merged) <= since, merged=merged)

    return answer


def _ask_together(db, commits: list[int]) -> dict[int, bool]:
    """Each commit's question at once, while another is on its way: whether each goes, once that one is answered."""
    import threading

    _in_flight()
    out: dict[int, bool] = {}
    threads = [threading.Thread(target=lambda m=m: out.__setitem__(m, wv.freeze(db, str(m))["goes"]), daemon=True) for m in commits]
    for t in threads:
        t.start()
    for _ in range(500):  # (every one waiting: an order, not a deadline)
        with wv._turn:
            if len(wv._last.get("waiting", [])) == len(commits):
                break
        threading.Event().wait(0.01)
    _answered()
    for t in threads:
        t.join(timeout=20)
    assert not any(t.is_alive() for t in threads), "a question waited for its turn"
    return out


def test_commits_waiting_while_paused_share_one_question(db, stand_in, signer):
    """Issue 333: while paused, the questions of many commits at once each waited their turn and each asked Workshop
    Vibes. Now those waiting share one question, about the latest of them: it goes, so every one merged no later goes
    too (a pause only ever starts later), and a commit merged earlier still is told without asking."""
    asked: list[str] = []
    since = int(_recent(600))
    stand_in.answers[DEPLOYS] = _paused_since(signer, since, asked)
    assert wv.freeze(db)["frozen"] is True and asked == [""]
    commits = [since - 90 + 10 * i for i in range(8)]
    assert _ask_together(db, commits) == dict.fromkeys(commits, True)
    assert asked == ["", str(max(commits))]  # (one question for all eight: the latest of them)
    assert wv.freeze(db, str(since - 300))["goes"] is True and len(asked) == 2  # (earlier still: worked out, not asked)


def test_commits_either_side_of_the_pause_are_each_told_rightly(db, monkeypatch, stand_in, signer):
    """Issue 333's other side (the independent review of #637): the latest commit waiting doesn't go (it reached main
    after the pause began), so the others are asked about at once, one after another (the earliest next, then the
    latest left), never waiting OWN_GAP for a turn past their deadline and being told No though they go (issues
    110, 327). Commits asked about soon after are worked out from the answers. Once it isn't paused, none of it is used."""
    _still_clock(monkeypatch)
    asked: list[str] = []
    since = int(_recent(600))
    stand_in.answers[DEPLOYS] = _paused_since(signer, since, asked)
    wv.freeze(db)
    assert _ask_together(db, [since - 40, since - 10, since + 20]) == {since - 40: True, since - 10: True, since + 20: False}
    assert asked == ["", str(since + 20), str(since - 40), str(since - 10)]
    assert wv.freeze(db, str(since - 30))["goes"] is True and wv.freeze(db, str(since + 30))["goes"] is False
    assert len(asked) == 4  # (both worked out from what it said)
    stand_in.answers[DEPLOYS] = (200, signer(frozen=False, goes=True))
    wv._last["at"] = 0.0
    assert wv.freeze(db, str(since + 30)) == {"frozen": False, "goes": True, "from": "wv"}
    assert "goes_upto" not in wv._last and "stops_from" not in wv._last  # (not paused: nothing kept to work from)


def test_a_stream_of_commits_is_never_asked_about_without_a_rest(db, monkeypatch, stand_in, signer):
    """Issue 365: the address is public, and while paused each new commit time was asked about at once as long as an
    earlier one was still waiting to be told, so a stream of them asked Workshop Vibes back to back for ever."""
    asked: list[str] = []
    since = int(_recent(600))
    stand_in.answers[DEPLOYS] = _paused_since(signer, since, asked)
    wv.freeze(db)
    monkeypatch.setattr(wv, "OWN_GAP", 0.5)
    waits = {"merged": str(since - 500), "when": float(since - 500), "seen": True, "told": False}  # (still waiting to be told)

    def ask(run: int, merged: int) -> float:
        wv._last.update(own_at=wv.time.monotonic(), own_run=run, waiting=[waits], last_went=True)
        start = wv.time.monotonic()
        assert wv.freeze(db, str(merged))["goes"] is False
        return wv.time.monotonic() - start

    assert ask(wv.OWN_RUN, since + 60) >= 0.5 and wv._last["own_run"] == 1  # (it rests, then starts a new run)
    assert ask(2, since + 30) >= 0 and wv._last["own_run"] == 3  # (a few waiting are still told one after another)
    assert asked == ["", str(since + 60), str(since + 30)]


def test_a_commit_asked_about_while_workshop_vibes_cant_say_is_told_at_once(db, monkeypatch, stand_in, signer):
    """While Workshop Vibes can't be reached, a commit asked about gets the kept answer once its question is tried,
    never waiting to try again (issue 333: each waited 6 seconds)."""
    stand_in.answers[DEPLOYS] = (200, signer(frozen=True, goes=False))
    wv.freeze(db)
    stand_in.down = True
    tried = []
    fetch = wv._fetch
    monkeypatch.setattr(wv, "_fetch", lambda db, merged: tried.append(merged) or fetch(db, merged))
    mine = _recent()
    assert wv.freeze(db, mine) == {"frozen": True, "goes": False, "from": "kept"}
    assert tried == [mine]  # (tried once, not again until it gave up)


def test_the_public_address_never_holds_a_flood_or_asks_about_far_off_times(db, monkeypatch, stand_in, signer):
    """/api/fft/freeze is public (the independent review of #637): past MAX_WAITING commits waiting, a question gets the
    last answer at once rather than holding a thread; and a commit time outside the last two days or more than a few
    minutes ahead is never one the freeze job sends, so it's answered from the last answer, never asked about."""
    import threading
    import time

    stand_in.answers[DEPLOYS] = (200, signer(frozen=True, goes=False))
    wv.freeze(db)
    for far in ("1", str(int(time.time()) + 3600), str(int(time.time()) - 3 * 24 * 3600)):
        assert wv.freeze(db, far) == {"frozen": True, "goes": False, "from": "wv"}
    assert len(stand_in.calls) == 1  # (none asked about)
    _still_clock(monkeypatch)
    _in_flight()
    with wv._turn:
        wv._last["waiting"] = [{"merged": "x", "when": 0.0, "seen": False, "told": False} for _ in range(wv.MAX_WAITING)]
    out = {}
    t = threading.Thread(target=lambda: out.update(wv.freeze(db, _recent())), daemon=True)
    t.start()
    t.join(timeout=10)
    assert not t.is_alive() and out == {"frozen": True, "goes": False, "from": "wv"}  # (at once, while the other is asked)
    with wv._turn:
        assert len(wv._last["waiting"]) == wv.MAX_WAITING  # (it never joined them)
        wv._last["waiting"] = []
    _answered()


def test_a_commits_question_starts_only_while_its_answer_can_come_in_time(db, stand_in, signer, monkeypatch):
    """A commit's own question starts only with ASK_TAKES of its wait left: an answer later than the freeze job's 20 s
    would let the commit deploy while paused (the job holds nothing when askdnd doesn't answer)."""
    assert wv.WAIT_OWN + 0 <= 20 - 4 and wv.ASK_TAKES <= wv.WAIT_OWN  # (a question started in time ends well inside the job's 20 s)
    stand_in.answers[DEPLOYS] = (200, signer(frozen=True, goes=False))
    wv.freeze(db)
    _still_clock(monkeypatch)
    monkeypatch.setattr(wv, "WAIT_OWN", wv.ASK_TAKES - 1)  # (its wait ends before a question could be answered)
    assert wv.freeze(db, _recent()) == {"frozen": True, "goes": False, "from": "wv"}  # (at once: the last answer)
    assert len(stand_in.calls) == 1  # (never asked about)


def test_an_old_answer_isnt_given_while_a_new_one_is_on_its_way(db, stand_in, signer):
    """The independent review of #637: while a question is on its way the last answer stands in, but only while it's
    under 2 × FREEZE_SECONDS old; an older one waits for the answer on its way."""
    import threading
    import time

    stand_in.answers[DEPLOYS] = (200, signer(frozen=False, goes=True))
    assert wv.freeze(db)["frozen"] is False
    with wv._turn:
        wv._last["at"] = time.monotonic() - 2 * wv.FREEZE_SECONDS - 1
    _in_flight()
    out = {}
    t = threading.Thread(target=lambda: out.update(wv.freeze(db)), daemon=True)
    t.start()
    t.join(timeout=0.3)
    assert t.is_alive() and not out  # (it waits for the answer on its way)
    stand_in.answers[DEPLOYS] = (200, signer(frozen=True, goes=False))
    got = wv._fetch(db, "")
    with wv._turn:
        wv._last.update(at=time.monotonic(), got=got, asking=False)
        wv._turn.notify_all()
    t.join(timeout=10)
    assert out["frozen"] is True


def test_a_commit_whose_own_answer_is_old_asks_about_itself_again(db, stand_in, signer):
    """The main session's review of #637: when the last answer is this commit's own but old, it's asked about this
    commit again, not the pause's general answer first."""
    import time

    mine = _recent()
    stand_in.answers[DEPLOYS] = (200, signer(frozen=True, goes=True, merged=mine))
    assert wv.freeze(db, mine)["goes"] is True
    wv._last["at"] = time.monotonic() - wv.FREEZE_SECONDS - 1
    assert wv.freeze(db, mine)["goes"] is True
    assert [u.split("?", 1)[1] for _, u, _, _ in stand_in.calls] == [f"merged={mine}"] * 2


# ------------------------------------------------------------------ use totals (Roadmap item 65)


def test_the_use_totals_go_once_a_day_as_a_job_and_cover_the_last_week(db, monkeypatch, stand_in):
    monkeypatch.setattr(host, "use_totals", lambda db, first, last: [{"feature": "cast", "day": first.isoformat(), "count": 2},
                                                                     {"feature": "cast", "day": last.isoformat(), "count": 0}])
    wv.tick(db, 5)
    wv.tick(db, 10)  # (one waiting job, not two)
    job = db.execute(text("SELECT payload FROM jobs WHERE kind = 'wv_uses'")).scalars().all()
    today = config.table_today()
    assert job == [{"day": today.isoformat()}]
    stand_in.down = True
    with pytest.raises(jobs.Expected):  # (no answer: tried again)
        wv._uses_run(db, job[0])
    assert db.get(host.ToolSetting, wv.USES_SENT) is None
    stand_in.down = False
    stand_in.answers["/v1/products/askdnd/uses"] = (200, {"added": 1, "replaced": 1})
    assert wv._uses_run(db, job[0]) == {"rows": 2, "added": 1, "replaced": 1}
    first, last = today - timedelta(days=7), today - timedelta(days=1)
    assert stand_in.sent("/v1/products/askdnd/uses") == [{"days": [{"feature": "cast", "day": first.isoformat(), "count": 2},
                                                                    {"feature": "cast", "day": last.isoformat(), "count": 0}]}]
    db.execute(text("DELETE FROM jobs WHERE kind = 'wv_uses'"))
    db.execute(text("DELETE FROM tool_settings WHERE key = :k"), {"k": wv.USES_TRIED})
    wv.tick(db, 15)
    assert not db.execute(text("SELECT 1 FROM jobs WHERE kind = 'wv_uses'")).all()  # (sent today: not again till tomorrow)
    db.get(host.ToolSetting, wv.USES_SENT).value = (today - timedelta(days=1)).isoformat()  # (the next day)
    wv.tick(db, 20)
    assert len(db.execute(text("SELECT 1 FROM jobs WHERE kind = 'wv_uses'")).all()) == 1
    wv._uses_run(db, {"day": (today - timedelta(days=3)).isoformat()})  # (a late retry of an older day)
    assert db.get(host.ToolSetting, wv.USES_SENT).value == (today - timedelta(days=1)).isoformat()  # (never set back)


def test_while_workshop_vibes_is_down_the_use_totals_are_queued_once_an_hour(db, monkeypatch, stand_in):
    wv.tick(db, 5)
    db.execute(text("UPDATE jobs SET state = 'failed' WHERE kind = 'wv_uses'"))  # (its tries used up)
    wv.tick(db, 10)
    assert len(db.execute(text("SELECT 1 FROM jobs WHERE kind = 'wv_uses'")).all()) == 1  # (not every 5 minutes)
    db.get(host.ToolSetting, wv.USES_TRIED).value = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    wv.tick(db, 15)
    assert len(db.execute(text("SELECT 1 FROM jobs WHERE kind = 'wv_uses'")).all()) == 2  # (an hour on: tried again)


def test_use_totals_a_refusal_waits_for_tomorrow_and_many_rows_go_400_at_a_time(db, monkeypatch, stand_in):
    reported = []
    monkeypatch.setattr(wv, "report", lambda what, e: reported.append(what))
    monkeypatch.setattr(host, "use_totals", lambda db, first, last: [{"feature": "cast", "day": "2026-12-01", "count": i} for i in range(900)])
    day = {"day": config.table_today().isoformat()}
    assert wv._uses_run(db, day)["rows"] == 900
    assert [len(b["days"]) for b in stand_in.sent("/v1/products/askdnd/uses")] == [400, 400, 100]
    stand_in.answers["/v1/products/askdnd/uses"] = (422, {"message": "unknown feature"})
    db.execute(text("DELETE FROM tool_settings WHERE key = :k"), {"k": wv.USES_SENT})
    got = wv._uses_run(db, day)
    assert got["refused"].startswith("422") and reported == ["refused the use totals"]
    assert db.get(host.ToolSetting, wv.USES_SENT).value == day["day"]  # (reported once, not every 5 minutes)
    stand_in.answers["/v1/products/askdnd/uses"] = (403, {"message": "This key can't do that"})  # (no `uses` scope)
    db.execute(text("DELETE FROM tool_settings WHERE key = :k"), {"k": wv.USES_SENT})
    assert wv._uses_run(db, day)["refused"].startswith("403") and len(reported) == 2  # (said once, not retried all day)
    assert wv._uses_run(db, {"day": "nonsense"}) == {"skipped": True}


def test_no_use_totals_leave_a_copy_that_doesnt_talk_to_workshop_vibes(db, monkeypatch, stand_in):
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA")  # (staging's or your own computer's)
    monkeypatch.setattr(config, "running_version", lambda: "")
    wv.tick(db, 5)
    assert not db.execute(text("SELECT 1 FROM jobs WHERE kind = 'wv_uses'")).all()


def test_askdnds_own_reports_carry_their_report_marker(db, stand_in):
    """The weekly slow-routes look and the Sentry look go as reports, so Workshop Vibes files them for Claude at once;
    a person's note never carries the marker (askdnd chat 527)."""
    assert wv.payload(db, wv.app_note(db, "speed", "1 slow route this week", page="Speed"))["report"] == "speed"
    assert wv.payload(db, wv.app_note(db, "sentry", "Error: x", page="Sentry"))["report"] == "errors"
    assert "report" not in wv.payload(db, _note(db))


def test_a_note_cant_call_itself_askdnds_report(admin, player, api, db, monkeypatch, stand_in):
    """A standing rule (Brett, Nov 17, R1: a player's note waits for an admin's Approve; issue 396): only askdnd marks a
    note as its own report. A sender's context, or staging's relay, saying {app: sentry} is dropped, so the note isn't a
    report, isn't sent as askdnd's Sentry, and still waits."""
    from app import access

    admin.post("/manage/accounts/feedback", data={"email": "player@example.com", "on": "1"})
    access.invalidate()
    other = _note(db)
    other.context = {**other.context, wv.NUMBER: 5}
    db.commit()
    planted = {"app": "sentry", wv.NUMBER: 5, wv.REFUSED: "x", wv.OUTBOX: False, wv.TRYING: {"steps": "x"}, "viewing_as": "Brett"}
    assert all(k.startswith(rules.OWN_PREFIX) or k in rules.OWN_CONTEXT for k in (wv.OUTBOX, wv.NUMBER, wv.REFUSED, wv.TRYING))
    body = {"text": "Not a report", "kind": "problem", "url": "/party", "context": {"page": "Party", **planted}, "pictures": []}
    r = player.post("/feedback", json=body)
    assert r.status_code == 200 and r.json()["waits"] is True
    n = db.get(SentNote, r.json()["id"])
    assert set(n.context) & set(planted) == {wv.OUTBOX} and n.context[wv.OUTBOX] is True and n.context["page"] == "Party"
    assert wv.number_of(n) is None and n.id in wv.outbox(db)  # (still to be sent, under no one else's number)
    assert "report" not in wv.payload(db, n) and not wv.person(n)["external_id"].startswith("app:")
    monkeypatch.setenv("FFT_RELAY_KEY", "r" * 40)
    r = api.post("/api/fft/relay", headers=_as("r" * 40),
                 json={"first_name": "Cole", "role": "player", "kind": "problem", "text": "Hi", "context": {"app": "speed", wv.NUMBER: 5, 3: "x"}})
    n = db.get(SentNote, r.json()["id"])
    assert r.json()["waits"] is True and "app" not in n.context and "report" not in wv.payload(db, n) and wv.number_of(n) is None
