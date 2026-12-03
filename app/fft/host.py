"""What Found, Fixed, Tried uses of the app it lives in: the one door between the tool and askdnd (the backend
look-back's LB3, Brett's pick A, Nov 25; "FFT is a product", Nov 20: Brett's reusable tool, askdnd its first user).

Everything in app/fft/ that needs askdnd itself (who someone is, what they may do, View as, campaigns and characters,
the page library, settings, the backup's runs, route speeds) asks here, never askdnd's modules directly, so a second
app hosting the tool replaces this file and nothing else. The platform pieces every host has (the database, templates,
the page helpers, config, the live connection, file storage, errors, timing, the one-copy lock and email) are used
directly. tests/test_fft_boundary.py keeps it so. No table moves: the tool's tables stay in askdnd's database.
"""

import os
import re
import urllib.parse

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import access as _access
from app import documents  # noqa: F401  (the page library, Backstage › Documents: the tool's questions open its pages)
from app.documents import doc_id, find  # noqa: F401  (a page's id in the library, and the page with that id)
from app.models import ToolSetting  # noqa: F401  (a key and a JSON value: the tool's own small settings)


def table_use(db: Session, days: int = 28) -> dict[str, int]:
    """How often the table used each Feature use name (a feature as Backstage › Feature use names it, or "page:<name>") in the last `days` (the players' and the DM's, never admins' or
    test accounts': app/usage.py `counted`), for a Roadmap item's use of its Product Areas (Roadmap item 55, piece 3)."""
    from collections import Counter
    from datetime import UTC, datetime, timedelta

    from app import usage

    uses = usage.counted(db, None, since=datetime.now(UTC) - timedelta(days=days))
    return dict(Counter(usage._family(e.feature) for e in uses) + Counter(f"page:{e.page}" for e in uses if e.page))  # (a Feature's use names are features, or "page:<name>" for the page they happened on)

ADMIN = _access.ADMIN


# ------------------------------------------------------------------ where the Workshop lives (Roadmap item 14, step 7)

HOMES = ("askdnd", "moving", "wv")


def home() -> str:
    """Where askdnd's Workshop lives, from the one setting WORKSHOP (a Railway variable; only this reads it): "askdnd"
    (unset: nothing changes), "moving" (its pages read-only and Claude's writes refused, while Workshop Vibes is loaded),
    or "wv" (Workshop Vibes holds it; askdnd forwards notes, its deploys and its jobs there). Anything else is askdnd."""
    got = os.getenv("WORKSHOP", "").strip().lower()
    return got if got in HOMES else "askdnd"


def moved() -> bool:
    """The Workshop isn't askdnd's to change now (moving or wv)."""
    return home() != "askdnd"


MOVED_WORDS = "Workshop moved to Workshop Vibes: make this change there."


