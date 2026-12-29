import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey

from app import auth, config
from app.config import is_allowed, parse_allowlist
from app.main import app


def test_parse_allowlist_normalizes():
    assert parse_allowlist(" A@x.com, b@Y.com ,,") == {"a@x.com", "b@y.com"}
    assert parse_allowlist(None) == frozenset()
    assert parse_allowlist("") == frozenset()


def test_is_allowed():
    allow = parse_allowlist("player@example.com")
    assert is_allowed("Player@Example.com", allow)
    assert not is_allowed("someone@example.com", allow)
    assert not is_allowed(None, allow)
    assert not is_allowed("", allow)
    assert not is_allowed("player@example.com", frozenset())


def fake_google(userinfo):
    async def authorize_access_token(request):
        return {"userinfo": userinfo}

    return authorize_access_token


@pytest.fixture
def client(monkeypatch, db):
    from app.db import get_db

    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("player@example.com"))
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_allowed_user_signs_in(client, monkeypatch):
    monkeypatch.setattr(
        auth.oauth.google,
        "authorize_access_token",
        fake_google({"email": "Player@example.com", "email_verified": True, "name": "Player"}),
    )
    response = client.get("/auth/callback", follow_redirects=False)
    assert response.headers["location"] == "/"
    home = client.get("/")
    assert home.status_code == 200
    assert "<title>Campaign · askdnd</title>" in home.text  # (no campaign yet: the home page is Campaign, empty)


def test_unlisted_user_is_rejected(client, monkeypatch):
    monkeypatch.setattr(
        auth.oauth.google,
        "authorize_access_token",
        fake_google({"email": "stranger@example.com", "email_verified": True}),
    )
    response = client.get("/auth/callback", follow_redirects=False)
    assert response.headers["location"] == "/login?error=not_allowed"
    assert client.get("/", follow_redirects=False).status_code == 303


def test_unverified_email_is_rejected(client, monkeypatch):
    monkeypatch.setattr(
        auth.oauth.google,
        "authorize_access_token",
        fake_google({"email": "player@example.com", "email_verified": False}),
    )
    response = client.get("/auth/callback", follow_redirects=False)
    assert response.headers["location"] == "/login?error=not_allowed"


def test_removing_from_allowlist_ends_session(client, monkeypatch):
    """A standing rule (CLAUDE.md › Stack): only people on the email allowlist sign in; taking someone off ends their
    session at once."""
    monkeypatch.setattr(
        auth.oauth.google,
        "authorize_access_token",
        fake_google({"email": "player@example.com", "email_verified": True}),
    )
    client.get("/auth/callback", follow_redirects=False)
    monkeypatch.setattr(config, "ALLOWED_EMAILS", frozenset())
    assert client.get("/", follow_redirects=False).status_code == 303


def test_logout(client, monkeypatch):
    monkeypatch.setattr(
        auth.oauth.google,
        "authorize_access_token",
        fake_google({"email": "player@example.com", "email_verified": True}),
    )
    client.get("/auth/callback", follow_redirects=False)
    client.post("/logout", follow_redirects=False)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_dev_login_only_when_configured_and_not_production(monkeypatch):
    """A standing rule (CLAUDE.md): the dev login is local only, never on beta or production."""
    c = TestClient(app)
    monkeypatch.setattr(config, "DEV_LOGIN_EMAIL", "")
    assert c.get("/dev/login", follow_redirects=False).headers["location"] == "/login"
    monkeypatch.setattr(config, "DEV_LOGIN_EMAIL", "player@example.com")
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("player@example.com"))
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    assert c.get("/dev/login", follow_redirects=False).headers["location"] == "/login"
    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    assert c.get("/dev/login", follow_redirects=False).headers["location"] == "/"


def test_dev_login_opens_the_page_asked_for_on_this_site_only(monkeypatch):
    """A link to try a change locally lands on its page; never another site."""
    monkeypatch.setattr(config, "DEV_LOGIN_EMAIL", "player@example.com")
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("player@example.com"))
    c = TestClient(app)
    where = lambda nxt: c.get("/dev/login", params={"next": nxt}, follow_redirects=False).headers["location"]
    assert where("/characters/1/battle") == "/characters/1/battle"
    for bad in ("https://evil.example", "//evil.example", "/\\evil.example", "battle"):
        assert where(bad) == "/", bad


