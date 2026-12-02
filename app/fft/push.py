"""Pushes to a phone (Roadmap item 49, step 6; Brett's pick N3 on docs/mockups/workshop-phone/): askdnd added to an
iPhone's home screen, its notifications allowed in For you, sends its own push when something new reaches For you, and
the push opens that card. Claude's own push (the Code tab's) stays only for what askdnd can't send.

Counts and a link only, never anyone's words: a push passes through Apple's push service, as an email through the mail
service (app/fft/nudge.py says the same). None while Deploys is Paused (game night): what came meanwhile is pushed once
he chooses another. One copy of the app at a time (a Postgres advisory lock); no keys, no pushes (VAPID_*)."""

import json
import logging
from collections import Counter

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config
from app.fft import rules
from app.fft.host import ToolSetting
from app.fft.models import FftPushSub

log = logging.getLogger(__name__)
TICK = 120  # seconds between looks
KEY = "fft_push_seen"  # (a ToolSetting: {"keys": [...]}, For you's rows already pushed about, or there when pushes began)
LOCK = 72_042_049
SITE = "https://askdnd.ai"  # (the VAPID claim's contact: askdnd's address, never a person's)
DEVICE = "iphone"  # (For you as the phone has it: a check for the laptop is one too, after this phone's own)
GONE = (404, 410)  # (the push service says the phone let the subscription go)
DROP_AFTER = 20  # (failures in a row, any other answer, before a phone is let go: a new key pair, say)
# The push services a phone's browser hands out (an endpoint anywhere else is refused: askdnd posts only to these)
SERVICES = ("web.push.apple.com", "fcm.googleapis.com", ".push.services.mozilla.com", ".notify.windows.com")
# What a new row asks, in a push's few words (For you's kinds, testing_page.SECTION_OF)
WORDS = {"check": ("a check to try", "checks to try"), "local": ("a local try", "local tries"), "question": ("a question", "questions"),
         "decision": ("a decision", "decisions"), "ask": ("a question", "questions"), "merge": ("a fix to OK", "fixes to OK"),
         "note": ("a note to approve", "notes to approve"), "idea": ("an idea to place", "ideas to place"),
         "roadmap": ("a Roadmap step", "Roadmap steps"), "scope": ("a scope to OK", "scopes to OK"),
         "tidy": ("a Tidy up proposal", "Tidy up proposals")}


def enabled() -> bool:
    from app.fft import host

    return bool(config.VAPID_PUBLIC_KEY and config.VAPID_PRIVATE_KEY) and not config.STAGING and not host.moved()  # (quiet once moved: step 7)


def subscribe(db: Session, user_id: int, sub: dict, device: str = DEVICE) -> FftPushSub:
    """This phone may get pushes (the browser's PushSubscription, as JSON): kept once per address, its keys renewed."""
    from urllib.parse import urlsplit

    endpoint, keys = str(sub.get("endpoint") or ""), sub.get("keys") or {}
    host = (urlsplit(endpoint).hostname or "") if endpoint.startswith("https://") else ""
    if not any(host == s or (s.startswith(".") and host.endswith(s)) for s in SERVICES) or len(endpoint) > 2000 or not isinstance(keys, dict):
        raise rules.RuleError("bad", "That isn't a push subscription from a phone's push service.")
    p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    if not p256dh or not auth or len(p256dh) > 200 or len(auth) > 100:
        raise rules.RuleError("bad", "That push subscription has no keys.")
    row = db.scalar(select(FftPushSub).where(FftPushSub.endpoint == endpoint))
    if row is None:
        row = FftPushSub(endpoint=endpoint)
        db.add(row)
    row.user_id, row.p256dh, row.auth, row.device, row.fails = user_id, p256dh, auth, device[:20] or DEVICE, 0
    db.flush()
    rules._event(db, f"user:{user_id}", "push_on", "tool", row.id, device=row.device)
    return row


def unsubscribe(db: Session, user_id: int, endpoint: str) -> bool:
    """This phone stops getting pushes (its own, never another person's)."""
    gone = db.execute(delete(FftPushSub).where(FftPushSub.endpoint == endpoint, FftPushSub.user_id == user_id)).rowcount
    if gone:
        rules._event(db, f"user:{user_id}", "push_off", "tool", 0)
    return bool(gone)


def subscribed(db: Session, user_id: int) -> bool:
    return db.scalar(select(FftPushSub.id).where(FftPushSub.user_id == user_id).limit(1)) is not None


def words(kinds: list[str]) -> str:
    """'a question and 2 checks to try': what the new rows ask, by kind, in For you's order."""
    n = Counter(kinds)
    bits = [WORDS.get(k, ("a thing to look at", "things to look at"))[0] if c == 1 else f"{c} {WORDS.get(k, ('', 'things to look at'))[1]}"
            for k, c in n.items()]
    return bits[0] if len(bits) == 1 else ", ".join(bits[:-1]) + " and " + bits[-1]


