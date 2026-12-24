"""People: tool roles (member, admin) on Manage › Accounts and roles per campaign (DM, reviewer, player) on each
campaign's Manage › Table (app/access.py, app/manage_accounts.py, app/manage_table.py)."""

import copy

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import access, auth, characters, config, ddb
from app.config import parse_allowlist
from app.db import get_db
from app.importer import import_bundle
from app.main import app
from app.models import Campaign, CampaignMember, Character, Role, User
from tests.table_setup import COLE


@pytest.fixture
def env(monkeypatch, db):
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("owner@example.com,player@example.com"))
    monkeypatch.setattr(config, "ADMIN_EMAILS", parse_allowlist("owner@example.com"))
    monkeypatch.setattr(config, "REVIEWER_EMAILS", frozenset())
    app.dependency_overrides[get_db] = lambda: db
    yield
    app.dependency_overrides.clear()


def sign_in(monkeypatch, email):
    c = TestClient(app)

    async def token(request):
        return {"userinfo": {"email": email, "email_verified": True, "name": email.split("@")[0].title()}}

    monkeypatch.setattr(auth.oauth.google, "authorize_access_token", token)
    r = c.get("/auth/callback", follow_redirects=False)
    return c, r


MAIN = {"campaign": {"slug": "main", "name": "Main"}}


def add(owner, email, role="player", name="", admin=False):
    """What an admin does: an account (Manage › Accounts), then a role in the campaign (its Table)."""
    if admin:
        owner.post("/manage/accounts", data={"email": email, "name": name, "admin": "1"})
    return owner.post("/manage/table/add", data={"new_email": email, "name": name, "role": role})


def test_owner_adds_a_reviewer_who_can_then_review(env, monkeypatch, db):
    import_bundle(db, MAIN)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "New@Example.com", "reviewer", "Nia")
    nia_row = db.scalar(select(User).where(User.email == "new@example.com"))
    assert nia_row.access == "member" and access.role("new@example.com") == "reviewer"
    nia, r = sign_in(monkeypatch, "new@example.com")
    assert r.headers["location"] == "/"  # allowed in without being in ALLOWED_EMAILS
    assert nia.get("/c/main/manage/sessions").status_code == 200
    assert nia.get("/manage/accounts").status_code == 403 and nia.get("/c/main/manage/table").status_code == 403
    owner.post("/manage/accounts/update", data={"email": "new@example.com", "admin": "1"})
    assert nia.get("/manage/accounts").status_code == 200 and access.role("new@example.com") == "reviewer"


def test_reviewer_is_per_campaign(env, monkeypatch, db):
    import_bundle(db, MAIN)
    other = Campaign(slug="other", name="Other")
    db.add(other)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "nia@example.com", "reviewer")
    first = db.scalar(select(Campaign).where(Campaign.slug == "main"))
    db.flush()
    assert access.role("nia@example.com", first.id) == "reviewer" and access.role("nia@example.com", other.id) is None
    assert auth.is_reviewer({"email": "nia@example.com"}, first.id) and not auth.is_reviewer({"email": "nia@example.com"}, other.id)


def test_role_changes_keep_the_membership_and_no_role_ends_it(env, monkeypatch, db):
    import_bundle(db, MAIN)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "nia@example.com", "player")
    owner.post("/manage/table/people", data={"email": "nia@example.com", "role": "dm"})
    rows = list(db.scalars(select(CampaignMember).join(User).where(User.email == "nia@example.com")))
    assert [(m.role, m.left_on) for m in rows] == [(Role.DM, None)]
    owner.post("/manage/table/people", data={"email": "nia@example.com", "role": "none"})
    db.expire_all()
    assert rows[0].left_on is not None and access.role("nia@example.com") is None
    assert "<b>Nia" not in owner.get("/c/main/manage/table").text.split("Left the table")[0]
    owner.post("/manage/table/people", data={"email": "nia@example.com", "role": "player"})  # back: a new membership
    assert len(list(db.scalars(select(CampaignMember).join(User).where(User.email == "nia@example.com")))) == 2