def writable(request: Request) -> None:
    """The Workshop pages' one router dependency. While the Workshop has moved, every press answers 409; once it's in
    Workshop Vibes (and WV_URL is set) opening one of its pages goes to the same page there, since the copy kept here
    is frozen and only the way back (Brett, Dec 3: the old pages confused him). While it moves, the pages stay
    readable here with the Moved band."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if moved():
            raise HTTPException(409, MOVED_WORDS)
        return
    there = wv_page(request.url.path) if home() == "wv" and _A_PAGE.match(_CAMPAIGN.sub("", request.url.path)) else None
    if there:
        if "/documents/" in there and request.query_params.get("page"):  # (a document's own page: the same word there)
            there += "?" + urllib.parse.urlencode({"page": request.query_params["page"]})
        if request.headers.get("HX-Request"):  # (a part of a page fetched in place: HTMX opens the whole page there)
            raise HTTPException(204, headers={"HX-Redirect": there})
        raise HTTPException(303, headers={"Location": there})


def wv_url() -> str:
    """Workshop Vibes' address (WV_URL), without a trailing slash; "" when it isn't set."""
    return os.getenv("WV_URL", "").strip().rstrip("/")


WV_PRODUCT = "askdnd"  # (askdnd's slug in Workshop Vibes)
_CAMPAIGN = re.compile(r"^/c/[^/]+(?=/)")
# askdnd's Workshop pages and the same page in Workshop Vibes: (a pattern on the address, its page there)
_WV_PAGES = ((re.compile(r"^/manage/(?:for-you|testing)(?:/|$)"), "/for-you"),
             (re.compile(r"^/manage/(?:feedback|product-areas)(?:/|$)"), "/p/{p}/feedback"),
             (re.compile(r"^/manage/work/(\d+)(?:/|$)"), "/p/{p}/development/plans/{0}"),
             (re.compile(r"^/manage/work(?:/|$)"), "/p/{p}/development"),
             (re.compile(r"^/manage/roadmap/(\d+)(?:/|$)"), "/p/{p}/roadmap/{0}"),
             (re.compile(r"^/manage/roadmap(?:/|$)"), "/p/{p}/roadmap"),
             (re.compile(r"^/manage/item/([a-z]\d+)$"), "/p/{p}/item/{0}"),
             (re.compile(r"^/manage/documents/([a-z0-9-]+)$"), "/p/{p}/documents/{0}"),  # (the same key: app/documents.py `doc_id`)
             (re.compile(r"^/manage/documents/?$"), "/p/{p}/documents"))


# The Workshop's pages themselves, which open in Workshop Vibes once it holds them; never the pieces other pages fetch
# (For you's count, the check card, a note's pictures, the usage window), which would throw a page elsewhere.
_A_PAGE = re.compile(r"^/manage/(?:for-you|testing|feedback|product-areas|work(?:/\d+)?|roadmap(?:/\d+)?|item/[a-z]\d+"
                     r"|documents(?:/[a-z0-9-]+)?)/?$")


def wv_page(path: str) -> str | None:
    """The same page in Workshop Vibes for one of askdnd's Workshop pages (its address), or None for any other page."""
    if not wv_url():  # (nowhere to send anyone: never a link to askdnd's own /p/…)
        return None
    path = _CAMPAIGN.sub("", path or "")
    for pattern, there in _WV_PAGES:
        m = pattern.match(path)
        if m:
            return wv_url() + there.format(*m.groups(), p=WV_PRODUCT)
    return None


def moved_band(request) -> dict | None:
    """What a Workshop page's Moved band says ({"href"}), or None: nothing has moved, or it isn't a Workshop page."""
    if not moved():
        return None
    path = _CAMPAIGN.sub("", request.url.path)
    if not any(pattern.match(path) for pattern, _ in _WV_PAGES):
        return None
    return {"href": wv_page(path), "home": home()}


# ------------------------------------------------------------------ the host's background jobs (app/jobs.py)

def job_kind(name: str, queue: str, run, **kw):
    """Register a kind of background job (app/jobs.py `Kind`): the web app and the worker load the same."""
    from datetime import timedelta

    from app import jobs

    kw = {k: timedelta(seconds=v) if k in ("timeout", "keep_done") and isinstance(v, int | float) else v for k, v in kw.items()}
    return jobs.register(jobs.Kind(name, queue, run, **kw))


def job_expected(words: str) -> Exception:
    """A failure a job expects at times (another service not answering): kept on the job as its words alone."""
    from app import jobs

    return jobs.Expected(words)


def enqueue(db: Session, kind: str, payload: dict, dedup_key: str, label: str = "", by: str = "") -> int:
    """A background job, in the caller's transaction; one with the same dedup_key already waiting or running is kept."""
    from app import jobs

    return jobs.enqueue(db, kind, payload, dedup_key, label=label, by=by)[0]


# ------------------------------------------------------------------ people and sign-in

def signed_in(request) -> dict | None:
    """The signed-in person ({email, name}) or None."""
    from app.auth import current_user

    return current_user(request)


def is_admin(user: dict | None) -> bool:
    from app.auth import is_admin as admin

    return admin(user)


def level(email: str | None):
    """Their access level (ADMIN for an admin), None for no account."""
    return _access.level(email)


def is_owner(email: str | None) -> bool:
    """askdnd's owner (ADMIN_EMAILS, set on Railway): in Workshop Vibes, their own notes go straight in (trusted)."""
    return _access.is_owner(email)


def role(email: str | None) -> str | None:
    """Their role at the table (dm, player, reviewer), if any."""
    return _access.role(email)


def sends_feedback(email: str | None) -> bool:
    """Whether they may send a note (admins and the accounts switched on for it)."""
    return _access.sends_feedback(email)


def account(db: Session, user: dict | None):
    """Their account row (created on first sight), or None."""
    from app import picks

    return picks.user_row(db, user)


