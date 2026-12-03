"""Backstage › Global › Documents (Brett, Nov 6): every page made for askdnd (guides, plans, designs, earlier ones) in one
place, for admins, read from the repo's own copies, so nothing depends on claude.ai to be found or kept.

The list is docs/library.json, the one source (the Roadmap page's table of documents was written from it until the
Roadmap moved into askdnd, Nov 20). A plan (Markdown) is shown in the page; an HTML page or a design's boards open in a sealed
frame: served with a Content-Security-Policy sandbox, so their scripts run without askdnd's origin (no sign-in, no
storage, no requests as you), from an address that carries a signed key good for an hour (the frame's own requests
for a page's pictures and styles can't carry the sign-in), and with no referrer, so the key never leaves askdnd.
"""

import hashlib
import json
import mimetypes
import re
import time
from collections.abc import Callable
from functools import cache
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer
from markupsafe import Markup, escape

from app import config, states, web
from app.auth import is_admin
from app.db import get_db
from app.render import markdown_to_html
from app.templating import _static, templates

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


# Pages Claude sends before their repo copy lands (item 39, scope v7, Nov 24: a page is data, not code, so it reaches
# Brett in seconds, not after a pull request and a deploy; rules.send_page keeps them). A sent copy is shown while it
# differs from the repo's; once a deploy carries the same page, rules.prune_landed_pages removes it, so the repo's
# copy (and any later change to it) is shown again.
ENTRY_KEYS = ("title", "kind", "status", "state", "date", "what", "line", "link")
CACHE_SECONDS = 10


def _sent_from_db() -> dict:
    from app.db import SessionLocal, engine

    if engine is None:
        return {"docs": {}, "files": {}}
    with SessionLocal() as db:
        return sent_from(db)


def sent_from(db) -> dict:
    """{"docs": {source: (entry, sent_at)}, "files": {path: digest}}: what Claude sent, without the files' bodies. None
    once the Workshop is in Workshop Vibes (step 7): `page send` goes there, and Documents shows the repo's copies."""
    from sqlalchemy import select

    from app.fft import host
    from app.fft.models import FftSentDoc, FftSentFile

    if host.moved():
        return {"docs": {}, "files": {}}

    return {"docs": {d.source: (dict(d.entry or {}), d.sent_at) for d in db.scalars(select(FftSentDoc))},
            "files": dict(db.execute(select(FftSentFile.path, FftSentFile.digest)).all())}


loader: Callable[[], dict] = _sent_from_db
_cache: dict = {"rows": {"docs": {}, "files": {}}, "at": 0.0}


def invalidate() -> None:
    _cache["at"] = 0.0


def _sent() -> dict:
    if time.monotonic() - _cache["at"] > CACHE_SECONDS:
        try:
            _cache["rows"] = loader()
        except Exception:
            pass  # database unavailable: the repo's pages still open
        _cache["at"] = time.monotonic()
    return _cache["rows"]


def same_entry(a: dict, b: dict) -> bool:
    """Whether a sent entry (a) is what the repo's (b) says: on the fields the sent one has (one sent before a field
    existed, a page's state and line from Nov 24, still lands)."""
    return all(str(a.get(k) or "") == str(b.get(k) or "") for k in ENTRY_KEYS if k in a)


def repo_library() -> tuple[dict, ...]:
    """docs/library.json as the repo's copy has it, read again when it changes."""
    return _library(LIBRARY.stat().st_mtime)


def library() -> tuple[dict, ...]:
    """docs/library.json with the pages Claude sent: a sent entry that differs from the repo's takes its place, and one
    the repo doesn't have yet comes first (the list is newest first)."""
    repo = repo_library()
    sent = _sent()["docs"]
    if not sent:
        return repo
    out, seen = [], set()
    for e in repo:
        s = sent.get(e["source"])
        out.append({**s[0], "source": e["source"], "id": e["id"], "sent": True} if s and not same_entry(s[0], e) else e)
        seen.add(e["source"])
    new = sorted(((src, ent, at) for src, (ent, at) in sent.items() if src not in seen), key=lambda x: x[2], reverse=True)
    return tuple([{**ent, "source": src, "id": doc_id(src), "sent": True} for src, ent, _ in new] + out)


def find(did: str) -> dict | None:
    return next((e for e in library() if e["id"] == did), None)


_LINK = re.compile(r"claude\.ai/(?:code/)?artifact/([A-Za-z0-9_-]+)|(docs/[A-Za-z0-9_./-]+\.(?:html|md))")


