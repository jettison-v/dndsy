"""Empty what a kept copy never holds (app/backup.py NEVER_KEPT, issue 326) in the copies already in S3 (v2/backups/keep/):
each read, scrubbed and written back under its own name, only when something was emptied. Run it with the backup
service's key, which Railway lends to this one command:
    railway run --service askdnd-backup --environment production -- uv run python scripts/scrub_kept_copy.py
Prints each copy and how many values it emptied; never touches anything outside v2/backups/keep/."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import backup


def main() -> None:
    import boto3

    s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION") or None)
    bucket = os.environ["AWS_S3_BUCKET_NAME"]
    keys = [o["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=backup.KEEP_PREFIX)
            for o in page.get("Contents", [])]
    for key in keys:
        if not key.startswith(backup.KEEP_PREFIX) or not key.endswith(".json.gz"):
            continue
        data = backup.from_bytes(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
        n = backup.scrub(data)
        if n:
            s3.put_object(Bucket=bucket, Key=key, Body=backup.to_bytes(data), ContentType="application/gzip", ServerSideEncryption="AES256")
        print(f"{key}: {n} emptied")


if __name__ == "__main__":
    main()
