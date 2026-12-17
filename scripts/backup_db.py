"""Back up the whole askdnd database to S3 (v2/backups/), keeping 30 days.

Runs nightly on Railway (the "backup" service, see docs/SETUP_LOG.md). Needs:
DATABASE_URL, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_S3_BUCKET_NAME,
AWS_REGION (optional), SENTRY_DSN (optional: failures are reported, app/errors.py).

Files (pictures, later maps and handouts) aren't in the database, so they aren't in the backup; its stored_files
table lists them. After the backup is saved, files.sweep() checks every listed file is in S3 (v2/files/; a missing
one fails the run, so the Manage overview shows it) and deletes files nothing has used for longer than backups are
kept, so every kept backup can still be restored with all its files (docs/DECISIONS.md, 2026-10-24).

With --out it writes a local file instead of uploading, and leaves files alone:

    uv run python scripts/backup_db.py --out private/backups/test.json.gz
"""

import os
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import backup, files


def engine_url() -> str:
    from app import config

    return config.DATABASE_URL  # DATABASE_URL on Railway; the local database otherwise


def record(engine, started, status: str, detail: str) -> None:
    """Note the run in the database, for the Manage overview (it says when backups last worked)."""
    from app.models import JobRun

    try:
        with engine.begin() as conn:
            conn.execute(JobRun.__table__.insert().values(name="backup", status=status, detail=detail[:2000], started_at=started))
    except Exception as e:
        print(f"Couldn't record the run: {e}")


def main() -> None:
    from app import errors

    errors.setup("backup")  # a failed night reaches Sentry and Brett, not just the Manage overview
    engine = create_engine(engine_url())
    started = datetime.now(UTC)
    try:
        detail = run(engine)
    except Exception as e:
        record(engine, started, "error", f"{type(e).__name__}: {e}")
        raise
    if "--out" not in sys.argv:
        record(engine, started, "ok", detail)


KEPT_SAID = {"workshop-tables": "the Workshop tables", "note-path-tables": "the note path's old tables"}  # (for the run's line)


def keep_tables(engine, s3, bucket: str, keys: list[str], today) -> str:
    """Once for each kind (app/backup.py `KEPT`), while the tables Roadmap item 64 drops are still there: a copy of them
    kept 90 days beside the nightly backups (v2/backups/keep/, app/backup.py `kept_copy`); and a kept copy past its 90
    days goes. Its words for the run's line ("" when nothing happened)."""
    said = ""
    for kind in backup.KEPT:
        if any(k.startswith(f"{backup.KEEP_PREFIX}{kind}-") for k in keys):
            continue
        with engine.connect() as conn:
            copy = backup.kept_copy(conn, kind)
        if copy is not None:
            key = backup.keep_key(today, kind)
            s3.put_object(Bucket=bucket, Key=key, Body=backup.to_bytes(copy), ContentType="application/gzip", ServerSideEncryption="AES256")
            print(f"Kept {KEPT_SAID[kind]} at s3://{bucket}/{key}")
            said += f" · {KEPT_SAID[kind]} kept ({sum(len(v) for v in copy['tables'].values()):,} rows)"
    for old in backup.old_kept(keys, today):
        s3.delete_object(Bucket=bucket, Key=old)
        print(f"Removed the kept copy {old}")
    return said


def run(engine) -> str:
    with engine.connect() as conn:
        data = backup.dump(conn)
    raw = backup.to_bytes(data)
    rows = sum(len(v) for v in data["tables"].values())
    if "--out" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--out") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        print(f"Wrote {out} ({len(raw):,} bytes, {rows:,} rows)")
        return str(out)
    import boto3

    bucket = os.environ["AWS_S3_BUCKET_NAME"]
    s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION") or None)
    today = datetime.now(UTC).date()
    key = backup.key_for(today)
    assert key.startswith(backup.PREFIX)
    s3.put_object(Bucket=bucket, Key=key, Body=raw, ContentType="application/gzip", ServerSideEncryption="AES256")
    print(f"Uploaded s3://{bucket}/{key} ({len(raw):,} bytes, {rows:,} rows)")
    listed = s3.list_objects_v2(Bucket=bucket, Prefix=backup.PREFIX).get("Contents") or []
    for old in backup.old_keys([o["Key"] for o in listed], today):
        s3.delete_object(Bucket=bucket, Key=old)
        print(f"Removed old backup {old}")
    detail = f"{key} · {len(raw) / 1e6:.1f} MB · {rows:,} rows"
    try:  # (the night's backup is saved already: a copy that fails is said, and tried again the next night)
        detail += keep_tables(engine, s3, bucket, [o["Key"] for o in listed], today)
    except Exception as e:
        from app import errors

        if errors.on():
            import sentry_sdk

            sentry_sdk.capture_exception(e)
        print(f"Couldn't keep the tables that leave askdnd this time: {e}")
        detail += " · the tables that leave askdnd not kept (tried again tomorrow)"
    with Session(engine) as db:
        swept = files.sweep(db, files.S3(bucket, os.environ.get("AWS_REGION")))
    detail += f" · {swept['files']:,} files" + "".join(f", {n} {what}" for what, n in (("deleted unused", swept["deleted"]),
                                                                                   ("leftovers deleted", swept["leftovers"])) if n)
    print(detail)
    if swept["missing"]:
        raise RuntimeError(f"Backup saved ({key}), but {len(swept['missing'])} files listed in the database aren't in "
                           f"storage: {', '.join(swept['missing'][:5])}")
    return detail


if __name__ == "__main__":
    main()
