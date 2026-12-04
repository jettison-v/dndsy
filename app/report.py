"""How askdnd stands, read-only, for Claude on askdnd.ai (Brett, Dec 3: one narrow way to look at the live database,
never a general one): `railway ssh --service askdnd-v2 -- python -m app.report`, the one command his settings allow.

It prints counts and times only, never what anyone wrote, a name or an email: the notes held for Workshop Vibes and
those it refused, the sender's lines likewise, the replies' cursor, the background jobs of the last day by queue and
state (a failed one with its error's kind alone), the worker's last beat and the last backups. Everything is read in a
transaction the database itself holds read-only (`SET TRANSACTION READ ONLY`), so not even a mistake here can change
anything; it takes no arguments, so the allowed command can't be bent into another."""

import re
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import config


def _ago(when) -> str:
    if when is None:
        return "never"
    secs = int((datetime.now(UTC) - when).total_seconds())
    return f"{secs // 60} min ago" if secs < 7200 else f"{secs // 3600} h ago" if secs < 172800 else f"{secs // 86400} days ago"


def _error_kind(err: str | None) -> str:
    """A failed job's error as its kind alone ("TimeoutError"): its words may carry an email, a name or an address
    (the code review of #624), and Sentry holds the rest, scrubbed."""
    head = (err or "").strip().split(":", 1)[0].strip()
    return head if re.fullmatch(r"[A-Za-z_][\w.]{0,80}", head) else "an error (its kind not said)" if err else "(no error kept)"


def lines(db: Session) -> list[str]:
    """The report, a line each (read only: the caller's transaction is read-only)."""
    from app.fft import wv
    from app.fft.models import FftLine, FftNote
    from app.models import Job, JobRun, ToolSetting

    out = [f"askdnd {config.running_version()[:12] or '(not deployed)'} · {datetime.now(UTC):%Y-%m-%d %H:%M} UTC"]
    out.append("Workshop Vibes: " + ("talks to it" if wv.enabled() else "doesn't talk to it here")
               + "".join(f"; {p}" for p in wv.problems()))
    held = list(db.scalars(select(FftNote.created_at).where(FftNote.id.in_(wv.outbox(db))).order_by(FftNote.created_at)))
    out.append(f"  notes held to send: {len(held)}" + (f" (oldest {_ago(held[0])})" if held else ""))
    out.append(f"  notes refused: {db.scalar(select(func.count()).select_from(FftNote).where(FftNote.context.has_key(wv.REFUSED))) or 0}")
    lines_held = db.scalar(select(func.count()).select_from(FftLine).where(FftLine.context.has_key(wv.HELD), ~FftLine.context.has_key(wv.SENT),
                                                                          ~FftLine.context.has_key(wv.REFUSED))) or 0
    out.append(f"  sender's lines held: {lines_held}; refused: "
               f"{db.scalar(select(func.count()).select_from(FftLine).where(FftLine.context.has_key(wv.REFUSED))) or 0}")
    cursor = db.get(ToolSetting, wv.SINCE)
    last_replies = db.scalar(select(func.max(Job.finished_at)).where(Job.kind == wv.REPLIES, Job.state == "done"))
    out.append(f"  replies: last asked {_ago(last_replies)}; cursor {'set' if cursor is not None and cursor.value else 'none'}")
    since = datetime.now(UTC) - timedelta(days=1)
    out.append("Jobs, the last day (queue · kind · state: how many):")
    rows = db.execute(select(Job.queue, Job.kind, Job.state, func.count()).where(Job.created_at >= since)
                      .group_by(Job.queue, Job.kind, Job.state).order_by(Job.queue, Job.kind, Job.state)).all()
    out += [f"  {q} · {k} · {s}: {n}" for q, k, s, n in rows] or ["  none"]
    for kind, err, when in db.execute(select(Job.kind, Job.error, Job.finished_at).where(Job.created_at >= since, Job.state == "failed")
                                      .order_by(Job.finished_at.desc()).limit(5)).all():
        out.append(f"  failed {kind} {_ago(when)}: {_error_kind(err)}")
    from app.worker import worker_seen

    seen = worker_seen(db) or {}
    beat = datetime.fromisoformat(seen["at"]) if seen.get("at") else None
    out.append(f"Worker: last beat {_ago(beat)}" + (f", version {str(seen.get('version'))[:12]}" if seen.get("version") else "")
               + (f", waiting for {seen['waiting']}" if seen.get("waiting") else ""))
    for run in db.scalars(select(JobRun).where(JobRun.name == "backup").order_by(JobRun.id.desc()).limit(3)):
        from app.admin import backup_row

        row = backup_row(run)
        out.append(f"Backup {run.status} {_ago(run.finished_at)}: {row['size'] or '?'}, {row['rows'] or '?'} rows, {row['files'] or '?'} files"
                   + (" · the Workshop tables kept" if "Workshop tables kept" in (run.detail or "") else "")
                   + (" · the Workshop tables not kept" if "not kept" in (run.detail or "") else ""))
    return out


def main() -> int:
    if len(sys.argv) > 1:
        print("It takes no arguments: python -m app.report", file=sys.stderr)
        return 2
    from app.db import SessionLocal

    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION READ ONLY"))  # (the database refuses any write from here on)
        try:
            print("\n".join(lines(db)))
        finally:
            db.rollback()
    return 0


if __name__ == "__main__":
    sys.exit(main())
