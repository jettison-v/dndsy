"""Workshop Vibes, from askdnd's side (Roadmap item 14, step 7; item 64: the only home of askdnd's Workshop since
Dec 3; Workshop Vibes' docs/move-askdnd.md and docs/api.md). askdnd keeps what only it can make and forwards it, while
WV_URL is set and it isn't staging (`enabled`; your own computer and the tests leave WV_URL unset):

- **notes**: a note anyone sends is still saved here (the outbox) and forwarded, with the safe copy of each picture, to
  `POST /v1/products/askdnd/notes` with the product key (WV_PRODUCT_KEY), as a person's id and first name only, never an
  email (T2), with `context.askdnd_note` (Workshop Vibes de-duplicates on it). Its number there is kept in the note's
  context (`wv_number`). Each is held (`wv_outbox`) and sent by a background job (app/jobs.py, kind `wv_note`), and a
  sweep every 5 minutes queues any not yet forwarded;
- **a sender's lines**: their own line on their note (an answer to a question, more words, Does it work now?) goes to
  `POST …/notes/<n>/lines` with its askdnd id (de-duplicated there), each line keeping its own state in its context;
- **replies**: each minute askdnd asks what changed on its notes (`GET …/notes?since=`) and writes it back onto them
  (where each stands, the issue it became, the lines meant for its sender, keyed by Workshop Vibes' name for each);
- **the deploy**: the commit askdnd runs, a job after each deploy (`deploy_live`);
- **the pause**: Workshop Vibes' signed Deploys answer, checked here (`freeze`); the last valid one stands in while
  Workshop Vibes can't be reached; with none, not paused (Brett's pick);
- **jobs**: the Mac Mini's and GitHub's job reports, forwarded with their own keys (WV_RUNNER_KEY, WV_GITHUB_KEY);
- **askdnd's own findings**: the Sentry look and the weekly speed review send notes, as askdnd, through the outbox.

A refusal (a 4xx Workshop Vibes means) is kept on its note or line with why, reported to Sentry once and counted on
Backstage's Overview, and `python -m app.fft.wv requeue` sends them again; 401, 403, 408, 409, 425 and 429 are tried
again like no answer. A sender's line waits with its note: it goes once its note has a number there, never while the
note waits or was refused (issue 344: a refused note's lines were queued every 5 minutes for good). A refused replies
question is kept (`REPLIES_REFUSED`, on Overview), reported once, and asked again hourly, not each minute (issue 344). Keys and address are Railway variables (WV_URL, WV_PRODUCT_KEY, WV_GITHUB_KEY, WV_RUNNER_KEY,
WV_DEPLOYS_PUBLIC_KEY, WV_COMPANY); askdnd-worker needs them too when it runs the jobs."""

import base64
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.fft import host
from app.fft.host import ToolSetting
from app.fft.models import NoteIssue, NoteLine, NotePicture, SentNote

log = logging.getLogger(__name__)

QUEUE = "wv"
KIND, LINE, REPLIES, DEPLOY_JOB, USES_JOB = "wv_note", "wv_line", "wv_replies", "wv_deploy", "wv_uses"  # (its background jobs)
OUTBOX, NUMBER, REFUSED = "wv_outbox", "wv_number", "wv_refused"  # (in a note's context: held, its number there, why it refused)
HELD, SENT, WORKS, KEY = "wv_held", "wv_sent", "wv_works", "wv_key"  # (in a line's context; KEY: a line written back's name there)
TRYING = "wv_trying"  # (in a note's context: {"issue", "steps", "expect"}, what its sender tries when the fix is theirs)
KEPT = "wv_deploys"  # (a ToolSetting: the last valid signed Deploys answer, {"signed", "signature", "kept_at"})
SINCE = "wv_replies_since"  # (a ToolSetting: the cursor Workshop Vibes last gave)
REPLIES_REFUSED = "wv_replies_refused"  # (a ToolSetting while Workshop Vibes refuses the replies' question: {"status", "words",
# "since", "asked"}; gone once it answers again)
REFUSED_ASK_SECONDS = 3600  # (while refused, the replies' question is asked this often: a refusal comes again until it's put right)
USES_SENT = "wv_uses_sent"  # (a ToolSetting: the table's day the use totals were last sent on)
USES_TRIED = "wv_uses_tried"  # (a ToolSetting: when the use totals were last queued, ISO time: once an hour at most)
USES_DAYS, USES_ROWS = 7, 400  # (the days each sending covers, ending yesterday; Workshop Vibes takes up to 400 rows a call)
SWEEP_SECONDS, REPLIES_SECONDS = 300, 60
LOCK = 72_042_050
NOTES = f"/v1/products/{host.WV_PRODUCT}/notes"
DEPLOY = f"/v1/products/{host.WV_PRODUCT}/deploy"  # (a product key's `deploy` scope: the commit only)
DEPLOYS = f"/v1/products/{host.WV_PRODUCT}/deploys"
USES = f"/v1/products/{host.WV_PRODUCT}/uses"  # (a server key's `uses` scope: totals per Feature per day, nothing else)
KEYS = {"product": "WV_PRODUCT_KEY", "github": "WV_GITHUB_KEY", "runner": "WV_RUNNER_KEY"}
PATH = re.compile(rf"/v1/products/{host.WV_PRODUCT}/(?:notes(?:/\d+/lines)?|deploys?|uses|jobs/[a-z][a-z0-9_]{{0,39}}|runner/tries)(?:\?[A-Za-z0-9_.%+=:-]*)?")
MERGED = re.compile(r"\d{1,12}|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})")  # (when main's commit reached main)
JOB = re.compile(r"[a-z][a-z0-9_]{0,39}")
# A sender's line, refused for good: 409, the note was declined or there's no fix of theirs to confirm; 403, not its
# sender (not_sender). Never sent again by the sweep: kept on the line with why, and the next replies say how it stands
LINE_FINAL = frozenset({403, 409})
RETRYABLE = frozenset({401, 403, 408, 409, 425, 429})  # (a key not set up yet, busy, too soon: tried again, as no answer)
MAX_HTML = 500_000  # (Workshop Vibes keeps the page as drawn up to this; a longer one goes without it)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


class Unreachable(Exception):
    """Workshop Vibes didn't answer (or answered 5xx, or one of RETRYABLE), or isn't set up here: try again later."""


class Refused(Exception):
    """Workshop Vibes refused it (a 4xx not in RETRYABLE): kept with why, never tried again by itself."""

    def __init__(self, status: int, words: str):
        super().__init__(f"{status}: {words}")
        self.status, self.words = status, words


SEND = None  # (tests replace it: (method, url, body, key) -> (status, answer); raise Unreachable for no answer)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A key goes to WV_URL and nowhere else: a redirect is never followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _base() -> str:
    got = host.wv_url()
    parts = urllib.parse.urlsplit(got)
    if not parts.hostname or not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1"))):
        raise Unreachable("WV_URL isn't set (https, or http to this machine)")
    return got