def _state(db: Session) -> dict:
    row = db.get(ToolSetting, KEY)
    try:
        return json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        return {}


def _save(db: Session, keys: list[str]) -> None:
    row = db.get(ToolSetting, KEY) or ToolSetting(key=KEY)
    row.value = json.dumps({"keys": keys})
    db.add(row)


def rows(db: Session) -> list[dict]:
    """For you's rows as the phone shows them: (key, kind), in its order."""
    from app.fft import testing_page, tidy

    return ([{"key": f"t{p['id']}", "kind": "tidy"} for p in tidy.proposals(db)]  # (Tidy up's list, at For you's top)
            + [r for g in testing_page.for_you(db, DEVICE) for r in g["rows"]])


def sig(row: dict) -> str:
    """What makes a row new: its key and kind, and for a Roadmap row its line too (a new scope version, a new step of his
    on an item already there; the review of #578)."""
    if row["kind"] in ("scope", "roadmap") and "item" in row:  # (only what Claude adds, never what his own answer, OK, tick or draft
        # changes: the newest decision ever asked, the newest scope version, the newest step of his; the review of #613)
        return f"{row['key']}|item|{row.get('version') or ''}|{row.get('his_steps') or ''}|{row.get('asked') or ''}"  # (its kind follows his drafts too)
    return f"{row['key']}|{row['kind']}" + (f"|{row.get('sub', '')}" if row["kind"] in ("scope", "roadmap") else "")


def check(db: Session) -> str:
    """One look: "nobody" (no phone gets pushes), "paused" (Deploys is Paused: game night), "first" (pushes just began:
    what's there now isn't new), "nothing", "failed" (no phone took it: seen stays as it was) or "sent"."""
    subs = list(db.scalars(select(FftPushSub)))
    if subs and rules.frozen(db):
        return "paused"  # (nothing marked seen: it's pushed once he chooses another)
    subs = [s for s in subs if _still_admin(db, s.user_id)]  # (issue 249: only an admin's phone gets For you; skipped, never deleted, so a
    if not subs:  # moment when access can't be read loses nobody's phone: the review of #594)
        if _state(db):  # (5: turned on again later, what came meanwhile isn't new; so too with only a player's phone left,
            db.delete(db.get(ToolSetting, KEY))  # issue 284)
            db.flush()
        return "nobody"
    now_rows = list({sig(r): r for r in rows(db)}.values())  # (issue 205: a check to try on two devices is one row, as For you counts it)
    keys = [sig(r) for r in now_rows]
    state = _state(db)
    if "keys" not in state:
        _save(db, keys)
        return "first"
    seen = set(state["keys"])
    new = [r for r in now_rows if sig(r) not in seen]
    if not new:
        _save(db, keys)
        return "nothing"
    n = len(new)
    said = words([r["kind"] for r in new])
    if not send(db, subs, {"title": f"askdnd · {n} new in For you", "body": said[:1].upper() + said[1:],  # (OK stays OK)
                           "url": f"/manage/for-you?open={new[0]['key']}", "tag": "for-you"}):  # (a path: the phone's own askdnd, askdnd.ai or beta)
        return "failed"  # (issue 205: nothing went, so nothing is marked seen; the next look tries again)
    _save(db, keys)
    rules._event(db, "askdnd", "push_sent", "tool", 0, new=n)
    return "sent"


def _still_admin(db: Session, user_id: int | None) -> bool:
    from app.fft import host

    row = host.account_by_id(db, user_id)
    return row is not None and host.is_admin({"email": row.email})


def _post(sub: FftPushSub, data: dict) -> None:
    from pywebpush import webpush

    webpush(subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}, data=json.dumps(data),
            vapid_private_key=config.VAPID_PRIVATE_KEY, vapid_claims={"sub": SITE}, ttl=12 * 3600, timeout=10)


POST = _post  # (tests replace it: no test reaches a push service)


def send(db: Session, subs: list[FftPushSub], data: dict) -> int:
    """To each phone; one the push service says is gone is let go, another failure counted. How many went."""
    sent = 0
    for sub in subs:
        try:
            POST(sub, data)
        except Exception as e:  # (pywebpush's WebPushException carries the push service's answer)
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in GONE or sub.fails + 1 >= DROP_AFTER:
                db.delete(sub)
            else:
                sub.fails += 1
                log.warning("A push didn't go (%s)", status or type(e).__name__)
            continue
        sub.last_ok_at, sub.fails = rules.now(), 0
        sent += 1
    db.flush()
    return sent


def run_once() -> str:
    from app import single

    def look(db: Session) -> str:
        said = check(db)
        db.commit()
        return said

    return single.alone(LOCK, look, "elsewhere")


async def loop() -> None:
    """Started with the app (app/main.py) where the keys are set: a look every TICK seconds, never stopping on an error."""
    from app import single

    await single.every(TICK, run_once, "The push look")
