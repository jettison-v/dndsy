"""What askdnd's side of Workshop Vibes uses of askdnd itself: the one door between app/fft/ and the rest of the app
(the backend look-back's LB3, Brett's pick A, Nov 25). Everything in app/fft/ that needs askdnd (who someone is, what
they may do, View as, background jobs) asks here, never askdnd's modules directly; the platform pieces (the database,
templates, the page helpers, config, the live connection, file storage, errors) are used directly.
tests/test_fft_boundary.py keeps it so.

The Workshop (Feedback, For you, Development, the Roadmap) lives in Workshop Vibes since Dec 3, and only there
(Roadmap item 64: askdnd cleared of it). askdnd keeps the note path (sending a note, Notes you sent, the outbox and
the replies: app/fft/wv.py) and forwards the Workshop's old page addresses to the same page there (`moved_router`)."""

import os
import re
import urllib.parse

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.orm import Session

from app import access as _access
from app import web
from app.models import ToolSetting  # noqa: F401  (a key and a JSON value: the tool's own small settings)

ADMIN = _access.ADMIN


# ------------------------------------------------------------------ Workshop Vibes' address and its pages

def wv_url() -> str:
    """Workshop Vibes' address (WV_URL), without a trailing slash; "" when it isn't set."""
    return os.getenv("WV_URL", "").strip().rstrip("/")


WV_PRODUCT = "askdnd"  # (askdnd's slug in Workshop Vibes)
_CAMPAIGN = re.compile(r"^/c/[^/]+(?=/)")
# askdnd's old Workshop pages and the same page in Workshop Vibes: (a pattern on the address, its page there)
_WV_PAGES = ((re.compile(r"^/manage/(?:for-you|testing|workshop)(?:/|$)"), "/p/{p}/for-you"),  # (Backstage's one link, Dec 4)
             (re.compile(r"^/manage/(?:feedback|product-areas)(?:/|$)"), "/p/{p}/feedback"),
             (re.compile(r"^/manage/work/(\d+)(?:/|$)"), "/p/{p}/development/plans/{0}"),
             (re.compile(r"^/manage/work(?:/|$)"), "/p/{p}/development"),
             (re.compile(r"^/manage/roadmap/(\d+)(?:/|$)"), "/p/{p}/roadmap/{0}"),
             (re.compile(r"^/manage/roadmap(?:/|$)"), "/p/{p}/roadmap"),
             (re.compile(r"^/manage/item/([a-z]\d+)$"), "/p/{p}/item/{0}"),
             (re.compile(r"^/manage/documents/([a-z0-9-]+)$"), "/p/{p}/documents/{0}"),  # (the same key: app/documents.py `doc_id`)
             (re.compile(r"^/manage/documents/?$"), "/p/{p}/documents"))


def wv_page(path: str) -> str | None:
    """The same page in Workshop Vibes for one of askdnd's old Workshop pages (its address), or None for any other page
    or while WV_URL isn't set (nowhere to send anyone: never a link to askdnd's own /p/…)."""
    if not wv_url():
        return None
    path = _CAMPAIGN.sub("", path or "")
    for pattern, there in _WV_PAGES:
        m = pattern.match(path)
        if m:
            return wv_url() + there.format(*m.groups(), p=WV_PRODUCT)
    return None


def forward(request: Request) -> None:
    """Opening an old Workshop page (Documents too) goes to the same page in Workshop Vibes: a 303, or HX-Redirect for a
    part of a page fetched in place (HTMX then opens the whole page there). Nothing when WV_URL isn't set."""
    there = wv_page(request.url.path)
    if not there:
        return
    if "/documents/" in there and request.query_params.get("page"):  # (a document's own page: the same word there)
        there += "?" + urllib.parse.urlencode({"page": request.query_params["page"]})
    if request.headers.get("HX-Request"):
        raise HTTPException(204, headers={"HX-Redirect": there})
    raise HTTPException(303, headers={"Location": there})


moved_router = APIRouter()
# The Workshop's old pages (For you, Testing, Feedback, Product areas, Development and its plans, the Roadmap and its
# items, the item window), each only forwarded now, so old bookmarks keep working; the Backstage menu has one link,
# /manage/workshop (Workshop Vibes' For you for askdnd; app/manage.py `PAGES`, Brett, Dec 4). Under a campaign's address too (/c/<campaign>/…: app/campaign_paths.py hands them the rest).
MOVED_PAGES = ("/manage/workshop", "/manage/for-you", "/manage/testing", "/manage/feedback", "/manage/product-areas", "/manage/work",
               "/manage/work/{n:int}", "/manage/roadmap", "/manage/roadmap/{n:int}", "/manage/item/{key}")


def _moved(request: Request):
    forward(request)
    return web.not_found(request, "That page is in Workshop Vibes now, and askdnd doesn't know its address (WV_URL).")


for _path in MOVED_PAGES:
    moved_router.add_api_route(_path, _moved, methods=["GET"])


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


def use_totals(db: Session, first, last) -> list[dict]:
    """The table's uses per Feature per day, `first` to `last`, as Workshop Vibes takes them (app/usage.py `wv_totals`)."""
    from app import usage

    return usage.wv_totals(db, first, last)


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


def first_name(name: str) -> str:
    """A first name only (Claude and Workshop Vibes never get a full name or an email)."""
    from app.extraction import first_name as first

    return first(name)


def viewing(session) -> dict | None:
    """Whom an admin is viewing as, if anyone."""
    from app import view_as

    return view_as.viewing(session)
