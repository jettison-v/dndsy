"""Workshop Vibes, from askdnd's side (Roadmap item 14, step 7: askdnd's Workshop moves to Workshop Vibes behind one
setting, WORKSHOP, read only by host.py `home`). While home is "wv", askdnd keeps what only it can make and forwards it:

- **notes**: a note anyone sends is still saved here (the outbox) and forwarded, with its pictures, to Workshop
  Vibes' `POST /v1/products/askdnd/notes` with the product key (WV_PRODUCT_KEY), as a person's id and first name only,
  never an email (T2). Workshop Vibes' number for it is kept in the note's context (`wv_number`). A note sent while home
  is "moving" is held (`wv_outbox`) and goes once home is "wv". Each is a background job (app/jobs.py, kind `wv_note`),
  and a sweep every 5 minutes queues any not yet forwarded, so a note sent while Workshop Vibes is down goes once it's
  back. A note Workshop Vibes refuses (4xx) is kept with why (`wv_refused`) and not tried again by the sweep;
- **the deploy**: the commit askdnd runs, posted after each deploy (`deploy_live`);
- **the pause**: whether deploys are paused, asked of Workshop Vibes' signed Deploys answer (`freeze`); the last signed
  answer is kept, and stands in while Workshop Vibes can't be reached; with none kept, not paused;
- **jobs**: the Mac Mini's and GitHub's job reports, forwarded with their own keys (WV_RUNNER_KEY, WV_GITHUB_KEY);
- **replies**: each minute askdnd asks what changed on its notes (`GET …/notes?since=`) and writes it back onto them
  (where each stands, the issue it became, the lines meant for its sender), so Notes you sent works as before; a
  sender's own line (an answer to a question, more words, Does it work now?) goes forward onto its note there;
- **askdnd's own findings**: the Sentry look and the weekly speed review send notes, as askdnd ("app:sentry",
  "app:speed"), through the same outbox.

Keys and address are Railway variables: WV_URL, WV_PRODUCT_KEY, WV_GITHUB_KEY, WV_RUNNER_KEY (and, optionally,
WV_DEPLOYS_PUBLIC_KEY to check a kept answer's signature). Nothing here reads WORKSHOP itself."""

import base64
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.fft import host
from app.fft.host import ToolSetting
from app.fft.models import FftIssue, FftLine, FftNote, FftPicture

log = logging.getLogger(__name__)

KIND, QUEUE = "wv_note", "wv"  # (the background job that forwards one note)
OUTBOX, NUMBER, REFUSED = "wv_outbox", "wv_number", "wv_refused"  # (in a note's context: held, Workshop Vibes' number, why it refused)
KEPT = "wv_deploys"  # (a ToolSetting: the last signed Deploys answer, {"signed", "signature", "kept_at"})
SWEEP_SECONDS = 300
LOCK = 72_042_050
NOTES = f"/v1/products/{host.WV_PRODUCT}/notes"
DEPLOY = f"/v1/products/{host.WV_PRODUCT}/deploy"  # (a product key's `deploy` scope: Workshop Vibes' step 7, s7)
DEPLOYS = f"/v1/products/{host.WV_PRODUCT}/deploys"
FREEZE = f"/v1/products/{host.WV_PRODUCT}/freeze"
KEYS = {"product": "WV_PRODUCT_KEY", "github": "WV_GITHUB_KEY", "runner": "WV_RUNNER_KEY"}
MAX_HTML = 500_000  # (Workshop Vibes keeps the page as drawn up to this; a longer one goes without it)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


class Unreachable(Exception):
    """Workshop Vibes didn't answer (or answered 5xx), or isn't set up here."""


class Refused(Exception):
    """Workshop Vibes answered with a 4xx."""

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


def call(method: str, path: str, body: dict | None = None, *, key: str = "product", timeout: float = 20) -> dict:
    """One request to Workshop Vibes with one of askdnd's keys (`key`: product, github or runner). Its answer, or
    Unreachable (no answer, a 5xx, not set up) or Refused (a 4xx)."""
    raw = os.getenv(KEYS[key], "").strip()
    if not raw:
        raise Unreachable(f"{KEYS[key]} isn't set")
    url = _base() + path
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
    if status >= 500:
        raise Unreachable(f"Workshop Vibes answered {status}")
    if status >= 400:
        said = got.get("message") or got.get("detail") or got.get("error") or "" if isinstance(got, dict) else ""
        raise Refused(status, str(said)[:300])
    return got if isinstance(got, dict) else {}


