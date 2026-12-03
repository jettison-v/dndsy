"""Which lane a plan takes, from the files its change touches (the work flow's slice 3; Brett's picks, Nov 19): pure
functions scripts/feedback_wv.py picks with, given Workshop Vibes' lane rules (`wv lanes`, where an admin edits them);
app/data/lanes.json is what a new copy starts with, and these functions' own default.

Careful where a mistake hurts people or can't be undone, Look where a person sees it, Ship otherwise. A rule only ever
picks; a person or Claude may move a plan up, and only an admin down (his pick 2A). A rule may also ask for Claude's run
on the Mac Mini's test seats before its change merges (`mini`, his pick 3A: the extension can't be tried on his Mac or
on staging, so the bridge and the extension are Look plus that run)."""

import json
import re
from fnmatch import fnmatch
from pathlib import Path

DEFAULTS = Path(__file__).resolve().parent.parent / "data" / "lanes.json"
ORDER = ("ship", "look", "careful")
RAISES = ("look", "careful")  # (a rule raises a plan; Ship is what no rule touches)


def defaults() -> list[dict]:
    return json.loads(DEFAULTS.read_text())["rules"]


def _few(xs: list[str]) -> str:
    return ", ".join(xs[:3]) + ("…" if len(xs) > 3 else "")


def hits(files: list[str], read=None, rules: list[dict] | None = None) -> list[tuple[dict, list[str]]]:
    """Each rule that's on and what it matched in `files`: (rule, what). `read(path)` gives a migration's text, to tell
    one that only adds from one that alters or removes data."""
    out = []
    for r in rules if rules is not None else defaults():
        if not r.get("on", True):
            continue
        if r["kind"] == "files":
            got = [f for f in files if any(fnmatch(f, g) for g in r["match"])]
        elif read is None:
            got = []
        else:
            got = []
            for f in files:
                if f.startswith("migrations/versions/") and f.endswith(".py"):
                    text = _upgrade(read(f) or "")
                    said = [m for m in r["match"] if _says(text, m)]
                    if said:
                        got.append(f"{f.rsplit('/', 1)[-1]} ({said[0].strip()})")
        if got:
            out.append((r, got))
    return out


def pick(files: list[str], read=None, rules: list[dict] | None = None) -> tuple[str, str]:
    """(lane, why) for a change touching `files`, by the rules (Workshop Vibes'; the defaults when none are given). The highest lane any rule raises it to wins, and the why names that rule."""
    found = hits(files, read, rules)
    if not found:
        return "ship", "Nothing a person sees: " + (_few(files) if files else "no files")
    top = max(found, key=lambda x: ORDER.index(x[0]["lane"]))
    r, got = top
    return r["lane"], f"{r['name']}: {_few(got)}" + (" (and Claude's Mac Mini run before it merges)" if mini(found) else "")


def mini(found: list[tuple[dict, list[str]]]) -> list[str]:
    """The rules among `found` that ask for Claude's Mac Mini run before the change merges."""
    return [r["name"] for r, _ in found if r.get("mini")]


def higher(a: str, b: str) -> bool:
    """Is lane a above lane b?"""
    return ORDER.index(a) > ORDER.index(b)


def _says(text: str, words: str) -> bool:
    """Do these words stand in the text as words (UPDATE, not inside UPDATED_AT; op.drop_column, not op.drop_columns)?"""
    w = words.strip()
    return bool(w) and re.search(r"(?<![A-Za-z0-9_])" + re.escape(w) + r"(?![A-Za-z0-9_])", text) is not None


def _upgrade(text: str) -> str:
    """A migration's upgrade() alone (its downgrade() drops what it added, which is fine)."""
    start = text.find("def upgrade(")
    end = text.find("def downgrade(", start)
    return text[start:end] if start >= 0 else text