def account_by_id(db: Session, user_id: int | None):
    from app.models import User

    return db.get(User, user_id) if user_id else None


def first_name(name: str) -> str:
    """A first name only (Claude and the tool's pages never show a full name or an email)."""
    from app.extraction import first_name as first

    return first(name)


# ------------------------------------------------------------------ View as and campaigns

def viewing(session) -> dict | None:
    """Whom an admin is viewing as, if anyone."""
    from app import view_as

    return view_as.viewing(session)


def view_refusal(real_email: str, as_email: str) -> str:
    """Why View as may not show this person ("" when it may)."""
    from app import view_as

    return view_as.refusal(real_email, as_email)


def character_exists(db: Session, character_id: int) -> bool:
    from app.models import Character

    return db.get(Character, character_id) is not None


def character_player(db: Session, character_id: int):
    """The account that plays a character, or None (no character, or no player in askdnd)."""
    from app.models import Character

    ch = db.get(Character, character_id)
    return account_by_id(db, ch.owner_id) if ch is not None and ch.owner_id else None


def current_campaign(email: str) -> dict | None:
    """The campaign a person has open ({id, …}), if any."""
    return _access.current_campaign(email)


def remember_campaign(db: Session, email: str, campaign_id: int) -> None:
    """Open this campaign for them next (a test round goes back where it started)."""
    from app import campaign_paths

    campaign_paths.remember_in(db, email, campaign_id)


def test_campaign_name(db: Session, *, slug: str = "", character_id: int | None = None) -> str:
    """The name of the test campaign a page is in, by its address's slug or a character in it; "" when it isn't one."""
    from app.models import Campaign, CampaignCharacter

    if slug:
        camp = db.scalar(select(Campaign).where(Campaign.slug == slug))
        return camp.name if camp is not None and camp.is_test else ""
    if character_id is not None:
        camp = db.scalar(select(Campaign).join(CampaignCharacter, CampaignCharacter.campaign_id == Campaign.id)
                         .where(CampaignCharacter.character_id == character_id, CampaignCharacter.left_on.is_(None), Campaign.is_test.is_(True)))
        return camp.name if camp is not None else ""
    return ""


def review_characters(db: Session) -> list[str]:
    """The characters a review can look through (Dig into a feature's With which characters; Roadmap item 46): the
    table's own, in its real campaigns, by name; a test campaign's are "the test sheets" (app/data/review_fills.json)."""
    from app.models import Campaign, CampaignCharacter, Character

    return list(db.scalars(select(Character.name).join(CampaignCharacter, CampaignCharacter.character_id == Character.id)
                           .join(Campaign, Campaign.id == CampaignCharacter.campaign_id)
                           .where(CampaignCharacter.left_on.is_(None), Campaign.is_test.is_(False))
                           .group_by(Character.name).order_by(func.min(Character.id))))


# ------------------------------------------------------------------ the host's jobs and speeds (Development › Scheduled)

def backup_runs(db: Session, name: str, limit: int = 1) -> list[dict]:
    """The backup's latest runs, newest first, as Scheduled shows them ({at, result, words}); it reports to its own table."""
    from app.models import JobRun

    return [{"at": r.finished_at, "result": "ok" if r.status == "ok" else "failed", "words": r.detail[:200] if r.status != "ok" else ""}
            for r in db.scalars(select(JobRun).where(JobRun.name == name).order_by(JobRun.id.desc()).limit(limit))]


def route_speeds(db: Session, days: int) -> dict:
    """Each route's time over the last `days` days, slowest tenth first, and the line a slow one crosses."""
    from app import speed

    return {"routes": speed.week(db, days), "slow_p90_ms": speed.SLOW_P90_MS}


def game_weekday(db: Session) -> int | None:
    """The table's usual game night (0 Monday … 6 Sunday): the weekday most of the last twelve played sessions fell on,
    in any campaign but a test one; None before any (Usage Limit Awareness keeps some of the week for it)."""
    from app.models import Campaign, GameSession

    days = [d.weekday() for d in db.scalars(select(GameSession.played_on).join(Campaign, Campaign.id == GameSession.campaign_id)
                                            .where(GameSession.played_on.is_not(None), Campaign.is_test.is_(False))
                                            .order_by(GameSession.played_on.desc()).limit(12))]
    return max(dict.fromkeys(days), key=days.count) if days else None  # (a tie: the more recent night)
