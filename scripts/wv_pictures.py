"""askdnd's note pictures for Workshop Vibes' copy (Roadmap item 14, step 7; run on the day of the move, after the load).

Every picture on a note or a line (fft_pictures), read from askdnd's own file storage (app/files.py: S3 under v2/files/
on askdnd.ai; nothing is written there or anywhere else in S3), in the one form a forwarded note carries its pictures
(app/fft/wv.py `picture`: {"kind", "full", "safe"} as data: URLs), with the note or line it belongs to:

    railway ssh -s askdnd-v2 -- python scripts/wv_pictures.py --out - > private/wv-pictures.json.gz

The file is gzipped JSON: {"format": "askdnd-pictures", "version": 1, "pictures": [{"askdnd_picture", "askdnd_note",
"askdnd_line", "kind", "full", "safe"}]}. A note's number in Workshop Vibes is its askdnd id (a forwarded one's is in
its context); `wv.moves.askdnd` attaches each by it. It prints how many it read, and each picture storage no longer has.
Written against the plan before Workshop Vibes' docs/move-askdnd.md named the form: `entry` is the one place it's shaped."""

import argparse
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FORMAT = "askdnd-pictures"


def entry(db, pic) -> dict | None:
    """One picture as the copy takes it, or None when storage no longer has it."""
    from app.fft import wv
    from app.fft.models import FftLine, FftNote

    got = wv.picture(pic)
    if got is None:
        return None
    note_id = pic.note_id or (db.get(FftLine, pic.line_id).note_id if pic.line_id and db.get(FftLine, pic.line_id) else None)
    note = db.get(FftNote, note_id) if note_id else None
    return {"askdnd_picture": pic.id, "askdnd_note": note_id, "askdnd_line": pic.line_id,
            "note_number": wv.number_of(note) if note is not None else None, **got}


def export(db) -> tuple[dict, list[int]]:
    """(the file's contents, the pictures storage no longer has)."""
    from sqlalchemy import select

    from app.fft.models import FftPicture

    out, missing = [], []
    for pic in db.scalars(select(FftPicture).order_by(FftPicture.id)):
        got = entry(db, pic)
        if got is None:
            missing.append(pic.id)
        else:
            out.append(got)
    return {"format": FORMAT, "version": 1, "pictures": out}, missing


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="askdnd's note pictures, for Workshop Vibes' copy.")
    p.add_argument("--out", required=True, help="a file to write (gzipped JSON), or - for standard output")
    a = p.parse_args(argv)
    from app.db import SessionLocal

    with SessionLocal() as db:
        data, missing = export(db)
    raw = gzip.compress(json.dumps(data).encode())
    if a.out == "-":
        sys.stdout.buffer.write(raw)
    else:
        Path(a.out).write_bytes(raw)
    print(f"{len(data['pictures'])} pictures" + (f"; storage no longer has {len(missing)}: {', '.join(map(str, missing))}" if missing else ""),
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
