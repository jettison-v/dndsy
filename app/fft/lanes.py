"""Which lane a plan takes, from the files its change touches (the work flow's slice 3; Brett's picks, Nov 19).

Careful where a mistake hurts people or can't be undone, Look where a person sees it, Ship otherwise. The rules are
kept in askdnd (issue 199, Brett's pick A, Nov 29: "The rules should ideally be stored in askdnd"), edited by an admin
on Development › How we work, every change an event in History; app/data/lanes.json is only what a new copy starts
with, so another product brings its own. A rule only ever picks; a person or Claude may move a plan up
(rules.set_lane), and only an admin down, with a warning saying what the move skips (his pick 2A).

A rule may also ask for Claude's run on the Mac Mini's test seats before its change merges (`mini`, his pick 3A: the
extension can't be tried on his Mac or on staging, so the bridge and the extension are Look plus that run)."""

import json
import re
from fnmatch import fnmatch
from pathlib import Path

DEFAULTS = Path(__file__).resolve().parent.parent / "data" / "lanes.json"
KEY = "fft_lane_rules"  # (a ToolSetting: {"rules": [...]}; none yet means the defaults)
ORDER = ("ship", "look", "careful")
RAISES = ("look", "careful")  # (a rule raises a plan; Ship is what no rule touches)
KINDS = ("files", "migration")
MOST = 40  # (rules, and patterns in one rule: a short list a person reads)


class RuleError(ValueError):
    def __init__(self, words: str):
        super().__init__(words)
        self.words = words


def defaults() -> list[dict]:
    return json.loads(DEFAULTS.read_text())["rules"]


def stored(db) -> list[dict]:
    """The rules as askdnd keeps them: the defaults until an admin first changes one."""
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, KEY)
    try:
        got = json.loads(row.value)["rules"] if row is not None and row.value else None
    except (ValueError, KeyError, TypeError):
        got = None
    return got if isinstance(got, list) else defaults()


def clean(rule: dict) -> dict:
    """One rule as it's kept, or RuleError saying what's wrong (a form's words, never a 500)."""
    name = " ".join(str(rule.get("name", "")).split())[:80]
    if not name:
        raise RuleError("Give the rule a name.")
    kind = rule.get("kind", "files")
    if kind not in KINDS:
        raise RuleError("Files, or a database change.")
    lane = rule.get("lane", "")
    if lane not in RAISES:
        raise RuleError("A rule raises a plan to Look or Careful.")
    raw = rule.get("match", [])
    match = [str(m).strip()[:120] for m in (raw.splitlines() if isinstance(raw, str) else raw)]
    match = [m for m in match if m]
    if not match:
        raise RuleError("Say which files (one a line) or, for a database change, which words.")
    if len(match) > MOST:
        raise RuleError(f"At most {MOST} lines.")
    key = re.sub(r"[^a-z0-9]+", "-", str(rule.get("key") or name).lower()).strip("-")[:40] or "rule"
    return {"key": key, "name": name, "kind": kind, "lane": lane, "mini": bool(rule.get("mini")), "on": bool(rule.get("on", True)),
            "match": match}


def save(db, actor: str, rule: dict, key: str = "", why: str = "") -> dict:
    """Add a rule (no key) or change the one with `key`; kept, with an event saying what changed and who."""
    from app.fft import rules as fft

    now = stored(db)
    new = clean({**rule, "key": key or rule.get("key") or rule.get("name")})
    if key:
        old = next((r for r in now if r["key"] == key), None)
        if old is None:
            raise RuleError("That rule isn't there any more.")
        new["key"] = key
        now = [new if r["key"] == key else r for r in now]
    else:
        if len(now) >= MOST:
            raise RuleError(f"At most {MOST} rules.")
        taken = {r["key"] for r in now} | _keys_with_history(db) | {"new"}  # ("new" is Add a rule's window; a removed
        base, n = new["key"], 2                                             # rule's key keeps its own history)
        while new["key"] in taken:
            new["key"], n = f"{base}-{n}", n + 1
        old = None
        now = [*now, new]
    if old == new:
        return new
    _keep(db, now)
    fft._event(db, actor, "lane_rule", "tool", 0, key=new["key"], name=new["name"], did="changed" if old else "added",
               was=_said(old) if old else "", now=_said(new), why=why.strip()[:300])
    return new


def _keys_with_history(db) -> set[str]:
    from sqlalchemy import select

    from app.fft.models import FftEvent

    return {k for k in db.scalars(select(FftEvent.data["key"].astext).where(FftEvent.kind == "lane_rule")) if k}


def remove(db, actor: str, key: str, why: str = "") -> None:
    from app.fft import rules as fft

    now = stored(db)
    old = next((r for r in now if r["key"] == key), None)
    if old is None:
        raise RuleError("That rule isn't there any more.")
    _keep(db, [r for r in now if r["key"] != key])
    fft._event(db, actor, "lane_rule", "tool", 0, key=key, name=old["name"], did="removed", was=_said(old), now="", why=why.strip()[:300])


def _keep(db, rules_now: list[dict]) -> None:
    from app.fft.host import ToolSetting

    row = db.get(ToolSetting, KEY) or ToolSetting(key=KEY)
    row.value = json.dumps({"rules": rules_now})
    db.merge(row)


def _said(r: dict) -> str:
    """A rule in a line, for History: its lane, whether it's on, and what it matches."""
    lane = {"look": "Look", "careful": "Careful"}[r["lane"]] + (" + Mac Mini run" if r.get("mini") else "")
    return f"{lane}{'' if r.get('on', True) else ' (off)'} · " + ", ".join(m.strip() for m in r["match"][:6]) + ("…" if len(r["match"]) > 6 else "")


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
    """(lane, why) for a change touching `files`, by the rules (askdnd's, from `stored`; the defaults when none are
    given). The highest lane any rule raises it to wins, and the why names that rule."""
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