def test_removed_person_is_locked_out_even_if_on_railway_list(env, monkeypatch, db):
    import_bundle(db, MAIN)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    player, _ = sign_in(monkeypatch, "player@example.com")
    assert player.get("/party").status_code == 200
    owner.post("/manage/accounts/update", data={"email": "player@example.com", "remove": "1"})
    assert player.get("/party", follow_redirects=False).headers["location"] == "/login"
    _, r = sign_in(monkeypatch, "player@example.com")
    assert "not_allowed" in r.headers["location"]
    assert 'data-table="away"' in owner.get("/manage/accounts").text  # folded at the bottom


def test_owner_cant_be_demoted_and_admins_cant_lower_themselves(env, monkeypatch, db):
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    owner.post("/manage/accounts/update", data={"email": "owner@example.com", "remove": "1"})
    assert access.level("owner@example.com") == "admin"
    owner.post("/manage/accounts", data={"email": "boss@example.com", "admin": "1"})
    boss, _ = sign_in(monkeypatch, "boss@example.com")
    boss.post("/manage/accounts/update", data={"email": "boss@example.com"})  # no Admin box on your own row
    assert access.level("boss@example.com") == "admin"
    # The Admin switch (the UI review's pick 1, Nov 16) saves in place; refused (here an owner removed), it says why (409)
    r = owner.post("/manage/accounts/update", data={"email": "owner@example.com", "remove": "1"}, headers={"X-Switch": "1"})
    assert r.status_code == 409 and "always admins" in r.headers["HX-Trigger"] and access.level("owner@example.com") == "admin"
    owner.post("/manage/accounts", data={"email": "pal@example.com"})
    r = owner.post("/manage/accounts/update", data={"email": "pal@example.com", "admin": "1"}, headers={"X-Switch": "1"})
    assert r.status_code == 204 and access.level("pal@example.com") == "admin"
    page = owner.get("/manage/accounts").text
    assert 'data-col="admin"' in page and 'data-switch="admin"' in page and 'name="admin" value="1" form=' not in page  # (no checkbox and Save: it saves itself)


def test_imported_members_need_an_invite(env, monkeypatch, db):
    import_bundle(db, {**MAIN, "members": [{"email": "mary@example.com", "name": "Mary", "role": "dm"}]})
    _, r = sign_in(monkeypatch, "mary@example.com")
    assert "not_allowed" in r.headers["location"]
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    page = owner.get("/manage/accounts").text
    assert "Mary" in page and "not invited yet" in page and "player@example.com" in page


def test_dm_never_sees_character_notes_even_as_admin(env, monkeypatch, db):
    """A standing rule (CLAUDE.md › Privacy): character notes are visible to players but never the DM. Being an admin
    too doesn't change that."""
    from app.models import Character, NoteSnapshot, NoteSource

    import_bundle(db, {**MAIN, "entities": [{"kind": "pc", "name": "Cole", "character": {"player_name": "Brett"}}]})
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "dm@example.com", "dm", admin=True)
    dm, _ = sign_in(monkeypatch, "dm@example.com")
    assert dm.get("/manage/usage").status_code == 200
    assert "/manage/askdnd" in dm.get("/").text  # an admin: the menu leads to askdnd's Overview
    # The campaign doc is for the whole table; an old character doc stays hidden from the DM
    campaign = db.scalar(select(Campaign))
    char = db.scalar(select(Character))
    src = NoteSource(campaign_id=campaign.id, google_doc_id="c" * 30, title="Secret Cole doc", character_id=char.id)
    src.snapshots.append(NoteSnapshot(content_hash="h", text="secret plan"))
    db.add(src)
    db.flush()
    assert "Secret Cole doc" not in dm.get("/c/main/manage/sessions/doc").text and "Secret Cole doc" in owner.get("/c/main/manage/sessions/doc").text
    assert "secret plan" not in dm.get(f"/c/main/manage/sessions/doc/snapshots/{src.snapshots[0].id}", follow_redirects=False).text
    assert dm.get("/c/main/manage/sessions/doc").status_code == 200 and owner.get("/c/main/manage/sessions/doc").status_code == 200
    assert dm.get(f"/characters/{char.id}/plan", follow_redirects=False).status_code == 303  # Plan is the players'


