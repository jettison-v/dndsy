"""Small helpers every page module shares: the campaign, signing in with a
permission check, and the plain "not available" / "not found" pages.

"The campaign" is the one the person asking is in now (app/access.py: the /c/<campaign>/ address, else the one
they last opened); with no one asking (background work, the upload API), the first one.
"""

import json
from collections.abc import Callable

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import access
from app.auth import current_user
from app.models import Campaign
from app.templating import templates


def campaign(db: Session) -> Campaign | None:
    if not access.viewer.get():
        return first_campaign(db)
    cid = access.current_campaign_id()
    return db.get(Campaign, cid) if cid else None


def first_campaign(db: Session) -> Campaign | None:
    return db.scalar(select(Campaign).order_by(Campaign.id))


def base(c: dict | Campaign | None = None) -> str:
    """The start of a story page's address in a campaign ("/c/main"), the current one if none is given."""
    c = c if c is not None else access.current_campaign()
    slug = c["slug"] if isinstance(c, dict) else c.slug if c is not None else None
    return f"/c/{slug}" if slug else ""


def person_name(user: dict | None) -> str:
    """How someone is named where we record who wrote something (a description, a recap, a suggestion, a review
    question): askdnd's name for them, never Google's over a Rename (access.shown_name, issue 276)."""
    return (access.shown_name(user) or "someone")[:200]


def message(request: Request, title: str, text: str, status: int = 200):
    return templates.TemplateResponse(request, "message.html", {"title": title, "message": text}, status_code=status)


def forbidden(request: Request, text: str = "Only the admin and the DM can do that."):
    return message(request, "Not available", text, 403)


def not_found(request: Request, text: str = "That isn't in the campaign."):
    return message(request, "Not found", text, 404)


NOTICE_KINDS = ("ok", "info", "warn", "error")


def notice(text: str, kind: str = "ok"):
    """A corner card's message (app.js "corner cards"; Brett, 2026-10-29), for `request.session["toast"]` (the next
    page shows it) or HX-Trigger's "toast". Its text alone when it says something was done; {"text", "kind"} for
    "info", "warn" (a refused or invalid action: amber, a little longer) or "error" (something didn't save: red, until
    closed)."""
    assert kind in NOTICE_KINDS
    return text if kind == "ok" else {"text": text, "kind": kind}


def switched(request: Request, toast, back: str, ok: bool = True, reload: bool = False):
    """A setting's switch was flipped (`_settings.html` `switch`, app.js "the switch"; the UI review's pick 1, Nov 16):
    from the page's script (X-Switch), 204 and its corner card, the switch flipping where it is (409 and an amber card
    when it wasn't changed; `reload` when the page shows more because of it, as Labs does); without the script, the
    message on the next page and back to `back`."""
    if request.headers.get("X-Switch"):
        events = {"toast": toast} | ({"switchReload": True} if reload else {})
        return Response(status_code=204 if ok else 409, headers={"HX-Trigger": json.dumps(events)})
    request.session["toast"] = toast
    return RedirectResponse(back, status_code=303)


def require(request: Request, allow: Callable[[dict], bool] | None = None,
            text: str = "This page is for the campaign admin."):
    """(user, None) if signed in and allowed, else (None, a sign-in redirect or a 403 page)."""
    user = current_user(request)
    if not user:
        return None, RedirectResponse("/login", status_code=303)
    if allow is not None and not allow(user):
        return None, forbidden(request, text)
    return user, None


def changed(character, toast: str = "", closePanel: bool = False, deliver: bool = False, **more) -> str:
    """The HX-Trigger header for "you changed something of this character's" (a pin, reminder, note, a change for D&D
    Beyond): the page and its open side panels show their new copy (app.js "characterChanged", the one way every page
    shows a new copy). `toast` says so; `closePanel` closes the window the form was in first; `deliver`: a change for
    D&D Beyond was just made (deliver_now); `more`: other events."""
    events = {"characterChanged": {"character": character.id}, **more}
    if deliver:
        events["bridgeDeliver"] = deliver_now(character)
    if toast:
        events["toast"] = toast
    if closePanel:
        events = {"closePanel": True, **events}
    return json.dumps(events)


