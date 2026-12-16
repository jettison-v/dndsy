"""Errors at the table, sent on (Roadmap item 42, Brett's pick 4A on docs/mockups/talking-both-ways/, Nov 24): Sentry
records every error, but it reached Claude only when Claude looked. Once a day askdnd asks Sentry for new unresolved
errors and sends each to Workshop Vibes as askdnd's own report (app/fft/wv.py `app_note`). The Mac Mini's live test
(environment live-test) is left out: its misses reach Claude on their issue already (issue 356).

Reads Sentry with a read-only key (SENTRY_READ_TOKEN, a Railway variable; SENTRY_ORG and SENTRY_PROJECT say which
project); off without it and never on staging. Each Sentry issue is sent once (its id kept), with a line saying how
often it happened and its link. Off on askdnd.ai since Dec 16 (Brett's yes): Workshop Vibes' own Sentry channel sends
the same errors straight to Claude, so this only duplicated them and its key was removed."""

import json
import logging
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app import config
from app.fft import rules, wv
from app.fft.host import ToolSetting

log = logging.getLogger(__name__)
KEY = "fft_sentry_in"  # (a ToolSetting: {"ran_at", "seen": [Sentry issue ids already filed]})
EVERY = timedelta(hours=20)  # (about once a day)
TICK = 3600
LOCK = 72_042_043
API = "https://sentry.io/api/0"
SEEN_KEEP = 500
LIVE_TEST = "live-test"  # (the Mac Mini's live test reports its misses to Sentry under this environment, scripts/real_table.py)
# New unresolved errors, the live test's left out: its misses already reach Claude without a yes, on the nightly's own
# issue (its job report), so a note of them is only a copy waiting for an admin (Brett, Dec 9, issue 356)
QUERY = f"is:unresolved firstSeen:-2d !environment:{LIVE_TEST}"


def _token() -> str:
    return os.getenv("SENTRY_READ_TOKEN", "").strip()


def enabled() -> bool:
    return bool(_token() and os.getenv("SENTRY_ORG") and os.getenv("SENTRY_PROJECT")) and not config.STAGING


def _fetch() -> list[dict]:
    q = urllib.parse.urlencode({"query": QUERY, "statsPeriod": "24h", "limit": 25})
    url = f"{API}/projects/{os.getenv('SENTRY_ORG')}/{os.getenv('SENTRY_PROJECT')}/issues/?{q}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {_token()}", "User-Agent": "askdnd"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


FETCH = _fetch  # (tests replace it)


def _state(db: Session) -> dict:
    row = db.get(ToolSetting, KEY)
    try:
        return json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        return {}


def run(db: Session, now: datetime | None = None, force: bool = False) -> list[int]:
    """One look, if a day has passed since the last: each new Sentry error sent to Workshop Vibes as a note. Returns the
    notes made."""
    now = now or rules.now()
    state = _state(db)
    if not force and state.get("ran_at") and now - datetime.fromisoformat(state["ran_at"]) < EVERY:
        return []
    try:
        found = FETCH()
    except Exception as e:
        log.warning("Sentry didn't answer: %s", type(e).__name__)
        state["ran_at"] = now.isoformat()
        _save(db, state)
        return []
    seen = list(state.get("seen") or [])
    made = []
    for s in found if isinstance(found, list) else []:
        sid = str(s.get("id") or "")
        if not sid or sid in seen:
            continue
        title = " ".join(str(s.get("title") or "An error").split())
        said = (f"From Sentry: {s.get('count', '?')} times, {s.get('userCount', 0)} people, first {str(s.get('firstSeen', ''))[:16]} UTC"
                f"{' · ' + str(s.get('culprit')) if s.get('culprit') else ''} · {s.get('permalink', '')}")
        made.append(wv.app_note(db, "sentry", f"Error: {title}\n\n{said}", page="Sentry").id)  # (a report: it reaches Claude as one)
        seen.append(sid)
    state.update({"ran_at": now.isoformat(), "seen": seen[-SEEN_KEEP:]})
    _save(db, state)
    return made


def _save(db: Session, state: dict) -> None:
    row = db.get(ToolSetting, KEY) or ToolSetting(key=KEY)
    row.value = json.dumps(state)
    db.add(row)


def run_once() -> list[int]:
    from app import single

    def look(db: Session) -> list[int]:
        made = run(db)
        db.commit()
        return made

    return single.alone(LOCK, look, [])


async def loop() -> None:
    """Started with the app (app/main.py) where the key is set: a look every TICK seconds, filing once a day."""
    from app import single

    await single.every(TICK, run_once, "The Sentry look")