# ------------------------------------------------------------------ notes: the outbox


def hold(db: Session, note: FftNote) -> None:
    """A note sent while the Workshop has moved (rules.send_note): held in the outbox, and queued to go at once when
    home is "wv" (while "moving", the sweep sends it once home is "wv")."""
    note.context = {**(note.context or {}), OUTBOX: True}
    if host.home() == "wv":
        queue(db, note.id)


def queue(db: Session, note_id: int) -> None:
    host.enqueue(db, KIND, {"note": note_id}, f"wv:note:{note_id}", label=f"Note {note_id} to Workshop Vibes", by="askdnd")


def person(note: FftNote) -> dict:
    """Who sent it, as Workshop Vibes keeps a product's people: askdnd's id for them and a first name, never an email
    (T2). A note askdnd sends itself is `app:<what>`; one relayed from staging, whose sender askdnd can't prove, by name."""
    first = (note.first_name or "Someone").split(" ")[0]
    first = "Someone" if "@" in first else first
    ctx = note.context or {}
    if ctx.get("app"):
        return {"external_id": f"app:{ctx['app']}"[:60], "first_name": first}
    if note.user_id:
        return {"external_id": str(note.user_id), "first_name": first}
    return {"external_id": f"{'staging' if note.staging else 'askdnd'}:{first.lower()}"[:60], "first_name": first}


def _no_email(v):
    if isinstance(v, dict):
        return {k: _no_email(x) for k, x in v.items() if "email" not in k}
    if isinstance(v, list):
        return [_no_email(x) for x in v]
    return EMAIL.sub("[email]", v) if isinstance(v, str) else v


TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def _data_url(key: str | None) -> str | None:
    """A stored picture as a data: URL (askdnd's own file storage: S3 under v2/files/), or None when it's gone."""
    from app import files

    data = files.read(key) if key else None
    kind = TYPES.get("." + (key or "").rsplit(".", 1)[-1].lower())
    return f"data:{kind};base64,{base64.b64encode(data).decode()}" if data and kind else None


def picture(pic: FftPicture) -> dict | None:
    """One picture as Workshop Vibes takes it with a note ({"kind", "full", "safe"}: data URLs, the safe copy the one its
    admins see, T5), or None when storage no longer has it. The one form: a forwarded note's, and the copy's
    (scripts/wv_pictures.py)."""
    safe = _data_url(pic.safe_key)
    full = _data_url(pic.key) if pic.key != pic.safe_key else safe
    if not (safe or full):
        return None
    return {"kind": pic.kind, "full": full or safe, "safe": safe}


def payload(db: Session, note: FftNote) -> dict:
    """What Workshop Vibes is sent for a note: its words as its sender wrote them, the page, its context with askdnd's
    number for it, its pictures, the page as drawn (its private parts already emptied, T5), and no email anywhere but
    what its sender typed themselves (T2)."""
    pics = [p for p in (picture(x) for x in db.scalars(select(FftPicture).where(FftPicture.note_id == note.id).order_by(FftPicture.id))) if p]
    ctx = {k: v for k, v in (note.context or {}).items() if k not in (OUTBOX, NUMBER, REFUSED)}
    ctx = _no_email(ctx) | {"askdnd_note": note.id, "pictures": len(pics)}
    html = note.html or ""
    if len(html) > MAX_HTML:
        html, ctx = "", ctx | {"page_left_out": "The page as drawn was too long to send; it's on askdnd's note."}
    out = {"person": person(note), "kind": note.kind, "text": note.text, "url": note.url or "", "page": note.page or "",
           "role": note.role or "member", "context": ctx, "html": _no_email(html), "pictures": pics}
    return out | ({"environment": "staging"} if note.staging or config.STAGING else {})