def request(method: str, path: str, body: dict | None = None, *, key: str = "product", timeout: float = 20) -> tuple[int, dict]:
    """One request to Workshop Vibes with one of askdnd's keys (`key`: product, github or runner): (its status, its
    answer). Unreachable only when nothing answered (or nothing is set up)."""
    raw = os.getenv(KEYS[key], "").strip()
    if not raw:
        raise Unreachable(f"{KEYS[key]} isn't set")
    if not PATH.fullmatch(path):  # (only askdnd's own addresses there, built from fixed words and numbers)
        raise ValueError(f"not a Workshop Vibes address askdnd asks: {path[:80]!r}")
    url = _base() + path  # (WV_URL's host is the only one ever asked)
    if SEND is not None:
        status, got = SEND(method, url, body, raw)
    else:
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {raw}", "Content-Type": "application/json",
                                              "Accept": "application/json", "User-Agent": "askdnd-server"})
        try:
            with urllib.request.build_opener(_NoRedirects).open(req, timeout=timeout) as r:
                status, got = r.status, json.loads(r.read(2_000_000) or b"{}")
        except urllib.error.HTTPError as e:
            try:
                got = json.loads(e.read(20_000) or b"{}")
            except ValueError:
                got = {}
            status = e.code
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise Unreachable(str(getattr(e, "reason", e))[:200]) from None
    return status, got if isinstance(got, dict) else {}


def _said(got: dict) -> str:
    return str(got.get("message") or got.get("detail") or got.get("error") or "")[:300]


def call(method: str, path: str, body: dict | None = None, *, key: str = "product", timeout: float = 20,
         final: frozenset = frozenset()) -> dict:
    """`request`, its answer when it's a 2xx; Unreachable for no answer, a 5xx or one of RETRYABLE (but those `final`
    says are this route's answer); else Refused."""
    status, got = request(method, path, body, key=key, timeout=timeout)
    if status >= 500 or (status in RETRYABLE and status not in final):
        raise Unreachable(f"Workshop Vibes answered {status}" + (f": {_said(got)}" if _said(got) else ""))
    if status >= 400:
        raise Refused(status, _said(got))
    return got


def report(what: str, e: Exception) -> None:
    """A refusal or a bad answer, said in the log and to Sentry (never anyone's words: what it was and the status)."""
    log.warning("Workshop Vibes: %s: %s", what, e)
    from app import errors

    if errors.on():
        import sentry_sdk

        sentry_sdk.capture_message(f"Workshop Vibes: {what}", level="warning")


# ------------------------------------------------------------------ notes: the outbox


def hold(db: Session, note: SentNote) -> None:
    """A note just sent (rules.send_note): held in the outbox, and queued to go at once (with no WV_URL, it waits there
    for the sweep of a copy that has one)."""
    note.context = {**(note.context or {}), OUTBOX: True}
    if enabled():
        queue(db, note.id)


def queue(db: Session, note_id: int) -> None:
    host.enqueue(db, KIND, {"note": note_id}, f"wv:note:{note_id}", label=f"Note {note_id} to Workshop Vibes", by="askdnd")


def person(note: SentNote) -> dict:
    """Who sent it, as Workshop Vibes keeps a product's people: askdnd's id for them and a first name, never an email
    (T2). The owner's id is how Workshop Vibes knows their notes as theirs (trusted). A note askdnd sends itself is
    `app:<what>`; one from staging is staging's own (`staging:<id>`, a person apart from askdnd.ai's), and one with no
    account (relayed, whose sender askdnd can't prove) a person of its own (`…:note-<id>`), never merged by name."""
    first = (note.first_name or "Someone").split(" ")[0]
    first = "Someone" if "@" in first else first
    ctx = note.context or {}
    if ctx.get("app"):
        return {"external_id": f"app:{ctx['app']}"[:60], "first_name": first}
    where = "staging" if note.staging or config.STAGING else ""
    if note.user_id:
        return {"external_id": f"{where}:{note.user_id}" if where else str(note.user_id), "first_name": first}
    return {"external_id": f"{where or 'askdnd'}:note-{note.id}", "first_name": first}


def _no_email(v):
    if isinstance(v, dict):
        return {k: _no_email(x) for k, x in v.items() if "email" not in k}
    if isinstance(v, list):
        return [_no_email(x) for x in v]
    return EMAIL.sub("[email]", v) if isinstance(v, str) else v


def _bytes(key: str | None) -> dict | None:
    """A stored picture as Workshop Vibes takes one ({"type", "data": its base64}; askdnd's own file storage: S3 under
    v2/files/), or None when it's gone."""
    from app import files

    data = files.read(key) if key else None
    kind = TYPES.get("." + (key or "").rsplit(".", 1)[-1].lower())
    return {"type": kind, "data": base64.b64encode(data).decode()} if data and kind else None


def picture(pic: NotePicture) -> dict | None:
    """One picture as Workshop Vibes takes it with a note or a line (its docs/api.md › Notes): {"type", "data", "kind"},
    and "safe" only when something was covered (its character notes, T5): then the picture is the safe copy and says
    so, and the full one stays in askdnd, its sender's alone; nobody in Workshop Vibes sees it. Nothing covered: the one
    copy as itself. None when storage no longer has it."""
    covered = bool(pic.safe_key) and pic.safe_key != pic.key
    one = _bytes(pic.safe_key if covered else pic.key)
    if one is None:
        return None
    return {**one, "kind": pic.kind if pic.kind in ("page", "added") else "page"} | ({"safe": dict(one)} if covered else {})


def _pictures(db: Session, **where) -> list[dict]:
    col = NotePicture.note_id if "note_id" in where else NotePicture.line_id
    rows = db.scalars(select(NotePicture).where(col == next(iter(where.values()))).order_by(NotePicture.id))
    return [p for p in (picture(x) for x in rows) if p]


# askdnd's own reports, marked as Workshop Vibes' Send a note takes them (`report`), so it files each at once as an issue
# for Claude to sort instead of holding it for an admin's Approve (WV chat 799; askdnd chat 527, Dec 15)
REPORTS = {"speed": "speed", "sentry": "errors"}


def payload(db: Session, note: SentNote) -> dict:
    """What Workshop Vibes is sent for a note: its words as its sender wrote them, the page, its context with askdnd's
    number for it (`askdnd_note`, what Workshop Vibes de-duplicates on), the safe copy of its pictures, the page as drawn
    (its private parts already emptied, T5), and no email anywhere but what its sender typed themselves (T2)."""
    pics = _pictures(db, note_id=note.id)
    ctx = {k: v for k, v in (note.context or {}).items() if k not in (OUTBOX, NUMBER, REFUSED, TRYING)}
    ctx = _no_email(ctx) | {"askdnd_note": note.id, "pictures": len(pics)}
    html = note.html or ""
    if len(html) > MAX_HTML:
        html, ctx = "", ctx | {"page_left_out": "The page as drawn was too long to send; it's on askdnd's note."}
    out = {"person": person(note), "kind": note.kind, "text": note.text, "url": _no_email(note.url or ""), "page": _no_email(note.page or ""),
           "role": note.role or "member", "context": ctx, "html": _no_email(html), "pictures": pics}
    report = REPORTS.get(str((note.context or {}).get("app") or ""))
    return out | ({"report": report} if report else {}) | ({"environment": "staging"} if note.staging or config.STAGING else {})


