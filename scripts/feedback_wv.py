"""feedback.py's every command, in Workshop Vibes, where askdnd's Workshop lives (Roadmap item 14, step 7; item 64:
askdnd keeps no Workshop of its own): a shim to the workshop-vibes plugin's own tool, `wv`, so every command, the hooks
in .claude/settings.json and the scheduled tasks keep working unchanged.

feedback.py asks askdnd where Workshop Vibes is (`GET /api/fft/home`, kept 5 minutes in private/fft/home.json). Each
command runs as `wv …` with WV_PRODUCT=askdnd, WV_URL from askdnd's answer (or the environment), and this computer's
sign-in (`wv login`, every product or askdnd's: Brett, Dec 8; `signed_in`), else Brett's claude key for Workshop Vibes
(WV_KEY, from the environment or .env), with these renames: `--whose brett` and `--to brett` say
owner; `mini --area N` is `run done N`; `lane --area` reads the lane rules with `wv lanes`, picks as before, then runs
`wv lane` (and `wv run wanted` for the Mac Mini's run);
a Product Area's key becomes its plan's number; `sync` says nothing is in play (Workshop Vibes keeps the pages now);
`live` does nothing (askdnd posts each deploy itself); `features` reads the repo's list, as always.

Where the tool is: WV_TOOL (the environment or .env), else `wv` on the PATH, else
~/Code/workshop-vibes/plugin/bin/wv."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME_SECONDS = 300  # (how long askdnd's answer is kept)
OWNER = {"brett": "owner"}


def _dotenv(root: Path, name: str) -> str:
    if os.getenv(name):
        return os.environ[name].strip()
    env = root / ".env"
    for line in env.read_text().splitlines() if env.exists() else []:
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def home(base: str, key: str, out: Path, now: float | None = None, timeout: float = 5, fresh: bool = False) -> dict:
    """Where Workshop Vibes is ({"home", "wv_url", "product"}), asked of askdnd at most every 5 minutes, or at once with
    `fresh`. An askdnd that can't be reached keeps the last answer; with none, WV_URL comes from the environment."""
    now = time.time() if now is None else now
    kept = out / "home.json"
    try:
        old = json.loads(kept.read_text())
    except (OSError, ValueError):
        old = None
    if not fresh and isinstance(old, dict) and old.get("base") == base and now - float(old.get("at", 0)) < HOME_SECONDS:
        return old
    req = urllib.request.Request(base.rstrip("/") + "/api/fft/home", headers={"X-Fft-Key": key, "Accept": "application/json",
                                                                              "User-Agent": "askdnd-feedback-script"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            got = json.loads(r.read())
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):  # (an HTTPError too: a key askdnd doesn't know)
        return old if isinstance(old, dict) else {"home": "wv"}
    got = {"home": got.get("home") or "wv", "wv_url": got.get("wv_url") or "", "product": got.get("product") or "askdnd",
           "base": base, "at": now}
    try:
        out.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps(got))
    except OSError:
        pass
    return got