def forward(db: Session, note: FftNote) -> int | None:
    """Send one note to Workshop Vibes (once: a note with its number is never sent again). Workshop Vibes' number, or
    None when it refused it (kept on the note with why). Raises Unreachable."""
    ctx = dict(note.context or {})
    if ctx.get(NUMBER):
        return ctx[NUMBER]
    try:
        got = call("POST", NOTES, payload(db, note))
    except Refused as e:
        note.context = ctx | {REFUSED: f"{e.status} {e.words}"[:300]}
        log.warning("Workshop Vibes refused note %s: %s", note.id, e)
        return None
    note.context = ctx | {NUMBER: got.get("number")}
    return got.get("number")


def _run(db: Session, job: dict) -> dict:
    """The `wv_note` job: forward one note, if home is still "wv" and it's still in the outbox."""
    note = db.get(FftNote, int(job.get("note") or 0))
    if note is None or host.home() != "wv" or not (note.context or {}).get(OUTBOX):
        return {"skipped": True}
    try:
        n = forward(db, note)
    except Unreachable as e:
        raise host.job_expected(f"Workshop Vibes didn't take it: {e}") from None
    db.commit()
    return {"number": n} if n is not None else {"refused": (note.context or {}).get(REFUSED, "")}


host.job_kind(KIND, QUEUE, _run, max_attempts=3, timeout=60, backoff=(30, 120))


def outbox(db: Session) -> list[int]:
    """The notes held and not yet forwarded (nor refused), oldest first."""
    return list(db.scalars(select(FftNote.id).where(FftNote.context.has_key(OUTBOX), ~FftNote.context.has_key(NUMBER),
                                                    ~FftNote.context.has_key(REFUSED)).order_by(FftNote.id)))


def sweep(db: Session) -> int:
    """Queue every note in the outbox and every line of a sender's not yet forwarded (one already waiting or being
    sent isn't queued twice): how many notes."""
    if host.home() != "wv":
        return 0
    ids = outbox(db)
    for nid in ids:
        queue(db, nid)
    for lid in lines_out(db):
        host.enqueue(db, LINE, {"line": lid}, f"wv:line:{lid}", label=f"Line {lid} to Workshop Vibes", by="askdnd")
    db.commit()
    return len(ids)


def enabled() -> bool:
    return host.home() == "wv"