def forward(db: Session, note: SentNote) -> int | None:
    """Send one note to Workshop Vibes (once: a note with its number is never sent again). Its number there, or None
    when it refused it (kept on the note with why, and reported). Raises Unreachable."""
    ctx = dict(note.context or {})
    if ctx.get(NUMBER):
        return ctx[NUMBER]
    try:
        got = call("POST", NOTES, payload(db, note))
    except Refused as e:
        note.context = ctx | {REFUSED: f"{e.status} {e.words}"[:300]}
        report(f"refused note {note.id}", e)
        return None
    if not isinstance(n := got.get("number") if isinstance(got, dict) else None, int) or n <= 0:  # (no number: as no answer,
        raise Unreachable("it took the note without giving its number")  # tried again; its lines keep waiting, `lines_out`)
    note.context = ctx | {NUMBER: n}
    return n


def _run(db: Session, job: dict) -> dict:
    """The `wv_note` job: forward one note, if it's still in the outbox."""
    note = db.get(SentNote, int(job.get("note") or 0))
    if note is None or not (note.context or {}).get(OUTBOX):
        return {"skipped": True}
    try:
        n = forward(db, note)
    except Unreachable as e:
        raise host.job_expected(f"Workshop Vibes didn't take it: {e}") from None
    if n is not None:  # (its sender's lines held meanwhile go now it has its number, not at the next sweep)
        for lid in lines_out(db, note.id):
            queue_line(db, lid)
    db.commit()
    return {"number": n} if n is not None else {"refused": (note.context or {}).get(REFUSED, "")}


host.job_kind(KIND, QUEUE, _run, max_attempts=3, timeout=60, backoff=(30, 120))


def outbox(db: Session) -> list[int]:
    """The notes held and not yet forwarded (nor refused), oldest first."""
    return list(db.scalars(select(SentNote.id).where(SentNote.context.has_key(OUTBOX), ~SentNote.context.has_key(NUMBER),
                                                    ~SentNote.context.has_key(REFUSED)).order_by(SentNote.id)))


def sweep(db: Session) -> int:
    """Queue every note in the outbox and every sender's line not yet forwarded (one already waiting or being sent
    isn't queued twice): how many notes."""
    if not enabled():
        return 0
    ids = outbox(db)
    for nid in ids:
        queue(db, nid)
    for lid in lines_out(db):
        queue_line(db, lid)
    db.commit()
    return len(ids)


def refused(db: Session) -> int:
    """How many notes and lines Workshop Vibes refused and nobody has sent again (Backstage › Overview counts them)."""
    from sqlalchemy import func

    return (db.scalar(select(func.count()).select_from(SentNote).where(SentNote.context.has_key(REFUSED))) or 0) + \
        (db.scalar(select(func.count()).select_from(NoteLine).where(NoteLine.context.has_key(REFUSED))) or 0)


def requeue(db: Session) -> int:
    """Send again what Workshop Vibes refused (once what it said is put right): each loses its `wv_refused` and goes in
    the next sweep, now. How many."""
    n = 0
    for note in db.scalars(select(SentNote).where(SentNote.context.has_key(REFUSED))):
        note.context = {k: v for k, v in note.context.items() if k != REFUSED}
        n += 1
    for line in db.scalars(select(NoteLine).where(NoteLine.context.has_key(REFUSED))):
        line.context = {k: v for k, v in line.context.items() if k != REFUSED}
        n += 1
    db.flush()
    sweep(db)
    db.commit()
    return n


def enabled() -> bool:
    """Whether this copy of askdnd talks to Workshop Vibes: askdnd.ai alone, deployed (Railway's commit,
    `config.running_version`, which staging and your own computer don't have) with WV_URL set (`problems` says what
    else is missing). Staging's notes go through askdnd.ai's relay (app/fft/sending.py `relay`); your own computer's
    stay in its outbox, even with WV_URL in its .env (the shim's), so a local copy of beta never sends test notes or
    real players' ids to Workshop Vibes, nor writes its replies here (the review of #620)."""
    return bool(host.wv_url()) and bool(config.running_version())