def deliver_now(character, also=()) -> dict:
    """The "bridgeDeliver" event for a change for D&D Beyond just made here: whatever page it was made on tells the
    extension to make it now (app.js → askdnd.js), instead of at its next check every 30 seconds. With the change it
    just made (`upto`, its newest one from the last few seconds), the corner card saying so follows it to D&D Beyond
    (app.js "following a change"; Bridge Review, Nov 3). A change waiting for another (Give) is made as soon as that
    one is: the card asks the extension again when what it says changes (feedback 3, Nov 4: a Give took a minute)."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select
    from sqlalchemy.orm import object_session

    from app.models import BridgeIntent

    out = {"ddbId": str(character.ddb_id or "")}
    if also:  # other characters' changes made in the same step (Give: the receiver's), made now too where their sheet is open here
        out["also"] = [str(x.ddb_id) for x in also if x.ddb_id]
    db = object_session(character)
    newest = db.scalar(select(BridgeIntent).where(BridgeIntent.character_id == character.id).order_by(BridgeIntent.id.desc()).limit(1)) if db else None
    if newest is not None and newest.created_at and newest.created_at > datetime.now(UTC) - timedelta(seconds=15):
        out |= {"character": character.id, "upto": newest.id}
    return out


def _no_nul(value):
    """Postgres can't keep a NUL character in text or JSON (Sentry ASKDND-V2-F: a page's text carried one into a feedback
    note), so a body never brings one in."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_no_nul(k): _no_nul(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_no_nul(v) for v in value]
    return value


# The most a compressed body may grow to (Nov 12: the bridge sends a sheet gzipped, about a tenth of its 540 KB; a body
# that would grow past this is refused, so a small upload can't unpack into something huge)
MAX_JSON_BYTES = 8 * 1024 * 1024


def gunzip(raw: bytes, limit: int = MAX_JSON_BYTES) -> bytes:
    """A gzip body unpacked, refused (ValueError) past `limit` bytes or if it isn't gzip."""
    import zlib

    d = zlib.decompressobj(wbits=31)
    try:
        out = d.decompress(raw, limit)
    except zlib.error as e:
        raise ValueError("not gzip") from e
    if d.unconsumed_tail or not d.eof:
        raise ValueError("too big, or cut short")
    return out


async def _body_json(request: Request):
    raw = await request.body()
    if "gzip" in request.headers.get("content-encoding", "").lower():  # (the bridge's sheets: app/ddb_bridge.py)
        try:
            raw = gunzip(raw)
        except ValueError:
            return None
    try:
        body = json.loads(raw) if raw else None
    except ValueError:
        return None  # (not JSON: the route's own check turns it away)
    return _no_nul(body) if b"\\u0000" in raw else body


async def _body_form(request: Request):
    return await request.form()


# A route that reads its body and uses the database takes it through one of these and is a plain `def`: reading a body
# has to wait, and a plain route runs on a worker thread, so its database work never holds up everyone's live connection.
JsonBody = Depends(_body_json)
FormBody = Depends(_body_form)


def seal(fields: dict, salt: str) -> str:
    """A signature over what a page hands back later (an Undo's fields), so the page can't change it on the way: only
    askdnd's own answer, untouched, passes `sealed` (the outside review's W2, Nov 10: a cast's Undo restored a familiar's
    story and removed a World entry from what the browser sent)."""
    from itsdangerous import Signer

    from app import config

    body = json.dumps({k: str(v) for k, v in sorted(fields.items()) if k != "sig" and v not in (None, "")}, sort_keys=True)
    return Signer(config.SESSION_SECRET, salt=salt).get_signature(body).decode()


def sealed(fields: dict, salt: str, sig: str) -> bool:
    import hmac

    return bool(sig) and hmac.compare_digest(seal(fields, salt), sig)


def timeline_day(at) -> str:
    """The table's day something happened on, as the one timeline groups its lines (`_timeline.html` `timeline`): Today,
    Yesterday, then Nov 30 (with its year once it isn't this year's)."""
    from datetime import timedelta

    from app import config

    today = config.table_today()
    d = at.astimezone(config.TABLE_TIME).date()
    if d == today:
        return "Today"
    if d == today - timedelta(days=1):
        return "Yesterday"
    return f"{d:%b} {d.day}" + (f", {d.year}" if d.year != today.year else "")


def timeline_row(at, words: str, who: str = "askdnd", mine: bool = False, **more) -> dict:
    """One line of the one timeline from anything that keeps its own history (a job's runs, a sync piece's steps,
    askdnd's History): when, who did it (a person's mark amber, askdnd's and Claude's violet), its words, and more of what
    the line may carry (`state`, a key of app/states.py drawn as its pill; `sub`; `later`; `opens`; `attrs`). `at` may
    be an ISO string, as a stored story keeps it."""
    from datetime import datetime

    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    return {"at": at, "words": words, "who": who, "mine": mine, "kind": more.pop("kind", ""), "event": more.pop("event", ""),
            "day": timeline_day(at), **more}
