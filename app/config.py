"""Settings read from environment variables (see .env.example)."""

import os
import secrets
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo


def parse_allowlist(raw: str | None) -> frozenset[str]:
    """Comma-separated emails -> normalized set. Blank entries are ignored."""
    if not raw:
        return frozenset()
    return frozenset(e.strip().lower() for e in raw.split(",") if e.strip())


def is_allowed(email: str | None, allowlist: frozenset[str]) -> bool:
    return bool(email) and email.strip().lower() in allowlist


APP_ENV = os.getenv("APP_ENV", "development")
IS_PRODUCTION = APP_ENV == "production"
# Staging (docs/SETUP_LOG.md › A staging copy): Railway names the environment; STAGING=1 shows its look locally. Every
# page says so (the Staging label and an amber menu bar), so no one mistakes it for the table's askdnd.
STAGING = os.getenv("RAILWAY_ENVIRONMENT_NAME") == "staging" or os.getenv("STAGING", "").strip() == "1"
STARTED_AT = datetime.now(UTC)  # (when this copy of askdnd started: on askdnd.ai, its last deploy; the paused bar says it, issue 110)
# Publishing a session drafts the next one with Claude (real cost). On in production; off locally unless
# AUTO_DRAFT=1, so testing with a copy of beta's data (scripts/pull_beta.sh) doesn't spend money by surprise.
AUTO_DRAFT = os.getenv("AUTO_DRAFT", "1" if IS_PRODUCTION else "0").strip().lower() in ("1", "true", "yes", "on")

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
ALLOWED_EMAILS = parse_allowlist(os.getenv("ALLOWED_EMAILS"))
# Admins can import data and review/publish recaps. Must also be in ALLOWED_EMAILS.
ADMIN_EMAILS = parse_allowlist(os.getenv("ADMIN_EMAILS"))
# At least reviewers in every campaign (draft, review and publish recaps), without
# People, Characters, Usage, Data or the campaign doc. Roles are normally set on Backstage › People.
REVIEWER_EMAILS = parse_allowlist(os.getenv("REVIEWER_EMAILS"))

SESSION_SECRET = os.getenv("SESSION_SECRET", "")
if not SESSION_SECRET:
    if IS_PRODUCTION:
        raise RuntimeError("SESSION_SECRET must be set in production")
    # Local dev without .env: sessions just won't survive a restart.
    SESSION_SECRET = secrets.token_urlsafe(32)

GOOGLE_CONFIGURED = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)

# Shared secret the local Processor uses to send filtered transcripts to askdnd.
UPLOAD_TOKEN = os.getenv("UPLOAD_TOKEN", "").strip()

# Local development only: /dev/login signs in as this email without Google.
# Ignored in production and for requests that don't come from this machine.
DEV_LOGIN_EMAIL = "" if IS_PRODUCTION else os.getenv("DEV_LOGIN_EMAIL", "").strip().lower()
# The D&D Beyond bridge (app/ddb_bridge.py, extension/askdnd-bridge) may run where DDB_BRIDGE=1 (beta since 2026-10-28,
# roadmap step 4); each campaign still has it only once switched on (the VTT piece "ddb_bridge", app/vtt.py)
DDB_BRIDGE = os.getenv("DDB_BRIDGE", "").strip() == "1"
# The bridge's test character on D&D Beyond (docs/testing-setup.md: Vi): the hourly health read and the pre-game check use
# it. A setting, so a new test sheet needs no code change (Nov 25, issue 127: an old id made every read fail).
BRIDGE_TEST_DDB_ID = (os.getenv("BRIDGE_TEST_DDB_ID") or "172992073").strip()
BRIDGE_TEST_NAME = (os.getenv("BRIDGE_TEST_NAME") or "Vi").strip()
# Claude's key to Found, Fixed, Tried (app/fft/api.py `/api/fft`, scripts/feedback.py): set with scripts/set-secret.sh;
# unset, the API answers nothing
FEEDBACK_KEY = os.getenv("FEEDBACK_KEY", "").strip()
# Prod's address: staging relays its notes there (app/fft/sending.py relay; Brett, Nov 6: one place for Feedback)
PROD_URL = os.getenv("PROD_URL", "https://askdnd.ai").rstrip("/")
# Discuss with Claude (issue 54): where a new Claude Code session opens. The folder this project is in on the Mac that
# runs Claude's sessions (claude://code/new's folder; unset, the app asks), and its GitHub repo (claude.ai/code/new's)
DISCUSS_FOLDER = os.getenv("DISCUSS_FOLDER", "").strip()
DISCUSS_REPO = os.getenv("DISCUSS_REPO", "jettison-v/dndsy").strip()
# The Inbox digest (app/digest.py): Resend's key, the address it's sent from (askdnd.ai's, verified at Resend) and the
# hour of the table's day it goes out (America/Los_Angeles, 0-23). No key: no email (locally, and on staging anyway).
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
EMAIL_FROM = os.getenv("EMAIL_FROM", "askdnd <noreply@askdnd.ai>")
DIGEST_HOUR = int(os.getenv("DIGEST_HOUR", "18"))
# Pushes to a phone (app/fft/push.py; Roadmap item 49): askdnd's own VAPID key pair, made once (scripts/vapid_keys.py)
# and kept as Railway variables. No keys: no pushes (locally, on staging, and until they're set).
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
# Where the table adds the extension: its Chrome Web Store listing (unlisted: only people with this link find it)
BRIDGE_EXTENSION_URL = "https://chromewebstore.google.com/detail/askdnd-bridge/obpgemimnhngpcckodjkcihiahoaefpl"


def sqlalchemy_url(raw: str | None) -> str:
    """Railway gives postgresql://...; SQLAlchemy needs the psycopg (v3) driver named."""
    if not raw:
        return ""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if raw.startswith(prefix):
            return "postgresql+psycopg://" + raw[len(prefix) :]
    return raw


DATABASE_URL = sqlalchemy_url(os.getenv("DATABASE_URL")) or (
    "" if IS_PRODUCTION else "postgresql+psycopg://localhost/askdnd_dev"
)

# File storage (app/files.py): "s3" keeps files in S3 under v2/files/ (the default on beta; it needs the bucket and
# an AWS key that may use v2/files/), anything else is a folder, relative to the repo (private/files locally).
FILE_STORAGE = os.getenv("FILE_STORAGE", "").strip() or ("s3" if IS_PRODUCTION else "private/files")
AWS_S3_BUCKET_NAME = os.getenv("AWS_S3_BUCKET_NAME", "").strip()
AWS_REGION = os.getenv("AWS_REGION", "").strip()


# The table's own clock (Pacific): the server's is UTC, already tomorrow by the table's evening. Every date a person
# sees as "today" comes from table_today(), never date.today().
TABLE_TIME = ZoneInfo("America/Los_Angeles")


def table_today() -> date:
    return datetime.now(TABLE_TIME).date()


def running_version() -> str:
    """The commit askdnd.ai runs (Railway's), for marking what's live (app/fft/rules.py `release_live`); "" anywhere
    else: staging runs another branch, and a local copy runs whatever's checked out."""
    if STAGING:
        return ""
    return (os.getenv("RAILWAY_GIT_COMMIT_SHA") or "").strip()