def linked(*texts: str) -> list[dict]:
    """The pages these words point to (a claude.ai link or a docs/ path), each as it opens inside askdnd: Documents'
    entry, in the order first named (issue 105, Brett's note Nov 23: a Roadmap item's scope named its page but nothing
    opened it). A link that isn't in docs/library.json is left out."""
    out: dict[str, dict] = {}
    for words in texts:
        for m in _LINK.finditer(words or ""):
            art, path = m.group(1), m.group(2)
            e = next((x for x in library() if (art and (x.get("link") or "").rstrip("/").endswith("/" + art)) or (path and x["source"] == path)), None)
            if e is not None and e["id"] not in out:
                out[e["id"]] = {"id": e["id"], "title": e["title"], "status": e.get("status", ""), "href": f"/manage/documents/{e['id']}"}
    return list(out.values())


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


@cache
def _digest_of(path: Path, mtime: float) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def repo_digest(rel: str) -> str | None:
    """The sha256 of the repo's copy of a file, or None when the repo has none."""
    path = inside_docs(rel)
    return _digest_of(path, path.stat().st_mtime) if path is not None and path.is_file() else None


def _from_sent(rel: str) -> bool:
    """Whether a file is read from what Claude sent: the repo has none, or a different one (not landed yet)."""
    digest = _sent()["files"].get(rel)
    return digest is not None and repo_digest(rel) != digest


def read(db, rel: str) -> bytes | None:
    """A file's contents, from the newer copy: Claude's sent one or the repo's."""
    if not safe(rel):
        return None
    if _from_sent(rel):
        from sqlalchemy import select

        from app.fft.models import FftSentFile

        body = db.scalar(select(FftSentFile.body).where(FftSentFile.path == rel))
        if body is not None:
            return bytes(body)
    path = inside_docs(rel)
    return path.read_bytes() if path is not None and path.is_file() else None


_LINK_WORDS = re.compile(r"(?<![\w/.])(?:https?://)?(?:" + _LINK.pattern + r")")  # (a whole address or path, never the end of another one)


def with_links(words: str) -> Markup:
    """Words as a person reads them, each page they point to named by its title and opening inside askdnd (Roadmap item
    55, round 3, Brett's pick 1A: a step showed a raw claude.ai address). A link not in the library stays as written."""
    out, last, pages = [], 0, None
    for m in _LINK_WORDS.finditer(words or ""):
        hit = _LINK.search(m.group(0))
        art, path = hit.group(1), hit.group(2)
        pages = library() if pages is None else pages
        e = next((x for x in pages if (art and (x.get("link") or "").rstrip("/").endswith("/" + art)) or (path and x["source"] == path)), None)
        out.append(escape(words[last:m.start()]))
        out.append(Markup('<a href="{0}" data-modal-url="{0}?part=1" data-modal-size="full" data-open-doc>{1} ↗</a>').format(f"/manage/documents/{e['id']}", e["title"])
                   if e is not None else escape(m.group(0)))
        last = m.end()
    out.append(escape((words or "")[last:]))
    return Markup("").join(out)


def pages_of(entry: dict) -> list[str]:
    """What a document opens to: one file, or a design's boards (its HTML files, the main one first), from the repo's
    copy and what Claude sent."""
    rel = entry["source"].removeprefix("docs/")
    sent = _sent()["files"]
    if rel in sent or ((p := inside_docs(rel)) is not None and p.is_file()):
        return [rel] if safe(rel) else []
    if not safe(rel.rstrip("/")):
        return []
    folder = rel.rstrip("/") + "/"
    found = {p.relative_to(DOCS).as_posix() for p in (DOCS / folder).rglob("*.html")
             if not any(x.startswith(".") for x in p.relative_to(DOCS).parts)} if inside_docs(folder.rstrip("/")) else set()
    found |= {f for f in sent if f.startswith(folder) and f.endswith(".html")}
    return sorted(found, key=lambda f: (Path(f).name.split(".")[0].lower() not in ("main", "index"), f.removeprefix(folder).lower()))  # (Main.dc.html too)


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.SESSION_SECRET or "local", salt="documents")


def file_url(page: str) -> str:
    """The sealed frame's address for one page: a key for the page's own folder (so its pictures and styles load),
    then the page's path."""
    folder, name = page.rsplit("/", 1) if "/" in page else ("", page)
    return f"/manage/documents/f/{_signer().dumps(folder)}/{page}"