def test_dev_login_as_someone_else_who_can_sign_in(monkeypatch):
    c = TestClient(app)
    monkeypatch.setattr(config, "DEV_LOGIN_EMAIL", "player@example.com")
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("player@example.com,other@example.com"))
    assert c.get("/dev/login?as=stranger@example.com", follow_redirects=False).headers["location"] == "/login"
    assert c.get("/dev/login?as=other@example.com", follow_redirects=False).headers["location"] == "/"
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    assert TestClient(app).get("/dev/login?as=other@example.com", follow_redirects=False).headers["location"] == "/login"


def test_dev_login_as_the_campaigns_dm_or_a_player_needs_no_email(monkeypatch, db):
    """`?as=dm` / `?as=player`: the campaign's DM, or one of its players other than you, so a two-person link works."""
    from app.auth import _dev_person
    from tests.roles import set_role

    monkeypatch.setattr(config, "DEV_LOGIN_EMAIL", "player@example.com")
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("player@example.com,other@example.com,dm@example.com"))
    set_role(db, "dm@example.com", "dm")
    set_role(db, "player@example.com", "player")
    set_role(db, "other@example.com", "player")
    assert _dev_person(db, "dm", "/c/main/party") == "dm@example.com"
    assert _dev_person(db, "player", "/c/main/") == "other@example.com"  # not you
    assert _dev_person(db, "dm", "/c/nowhere/") == "x@invalid"  # no such campaign: no sign-in
    assert _dev_person(db, "other@example.com", "/") == "other@example.com"  # an email as it is


def test_www_goes_to_askdnd_ai():
    """One address (Brett, 2026-11-02): www.askdnd.ai sends you to the same page at askdnd.ai, so one sign-in and one
    address Google returns to."""
    r = TestClient(app, base_url="https://www.askdnd.ai").get("/c/main/campaign?tab=map", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (308, "https://askdnd.ai/c/main/campaign?tab=map")
    assert TestClient(app, base_url="https://askdnd.ai").get("/login", follow_redirects=False).status_code == 200


def test_every_answer_says_the_safe_headers(db):
    """The outside review's C1 (Nov 10): every page, file and refusal says nosniff, framing only by askdnd itself, and
    only askdnd's address to other sites; a route's own headers win (Documents' sealed frame)."""
    from app.main import SAFE_HEADERS

    c = TestClient(app, base_url="https://askdnd.ai")
    for r in (c.get("/login", follow_redirects=False), c.get("/static/app.css"), c.get("/no/such/page"), c.get("/c/main/", follow_redirects=False)):
        assert all(r.headers.get(k) == v for k, v in SAFE_HEADERS.items()), r.url


def test_a_page_opened_signed_out_opens_again_after_signing_in(monkeypatch, db):
    """Brett, 2026-11-05: askdnd.ai/twin (a page since retired), opened signed out, landed on the Story page after signing in."""
    from fastapi.testclient import TestClient

    from app import auth, config
    from app.config import parse_allowlist
    from app.db import get_db
    from app.main import app

    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("player@example.com"))
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    page = {"accept": "text/html,application/xhtml+xml"}
    r = c.get("/party?x=1", headers=page, follow_redirects=False)
    assert r.headers["location"] == "/login?next=%2Fparty%3Fx%3D1"
    assert 'href="/auth/google?next=/party%3Fx%3D1"' in c.get(r.headers["location"]).text
    assert c.get("/party", headers={**page, "HX-Request": "true"}, follow_redirects=False).headers["location"] == "/login"  # (not a page visit)

    c.get("/auth/google?next=/party%3Fx%3D1", follow_redirects=False)

    async def token(request):
        return {"userinfo": {"email": "player@example.com", "email_verified": True, "name": "Pat"}}

    monkeypatch.setattr(auth.oauth.google, "authorize_access_token", token)
    assert c.get("/auth/callback", follow_redirects=False).headers["location"] == "/party?x=1"
    assert c.get("/login?next=/party", follow_redirects=False).headers["location"] == "/party"  # (signed in already)
    app.dependency_overrides.clear()


