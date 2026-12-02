"""askdnd's note pictures for Workshop Vibes' copy (Roadmap item 14, step 7; Workshop Vibes' docs/move-askdnd.md ›
The pictures file). askdnd's pictures are in its file storage, not its backup: this reads every key the backup's
`fft_pictures` names (`key` and `safe_key`) from askdnd's own file storage (app/files.py: S3 under v2/files/ on
askdnd.ai; nothing is written to S3) and writes the file `wv.moves.askdnd load --pictures` takes:

    railway run --service askdnd-v2 -- uv run python scripts/wv_pictures.py \
        --backup private/backups/<the backup>.json.gz --out private/backups/askdnd-pictures-<when>.json.gz

    {"format": "askdnd-pictures/1", "backup_made_at": "<the backup's own made_at, exactly>",
     "files": {"<key>": {"type": "image/png", "data": "<base64>"}}}

gzipped. It prints how many files it wrote, and each key storage no longer has (the copy skips and counts those).
`files_of` is the one place the file is shaped."""

import argparse
import base64
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FORMAT = "askdnd-pictures/1"


def keys_of(backup: dict) -> list[str]:
    """Every file the backup's note pictures name, full and safe copies, in the backup's order, each once."""
    out: dict[str, None] = {}
    for row in (backup.get("tables") or {}).get("fft_pictures") or []:
        for k in (row.get("key"), row.get("safe_key")):
            if isinstance(k, str) and k:
                out[k] = None
    return list(out)


def files_of(backup: dict, read) -> tuple[dict, list[str]]:
    """(the pictures file, the keys storage no longer has); `read(key)` gives a file's bytes or None."""
    from app.fft import wv

    files, missing = {}, []
    for key in keys_of(backup):
        data = read(key)
        kind = wv.TYPES.get("." + key.rsplit(".", 1)[-1].lower())
        if data is None or kind is None:
            missing.append(key)
            continue
        files[key] = {"type": kind, "data": base64.b64encode(data).decode()}
    return {"format": FORMAT, "backup_made_at": backup.get("made_at"), "files": files}, missing


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="askdnd's note pictures, for Workshop Vibes' copy (--pictures).")
    p.add_argument("--backup", required=True, type=Path, help="the askdnd backup the copy loads (.json.gz)")
    p.add_argument("--out", required=True, type=Path, help="the pictures file to write (.json.gz)")
    a = p.parse_args(argv)
    from app import backup, files

    data, missing = files_of(backup.from_bytes(a.backup.read_bytes()), files.read)
    a.out.write_bytes(gzip.compress(json.dumps(data).encode()))
    print(f"{len(data['files'])} files written to {a.out}" + (f"; storage no longer has {len(missing)}: {', '.join(missing)}" if missing else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
