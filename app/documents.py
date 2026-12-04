"""Backstage › Global › Documents (Brett, Nov 6): every page made for askdnd (guides, plans, designs, earlier ones) in one
place, for admins, read from the repo's own copies, so nothing depends on claude.ai to be found or kept.

The list is docs/library.json, the one source. A plan (Markdown) is shown in the page; an HTML page or a design's
boards open in a sealed frame: served with a Content-Security-Policy sandbox, so their scripts run without askdnd's
origin (no sign-in, no storage, no requests as you), from an address that carries a signed key good for an hour (the
frame's own requests for a page's pictures and styles can't carry the sign-in), and with no referrer, so the key never
leaves askdnd.

Documents is the Workshop's, in Workshop Vibes since Dec 3: where WV_URL is set, its two pages open the same page there
(app/fft/host.py `forward`); the sealed frame's files still answer here.
"""

import json
import mimetypes
import re
from functools import cache
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer
from markupsafe import Markup

from app import config, states, web
from app.auth import is_admin
from app.render import markdown_to_html
from app.templating import templates

router = APIRouter()

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
LIBRARY = DOCS / "library.json"
KEY_SECONDS = 3600
# The groups, in order, and what each holds
KINDS = (
    ("guide", "Guides you use", "Kept current: how things work and how to do them"),
    ("plan", "Plans", "What's being built and why, in the order it happens"),
    ("design", "Designs", "Mockups and proposals, with what was chosen and whether it's built"),
    ("earlier", "Earlier and superseded", "Kept for the record; a newer page took over"),
)
# Each document's state, a fixed key in docs/library.json (Brett's picks S2 and D1 on docs/mockups/backstage-design-review/,
# Nov 24): its word and colour come from the key, never from the status's words (which said the same thing ten ways,
# coloured by their first word). Waiting on you amber, in hand blue, current or done green, earlier grey.
STATES = ("waiting", "building", "current", "done", "earlier")  # (each one's word and colour: app/states.py, the one key, AU2)
VIEWS = (("waiting", "Waiting on you"), ("current", "Current"), ("all", "All"))
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def date_rank(when: str) -> int:
    """A row's date as a number to sort by, newest highest ("Nov 24" → 1124); 0 when it isn't one. The library's dates
    have no year and begin in October 2026, so January to September count as the year after (2027: until next October,
    when the dates need their year)."""
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})\b", when or "")
    if not m or m.group(1).lower() not in _MONTHS:
        return 0
    month = _MONTHS[m.group(1).lower()]
    return (month + (12 if month < 10 else 0)) * 100 + int(m.group(2))


def state_of(e: dict) -> str:
    """A document's state: its key, or earlier for one in the earlier group, else current."""
    s = e.get("state") or ""
    return s if s in STATES else ("earlier" if e.get("kind") == "earlier" else "current")


def rows_for(entries) -> list[dict]:
    """The list's rows: each document with its state's word and colour, its group (an earlier one moves to Earlier and
    superseded, whatever its kind), the views it shows in, and its place: by group, newest first within it."""
    order = {k: i for i, (k, _, _) in enumerate(KINDS)}
    names = {k: n for k, n, _ in KINDS}
    out = []
    for e in entries:
        st = state_of(e)
        group = "earlier" if st == "earlier" else (e.get("kind") if e.get("kind") in order else "earlier")
        views = {"waiting": "waiting all", "building": "current all", "current": "current all"}.get(st, "all")
        out.append({"e": e, "state": st, "word": states.word(st), "tone": states.tone(st), "group": names[group], "views": views,
                    "line": e.get("line") or e.get("what") or "", "rank": order[group] * 10000 + (9999 - date_rank(e.get("date", "")))})
    return sorted(out, key=lambda r: r["rank"])


# (allow-forms so a mockup's form reaches its own script, its Save my picks; form-action 'none' so no form sends anywhere:
# Brett's round, Nov 18)
SANDBOX = ("sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox; form-action 'none'; "
           "default-src 'self' 'unsafe-inline' data: blob:; "
           "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' data: https://fonts.gstatic.com; "
           "script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com; "
           "img-src 'self' data: blob: https:")


def doc_id(source: str) -> str:
    """A document's address in askdnd: its repo path, as a word (docs/artifacts/recording-to-recap.html → artifacts-recording-to-recap)."""
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"\.(html|md)$", "", source.removeprefix("docs/")).lower()).strip("-")


@cache
def _library(mtime: float) -> tuple[dict, ...]:
    return tuple({**e, "id": doc_id(e["source"])} for e in json.loads(LIBRARY.read_text()))


def library() -> tuple[dict, ...]:
    """docs/library.json as the repo's copy has it, read again when it changes."""
    return _library(LIBRARY.stat().st_mtime)


def find(did: str) -> dict | None:
    return next((e for e in library() if e["id"] == did), None)


def safe(rel: str) -> bool:
    """A path under docs/, never outside it and never a hidden file."""
    if not rel or "\\" in rel or rel.startswith("/") or any(part.startswith(".") for part in Path(rel).parts):
        return False
    return (DOCS / rel).resolve().is_relative_to(DOCS)