def _workshop(request: Request) -> None:
    """Documents is the Workshop's: once it's in Workshop Vibes, its pages open there (app/fft/host.py `writable`)."""
    from app.fft import host

    host.writable(request)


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
def document_page(request: Request, did: str, page: str = "", part: int = 0, decision: int = 0, v: int = 0, db=Depends(get_db)):
    """One document: a plan in the page, anything else in the sealed frame, a design's boards as tabs. `part=1`: the
    page alone in a window nearly as big as the screen (For you's Open mockup, Brett, Nov 17: "a large modal")."""
    _, stop = web.require(request, is_admin, "askdnd's documents are for admins.")
    if stop:
        return stop
    entry = find(did)
    pages = pages_of(entry) if entry else []
    if not pages:
        return web.not_found(request, "That document isn't in the library.")
    current = next((p for p in pages if p == page), pages[0])  # (one of its own listed pages, never the address's text)
    from sqlalchemy import select

    from app.fft.models import FftDocVersion

    versions = list(db.execute(select(FftDocVersion.n, FftDocVersion.sent_at, FftDocVersion.body.is_not(None)).where(FftDocVersion.doc == entry["source"])
                               .order_by(FftDocVersion.n)).all())  # (each version sent, an earlier one opened again: Roadmap item 55, piece 3)
    v = v if any(n == v and has for n, _, has in versions[:-1]) else 0
    body = None
    if current.endswith(".md"):
        body = Markup(markdown_to_html((read(db, current) or b"").decode(errors="replace"), lambda _name: None))  # noqa: S704
    if part:  # (a plan written as text too, in the window as itself: it showed the whole page there, unscrollable, Nov 19)
        from app.fft.models import FftQuestion

        d = db.get(FftQuestion, decision) if decision else None  # (a decision's mockup: its question at the window's foot, Roadmap item 55)
        d = d if d is not None and d.item_id and d.doc_path == entry["source"] and d.answered_at is None else None
        offer = reviewing = False
        if d is not None:  # (while its scope waits on Brett, picked then sent: Start a review or Send now; piece 2)
            from app.fft import rules
            from app.fft.models import FftItem

            owner = db.get(FftItem, d.item_id)
            offer = owner is not None and owner.section in rules.ROADMAP_SECTIONS and rules.waits_on_brett(rules.latest_scope(db, owner))
            reviewing = offer and owner.review_at is not None
        return templates.TemplateResponse(request, "_document_window.html", {"e": entry, "body": body, "frame": None if body else file_url(current) + (f"?v={v}" if v else ""), "d": d,
                                                                             "offer": offer, "reviewing": reviewing, "versions": versions, "v": v})
    return templates.TemplateResponse(request, "manage_document.html", {
        "e": entry, "pages": pages, "current": current, "body": body, "frame": None if body else file_url(current) + (f"?v={v}" if v else ""), "versions": versions, "v": v,
        "label": lambda p: Path(p).name.removesuffix(".dc.html").removesuffix(".html")})


@router.get("/manage/documents/f/{key}/{rel:path}")
def document_file(key: str, rel: str, v: int = 0, db=Depends(get_db)):
    """A page or one of its files, for the sealed frame: only under the folder its key was made for, only for an
    hour, never askdnd's origin (the sandbox), never sent on to anyone (no referrer)."""
    try:
        folder = _signer().loads(key, max_age=KEY_SECONDS)
    except BadSignature:
        return Response("This link has run out. Open the document again from Backstage › Global › Documents.", status_code=403)
    data = read(db, rel) if (folder == "" or rel.startswith(folder + "/")) and not (folder == "" and "/" in rel) else None
    if data is not None and v:  # (an earlier version of the page itself, kept when it was sent: piece 3)
        from sqlalchemy import select

        from app.fft.models import FftDocVersion

        mine = ["docs/" + rel] + (["docs/" + rel.removesuffix("index.html")] if rel.endswith("/index.html") else [])  # (a folder's version is its index page)
        old = db.scalar(select(FftDocVersion.body).where(FftDocVersion.doc.in_(mine), FftDocVersion.n == v))
        data = bytes(old) if old is not None else data  # (a design's other boards and its files are only kept as they are now)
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
        # (every mockup, older ones too, gets the comment layer: pins where Brett clicks, issue 24; it does nothing alone)
        layer = f'<script src="{_static("doc-layer.js")}" defer></script>'
        at = page.lower().rfind("</body>")
        page = page[:at] + layer + page[at:] if at >= 0 else page + layer
        return HTMLResponse(page, headers=headers)
    return Response(data, media_type=kind, headers=headers)