def test_a_dm_who_stops_dming_reads_the_notes_like_any_player(env, monkeypatch, db):
    """Decision 3: only characters in campaigns they DM now."""
    from app.models import Character

    import_bundle(db, {**MAIN, "entities": [{"kind": "pc", "name": "Cole", "character": {"player_name": "Brett"}}]})
    char = db.scalar(select(Character))
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "dm@example.com", "dm")
    assert not auth.can_see_character_notes({"email": "dm@example.com"}, char)
    owner.post("/manage/table/people", data={"email": "dm@example.com", "role": "player"})
    assert auth.can_see_character_notes({"email": "dm@example.com"}, char)


def test_players_cant_manage_people(env, monkeypatch, db):
    player, _ = sign_in(monkeypatch, "player@example.com")
    assert player.get("/manage/accounts").status_code == 403 and player.get("/c/main/manage/table").status_code in (403, 404)
    assert player.post("/manage/accounts", data={"email": "x@example.com", "admin": "1"}).status_code == 403
    assert player.post("/manage/table/add", data={"new_email": "x@example.com"}).status_code == 403
    assert db.scalar(select(User).where(User.email == "x@example.com")) is None


def test_sign_in_records_name_and_time(env, monkeypatch, db):
    sign_in(monkeypatch, "player@example.com")
    u = db.scalar(select(User).where(User.email == "player@example.com"))
    assert u.name == "Player" and u.last_seen_at is not None and u.access is None


def test_invite_from_the_list(env, monkeypatch, db):
    import_bundle(db, {**MAIN, "members": [{"email": "mary@example.com", "name": "Mary", "role": "dm"}]})
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    assert ">Invite</button>" in owner.get("/manage/accounts").text
    owner.post("/manage/accounts/update", data={"email": "mary@example.com"})
    assert access.level("mary@example.com") == "member" and access.is_dm("mary@example.com")


def test_who_plays_which_character_on_the_table(env, monkeypatch, db):
    from app.models import Character

    import_bundle(db, {**MAIN, "entities": [{"kind": "pc", "name": "Cole", "character": {"player_name": "Brett"}},
                                            {"kind": "pc", "name": "Trah", "character": {"player_name": "Mark"}}]})
    cole, trah = (db.scalar(select(Character).where(Character.name == n)) for n in ("Cole", "Trah"))
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "player@example.com", "player")
    player = db.scalar(select(User).where(User.email == "player@example.com"))
    assert f'<option value="{player.id}">player@example.com</option>' in owner.get("/c/main/manage/table").text
    owner.post(f"/manage/table/characters/{cole.id}", data={"user_id": str(player.id)})
    assert cole.owner.email == "player@example.com"
    owner.post(f"/manage/table/characters/{trah.id}", data={"user_id": str(player.id)})  # one character each here
    assert trah.owner_id == player.id and cole.owner_id is None
    owner.post(f"/manage/table/characters/{trah.id}", data={"user_id": ""})
    assert trah.owner_id is None