def tick(db: Session, n: int) -> None:
    """Each minute: ask Workshop Vibes what changed on askdnd's notes (a job); every fifth, sweep the outbox and, once a
    day, send the use totals (`uses_due`)."""
    fifth = n % (SWEEP_SECONDS // REPLIES_SECONDS) == 0
    if not enabled():
        return
    if _replies_due(db):
        host.enqueue(db, REPLIES, {}, "wv:replies", label="Replies from Workshop Vibes", by="askdnd")
    if fifth:
        uses_due(db)
    db.commit()
    if fifth:
        sweep(db)


_ticks = {"n": 0}


def tick_once() -> None:
    from app import single

    _ticks["n"] += 1
    single.alone(LOCK, lambda db: tick(db, _ticks["n"]), None)


async def loop() -> None:
    """Started with the app (app/main.py) while WV_URL is set: replies asked for every minute, the outbox swept every 5."""
    from app import single

    await single.every(REPLIES_SECONDS, tick_once, "Workshop Vibes' replies and the outbox")


def app_note(db: Session, app: str, text: str, page: str = "", kind: str = "problem") -> SentNote:
    """askdnd's own finding (the Sentry look, the speed review) as a note to Workshop Vibes, sent as a report (`payload`'s
    `report`), which reaches Claude without an admin's Approve. Only askdnd sets `app`: a client's context never carries
    it (`rules.from_client`, issue 396)."""
    from app.fft import rules

    name = {"sentry": "Sentry", "speed": "askdnd"}.get(app, "askdnd")
    return rules.send_note(db, user_id=None, first_name=name, role="member", kind=kind, text=text, page=page, context={"app": app})


# ------------------------------------------------------------------ a sender's lines, forward


def hold_line(db: Session, line: NoteLine, works: bool | None = None) -> None:
    """A sender's own line on their note (an answer to a question, more words, Does it work now?): held on the line
    itself, and sent once its note is in Workshop Vibes."""
    line.context = {**(line.context or {}), HELD: True} | ({WORKS: works} if works is not None else {})
    db.flush()
    if enabled() and line.id in lines_out(db, line.note_id):  # (its note not there yet: it goes with it, `_run`)
        queue_line(db, line.id)


def queue_line(db: Session, line_id: int) -> None:
    host.enqueue(db, LINE, {"line": line_id}, f"wv:line:{line_id}", label=f"Line {line_id} to Workshop Vibes", by="askdnd")


def _unsent():
    return NoteLine.context.has_key(HELD) & ~NoteLine.context.has_key(SENT) & ~NoteLine.context.has_key(REFUSED)


def lines_out(db: Session, note_id: int | None = None) -> list[int]:
    """A sender's lines held and not yet forwarded (nor refused) whose note is in Workshop Vibes, oldest first: one whose
    note is still on its way waits for it, and one whose note was refused waits with it until it's sent again (issue
    344: each was queued every 5 minutes for good, the job finding nothing to do)."""
    q = select(NoteLine.id).join(SentNote, SentNote.id == NoteLine.note_id).where(
        _unsent(), ~SentNote.context.has_key(REFUSED), SentNote.context.has_key(NUMBER) | ~SentNote.context.has_key(OUTBOX))  # (`number_of`)
    if note_id is not None:
        q = q.where(NoteLine.note_id == note_id)
    return list(db.scalars(q.order_by(NoteLine.id)))


def has_unsent(db: Session, note_id: int) -> bool:
    """Whether a note has a line of its sender's still on its way (a reply mustn't undo what they just said)."""
    return db.scalar(select(NoteLine.id).where(NoteLine.note_id == note_id, _unsent()).limit(1)) is not None


def number_of(note: SentNote) -> int | None:
    """A note's number in Workshop Vibes: the one it gave a forwarded note; a note from before the move was copied
    under askdnd's own id; one still in the outbox has none yet."""
    ctx = note.context or {}
    return ctx.get(NUMBER) or (None if ctx.get(OUTBOX) else note.id)


def _line_run(db: Session, job: dict) -> dict:
    """The `wv_line` job: one sender's line onto its note in Workshop Vibes (once its note has a number there), with
    its askdnd id, which Workshop Vibes de-duplicates on."""
    line = db.get(NoteLine, int(job.get("line") or 0))
    note = db.get(SentNote, line.note_id) if line is not None and line.note_id else None
    ctx = dict(line.context or {}) if line is not None else {}
    if note is None or ctx.get(SENT) or ctx.get(REFUSED):
        return {"skipped": True}
    number = number_of(note)
    if not number:
        return {"waits": "its note isn't in Workshop Vibes yet"}  # (the sweep queues it again once it is)
    body = {"person": person(note), "text": line.text, "pictures": _pictures(db, line_id=line.id), "askdnd_line": line.id}
    if ctx.get(WORKS) is not None:
        body["works"] = ctx[WORKS]
    try:
        call("POST", f"{NOTES}/{int(number)}/lines", body, final=LINE_FINAL)
    except Unreachable as e:
        raise host.job_expected(f"Workshop Vibes didn't take it: {e}") from None
    except Refused as e:
        line.context = ctx | {REFUSED: f"{e.status} {e.words}"[:300]}
        report(f"refused line {line.id}", e)
        db.commit()
        return {"refused": line.context[REFUSED]}
    line.context = ctx | {SENT: True}
    db.commit()
    return {"note": number}


host.job_kind(LINE, QUEUE, _line_run, max_attempts=3, timeout=60, backoff=(30, 120))


# ------------------------------------------------------------------ what Workshop Vibes did, back onto askdnd's notes

WHO = {"claude": "claude", "admin": "admin", "owner": "admin", "app": "askdnd", "sender": "sender"}
NOTE_STATES = ("waiting", "filed", "declined")
FILED_AS = ("", "issue", "idea", "question", "answered")
ISSUE_STATES = ("to_fix", "fixing", "asks", "merge_ok", "ready", "closed")
IDEA_STATES = ("new", "roadmap", "shipped", "declined")
CLOSE_REASONS = ("", "works", "wont", "same", "cant_repro", "withdrawn")


class Bad(ValueError):
    """A change askdnd can't hold as it came: skipped and reported, never failing the rest."""


def read_changes(answer: dict) -> tuple[list[dict], str]:
    """Workshop Vibes' answer to `GET …/notes?since=` with the product key (its docs/api.md: {"cursor", "notes": [what
    each sender reads of their note]}) as (changes, the next cursor): the one function that knows its shape. Each
    change: {"number", "askdnd_note", "person", "state", "filed_as", "issue": {"number", "state", "close_reason",
    "close_words", "confirm", "trying"} or None, "idea": {"state", "reason"} or None, "lines": [{"on", "number",
    "place", "who", "text"}]}: only what its sender may read (R2, T1)."""
    out = []
    for n in answer.get("notes") or []:
        if not isinstance(n, dict) or not isinstance(n.get("number"), int):
            continue
        issues = [i for i in n.get("issues") or [] if isinstance(i, dict) and isinstance(i.get("number"), int)]
        issue = issues[0] if issues else None  # (the one it was filed as; its parts follow)
        trying = issue.get("trying") if issue and isinstance(issue.get("trying"), dict) else {}
        lines = [{"on": "issue" if x.get("on") == "issue" else "note", "number": x.get("number"), "place": x.get("place"),
                  "who": WHO.get(x.get("who") or "", "askdnd"), "text": x["text"]}
                 for x in n.get("lines") or [] if isinstance(x, dict) and isinstance(x.get("text"), str) and x["text"].strip()]
        out.append({"number": n["number"], "askdnd_note": n.get("askdnd_note") if isinstance(n.get("askdnd_note"), int) else None,
                    "person": n.get("person") if isinstance(n.get("person"), str) else None,
                    "state": n.get("state"), "filed_as": n.get("filed_as") or "", "lines": lines,
                    "idea": n.get("idea") if isinstance(n.get("idea"), dict) else None,
                    "issue": {"number": issue["number"], "state": issue.get("state"), "close_reason": issue.get("close_reason") or "",
                              "close_words": issue.get("close_words") or "", "confirm": bool(issue.get("yours")),
                              "trying": {"steps": [x for x in trying.get("steps") or [] if isinstance(x, str)],
                                         "expect": trying.get("expect") if isinstance(trying.get("expect"), str) else ""}} if issue else None})
    cursor = answer.get("cursor")
    return out, str(cursor) if isinstance(cursor, int | str) and str(cursor) else ""


def _check(c: dict) -> None:
    """Every value as askdnd's columns and states hold them, or Bad."""
    if c["state"] not in NOTE_STATES:
        raise Bad(f"note state {c['state']!r}")
    if c["filed_as"] not in FILED_AS:
        raise Bad(f"filed as {c['filed_as']!r}")
    i = c["issue"]
    if i and (i["state"] not in ISSUE_STATES or i["close_reason"] not in CLOSE_REASONS):
        raise Bad(f"issue {i['number']} state {i['state']!r}, closed {i['close_reason']!r}")
    if c["idea"] and c["idea"].get("state") not in IDEA_STATES:
        raise Bad(f"idea state {c['idea'].get('state')!r}")
    for x in c["lines"]:
        if not isinstance(x["number"], int) or not isinstance(x["place"], int):
            raise Bad("a line without its conversation's number and its place")


def _note_of(db: Session, c: dict) -> SentNote | None:
    note = db.get(SentNote, c["askdnd_note"]) if c["askdnd_note"] else None
    if note is None:
        note = db.scalar(select(SentNote).where(SentNote.context[NUMBER].as_integer() == c["number"]))
    if note is None and (same := db.get(SentNote, c["number"])) is not None and number_of(same) == c["number"]:
        note = same  # (a note from before the move: copied under its own id)
    return note


def _mirror_issue(db: Session, note: SentNote, got: dict) -> NoteIssue:
    """The issue Workshop Vibes filed the note as, kept here under its number (askdnd's ids carry on there), so Notes
    you sent says where it stands and Does it work now? asks its sender, as before. Its title is the team's and never
    kept here (R2)."""
    issue = db.get(NoteIssue, got["number"])
    if issue is None:
        issue = NoteIssue(id=got["number"])
        db.add(issue)
        db.flush()
    issue.state = got["state"]
    if got["confirm"] and issue.state == "ready" and note.user_id:
        if issue.confirm_by != note.user_id:
            issue.confirm_by, issue.confirm_since = note.user_id, datetime.now(UTC)
    elif issue.state != "ready":
        issue.confirm_by = issue.confirm_since = None
    issue.close_reason = got["close_reason"]
    issue.close_words = got["close_words"]
    return issue


def _apply_one(db: Session, c: dict, note: SentNote, got: dict) -> None:
    pending = has_unsent(db, note.id)  # (their answer is on its way: what it changes isn't undone by an older reply)
    if not pending:
        note.state = c["state"]
        note.filed_as = c["filed_as"] or note.filed_as
        if c["issue"]:
            note.issue_id = _mirror_issue(db, note, c["issue"]).id
        if c["idea"] and note.idea_state:  # (only a note that joined an idea before the move has one to write back onto)
            note.idea_state, note.idea_reason = c["idea"]["state"], c["idea"].get("reason") or note.idea_reason
        ctx = {k: v for k, v in (note.context or {}).items() if k != TRYING}
        if c["issue"] and c["issue"]["confirm"]:  # (theirs to confirm: what to try, as Workshop Vibes' check says)
            ctx[TRYING] = {"issue": c["issue"]["number"], **c["issue"]["trying"]}
        note.context = ctx
    else:
        got["pending"] += 1
    for x in c["lines"]:  # (all meant for its sender: on the note, or to every sender on its issue)
        if x["who"] == "sender":
            continue  # (their own words: askdnd's already, never overwritten)
        name = f"{x['on']}:{x['number']}:{x['place']}"  # (Workshop Vibes' name for it: its conversation and place, never changing)
        if db.scalar(select(NoteLine.id).where(NoteLine.context[KEY].as_string() == name)):
            continue  # (already brought back; the same words again are a new line, at a new place)
        on = {"issue_id": x["number"]} if x["on"] == "issue" and db.get(NoteIssue, x["number"]) else {"note_id": note.id}
        db.add(NoteLine(**on, who=x["who"], to="sender", text=x["text"], approved=True, context={KEY: name}))
        db.flush()
        got["lines"] += 1
    if (note.context or {}).get(OUTBOX) and (note.context or {}).get(NUMBER) != c["number"]:
        note.context = {**note.context, NUMBER: c["number"]}


def apply_changes(db: Session, changes: list[dict]) -> dict:
    """Each change onto its askdnd note: where it stands, the issue it became, and the lines meant for its sender. A
    change that doesn't fit (a value askdnd can't hold, another person's note) is skipped and reported, the rest go on.
    Counts."""
    got = {"notes": 0, "lines": 0, "unknown": 0, "skipped": 0, "pending": 0}
    for c in changes:
        note = _note_of(db, c)
        if note is None:
            got["unknown"] += 1  # (a note born in Workshop Vibes: its sender reads it there)
            continue
        try:
            _check(c)
            if c["person"] is not None and c["person"] != person(note)["external_id"]:
                raise Bad(f"its person isn't note {note.id}'s sender")
            with db.begin_nested():
                _apply_one(db, c, note, got)
        except Bad as e:
            got["skipped"] += 1
            report(f"a reply for note {note.id} skipped", e)
            continue
        got["notes"] += 1
    db.flush()
    return got


def replies_refused(db: Session) -> dict | None:
    """While Workshop Vibes refuses the replies' question: {"status", "words", "since", "asked"} (Overview says it)."""
    row = db.get(ToolSetting, REPLIES_REFUSED)
    try:
        got = json.loads(row.value) if row is not None and row.value else None
    except ValueError:
        return None
    return got if isinstance(got, dict) else None


def _replies_due(db: Session) -> bool:
    """Whether to ask for replies now: each minute, but only hourly while they're refused (issue 344)."""
    got = replies_refused(db)
    try:
        return got is None or (_now() - datetime.fromisoformat(got["asked"])).total_seconds() >= REFUSED_ASK_SECONDS
    except (KeyError, TypeError, ValueError):
        return True


def _replies_refused(db: Session, e: Refused) -> None:
    """Workshop Vibes refused the replies' question: kept, and said to Sentry once, not every minute (issue 344); a
    different refusal is said again."""
    was = replies_refused(db) or {}
    now = _now().isoformat()
    if was.get("status") != e.status:
        report("refused the replies' question", e)
    row = db.get(ToolSetting, REPLIES_REFUSED) or ToolSetting(key=REPLIES_REFUSED)
    row.value = json.dumps({"status": e.status, "words": e.words[:200], "since": was.get("since") if was.get("status") == e.status else now,
                            "asked": now})
    db.merge(row)


def _replies_run(db: Session, job: dict) -> dict:
    """The `wv_replies` job: what changed on askdnd's notes since the last ask, written back."""
    row = db.get(ToolSetting, SINCE)
    since = row.value.strip() if row is not None and row.value else ""
    since = since if MERGED.fullmatch(since) else ""  # (an event's number or a time, as Workshop Vibes gives it)
    try:
        answer = call("GET", NOTES + (f"?{urllib.parse.urlencode({'since': since})}" if since else ""))  # (none yet: from the start,
        # written back the same way, so what's already here is left as it is)
    except Unreachable as e:
        if (was := replies_refused(db)) is not None:  # (refused before, no answer now: still asked hourly, not each minute)
            row = db.get(ToolSetting, REPLIES_REFUSED)
            row.value = json.dumps({**was, "asked": _now().isoformat()})
            db.commit()
        raise host.job_expected(f"Workshop Vibes didn't answer: {e}") from None
    except Refused as e:
        _replies_refused(db, e)
        db.commit()
        return {"refused": str(e)}
    if (gone := db.get(ToolSetting, REPLIES_REFUSED)) is not None:  # (answered again: back to each minute)
        log.info("Workshop Vibes answers the replies' question again")
        db.delete(gone)
    changes, nxt = read_changes(answer)
    got = apply_changes(db, changes)
    if nxt:
        row = row or ToolSetting(key=SINCE)
        row.value = nxt
        db.merge(row)
    db.commit()
    return got


host.job_kind(REPLIES, QUEUE, _replies_run, max_attempts=2, timeout=60, backoff=(30,))


# ------------------------------------------------------------------ the deploy, the pause, jobs


def deploy_live(db: Session, commit: str) -> None:
    """After a deploy: the commit askdnd runs, as a job (tried again; once per commit), for Workshop Vibes to release
    what it carries."""
    if commit:
        host.enqueue(db, DEPLOY_JOB, {"commit": commit[:40]}, f"wv:deploy:{commit[:40]}", label="The deploy to Workshop Vibes", by="askdnd")


def _deploy_run(db: Session, job: dict) -> dict:
    commit = str(job.get("commit") or "")[:40]
    if not commit:
        return {"skipped": True}
    try:
        return call("POST", DEPLOY, {"commit": commit})  # (a product key says the commit alone: no pull requests, no rollback)
    except Unreachable as e:
        raise host.job_expected(f"Workshop Vibes didn't take the deploy: {e}") from None
    except Refused as e:
        report(f"refused the deploy {commit[:12]}", e)
        return {"refused": str(e)}


host.job_kind(DEPLOY_JOB, QUEUE, _deploy_run, max_attempts=5, timeout=60, backoff=(30, 120, 300, 900))


# ------------------------------------------------------------------ use totals (Roadmap item 65)


def uses_due(db: Session) -> None:
    """Once a table's day: the use totals as a job (`_uses_run`), unless today's were sent (or refused); while Workshop
    Vibes doesn't answer, queued again once an hour, not every sweep (the review of #632: no pile of failed jobs)."""
    today = config.table_today().isoformat()
    sent = db.get(ToolSetting, USES_SENT)
    if sent is not None and sent.value >= today:
        return
    tried = db.get(ToolSetting, USES_TRIED) or ToolSetting(key=USES_TRIED, value="")
    now = datetime.now(UTC)
    try:
        if now - datetime.fromisoformat(tried.value) < timedelta(hours=1):
            return
    except ValueError:
        pass
    tried.value = now.isoformat()
    db.merge(tried)
    host.enqueue(db, USES_JOB, {"day": today}, f"wv:uses:{today}", label="Use totals to Workshop Vibes", by="askdnd")


def _uses_run(db: Session, job: dict) -> dict:
    """The `wv_uses` job: each Feature's uses on each of the last USES_DAYS days, ending yesterday, sent whole (Workshop
    Vibes replaces a Feature's day it already has, so a day missed or sent again comes out right). Only totals: no
    people, pages or campaigns. A refusal is reported and waits for tomorrow; no answer is tried again."""
    try:
        today = date.fromisoformat(str(job.get("day") or ""))
    except ValueError:
        return {"skipped": True}
    rows = host.use_totals(db, today - timedelta(days=USES_DAYS), today - timedelta(days=1))
    got = {"rows": len(rows), "added": 0, "replaced": 0}
    try:
        for i in range(0, len(rows), USES_ROWS):
            answer = call("POST", USES, {"days": rows[i:i + USES_ROWS]}, final=frozenset({403}))  # (a key without `uses`: said once)
            for k in ("added", "replaced"):
                got[k] += n if isinstance(n := answer.get(k), int) else 0
    except Unreachable as e:
        raise host.job_expected(f"Workshop Vibes didn't take the use totals: {e}") from None
    except Refused as e:
        report("refused the use totals", e)
        got["refused"] = str(e)
    row = db.get(ToolSetting, USES_SENT) or ToolSetting(key=USES_SENT, value="")
    row.value = max(row.value or "", today.isoformat())  # (a late retry of an older day never sets it back)
    db.merge(row)
    db.commit()
    return got


host.job_kind(USES_JOB, QUEUE, _uses_run, max_attempts=3, timeout=60, backoff=(60, 300))


def _unb64(text: str) -> bytes:
    text = (text or "").strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _when(text) -> datetime:
    t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("a time without its offset")
    return t


def _now() -> datetime:
    return datetime.now(UTC)


def signed_body(answer: dict, now: datetime | None = None) -> dict | None:
    """What a signed Deploys answer says, read from its signed bytes only, when its signature checks against
    WV_DEPLOYS_PUBLIC_KEY, it's this company's (WV_COMPANY) and askdnd's, and it hasn't expired; else None."""
    public = os.getenv("WV_DEPLOYS_PUBLIC_KEY", "").strip()
    if not public:
        return None
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        raw = _unb64(answer["signed"])
        Ed25519PublicKey.from_public_bytes(_unb64(public)).verify(_unb64(answer["signature"]), raw)
        body = json.loads(raw)
        issued, expires = _when(body["issued_at"]), _when(body["expires_at"])
    except Exception:  # (a bad signature, a shape it doesn't know: no answer)
        return None
    now = now or _now()
    if not isinstance(body, dict) or body.get("v") != 1 or not isinstance(body.get("frozen"), bool):
        return None
    if body.get("company") != os.getenv("WV_COMPANY", "team").strip() or body.get("product") != host.WV_PRODUCT:
        return None
    if now >= expires or issued > now + timedelta(minutes=5) or expires - issued > timedelta(hours=1):
        return None
    return body


FREEZE_SECONDS = 45  # (Workshop Vibes' answer is asked for at most this often, whoever asks askdnd)
OWN_GAP = 5  # (while paused, a new question about a particular commit at most this often; those waiting share it)
OWN_RUN = 8  # (questions one after another, for commits still waiting to be told, before OWN_GAP counts again: the address
#              is public, and a stream of new ones asked back to back without end; issue 365)
WAIT = 6  # (the longest a question waits for the pause's answer on its way; then the last answer)
WAIT_OWN = 16  # (the longest a commit's own question waits for its answer: the freeze job's curl allows 20 seconds)
ASK_TAKES = 10  # (the longest a question to Workshop Vibes can take: connecting and reading, 5 s each; a commit's own
#                question starts only with this much of its wait left, so its answer comes before the freeze job gives
#                up, which would let the commit deploy while paused: the independent review of #637)
MAX_WAITING = 8  # (commits waiting for their own answer at once; past that, the last answer at once: the address is public)
PLAUSIBLE = (2 * 24 * 3600, 5 * 60)  # (a commit time worth asking about: from the last two days to five minutes ahead)
# Workshop Vibes' last answer, in this copy ("got": {"from", "body"}, keyed on nothing), and, while paused, what its
# answers said about particular commits (issue 333): the latest one it said goes ("goes_upto", a time), the earliest it
# said doesn't ("stops_from": (that time, when it said so)), whether the last one asked about went ("last_went"), when
# one was last asked about ("own_at"), whether a question is on its way ("asking") and the questions waiting for an
# answer about their own commit ("waiting": {"merged", "when", "seen": asked about with others, "told": it couldn't say})
_last: dict = {"at": 0.0, "got": None}
_turn = threading.Condition()  # (guards `_last`: one question to Workshop Vibes at a time; the rest wait for it or use the last)
_told: dict[str, float] = {}


def report_hourly(what: str, e: Exception) -> None:
    """`report`, at most once an hour for the same thing (the pause is asked all day)."""
    if time.monotonic() - _told.get(what, -3600.0) >= 3600:
        _told[what] = time.monotonic()
        report(what, e)


def problems() -> list[str]:
    """What's missing for askdnd to work with Workshop Vibes (`GET /api/fft/home` and Backstage's Overview say it, so
    the runbook's check catches it). Nothing on staging, which never talks to Workshop Vibes (its notes go through
    askdnd.ai's relay), nor on your own computer (`enabled`)."""
    if not config.running_version():  # (staging and your own computer: they never talk to Workshop Vibes)
        return []
    out = [f"{k} isn't set" for k in ("WV_URL", "WV_PRODUCT_KEY", "WV_GITHUB_KEY", "WV_RUNNER_KEY") if not os.getenv(k, "").strip()]
    if not os.getenv("WV_DEPLOYS_PUBLIC_KEY", "").strip():
        out.append("WV_DEPLOYS_PUBLIC_KEY isn't set: no pause answer can be checked, so deploys never pause")
    return out


def freeze(db: Session, merged: str = "") -> dict:
    """Whether deploys are paused, and whether main's commit (`merged`: when it reached main) goes, as Workshop Vibes'
    signed answer says, checked here. One question to Workshop Vibes at a time: its answer is asked for at most once per
    FREEZE_SECONDS (meanwhile the last one answers, and while it's asked again the others use the last), and whether a
    commit goes is worked out from it. While paused, a commit merged before the pause still goes (issue 110), which only
    Workshop Vibes can say, so a commit whose answer can't be worked out has it asked about, and the questions waiting
    share each answer (issue 333: each waited its turn and asked its own). A commit merged no later than one that goes
    goes too (a pause only ever starts later), and one merged no earlier than one that doesn't go doesn't either, while
    that answer is fresh: so the latest commit waiting is asked about first (before a pause, every commit waiting goes on
    that one answer), and after a No the earliest, until every one waiting is told, one after another (never another's
    answer as its own while it can still be asked: issue 327). A new question about a commit waits OWN_GAP after the
    last; one waits at most WAIT_OWN for its own answer (WAIT for the pause's), then gets the last answer. The address is
    public: past MAX_WAITING commits waiting, or a commit time outside PLAUSIBLE, it's the last answer at once, never a
    question. The last valid answer is kept and stands in while Workshop Vibes can't be reached; an expired or invalid
    one is none, and with none, not paused (Brett's pick). A refusal is an answer: reported, and nothing held. Signed
    answers not set up there (503 not_set_up) read as paused, as its spec says. `from`: wv, kept, none, refused or
    not_set_up."""
    merged = merged.strip()[:40]
    merged = merged if MERGED.fullmatch(merged) else ""  # (epoch seconds or a time with its offset, as the freeze job sends; else none)
    when, start = _time(merged), time.monotonic()
    if when is not None and not time.time() - PLAUSIBLE[0] <= when <= time.time() + PLAUSIBLE[1]:
        when = None  # (not a commit the freeze job would ask about: answered from the last answer, never asked)
    mine = {"merged": merged, "when": when, "seen": False, "told": False}  # (this question among those waiting: by identity)
    with _turn:
        waiting = _last.setdefault("waiting", [])
        try:
            while True:
                got, now, asking = _last["got"], time.monotonic(), _last.get("asking", False)
                age = now - _last["at"]
                known = None if got is None else _known(got, merged, when)
                if known is not None and (age < FREEZE_SECONDS or (asking and age < 2 * FREEZE_SECONDS)):
                    return known  # (fresh; or, while it's asked again, the last answer if it isn't old)
                own = known is None and when is not None  # (only Workshop Vibes can say whether this commit goes)
                end = start + (WAIT_OWN if own else WAIT)
                if own and mine["told"]:
                    return _answer(got, merged)  # (asked about while it couldn't say: the last answer, as no other could)
                if own and not any(w is mine for w in waiting):
                    if len(waiting) >= MAX_WAITING:
                        return _answer(got, merged)  # (too many at once: the last answer)
                    waiting.append(mine)
                untold = [w for w in waiting if got is None or _known(got, w["merged"], w["when"]) is None]
                # (when it may be asked about: at once while one it was asked with is still untold, else OWN_GAP after the last)
                straight_on = any(w["seen"] for w in untold) and _last.get("own_run", 0) < OWN_RUN
                turn = now if not own or straight_on else _last.get("own_at", -OWN_GAP) + OWN_GAP
                if not asking and turn <= now:
                    if own and end - now < ASK_TAKES:
                        return _answer(got, merged)  # (too late to ask: its answer could come after the freeze job gave up)
                    if own:  # (the latest untold, or after a No the earliest: issue 333)
                        ask = (max if _last.get("last_went", True) else min)(untold, key=lambda w: w["when"])["merged"]
                        for w in waiting:
                            w["seen"] = True
                    else:  # (the pause's answer again: about this commit, when it has one)
                        ask = merged if when is not None else ""
                    _last["asking"] = True
                    _turn.release()
                    try:
                        got = _fetch(db, ask)
                    finally:
                        _turn.acquire()
                        _last["asking"] = False
                        _turn.notify_all()
                    _last.update(at=time.monotonic(), got=got)
                    if ask:
                        rested = _last["at"] - _last.get("own_at", -OWN_GAP) >= OWN_GAP
                        _last["own_run"] = 1 if rested else _last.get("own_run", 0) + 1
                        _last["own_at"] = time.monotonic()
                        body = got.get("body") or {}
                        its_own = got["from"] == "wv" and body.get("merged") == ask
                        for w in waiting:  # (it couldn't say: none waits for another try; nor the one asked about)
                            w["told"] = w["told"] or got["from"] != "wv" or (w["merged"] == ask and not its_own)
                        if its_own and body.get("frozen"):
                            _last["last_went"] = body.get("goes") is True
                    _learn(got, ask)
                    continue
                if now >= end:
                    return _answer(got, merged)  # (not told in time: the last answer)
                _turn.wait((end if asking else min(end, turn)) - now)
        finally:
            waiting[:] = [w for w in waiting if w is not mine]


def _time(merged: str) -> float | None:
    """When main's commit reached main, as Workshop Vibes reads it (epoch seconds, or a time with its offset), in epoch
    seconds; None for none, or one it can't read (it says such a commit doesn't go)."""
    if not merged:
        return None
    try:
        t = datetime.fromtimestamp(int(merged), UTC) if merged.isdigit() else datetime.fromisoformat(merged)
    except (ValueError, OverflowError, OSError):
        return None
    return t.timestamp() if t.tzinfo is not None else None


def _known(got: dict, merged: str, when: float | None) -> dict | None:
    """The answer for main's commit at `merged` from Workshop Vibes' last answer and what its answers said about other
    commits during this pause, or None when only its own question can say (paused, and nothing said settles it)."""
    out = _answer(got, merged)
    body = got.get("body")
    if body is None or not body["frozen"] or when is None or body.get("merged") == merged:
        return out  # (not paused, a commit time it can't read, or its own answer)
    if when <= _last.get("goes_upto", float("-inf")):
        return out | {"goes": True}  # (merged no later than one that goes: before the pause too)
    stops = _last.get("stops_from")
    if stops is not None and when >= stops[0] and time.monotonic() - stops[1] < FREEZE_SECONDS:
        return out | {"goes": False}  # (merged no earlier than one that doesn't go, said lately)
    return None


def _learn(got: dict, asked: str) -> None:
    """What an answer says about commits besides its own: one that goes bounds the pause's start from below (for as long
    as it's paused: a later pause starts later still), one asked about now that doesn't go from above (for a while: the
    pause may be turned off and on again). Not paused: nothing to work out."""
    body = got.get("body")
    if body is None:
        return
    if not body["frozen"]:
        _last.pop("goes_upto", None)
        _last.pop("stops_from", None)
        return
    t = _time(body.get("merged") or "")
    if t is None:
        return
    if body.get("goes") is True:
        _last["goes_upto"] = max(t, _last.get("goes_upto", t))
    elif got["from"] == "wv" and asked and body.get("merged") == asked:
        stops, now = _last.get("stops_from"), time.monotonic()
        if stops is None or now - stops[1] >= FREEZE_SECONDS or t <= stops[0]:
            _last["stops_from"] = (t, now)


def _answer(got: dict | None, merged: str) -> dict:
    if got is None or got["from"] in ("none", "refused"):
        return {"frozen": False, "goes": True, "from": (got or {}).get("from", "none")}
    if got["from"] == "not_set_up":
        return {"frozen": True, "goes": False, "from": "not_set_up"}
    body = got["body"]
    return {"frozen": body["frozen"], "goes": _goes(body, merged), "from": got["from"]}


def _goes(body: dict, merged: str) -> bool:
    return body.get("goes") is True if merged and body.get("merged") == merged else not body["frozen"]


def _fetch(db: Session, merged: str) -> dict:
    """Workshop Vibes' answer, checked: {"from", "body"} (the signed body, when there's a valid one)."""
    if not os.getenv("WV_DEPLOYS_PUBLIC_KEY", "").strip():
        if not config.STAGING:  # (staging isn't meant to have it: issue 459)
            report_hourly("WV_DEPLOYS_PUBLIC_KEY isn't set: deploys never pause", ValueError("no public key"))
        return {"from": "none", "body": None}
    q = f"?{urllib.parse.urlencode({'merged': merged})}" if merged else ""
    try:
        status, got = request("GET", DEPLOYS + q, key="github", timeout=5)
    except Unreachable as e:
        log.warning("Workshop Vibes couldn't be asked whether deploys are paused: %s", e)
        status, got = 0, {}
    if status == 200:
        body = signed_body(got)
        if body is not None:
            _keep(db, got)
            return {"from": "wv", "body": body}
        report_hourly("its Deploys answer didn't check (signature, company, product or time)", ValueError("invalid signed answer"))
    elif status == 503 and got.get("error") == "not_set_up":
        report_hourly("signed Deploys answers aren't set up there", ValueError("not_set_up"))
        return {"from": "not_set_up", "body": None}
    elif 400 <= status < 500:
        report_hourly(f"refused the pause question ({status})", Refused(status, _said(got)))
        return {"from": "refused", "body": None}
    row = db.get(ToolSetting, KEPT)
    try:
        kept = json.loads(row.value) if row is not None and row.value else None
    except ValueError:
        kept = None
    body = signed_body(kept) if isinstance(kept, dict) else None
    return {"from": "kept", "body": body} if body is not None else {"from": "none", "body": None}


def _keep(db: Session, got: dict) -> None:
    """The newest valid answer, kept only when it's another one (no write for every ask)."""
    row = db.get(ToolSetting, KEPT)
    try:
        old = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        old = {}
    if old.get("signed") == got["signed"] and old.get("signature") == got["signature"]:
        return
    row = row or ToolSetting(key=KEPT)
    row.value = json.dumps({"signed": got["signed"], "signature": got["signature"], "kept_at": datetime.now(UTC).isoformat()})
    db.merge(row)
    db.commit()


JOB_KEYS = {"mini": "runner", "github": "github"}  # (whose key forwards whose job reports)


def job(actor: str, key: str, body: dict) -> dict:
    """A scheduled job's run, reported by the Mac Mini or GitHub, forwarded with their own key in Workshop Vibes."""
    if not JOB.fullmatch(key or ""):
        raise Refused(422, "not a job's key")
    return call("POST", f"/v1/products/{host.WV_PRODUCT}/jobs/{key}",
                {"result": str(body.get("result") or "")[:10], "words": str(body.get("words") or "")[:200]}, key=JOB_KEYS[actor])


TRY_RESULTS = ("passed", "failed", "cant")


def runner_try(body: dict) -> dict:
    """The Mac Mini's go at a check a person can't run alone (a runner check: several seats, the real D&D Beyond),
    forwarded with the runner key, as its job reports are (WV issue 250, Dec 16: one road from the Mini to Workshop
    Vibes, no key of its own there). Workshop Vibes decides what it means: a runner's pass confirms nothing by itself."""
    check, result = body.get("check"), str(body.get("result") or "")
    if not isinstance(check, int) or isinstance(check, bool) or not 0 < check < 10**9 or result not in TRY_RESULTS:
        raise ValueError("a check's number and passed, failed or cant")  # (askdnd's own refusal: nothing went to Workshop Vibes)
    out = {"check": check, "result": result, "words": str(body.get("words") or "")[:500]}
    out |= {k: str(body[k])[:60] for k in ("app_version", "environment") if body.get(k)}
    # (a 403 or 409 is its answer about this check, not an outage to try again after: issue 408)
    return call("POST", f"/v1/products/{host.WV_PRODUCT}/runner/tries", out, key="runner", final=frozenset({403, 409}))


def main(argv: list[str] | None = None) -> int:  # pragma: no cover  (run on askdnd's server: railway ssh)
    """`python -m app.fft.wv requeue`: send again what Workshop Vibes refused, once what it said is put right."""
    args = sys.argv[1:] if argv is None else argv
    if args != ["requeue"]:
        sys.stderr.write("usage: python -m app.fft.wv requeue\n")
        return 2
    from app.db import SessionLocal

    with SessionLocal() as db:
        print(f"{requeue(db)} refused note(s) and line(s) queued again.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