def running(base: str) -> str:
    """The commit askdnd runs (its /health's version), or ""."""
    try:
        req = urllib.request.Request(base.rstrip("/") + "/health", headers={"User-Agent": "askdnd-feedback-script"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return str(json.loads(r.read()).get("version") or "")[:40]
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        print("askdnd didn't say which commit it runs (/health).", file=sys.stderr)
        return ""


CHATS = "chat-moving.json"  # (in private/fft: Brett's words in chat kept while the Workshop was moving to Workshop Vibes, Dec 3)


def replay_chats(w, out: Path) -> int:
    """Each message kept while the Workshop was moving, said again through `wv chat said` (its number there is new, and
    filed from there): what's left of the move, once. How many."""
    f = out / CHATS
    try:
        kept = json.loads(f.read_text()) if f.exists() else []
    except (OSError, ValueError):
        return 0
    sent, left = 0, []
    for c in kept:
        got = subprocess.run([w.path, "chat", "said"], env=w.env, input=json.dumps({"prompt": c["words"], "session_id": c.get("session", "")}),
                             capture_output=True, text=True, check=False)
        if got.returncode == 0 and got.stdout.strip():  # (`wv chat said` says the number it saved it as; silence: not saved)
            sent += 1
            print(got.stdout.strip() + " (said while askdnd couldn't take it)")
        else:
            left.append(c)
    try:
        f.write_text(json.dumps(left)) if left else f.unlink(missing_ok=True)  # (only what went is let go)
    except OSError:
        pass
    return sent


def tool(root: Path) -> str | None:
    """The plugin's `wv`: WV_TOOL, else on the PATH, else the Workshop Vibes checkout beside this one."""
    named = _dotenv(root, "WV_TOOL")
    if named:
        return named
    found = shutil.which("wv")
    if found:
        return found
    beside = Path.home() / "Code" / "workshop-vibes" / "plugin" / "bin" / "wv"
    return str(beside) if beside.exists() else None


def safe_url(url: str) -> bool:
    """An address the key may go to: https, or plain http to this machine alone."""
    parts = urllib.parse.urlsplit(url or "")
    return bool(parts.hostname) and (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")))


DEFAULT_URL = "https://workshop-vibes.com"  # (wv's own default address, plugin 0.15.1)
RAILWAY_URL = "https://workshop-vibes-production.up.railway.app"  # (its default before 0.15.1)


def signed_in(url: str = "") -> bool:
    """Whether this computer is signed in to Workshop Vibes at `url` (`wv login`) for askdnd: its sign-in, kept by wv in
    ~/.config/workshop-vibes/credentials.json under each address, is for every product or for askdnd. Only the file's
    shape is read here, never the credential, which wv alone uses (Brett, Dec 8: one sign-in per computer, every product,
    in place of the shared key)."""
    try:
        kept = json.loads((Path.home() / ".config" / "workshop-vibes" / "credentials.json").read_text())
    except (OSError, ValueError):
        return False
    servers = kept.get("servers") if isinstance(kept, dict) else None  # (wv's own layout: wv_tool._keep_credentials)
    if not isinstance(servers, dict):
        return False
    address = (url or os.getenv("WV_URL") or "").strip().rstrip("/") or DEFAULT_URL
    entry = servers.get(address)
    if entry is None and address == DEFAULT_URL:
        entry = servers.get(RAILWAY_URL)  # (signed in before plugin 0.15.1, at the host's address: wv carries it over)
    return (isinstance(entry, dict) and str(entry.get("credential") or "").startswith("wvc_")
            and (entry.get("product") or "askdnd") == "askdnd")


def env_for(where: dict, root: Path) -> dict:
    """The tool's settings: Workshop Vibes' address and askdnd's slug as askdnd says (an address only when it's https or
    this machine: askdnd's answer, or the file kept from it, never sends the key anywhere else), and, only on a computer
    not signed in for askdnd (`signed_in`), Brett's claude key from .env (WV_KEY): wv reads a key before the sign-in, so
    one put in here, or left in the environment, would hide the sign-in, and once its key is revoked every command would be
    refused."""
    env = dict(os.environ)
    env["WV_PRODUCT"] = where.get("product") or "askdnd"
    if where.get("wv_url") and not os.getenv("WV_URL"):
        if not safe_url(where["wv_url"]):
            raise SystemExit(f"askdnd says Workshop Vibes is at {where['wv_url']!r}, which isn't https: set WV_URL yourself.")
        env["WV_URL"] = where["wv_url"]
    if signed_in(env.get("WV_URL", "")):
        env.pop("WV_KEY", None)  # (one left in the session's environment too: issue 359)
    elif not env.get("WV_KEY", "").strip():
        got = _dotenv(root, "WV_KEY")
        if got:
            env["WV_KEY"] = got
    return env


PLUGIN = "workshop-vibes@workshop-vibes"


def plugin_hooks_on(root: Path) -> bool:
    """Whether the workshop-vibes plugin's own hooks save Brett's messages and hold the turn in this folder: the plugin is
    enabled here (Claude Code's settings, the folder's own winning over yours: `.claude/settings.local.json`, then
    `.claude/settings.json`, then `~/.claude/settings.json`) and its hooks can act as askdnd (WV_PRODUCT askdnd in the
    session's environment, from the local settings' env, and a key there, WV_KEY, or this computer signed in for askdnd:
    `signed_in`). Read each time, so switching it off brings askdnd's own
    hooks straight back."""
    if os.getenv("WV_PRODUCT", "").strip() != "askdnd" or not (os.getenv("WV_KEY", "").strip() or signed_in()):
        return False
    for f in (root / ".claude" / "settings.local.json", root / ".claude" / "settings.json", Path.home() / ".claude" / "settings.json"):
        try:
            on = json.loads(f.read_text()).get("enabledPlugins", {}).get(PLUGIN)
        except (OSError, ValueError, AttributeError):
            continue
        if on is not None:
            return on is True
    return False


def _listener(listener: str) -> list[str]:
    """A listener named on the command line, only when it's one Workshop Vibes issued (`L-<n>`, `wv listen` lists them).
    Since plugin 0.14.0 each session has its own, used when none is named, and Workshop Vibes sends a plan's messages to
    the session that claimed it: the old per-product names ("main", "area-<id>") answer 404, so they name none."""
    return ["--listener", listener] if re.fullmatch(r"L-[1-9][0-9]{0,8}", listener or "") else []  # (as wv issues them)


def _opt(flag: str, v) -> list[str]:
    return [] if v in (None, "", 0, False) else [flag] if v is True else [flag, str(v)]


def _many(flag: str, vs) -> list[str]:
    return [x for v in vs or [] for x in (flag, str(v))]


def argv(a, area_number) -> list[str] | str:
    """The `wv` command for one parsed feedback.py command, or the words to say instead (nothing to run).
    `area_number(ident)` turns a plan's id or a Product Area's key into its plan's number."""
    c = a.cmd
    if c == "inbox":
        return ["inbox", *_opt("--peek", a.peek), *_listener(a.listener)]
    if c == "wait":
        return ["wait", *_listener(a.listener), "--hours", str(a.hours), "--every", str(a.every)]
    if c in ("next", "notes", "areas", "available"):
        return [c]
    if c == "claim":
        return ["claim", *_opt("--area", a.area), *_opt("--release", a.release), *_listener(a.listener)]
    if c == "pulls":
        return ["pulls", *_opt("--all", a.all)]
    if c == "gaps":
        return ["gaps", *_opt("--hook", a.hook)]
    if c == "note":
        page = []
        if a.page:
            folder = Path("private") / "fft" / "notes" / str(a.id)
            folder.mkdir(parents=True, exist_ok=True)
            page = ["--page", str(folder / "page.html")]
        return ["note", str(a.id), *page, *_opt("--answer", a.answer), *_opt("--ask", a.ask)]
    if c == "issues":
        return ["issues", *_opt("--state", a.state), *_opt("--area", a.area), *_opt("--feature", a.feature)]
    if c == "issue":
        return ["issue", str(a.id), *([a.do] if a.do else []), *a.words, *_opt("--area", a.area), *_opt("--feature", a.feature),
                *_opt("--kind", a.kind), *_opt("--source", a.source), *_opt("--same-as", a.same_as), "--to", OWNER.get(a.to, a.to),
                *_many("--part", a.part), *_many("--part-feature", a.part_feature)]
    if c == "sort":
        return ["sort", str(a.id), *_opt("--title", a.title), *_opt("--feature", a.feature), *_opt("--kind", a.kind),
                *_opt("--tell", a.tell), "--to", OWNER.get(a.to, a.to), *_opt("--pr", a.pr)]
    if c == "checks":
        return ["checks", *_opt("--area", a.area)]
    if c == "check":
        return ["check", str(a.id), *([a.do] if a.do else []), *a.words, *_many("--step", a.step), *_opt("--expect", a.expect),
                *_opt("--path", a.path), *_opt("--why", a.why), *_opt("--before", a.before), *_opt("--now", a.now),
                *_opt("--people", a.people), *_opt("--area", a.area), *_many("--issue", a.issue), *_many("--device", a.device),
                *(["--minutes", str(a.minutes)] if a.minutes != 2 else []), *_opt("--makes", a.makes), *_opt("--tried", a.tried),
                *_opt("--pr", a.pr), *(["--context", f"character={a.as_character}"] if a.as_character else [])]
    if c == "ask":
        return ["ask", a.about, str(a.about_id), a.text, *_many("--choice", a.choice), *_opt("--mine", a.mine), *_opt("--doc", a.doc)]
    if c == "review":
        return ["review", *a.words, *_many("--input", a.input), *_opt("--file", a.file), *_opt("--result", a.json),
                *_opt("--cadence", a.cadence), *_opt("--schedule", a.schedule), *_opt("--session", a.session)]
    if c == "question":
        return ["question", str(a.id), a.do, a.why]
    if c == "questions":
        return ["questions", *_opt("--all", a.all)]
    if c == "area":
        n = str(a.id) if a.do == "new" else str(area_number(a.id))
        return ["area", a.do, n, *a.words, "--owner", a.owner]
    if c == "item":
        if a.next is not None:
            return ["item", str(a.title_or_id), "--next", a.next, *_opt("--whose", OWNER.get(a.whose, a.whose))]
        return ["item", a.title_or_id, "--section", a.section, *_opt("--standing", a.standing)]
    if c == "mini":
        return ["run", "done", str(area_number(a.area)), *a.words]
    if c == "tidy":
        return ["tidy", str(a.run), a.do, a.kind, a.ref, *a.why, *_opt("--into", a.into), *_opt("--section", a.section)]
    if c == "incident":
        return ["incident", str(area_number(a.area)), *(a.words or ["it broke at the table"])]
    if c == "local":
        return ["local", a.title, *_opt("--area", area_number(a.area) if a.area else None), *_many("--changed", a.changed),
                *_opt("--look", a.look), "--path", a.path, *_opt("--pr", a.pr)]
    if c == "job":
        return ["job", a.key, a.result, *a.words]
    if c == "freeze":
        return ["freeze", *_opt("--check", a.check)]
    if c == "deploy":
        return ["deploy", a.commit, *_many("--pr", a.pr), *_opt("--rollback", a.rollback)]
    if c == "roadmap":
        return ["roadmap", *([str(a.id)] if a.id is not None else []), *([a.do] if a.do else []), *a.words, *_opt("--history", a.history),
                *_opt("--what", a.what), *_many("--in", a.inside), *_many("--not", a.not_now), *_many("--question", a.question),
                *_opt("--changed", a.changed), *_opt("--version", a.version), *_opt("--whose", OWNER.get(a.whose, a.whose)),
                *_opt("--undo", a.undo), *_opt("--said", a.words_opt), *(["--section", a.section] if a.id == "new" else []),
                *_opt("--title", a.title), *_opt("--why", a.why), *_opt("--why-from", a.why_from), *_opt("--size", a.size),
                *_opt("--status", a.status), *(["--result", a.result] if a.result is not None else []), *_many("--suggest", a.suggest),
                *_opt("--where", a.where)]
    if c == "ideas":
        return ["ideas", *([str(a.id)] if a.id else []), *([a.do] if a.do else [])]
    if c == "chat":
        return ["chat", *[str(x) for x in (a.do, a.id, a.as_, a.thing) if x]]
    if c == "usage":
        return ["usage", *([a.do] if a.do else []), *_opt("--five", a.five), *_opt("--week", a.week), *_opt("--extra", a.extra),
                *_opt("--extra-limit", a.extra_limit), *_opt("--five-resets", a.five_resets), *_opt("--week-resets", a.week_resets),
                *_opt("--extra-off", a.extra_off), *_listener(a.listener)]
    if c == "page":
        return ["page", a.do, a.path]
    if c == "sync":
        return "Nothing in play: Workshop Vibes keeps the pages and their comments now."
    raise SystemExit(f"feedback.py {c} has no Workshop Vibes command: use wv directly.")


class Wv:
    """Runs the tool: `run` (its output to this terminal, its exit code) and `json` (its --json answer)."""

    def __init__(self, path: str, env: dict):
        self.path, self.env = path, env

    def run(self, args: list[str]) -> int:
        return subprocess.run([self.path, *args], env=self.env, check=False).returncode

    def json(self, args: list[str]) -> dict:
        got = subprocess.run([self.path, *args, "--json"], env=self.env, capture_output=True, text=True, check=False)
        if got.returncode:
            raise SystemExit(got.stderr.strip() or f"wv {' '.join(args)} failed")
        return json.loads(got.stdout or "{}")


def area_numbers(w: Wv):
    """A plan's number from its number or a Product Area's key (read once from `wv areas`)."""
    cache: dict = {}

    def number(ident) -> int:
        ident = str(ident)
        if ident.isdigit():
            return int(ident)
        if "areas" not in cache:
            cache["areas"] = {x.get("key"): x["number"] for it in w.json(["areas"]).get("items", []) for x in it.get("areas", []) if x.get("key")}
        if ident not in cache["areas"]:
            raise SystemExit(f"No plan for “{ident}” yet: it's made when an issue first gets one of its Features.")
        return cache["areas"][ident]

    return number


def wv_rules(w: Wv) -> list[dict]:
    """Workshop Vibes' lane rules in askdnd's shape (its `run` is askdnd's `mini`), for app/fft/lanes.py to pick with."""
    return [r | {"mini": bool(r.get("run"))} for r in w.json(["lanes"]).get("rules", [])]


def set_lane(w: Wv, lanes, number: int, files: list[str], read, to: str = "", why_to: str = "") -> int:
    """The lane a change takes, picked from Workshop Vibes' rules, set on its plan there (up only: Workshop Vibes keeps
    that), and the live run asked for when a rule wants the Mac Mini's: 0, or the exit code of what Workshop Vibes
    refused (and then nothing is said to be owed)."""
    kept = wv_rules(w)
    picked, why = lanes.pick(files, read=read, rules=kept)
    if to and lanes.higher(to, picked):
        picked, why = to, why_to or f"Claude moved it up from {picked}: {why}"
    print(f"{picked}: {why}")
    if picked in lanes.RAISES and (code := w.run(["lane", str(number), picked, why])):
        print(f"  Workshop Vibes didn't set the lane on plan {number} (wv lane exited {code}).", file=sys.stderr)
        return code
    found = lanes.hits(files, read, kept)
    if lanes.mini(found):
        what = "; ".join(f"{r['name']}: {', '.join(got[:3])}" for r, got in found if r.get("mini"))
        if code := w.run(["run", "wanted", str(number), what]):
            print(f"  Workshop Vibes didn't take the live run on plan {number} (wv run wanted exited {code}).", file=sys.stderr)
            return code
        print(f"  The live run is owed before it merges ({what}): run Part 1 of docs/live-test-plan.md, then feedback.py mini --area {number} \"what it showed\"")
    return 0


def run(a, where: dict, root: Path, branch_files, pr_files) -> int:
    """One feedback.py command, through `wv`: its exit code. `branch_files(a)` and `pr_files(pr)` are feedback.py's
    (files, read) of this branch's change and of a pull request's."""
    hook = (a.cmd == "chat" and a.do == "said") or (a.cmd == "gaps" and a.hook)
    if hook and plugin_hooks_on(root):
        return 0  # (the Workshop Vibes plugin's own hooks save the message and hold the turn here: never twice)
    path = tool(root)
    if path is None:
        if hook:
            return 0  # (a hook never stops Brett's message or the turn)
        raise SystemExit("askdnd's Workshop is in Workshop Vibes, and its wv tool isn't here: set WV_TOOL in .env (the plugin's bin/wv).")
    try:
        w = Wv(path, env_for(where, root))
    except SystemExit:
        if hook:
            return 0
        raise
    if not hook:  # (never before a hook's own answer: the end-of-turn hook's is JSON)
        replay_chats(w, root / "private" / "fft")
    if a.cmd == "lane":
        from app.fft import lanes

        files, read = branch_files(a)
        if a.area:
            return set_lane(w, lanes, area_numbers(w)(a.area), files, read, a.to or "", a.why)
        picked, why = lanes.pick(files, read=read, rules=wv_rules(w))
        print(f"{picked}: {why}")
        return 0
    if a.cmd == "live":  # (the deploy again, by hand: askdnd's running commit, with Claude's own key)
        commit = running(a.base)
        return w.run(["deploy", commit]) if commit else 1
    got = argv(a, area_numbers(w))
    if isinstance(got, str):
        print(got)
        return 0
    code = w.run(got)
    pr = (a.words[0] if a.cmd == "issue" and a.do == "pr" and a.words else a.pr if a.cmd == "sort" else "")
    if code == 0 and pr:  # (a fix never goes without its lane: attaching its pull request picks one, Brett, Nov 19)
        from app.fft import lanes

        number = w.json(["issue", str(a.id)]).get("area")
        files, read = pr_files(pr)
        if not number:
            print(f"  Lane: issue {a.id} isn't in a plan yet (give it its Feature), so its lane waits: feedback.py lane --area <plan> once it is.")
        elif not files:
            print(f"  Lane: couldn't read the pull request's files; set it with feedback.py lane --area {number}")
        else:
            code = set_lane(w, lanes, int(number), files, read)
    return 0 if hook else code