def test_access_chart_is_drawn_from_the_rules_the_app_uses():
    rows = {r["what"]: r for r in access.chart()["rows"]}
    assert access.chart()["columns"] == ["Player", "Reviewer", "DM", "Admin"]
    assert rows["Decide on the table's suggestions"]["cells"] == ["no", "yes", "yes", "yes"]  # the DM includes Reviewer
    assert rows["Players' notes, pins, reminders and shortlists"]["cells"] == ["yes", "yes", "no", "yes"]
    assert rows["Table: roles, who plays which character, adding characters and D&D Beyond links"]["cells"] == ["no", "no", "no", "yes"]
    assert rows["See the Table: who plays which character, D&D Beyond links"]["cells"] == ["no", "no", "yes", "yes"]
    assert rows["Settings: the campaign's name, the DM's name, which finished VTT pieces the table gets"]["cells"] == ["no", "no", "yes", "yes"]
    assert rows["Notes, pins, reminders, shortlists, the Wild Shape switch and table rolls"]["cells"] == ["own"] * 4
    for r in access.CHART:  # every rule in the chart is one the app checks
        if r[2] != "own":
            access.allows(r[2], access.MEMBER, access.PLAYER)
    assert not access.allows("player_notes", access.ADMIN, access.DM)  # an admin who DMs still never sees the notes
    assert "never sees" in access.summary(access.ADMIN, access.DM)


def test_table_lists_people_by_role_and_folds_the_chart(env, monkeypatch, db):
    import_bundle(db, MAIN)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "pat@example.com", "player", "Pat")
    add(owner, "rev@example.com", "reviewer", "Rev")
    add(owner, "dm@example.com", "dm", "Dee")
    page = owner.get("/c/main/manage/table").text
    assert "What each role can do" in page and "Not included for anyone" in page
    assert page.index("<b>Dee</b>") < page.index("<b>Rev</b>") < page.index("<b>Pat</b>")  # DM, reviewers, players
    assert "Runs this campaign" in page  # the DM's row explains the role
    accounts = owner.get("/manage/accounts").text
    assert "Main</a> (DM)" in accounts and "Main</a> (player)" in accounts  # Accounts shows each person's campaigns


def test_the_dm_runs_their_own_table_but_a_new_email_stays_an_admins(env, monkeypatch, db):
    """A standing rule (app/access.py; Brett, 2026-10-30, docs/mockups/the-table.html, widening who changes the table):
    the campaign's DM adds people with accounts, changes roles and characters, and removes; a brand-new email, which
    lets someone sign in to askdnd, stays an admin's, and so does Accounts."""
    import_bundle(db, MAIN)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    add(owner, "dm@example.com", "dm", "Dee")
    add(owner, "pat@example.com", "player", "Pat")
    dm, _ = sign_in(monkeypatch, "dm@example.com")
    page = dm.get("/c/main/manage/table").text
    assert "<b>Pat</b>" in page and 'name="role"' in page and "+ Add to the table" in page and 'name="new_email"' not in page
    assert dm.post("/manage/table/people", data={"email": "pat@example.com", "role": "reviewer"}).status_code == 200
    assert access.role("pat@example.com", db.scalar(select(Campaign)).id) == "reviewer"
    r = dm.post("/manage/table/add", data={"new_email": "brandnew@example.com"}, follow_redirects=False)
    assert r.status_code == 303 and db.scalar(select(User).where(User.email == "brandnew@example.com")) is None
    assert dm.post("/manage/table/people", data={"email": "dm@example.com", "role": "none"}).status_code == 200
    assert access.role("dm@example.com", db.scalar(select(Campaign)).id) == "dm"  # not yourself
    assert dm.get("/manage/accounts").status_code == 403
    dm.post("/manage/settings", data={"name": "The Lost Mine", "dm_name": "Dee", "ddb_campaign_id": "42"})
    main = db.scalar(select(Campaign))
    assert (main.name, main.dm_name, main.ddb_campaign_id, main.slug) == ("The Lost Mine", "Dee", "42", "main")
    pat, _ = sign_in(monkeypatch, "pat@example.com")
    assert pat.get("/c/main/manage/settings").status_code == 403 and pat.get("/c/main/manage/table").status_code == 403