def tick(db: Session, n: int) -> None:
    """Each minute: ask Workshop Vibes what changed on askdnd's notes (a job); every fifth, sweep the outbox."""
    if host.home() != "wv":
        return
    host.enqueue(db, REPLIES, {}, "wv:replies", label="Replies from Workshop Vibes", by="askdnd")
    db.commit()
    if n % (SWEEP_SECONDS // REPLIES_SECONDS) == 0:
        sweep(db)


_ticks = {"n": 0}


def tick_once() -> None:
    from app import single

    _ticks["n"] += 1
    single.alone(LOCK, lambda db: tick(db, _ticks["n"]), None)


async def loop() -> None:
    """Started with the app (app/main.py) while home is "wv": replies asked for every minute, the outbox swept every 5."""
    from app import single

    await single.every(REPLIES_SECONDS, tick_once, "Workshop Vibes' replies and the outbox")


# ------------------------------------------------------------------ a sender's lines, forward (their answer to a question)

LINE, LINES_SENT = "wv_line", "wv_lines"  # (the job; a ToolSetting: {"sent": [line ids], "works": {line id: true|false}})


def _lines_state(db: Session) -> dict:
    row = db.get(ToolSetting, LINES_SENT)
    try:
        got = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        got = {}
    return {"sent": list(got.get("sent") or []), "works": dict(got.get("works") or {}), "from": int(got.get("from") or 0)}


def _save_lines(db: Session, state: dict) -> None:
    row = db.get(ToolSetting, LINES_SENT) or ToolSetting(key=LINES_SENT)
    row.value = json.dumps({"sent": state["sent"][-2000:], "works": state["works"], "from": state["from"]})
    db.merge(row)


def hold_line(db: Session, line: FftLine, works: bool | None = None) -> None:
    """A sender's own line on their note, written while the Workshop has moved (an answer to a question, more words,
    Does it work now?): forwarded to Workshop Vibes once its note is there."""
    state = _lines_state(db)
    if not state["from"] or line.id < state["from"]:
        state["from"] = line.id
    if works is not None:
        state["works"][str(line.id)] = works
    _save_lines(db, state)
    if host.home() == "wv":
        host.enqueue(db, LINE, {"line": line.id}, f"wv:line:{line.id}", label=f"Line {line.id} to Workshop Vibes", by="askdnd")


def lines_out(db: Session) -> list[int]:
    """A sender's lines held and not yet forwarded, oldest first."""
    state = _lines_state(db)
    if not state["from"]:
        return []
    sent = set(state["sent"])
    rows = db.scalars(select(FftLine.id).where(FftLine.who == "sender", FftLine.note_id.is_not(None), FftLine.id >= state["from"])
                      .order_by(FftLine.id))
    return [x for x in rows if x not in sent]


def number_of(note: FftNote) -> int | None:
    """A note's number in Workshop Vibes: the one it gave a forwarded note; a note from before the move was copied
    under askdnd's own id; one still in the outbox has none yet."""
    ctx = note.context or {}
    return ctx.get(NUMBER) or (None if ctx.get(OUTBOX) else note.id)


def _line_run(db: Session, job: dict) -> dict:
    """The `wv_line` job: one sender's line onto its note in Workshop Vibes (once its note has Workshop Vibes' number)."""
    line = db.get(FftLine, int(job.get("line") or 0))
    note = db.get(FftNote, line.note_id) if line is not None and line.note_id else None
    state = _lines_state(db)
    if note is None or host.home() != "wv" or line.id in state["sent"]:
        return {"skipped": True}
    number = number_of(note)
    if not number:
        return {"waits": "its note isn't in Workshop Vibes yet"}  # (the sweep queues it again once it is)
    pics = [p for p in (picture(x) for x in db.scalars(select(FftPicture).where(FftPicture.line_id == line.id).order_by(FftPicture.id))) if p]
    body = {"person": person(note), "text": line.text, "pictures": pics}
    works = state["works"].get(str(line.id))
    if works is not None:
        body["works"] = works
    try:
        call("POST", f"{NOTES}/{int(number)}/lines", body)
    except Unreachable as e:
        raise host.job_expected(f"Workshop Vibes didn't take it: {e}") from None
    except Refused as e:
        log.warning("Workshop Vibes refused line %s: %s", line.id, e)
    state["sent"].append(line.id)
    _save_lines(db, state)
    db.commit()
    return {"note": number}


host.job_kind(LINE, QUEUE, _line_run, max_attempts=3, timeout=60, backoff=(30, 120))


# ------------------------------------------------------------------ what Workshop Vibes did, back onto askdnd's notes

REPLIES, SINCE = "wv_replies", "wv_replies_since"  # (the job; a ToolSetting: the cursor Workshop Vibes last gave)
REPLIES_SECONDS = 60
WHO = {"claude": "claude", "admin": "admin", "owner": "admin", "app": "askdnd", "sender": "sender"}
BY = {"Claude": "claude", "An admin": "admin", "Workshop Vibes": "askdnd"}
NOTE_STATES = ("waiting", "filed", "declined")
ISSUE_STATES = ("to_fix", "fixing", "asks", "merge_ok", "ready", "closed")


def read_changes(answer: dict) -> tuple[list[dict], str]:
    """Workshop Vibes' answer to `GET …/notes?since=` as (changes, the next cursor): the one function that knows its
    shape (written before docs/move-askdnd.md named it). Each change: {"number", "askdnd_note" (None: born there),
    "state", "filed_as", "issue": {"number", "title", "state", "close_reason", "close_words", "confirm"} or None,
    "lines": [{"key", "who", "to", "text", "at"}]}."""
    out = []
    for n in answer.get("items") or []:
        if not isinstance(n, dict) or not isinstance(n.get("number"), int):
            continue
        ctx = n.get("context") if isinstance(n.get("context"), dict) else {}
        issue = n.get("issue")
        if isinstance(issue, int):
            issue = {"number": issue, "state": n.get("issue_state"), "title": n.get("issue_title") or "",
                     "confirm": bool(n.get("confirm_by_person") or n.get("confirm"))}
        lines = []
        for x in n.get("lines") or []:
            text = x.get("text") if isinstance(x.get("text"), str) else x.get("quoted")
            who = WHO.get(x.get("who") or "") or BY.get(x.get("by") or "") or "sender"
            if isinstance(text, str) and text.strip():
                lines.append({"key": str(x.get("id") or f"{x.get('at')}|{who}"), "who": who,
                              "to": "sender" if x.get("to") in ("sender", "senders") else (x.get("to") or ""), "text": text, "at": x.get("at")})
        out.append({"number": n["number"], "askdnd_note": ctx.get("askdnd_note") if isinstance(ctx.get("askdnd_note"), int) else None,
                    "state": n.get("state"), "filed_as": n.get("filed_as") or "", "issue": issue if isinstance(issue, dict) else None,
                    "lines": lines})
    return out, str(answer.get("next") or answer.get("since") or "")


def _mirror_issue(db: Session, note: FftNote, got: dict) -> FftIssue | None:
    """The issue Workshop Vibes filed the note as, kept here under its number (askdnd's ids carry on there), so Notes
    you sent says where it stands and Does it work now? asks its sender, as before."""
    if not isinstance(got.get("number"), int):
        return None
    issue = db.get(FftIssue, got["number"])
    if issue is None:
        issue = FftIssue(id=got["number"], title=(got.get("title") or note.text or "")[:120] or "An issue", from_player=note.role != "admin",
                         source="note")
        db.add(issue)
        db.flush()
    if got.get("title"):
        issue.title = got["title"][:120]
    if got.get("state") in ISSUE_STATES and got["state"] != issue.state:
        issue.state = got["state"]
        if issue.state == "ready" and got.get("confirm") and note.user_id:
            issue.confirm_by, issue.confirm_since = note.user_id, datetime.now(UTC)
    if got.get("close_reason"):
        issue.close_reason = got["close_reason"]
    if got.get("close_words") is not None:
        issue.close_words = got["close_words"]
    return issue


def apply_changes(db: Session, changes: list[dict]) -> dict:
    """Each change onto its askdnd note: where it stands, the issue it became, and the lines meant for its sender
    (an answer, a reply, Claude's question once the owner sent it). Its sender's own lines are askdnd's already. Counts."""
    from sqlalchemy import text as sql

    got = {"notes": 0, "lines": 0, "unknown": 0}
    for c in changes:
        note = db.get(FftNote, c["askdnd_note"]) if c["askdnd_note"] else None
        if note is None:
            note = db.scalar(select(FftNote).where(FftNote.context[NUMBER].as_integer() == c["number"]))
        if note is None and (same := db.get(FftNote, c["number"])) is not None and number_of(same) == c["number"]:
            note = same  # (a note from before the move: copied under its own id)
        if note is None:
            got["unknown"] += 1  # (a note born in Workshop Vibes: its sender reads it there)
            continue
        if c["state"] in NOTE_STATES:
            note.state = c["state"]
        if c["filed_as"]:
            note.filed_as = c["filed_as"]
        if c["issue"]:
            issue = _mirror_issue(db, note, c["issue"])
            note.issue_id = issue.id if issue is not None else note.issue_id
        seen = {(x.who, x.text) for x in db.scalars(select(FftLine).where(FftLine.note_id == note.id))}
        for x in c["lines"]:
            if x["who"] == "sender" or (x["who"], x["text"]) in seen:
                continue
            db.add(FftLine(note_id=note.id, who=x["who"], to=x["to"], text=x["text"], approved=True))
            seen.add((x["who"], x["text"]))
            got["lines"] += 1
        if (note.context or {}).get(OUTBOX):
            note.context = {**note.context, NUMBER: c["number"]}
        got["notes"] += 1
    db.flush()
    db.execute(sql("SELECT setval(pg_get_serial_sequence('fft_issues', 'id'), GREATEST(COALESCE((SELECT max(id) FROM fft_issues), 0), 1))"))
    return got


def _replies_run(db: Session, job: dict) -> dict:
    """The `wv_replies` job: what changed on askdnd's notes since the last ask, written back."""
    if host.home() != "wv":
        return {"skipped": True}
    row = db.get(ToolSetting, SINCE)
    since = row.value if row is not None else ""
    try:
        answer = call("GET", NOTES + (f"?{urllib.parse.urlencode({'since': since})}" if since else ""))
    except Unreachable as e:
        raise host.job_expected(f"Workshop Vibes didn't answer: {e}") from None
    changes, nxt = read_changes(answer)
    got = apply_changes(db, changes)
    if nxt:
        row = row or ToolSetting(key=SINCE)
        row.value = nxt
        db.merge(row)
    db.commit()
    return got


host.job_kind(REPLIES, QUEUE, _replies_run, max_attempts=2, timeout=60, backoff=(30,))


def app_note(db: Session, app: str, text: str, page: str = "", kind: str = "problem") -> FftNote:
    """askdnd's own finding (the Sentry look, the speed review) as a note to Workshop Vibes, where an admin files it."""
    from app.fft import rules

    name = {"sentry": "Sentry", "speed": "askdnd"}.get(app, "askdnd")
    return rules.send_note(db, user_id=None, first_name=name, role="member", kind=kind, text=text, page=page, context={"app": app})


# ------------------------------------------------------------------ the deploy, the pause, jobs


def deploy_live(commit: str) -> dict:
    """After a deploy: the commit askdnd runs now, for Workshop Vibes to release what it carries."""
    return call("POST", DEPLOY, {"commit": commit[:40], "prs": []})


def _kept(db: Session) -> dict | None:
    row = db.get(ToolSetting, KEPT)
    try:
        return json.loads(row.value) if row is not None and row.value else None
    except ValueError:
        return None


def _unb64(text: str) -> bytes:
    text = (text or "").strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _signed_body(kept: dict) -> dict | None:
    """What a kept answer says, from its signed bytes only; checked against WV_DEPLOYS_PUBLIC_KEY when that's set."""
    try:
        raw = _unb64(kept["signed"])
        public = os.getenv("WV_DEPLOYS_PUBLIC_KEY", "").strip()
        if public:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

            Ed25519PublicKey.from_public_bytes(_unb64(public)).verify(_unb64(kept["signature"]), raw)
        body = json.loads(raw)
    except Exception:  # (a bad signature, a shape it doesn't know, no cryptography: nothing usable kept)
        return None
    return body if isinstance(body, dict) and isinstance(body.get("frozen"), bool) else None


def freeze(db: Session, merged: str = "") -> dict:
    """Whether deploys are paused, and whether main's commit (`merged`: when it reached main) goes, as Workshop Vibes
    says, signed. The answer is kept; while Workshop Vibes can't be reached (or refuses askdnd's key) the last kept one
    stands in; with none kept, not paused. `from`: wv, kept or none."""
    q = f"?{urllib.parse.urlencode({'merged': merged[:40]})}" if merged else ""
    try:
        got = call("GET", DEPLOYS + q, key="github")
        if isinstance(got.get("signed"), str) and isinstance(got.get("signature"), str):
            row = db.get(ToolSetting, KEPT) or ToolSetting(key=KEPT)
            row.value = json.dumps({"signed": got["signed"], "signature": got["signature"], "kept_at": datetime.now(UTC).isoformat()})
            db.merge(row)
            db.commit()
        return {"frozen": bool(got.get("frozen")), "goes": bool(got.get("goes")), "from": "wv"}
    except Refused as e:
        if e.status == 503 or e.status == 404:  # (Workshop Vibes without signed answers yet: its plain one)
            try:
                got = call("GET", FREEZE + q, key="github")
                return {"frozen": bool(got.get("frozen")), "goes": bool(got.get("goes", not got.get("frozen"))), "from": "wv"}
            except (Refused, Unreachable):
                pass
        log.warning("Workshop Vibes refused askdnd's pause question: %s", e)
    except Unreachable as e:
        log.warning("Workshop Vibes couldn't be asked whether deploys are paused: %s", e)
    body = _signed_body(_kept(db) or {})
    if body is None:
        return {"frozen": False, "goes": True, "from": "none"}
    goes = body.get("goes") is True if merged and body.get("merged") == merged[:40] else not body["frozen"]
    return {"frozen": body["frozen"], "goes": goes, "from": "kept"}


JOB_KEYS = {"mini": "runner", "github": "github"}  # (whose key forwards whose job reports)


def job(actor: str, key: str, body: dict) -> dict:
    """A scheduled job's run, reported by the Mac Mini or GitHub, forwarded with their own key in Workshop Vibes."""
    return call("POST", f"/v1/products/{host.WV_PRODUCT}/jobs/{urllib.parse.quote(key[:40], safe='')}",
                {"result": str(body.get("result") or "")[:10], "words": str(body.get("words") or "")[:200]}, key=JOB_KEYS[actor])
