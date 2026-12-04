"""What still answers at /api/fft (app/fft/api.py, app/fft/keys.py) once askdnd's Workshop is in Workshop Vibes: where it
lives, the pause, the Mac Mini's and GitHub's job reports (forwarded: tests/test_fft_wv.py) and staging's relay, each
key allowed only what it does (T6). Claude's old API (its inbox, issues, checks, the Roadmap) is gone."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config
from app.db import get_db
from app.fft import keys, wv
from app.fft.models import ApiKey, SentNote
from app.main import app
from tests.table_setup import plain_id

CLAUDE, RELAY, MINI = "c" * 40, "r" * 40, "m" * 40


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(config, "FEEDBACK_KEY", CLAUDE)
    monkeypatch.setenv("FFT_RELAY_KEY", RELAY)
    monkeypatch.setenv("FFT_MINI_KEY", MINI)
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def _as(key):
    return {"X-Fft-Key": key}


def test_keys_each_do_only_their_own_job(api, db):
    """A standing rule (the audit, Nov 17; T6): an unknown key finds no API; staging's relay may only send notes, the Mac
    Mini only report its own jobs; Claude's key can't relay a note as staging."""
    assert api.get("/api/fft/home").status_code == 404
    assert api.get("/api/fft/home", headers=_as("x" * 40)).status_code == 404
    for key in (CLAUDE, RELAY, MINI):
        assert api.get("/api/fft/home", headers=_as(key)).status_code == 200
    assert api.post("/api/fft/relay", headers=_as(CLAUDE), json={"kind": "problem", "text": "x"}).status_code == 403
    assert api.post("/api/fft/relay", headers=_as(MINI), json={"kind": "problem", "text": "x"}).status_code == 403
    assert api.post("/api/fft/jobs/nightly", headers=_as(RELAY), json={"result": "ok"}).status_code == 403
    assert api.post("/api/fft/jobs/drift", headers=_as(MINI), json={"result": "ok"}).status_code == 403  # (GitHub's, not the Mini's)
    assert api.post("/api/fft/jobs/nightly", headers=_as("x" * 40), json={"result": "ok"}).status_code == 404


def test_a_key_made_in_the_app_is_kept_only_hashed_and_can_be_revoked(api, db):
    key = keys.make(db, "Second Mac", "mini")
    db.flush()
    row = db.scalar(select(ApiKey).where(ApiKey.name == "Second Mac"))
    assert key not in (row.key_hash, row.name) and row.key_hash == keys.digest(key)
    assert keys.actor_for(db, key).name == "mini"
    row.revoked = True
    db.flush()
    assert keys.actor_for(db, key) is None
    with pytest.raises(ValueError):
        keys.make(db, "Someone", "stranger")
    assert keys.actor_for(db, "short") is None and keys.actor_for(db, "é" * 40) is None


def test_a_note_relayed_from_staging_always_waits_whoever_it_names(api, db):
    """A standing rule (the audit, Nov 17; T6): the relay can't prove who sent a note, so even one naming an admin
    waits for an admin, here and in Workshop Vibes (a person of its own there, never the owner); it keeps no email."""
    r = api.post("/api/fft/relay", headers=_as(RELAY), json={"first_name": "Brett Full", "role": "admin", "kind": "problem",
                                                              "text": "From staging", "context": {"who": "admin@example.com"}})
    assert r.status_code == 200 and r.json()["waits"]
    n = db.get(SentNote, r.json()["id"])
    assert n.state == "waiting" and n.staging and n.first_name == "Brett" and "who" not in n.context
    assert n.context[wv.OUTBOX] is True and wv.person(n)["external_id"] == f"staging:note-{n.id}"
    assert api.post("/api/fft/relay", headers=_as(RELAY), json={"kind": "problem", "text": ""}).status_code == 400
    assert api.post("/api/fft/relay", headers=_as(RELAY), json={"kind": "", "text": "x"}).status_code == 400
    assert api.post("/api/fft/relay", headers=_as(RELAY), json={"kind": "problem", "text": "x", "pictures": ["nope"]}).status_code == 400


def test_the_freeze_answers_anyone_with_only_whether_its_on(api, db, monkeypatch):
    """GitHub's tests ask it with no key: it says only whether deploys are paused (Workshop Vibes' signed answer; with
    none to check, not paused: tests/test_fft_wv.py has the rest)."""
    monkeypatch.delenv("WV_DEPLOYS_PUBLIC_KEY", raising=False)
    monkeypatch.setattr(wv, "_last", {"at": 0.0, "got": None})
    assert api.get("/api/fft/freeze").json() == {"frozen": False}
    assert api.get("/api/fft/freeze?merged=1700000000").json() == {"frozen": False, "goes": True}


def test_where_the_workshop_lives_is_workshop_vibes(api, db, monkeypatch):
    monkeypatch.setenv("WV_URL", "https://wv.test/")
    got = api.get("/api/fft/home", headers=_as(CLAUDE)).json()
    assert got["home"] == "wv" and got["wv_url"] == "https://wv.test" and got["product"] == "askdnd"


@pytest.mark.parametrize("path", ["/api/fft/inbox", "/api/fft/issues", "/api/fft/roadmap", "/api/fft/checks", "/api/fft/usage"], ids=plain_id)
def test_claudes_old_api_is_gone(api, path):
    assert api.get(path, headers=_as(CLAUDE)).status_code == 404
    assert api.post("/api/fft/github/pulls", headers=_as(CLAUDE), json={"pulls": []}).status_code in (404, 405)