def test_an_admin_renames_an_account_and_google_leaves_it_alone(env, monkeypatch, db):
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    sign_in(monkeypatch, "player@example.com")
    owner.post("/manage/accounts/name", data={"email": "player@example.com", "name": "  Pat   Lee "})
    u = db.scalar(select(User).where(User.email == "player@example.com"))
    assert u.name == "Pat Lee" and "<b>Pat Lee</b>" in owner.get("/manage/accounts").text
    pat, _ = sign_in(monkeypatch, "player@example.com")  # Google says "Player" again
    assert u.name == "Pat Lee"
    head = pat.get("/your-notes").text.split('data-item="me"')[1].split("</div>")[0]
    assert "<b>Pat Lee</b>" in head  # (under their picture too, never the sign-in's name: issue 275)
    owner.post("/manage/accounts/name", data={"email": "player@example.com", "name": "  "})
    assert u.name == "Pat Lee"


def test_only_admins_rename_accounts(env, monkeypatch, db):
    player, _ = sign_in(monkeypatch, "player@example.com")
    assert player.post("/manage/accounts/name", data={"email": "player@example.com", "name": "Me"}).status_code == 403


def test_a_character_added_while_private_takes_its_name_from_the_sheet_once_it_can_be_read(env, monkeypatch, db):
    """Brett, 2026-10-30: added while private, it stayed "New character" with no way to change it."""
    import_bundle(db, MAIN)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    sheet = {"private": True}

    def fetch(_id):
        if sheet["private"]:
            raise ddb.DdbError("D&D Beyond says this character is private.")
        return copy.deepcopy(COLE)

    monkeypatch.setattr(characters, "FETCH", fetch)
    owner.post("/manage/table/add", data={"ddb_link": "https://www.dndbeyond.com/characters/12345678"})
    ch = db.scalar(select(Character).where(Character.ddb_id == "12345678"))
    assert ch.name == "New character"
    sheet["private"] = False
    characters.refresh(db, ch)
    assert ch.name == ch.membership.entity.name == "Cole Lockhard" and not ch.membership.entity.aliases
    ch.name = ch.membership.entity.name = "Sir Cole"  # a table's own name stays
    characters.refresh(db, ch)
    assert ch.name == "Sir Cole"


def test_the_table_renames_a_character_keeping_its_old_name_as_another(env, monkeypatch, db):
    import_bundle(db, MAIN)
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    owner.post("/manage/table/add", data={"char_name": "Sarkas"})
    ch = db.scalar(select(Character).where(Character.name == "Sarkas"))
    owner.post(f"/manage/table/characters/{ch.id}/name", data={"name": "No Name"})
    assert ch.name == ch.membership.entity.name == "No Name"
    assert [a.alias for a in ch.membership.entity.aliases] == ["Sarkas"]
    assert 'value="No Name"' in owner.get("/c/main/manage/table").text



def test_a_rename_clears_the_access_cache_and_the_menu_head_letter_follows_it(env, monkeypatch, db):
    """Issue 280: Rename left askdnd's access cache as it was, so the name under the picture stayed old for up to
    CACHE_SECONDS; with no picture, the menu head's letter came from the sign-in's name."""
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    pat, _ = sign_in(monkeypatch, "player@example.com")
    monkeypatch.setattr(access, "loader", lambda: access.rows_from(db))
    monkeypatch.setattr(access, "CACHE_SECONDS", 10)
    access.invalidate()
    assert access.name_of("player@example.com") == "Player"  # (cached, fresh for 10 seconds)
    owner.post("/manage/accounts/name", data={"email": "player@example.com", "name": "Zed"}, follow_redirects=False)
    assert access.name_of("player@example.com") == "Zed"
    head = pat.get("/your-notes").text.split('data-item="me"')[1].split("</div>")[0]
    assert '<span class="me-av" aria-hidden="true">Z</span><b>Zed</b>' in head