def inside_docs(rel: str) -> Path | None:
    """A path under docs/ that's in the repo's copy; None otherwise. (Its own checks, next to the use: CodeQL's path
    check doesn't follow them into `safe`, #486.)"""
    if not rel or "\\" in rel or rel.startswith("/") or any(part.startswith(".") for part in Path(rel).parts):
        return None
    path = (DOCS / rel).resolve()
    if not path.is_relative_to(DOCS) or not path.exists():
        return None
    return path


def read(rel: str) -> bytes | None:
    """A file's contents, from the repo's copy."""
    if not safe(rel):
        return None
    path = inside_docs(rel)
    return path.read_bytes() if path is not None and path.is_file() else None


def pages_of(entry: dict) -> list[str]:
    """What a document opens to: one file, or a design's boards (its HTML files, the main one first)."""
    rel = entry["source"].removeprefix("docs/")
    if (p := inside_docs(rel)) is not None and p.is_file():
        return [rel] if safe(rel) else []
    if not safe(rel.rstrip("/")):
        return []
    folder = rel.rstrip("/") + "/"
    found = {p.relative_to(DOCS).as_posix() for p in (DOCS / folder).rglob("*.html")
             if not any(x.startswith(".") for x in p.relative_to(DOCS).parts)} if inside_docs(folder.rstrip("/")) else set()
    return sorted(found, key=lambda f: (Path(f).name.split(".")[0].lower() not in ("main", "index"), f.removeprefix(folder).lower()))  # (Main.dc.html too)


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.SESSION_SECRET or "local", salt="documents")


def file_url(page: str) -> str:
    """The sealed frame's address for one page: a key for the page's own folder (so its pictures and styles load),
    then the page's path."""
    folder, name = page.rsplit("/", 1) if "/" in page else ("", page)
    return f"/manage/documents/f/{_signer().dumps(folder)}/{page}"


def _workshop(request: Request) -> None:
    """Documents is the Workshop's: where WV_URL is set, its pages open in Workshop Vibes (app/fft/host.py `forward`)."""
    from app.fft import host

    host.forward(request)


@router.get("/manage/documents", dependencies=[Depends(_workshop)])
def library_page(request: Request):
    """Every document, in its group, newest first within it, on the shared list pieces: Waiting on you · Current · All
    (starting on what waits on you, else Current), the search box (title, state, status and what it is), a row opening
    the document in the large window over the list (Brett's picks D1–D3, Nov 24)."""
    _, stop = web.require(request, is_admin, "askdnd's documents are for admins.")
    if stop:
        return stop
    rows = rows_for(library())
    waiting = sum(1 for r in rows if r["state"] == "waiting")
    return templates.TemplateResponse(request, "manage_documents.html", {
        "rows": rows, "count": len(rows), "views": VIEWS, "start": "waiting" if waiting else "current",
        "notes": {name: about for _, name, about in KINDS}})


@router.get("/manage/documents/{did}", dependencies=[Depends(_workshop)])
def document_page(request: Request, did: str, page: str = "", part: int = 0):
    """One document: a plan in the page, anything else in the sealed frame, a design's boards as tabs. `part=1`: the
    page alone in a window nearly as big as the screen (Brett, Nov 17: "a large modal")."""
    _, stop = web.require(request, is_admin, "askdnd's documents are for admins.")
    if stop:
        return stop
    entry = find(did)
    pages = pages_of(entry) if entry else []
    if not pages:
        return web.not_found(request, "That document isn't in the library.")
    current = next((p for p in pages if p == page), pages[0])  # (one of its own listed pages, never the address's text)
    body = None
    if current.endswith(".md"):
        body = Markup(markdown_to_html((read(current) or b"").decode(errors="replace"), lambda _name: None))  # noqa: S704
    frame = None if body else file_url(current)
    if part:  # (a plan written as text too, in the window as itself: it showed the whole page there, unscrollable, Nov 19)
        return templates.TemplateResponse(request, "_document_window.html", {"e": entry, "body": body, "frame": frame})
    return templates.TemplateResponse(request, "manage_document.html", {
        "e": entry, "pages": pages, "current": current, "body": body, "frame": frame,
        "label": lambda p: Path(p).name.removesuffix(".dc.html").removesuffix(".html")})


@router.get("/manage/documents/f/{key}/{rel:path}")
def document_file(key: str, rel: str):
    """A page or one of its files, for the sealed frame: only under the folder its key was made for, only for an
    hour, never askdnd's origin (the sandbox), never sent on to anyone (no referrer)."""
    try:
        folder = _signer().loads(key, max_age=KEY_SECONDS)
    except BadSignature:
        return Response("This link has run out. Open the document again from Backstage › Global › Documents.", status_code=403)
    data = read(rel) if (folder == "" or rel.startswith(folder + "/")) and not (folder == "" and "/" in rel) else None
    if data is None:
        return Response("Not found", status_code=404)
    headers = {"Content-Security-Policy": SANDBOX, "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
               "Cache-Control": "private, max-age=300"}
    kind = mimetypes.guess_type(Path(rel).name)[0] or "application/octet-stream"
    if kind == "text/html":
        page = data.decode(errors="replace")
        if not page.lstrip()[:15].lower().startswith("<!doctype"):  # (claude.ai pages are written without their skeleton)
            page = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,'
                    'initial-scale=1"></head><body style="margin:0">' + page + "</body></html>")
        return HTMLResponse(page, headers=headers)
    return Response(data, media_type=kind, headers=headers)