def test_after_signing_in_askdnd_goes_only_to_its_own_pages():
    from app.auth import back_to

    assert back_to("https://evil.example/") == "/" and back_to("//evil.example/") == "/" and back_to("/\\evil.example") == "/"
    assert back_to("/login?next=/x") == "/" and back_to("") == "/" and back_to("/c/main/campaign?tab=map") == "/c/main/campaign?tab=map"
    # (code review, Nov 5: a browser drops tabs and newlines, so "/\t/evil" would open //evil)
    assert back_to("/\t/evil.example") == "/" and back_to("/\n/evil.example") == "/" and back_to("/x\r") == "/"


# What Google publishes about its sign-in (accounts.google.com/.well-known/openid-configuration), as far as it's used
GOOGLE = {"issuer": "https://accounts.google.com", "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
          "token_endpoint": "https://oauth2.googleapis.com/token", "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
          "id_token_signing_alg_values_supported": ["RS256"], "authorization_response_iss_parameter_supported": True}


def google_signs_in(client, monkeypatch, **claims):
    """The whole sign-in with a stand-in for Google: the button's address, then Google's return with a token it signed.
    Only what goes over the internet is replaced, so the sign-in library checks the token as it does for real."""
    key = RSAKey.generate_key(2048, {"kid": "g1", "use": "sig", "alg": "RS256"}, private=True)
    google = auth.oauth.google
    monkeypatch.setattr(config, "GOOGLE_CONFIGURED", True)
    monkeypatch.setattr(google, "client_id", "askdnd-client")

    async def metadata():
        google.server_metadata.update(GOOGLE)
        return google.server_metadata

    async def keys(force=False):
        return {"keys": [key.as_dict(private=False)]}

    monkeypatch.setattr(google, "server_metadata", {})
    monkeypatch.setattr(google, "load_server_metadata", metadata)
    monkeypatch.setattr(google, "fetch_jwk_set", keys)
    asked = parse_qs(urlparse(client.get("/auth/google?next=/party", follow_redirects=False).headers["location"]).query)
    now = int(time.time())
    signed = jwt.encode({"alg": "RS256", "kid": "g1"}, {
        "iss": GOOGLE["issuer"], "aud": "askdnd-client", "azp": "askdnd-client", "sub": "1", "nonce": asked["nonce"][0], "iat": now, "exp": now + 3600,
        "email": "player@example.com", "email_verified": True, "name": "Player", **claims}, key)

    async def token(**kw):
        assert kw["code"] == "from-google"
        return {"access_token": "t", "token_type": "Bearer", "expires_in": 3599, "id_token": signed}

    monkeypatch.setattr(google, "fetch_access_token", token)
    query = {"state": asked["state"][0], "code": "from-google", "iss": GOOGLE["issuer"], "scope": "email profile openid", "authuser": "0", "prompt": "none"}
    return client.get("/auth/callback", params=query, follow_redirects=False)


def test_googles_own_signed_token_signs_in(client, monkeypatch):
    """A standing rule (CLAUDE.md, Stack: Google sign-in limited to an allowlist): every other test swaps the library's
    answer for a ready one, so an update of the library could stop everyone signing in with the tests green (Dec 27)."""
    assert google_signs_in(client, monkeypatch).headers["location"] == "/party"
    assert client.get("/party", follow_redirects=False).status_code == 200


@pytest.mark.parametrize("claims", [{"aud": "another-app"}, {"nonce": "another-visit"}, {"iss": "https://evil.example"}, {"exp": 1}, {"email": "stranger@example.com"}, {"email_verified": False}],
                         ids=["another app's", "another visit's", "not Google's", "expired", "not on the list", "email not verified"])
def test_a_token_that_isnt_for_this_sign_in_signs_nobody_in(client, monkeypatch, claims):
    """A standing rule (CLAUDE.md, Stack: Google sign-in limited to an allowlist). Authlib before 1.10 took another app's."""
    assert google_signs_in(client, monkeypatch, **claims).headers["location"].startswith("/login?error=")
    assert client.get("/party", follow_redirects=False).status_code == 303
