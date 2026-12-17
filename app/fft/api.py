"""What still answers at /api/fft once askdnd's Workshop is in Workshop Vibes (Roadmap item 64), each with its own key
(keys.py): where the Workshop lives (feedback.py's shim asks it), the game-night pause (GitHub's freeze job asks it of
Workshop Vibes through askdnd), the Mac Mini's and GitHub's job reports and the Mini's tries at runner checks (forwarded there
with their own keys) and
staging's relayed notes (saved here, askdnd's outbox, and forwarded). Claude's own Workshop commands go to Workshop
Vibes through its `wv` tool, never here."""

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import web
from app.db import get_db
from app.fft import host, keys, rules, sending, wv

NO_STORE = {"Cache-Control": "no-store"}

router = APIRouter(prefix="/api/fft")


def _ok(data) -> JSONResponse:
    return JSONResponse(data, headers=NO_STORE)


def _str(body: dict, k: str, n: int = 4000, need: bool = False) -> str:
    v = body.get(k)
    v = v.strip()[:n] if isinstance(v, str) else ""
    if need and not v:
        raise HTTPException(400, f"{k}: required")
    return v


@router.get("/home")
def home(x_fft_key: str | None = Header(default=None), db: Session = Depends(get_db)):
    """Where askdnd's Workshop lives (Workshop Vibes), its address and askdnd's product there: feedback.py asks it
    (cached 5 minutes) to run the wv tool. Any of askdnd's keys may ask."""
    if keys.actor_for(db, x_fft_key) is None:
        raise HTTPException(404)
    return _ok({"home": "wv", "wv_url": host.wv_url(), "product": host.WV_PRODUCT,
                "problems": wv.problems()})  # (what's missing for it to work there: the runbook checks it's empty)


@router.get("/freeze")
def freeze(merged: str = "", db: Session = Depends(get_db)):
    """Public, and only this (Brett, Nov 19: a switch he turns on before a game): whether deploys are paused, as Workshop
    Vibes' signed answer says (app/fft/wv.py `freeze`; its last kept answer while it can't be reached). GitHub's Server
    tests ask it first: while it's on nothing new deploys to askdnd.ai, and a commit saying [table-fix] goes. Given
    main's commit time (`merged`), it also says whether that commit goes: one merged before the pause finishes going
    live (issue 110, Brett: "a pause is not a nuclear option")."""
    got = wv.freeze(db, merged)
    return _ok({"frozen": got["frozen"]} | ({"goes": got["goes"]} if merged else {}))


@router.post("/jobs/{key}")
def job_ran(key: str, body=web.JsonBody, x_fft_key: str | None = Header(default=None), db: Session = Depends(get_db)):
    """A scheduled job's run, reported by the Mac Mini or GitHub ({"result": "ok"|"failed", "words": "…"}), each only
    its own (keys.JOBS_OF), forwarded to Workshop Vibes with their own keys. Claude's own go through its wv tool."""
    actor = keys.actor_for(db, x_fft_key)
    if actor is None:
        raise HTTPException(404)
    if not (actor.may("write") or key in keys.JOBS_OF.get(actor.name, ())):
        raise HTTPException(403, "This key can't report that job.")
    if actor.name not in wv.JOB_KEYS:  # (Claude's own: through its wv tool)
        raise HTTPException(409, "moved: report it to Workshop Vibes with the wv tool.")
    body = body if isinstance(body, dict) else {}
    try:
        return _ok({"job": key, "wv": wv.job(actor.name, key, body)})
    except wv.Refused as e:
        raise HTTPException(e.status if e.status in (400, 403, 404, 409, 422) else 400, f"Workshop Vibes refused it: {e.words}") from e
    except wv.Unreachable as e:
        raise HTTPException(502, f"Workshop Vibes didn't take it: {e}") from e


@router.post("/runner/tries")
def runner_tried(body=web.JsonBody, x_fft_key: str | None = Header(default=None), db: Session = Depends(get_db)):
    """The Mac Mini's go at a runner check ({"check": 163, "result": "passed"|"failed"|"cant", "words", "app_version"}),
    forwarded to Workshop Vibes with the runner key (wv.runner_try). Only the Mini's key."""
    actor = keys.actor_for(db, x_fft_key)
    if actor is None:
        raise HTTPException(404)
    if actor.name != "mini":
        raise HTTPException(403, "Only the Mac Mini reports its tries at checks.")
    body = body if isinstance(body, dict) else {}
    try:
        return _ok({"wv": wv.runner_try(body)})
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except wv.Refused as e:
        raise HTTPException(e.status if e.status in (400, 403, 404, 409, 422) else 400, f"Workshop Vibes refused it: {e.words}") from e
    except wv.Unreachable as e:
        raise HTTPException(502, f"Workshop Vibes didn't take it: {e}") from e


@router.post("/relay")
def relay(body=web.JsonBody, x_fft_key: str | None = Header(default=None), db: Session = Depends(get_db)):
    """A note sent on staging, relayed here (app/fft/sending.py `relay`): saved as askdnd's own and forwarded to Workshop
    Vibes, where it always waits for an admin (T6), whoever it says sent it."""
    keys.require(db, x_fft_key, "relay")
    body = body if isinstance(body, dict) else {}
    raw = body.get("pictures") or []
    if not isinstance(raw, list) or len(raw) > sending.MAX_PICS or not all(sending.image(x) for x in raw):
        raise HTTPException(400, f"pictures: up to {sending.MAX_PICS} safe copies as data: URLs")
    stored = sending.store_pictures(db, [{"full": x, "safe": x, "kind": "added"} for x in raw], safe_only=True)  # (before the event: T8)
    try:
        n = rules.send_note(db, user_id=None, first_name=_str(body, "first_name", 60) or "Someone", role=_str(body, "role", 12) or "member",
                            kind=_str(body, "kind", 10), text=_str(body, "text", need=True), url=_str(body, "url", 1000), page=_str(body, "page", 120),
                            context=rules.from_client(body.get("context")),
                            staging=True)
    except rules.RuleError as e:
        raise HTTPException(400, e.words) from e
    sending.attach_pictures(db, stored, note_id=n.id)
    db.commit()
    return _ok({"id": n.id, "waits": n.state == "waiting"})