def test_a_change_looked_at_before_it_commits_is_loaded_again_once_it_does(monkeypatch):
    """Issue 280: a look between a flushed change and its commit reads the rows from before it, and kept them as fresh."""
    from sqlalchemy.orm import Session

    rows = {"pat@example.com": {"name": "Pat"}}
    monkeypatch.setattr(access, "loader", lambda: copy.deepcopy(rows))
    monkeypatch.setattr(access, "CACHE_SECONDS", 10)
    with Session() as s:
        access.invalidate(s)
        assert access.name_of("pat@example.com") == "Pat"  # (a look before the commit)
        rows["pat@example.com"]["name"] = "Zed"
        assert access.name_of("pat@example.com") == "Pat"
        s.commit()
        assert access.name_of("pat@example.com") == "Zed"


def test_records_name_a_person_as_askdnd_has_them(env, monkeypatch, db):
    """Issue 276: suggestions, entries, review questions and messages recorded the sign-in's (Google's) name."""
    from app import review, sheet_reads, suggestions, web

    owner, _ = sign_in(monkeypatch, "owner@example.com")
    sign_in(monkeypatch, "player@example.com")
    owner.post("/manage/accounts/name", data={"email": "player@example.com", "name": "Pat Lee"})
    google = {"email": "player@example.com", "name": "Player"}
    assert access.shown_name(google) == "Pat Lee"
    assert suggestions._author(google)["author_name"] == "Pat Lee"
    assert web.person_name(google) == "Pat Lee" and sheet_reads.who(google) == "Pat"  # (recaps, entries, house rules; Sync)
    own, _, first, _ = review.names_for(db, google, None)
    assert "pat lee" in own and {"pat", "player"} <= first
    assert access.shown_name({"email": "new@example.com", "name": "New"}) == "New"
    assert access.shown_name({"email": "new@example.com"}) == "new@example.com" and access.shown_name(None) == ""


def test_workshop_takes_askdnds_first_name_and_never_an_email(env, monkeypatch, db):
    """Issue 276; a standing rule (T2, docs/mockups/found-fixed-tried/): Workshop shows a first name, never an email."""
    from app.fft import views

    owner, _ = sign_in(monkeypatch, "owner@example.com")
    sign_in(monkeypatch, "player@example.com")
    google = {"email": "player@example.com", "name": "Player Person"}
    owner.post("/manage/accounts/name", data={"email": "player@example.com", "name": "Pat Lee"})
    assert views.person(db, google)["first_name"] == "Pat"
    db.scalar(select(User).where(User.email == "player@example.com")).name = "player@example.com"
    db.flush()
    assert views.person(db, google)["first_name"] == "Player"


def test_an_account_added_with_no_name_shows_googles_once_signed_in(env, monkeypatch, db):
    """Review of issue 276's fix: an account added with no name has its email as one until sign-in fills it; that's no
    name, never shown or recorded over Google's."""
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    owner.post("/manage/accounts", data={"email": "new@example.com"})
    assert db.scalar(select(User).where(User.email == "new@example.com")).name == "new@example.com"
    assert access.name_of("new@example.com") == ""
    assert access.shown_name({"email": "new@example.com", "name": "New Person"}) == "New Person"
    gen = access._cache["gen"]
    monkeypatch.setattr(config, "ALLOWED_EMAILS", parse_allowlist("owner@example.com,player@example.com,new@example.com"))
    sign_in(monkeypatch, "new@example.com")
    assert access._cache["gen"] > gen and access.name_of("new@example.com") == "New"


def test_renaming_yourself_reloads_the_page_so_the_menu_bar_shows_it(env, monkeypatch, db):
    """Issue 311 (Brett's try of check 187): a Save redraws only the page under the menu bar, so your own new name
    waited for a refresh in the menu under your picture. Renaming yourself reloads the page; anyone else's stays a
    quick redraw."""
    owner, _ = sign_in(monkeypatch, "owner@example.com")
    sign_in(monkeypatch, "player@example.com")
    mine = owner.get("/manage/accounts/rename?email=owner@example.com").text
    theirs = owner.get("/manage/accounts/rename?email=player@example.com").text
    assert 'action="/manage/accounts/name" data-reload' in mine
    assert "data-reload" not in theirs
