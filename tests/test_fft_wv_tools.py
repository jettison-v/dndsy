"""Claude's side, with askdnd's Workshop in Workshop Vibes (Roadmap item 14, step 7; item 64): scripts/feedback.py is a
shim to the plugin's `wv` (scripts/feedback_wv.py). No internet: askdnd's answer and the tool are stand-ins."""

import argparse
import io
import json
import sys
from pathlib import Path

import pytest

from scripts import feedback_wv as shim
from tests.table_setup import plain_id


@pytest.fixture(autouse=True)
def _a_home_of_its_own(monkeypatch, tmp_path):
    """No test reads this computer's own Workshop Vibes sign-in (~/.config/workshop-vibes): each has a made-up home."""
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path / "home")

# ------------------------------------------------------------------ where the Workshop lives, kept 5 minutes


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_home_is_asked_once_in_five_minutes_and_kept_when_askdnd_is_away(monkeypatch, tmp_path):
    asked = []

    def answer(req, timeout=0):
        asked.append(req.full_url)
        return Answer(json.dumps({"home": "wv", "wv_url": "https://wv.test", "product": "askdnd"}).encode())

    monkeypatch.setattr(shim.urllib.request, "urlopen", answer)
    got = shim.home("http://askdnd.test", "k" * 40, tmp_path, now=1000)
    assert got["home"] == "wv" and got["wv_url"] == "https://wv.test" and asked == ["http://askdnd.test/api/fft/home"]
    assert shim.home("http://askdnd.test", "k" * 40, tmp_path, now=1200)["home"] == "wv" and len(asked) == 1  # (kept)

    def away(req, timeout=0):
        raise shim.urllib.error.URLError("down")

    monkeypatch.setattr(shim.urllib.request, "urlopen", away)
    assert shim.home("http://askdnd.test", "k" * 40, tmp_path, now=2000)["home"] == "wv"  # (askdnd away: the last answer)
    assert shim.home("http://other.test", "k" * 40, tmp_path / "x", now=2000) == {"home": "wv"}  # (nothing kept: WV_URL from the environment)


# ------------------------------------------------------------------ the commands, renamed


def _parser():
    """feedback.py's own parser, taken from its main() by stopping it right where it parses."""
    import unittest.mock as m

    from scripts import feedback as fb

    got = {}

    def keep(self, args=None, namespace=None):
        got["p"] = self
        raise SystemExit(0)

    with m.patch.object(argparse.ArgumentParser, "parse_args", keep), pytest.raises(SystemExit):
        fb.main()
    return got["p"]


def _parse(*argv):
    a = _parser().parse_args(list(argv))
    if a.cmd == "item":  # (as main() does)
        a.next = a.step if a.next == "next" else None
    return a


def wv_args(*argv, areas=None):
    a = _parse(*argv)
    return shim.argv(a, lambda ident: int(ident) if str(ident).isdigit() else (areas or {})[ident])


@pytest.mark.parametrize(("given", "want"), [
    (["inbox"], ["inbox"]),
    (["claim"], ["claim"]),
    (["inbox", "--peek", "--listener", "area-12"], ["inbox", "--peek"]),
    (["inbox", "--listener", "L-3"], ["inbox", "--listener", "L-3"]),
    (["inbox", "--listener", "L-0"], ["inbox"]),
    (["claim", "--area", "4", "--listener", "main"], ["claim", "--area", "4"]),
    (["wait", "--listener", "main"], ["wait", "--hours", "8", "--every", "30"]),
    (["issue", "7", "tell", "Fixed: it fits", "--to", "brett"], ["issue", "7", "tell", "Fixed: it fits", "--to", "owner"]),
    (["issue", "new", "Rest wraps", "--feature", "resources"], ["issue", "new", "Rest wraps", "--feature", "resources", "--to", "senders"]),
    (["sort", "5", "--title", "Short", "--feature", "hp", "--tell", "Go: …"], ["sort", "5", "--title", "Short", "--feature", "hp", "--tell", "Go: …", "--to", "senders"]),
    (["item", "2", "next", "Pick a design", "--whose", "brett"], ["item", "2", "--next", "Pick a design", "--whose", "owner"]),
    (["roadmap", "14", "step", "Try it", "--whose", "brett"], ["roadmap", "14", "step", "Try it", "--whose", "owner"]),
    (["roadmap", "new", "Idea", "--words", "his words"], ["roadmap", "new", "Idea", "--said", "his words", "--section", "next"]),
    (["roadmap", "14", "add", "his words"], ["roadmap", "14", "add", "his words"]),
    (["mini", "--area", "battle", "Seat 2 rolled"], ["run", "done", "3", "Seat 2 rolled"]),
    (["incident", "battle", "It broke"], ["incident", "3", "It broke"]),
    (["check", "4", "preflight", "pass"], ["check", "4", "preflight", "pass"]),
    (["check", "new", "Fits", "--step", "Open it.", "--expect", "One line.", "--as-character", "9", "--tried"],
     ["check", "new", "Fits", "--step", "Open it.", "--expect", "One line.", "--tried", "--context", "character=9"]),
    (["review", "7", "done", "--json", "{}"], ["review", "7", "done", "--result", "{}"]),
    (["chat", "file", "12", "item", "14"], ["chat", "file", "12", "item", "14"]),
    (["chat", "said"], ["chat", "said"]),
    (["gaps", "--hook"], ["gaps", "--hook"]),
    (["freeze", "--check"], ["freeze", "--check"]),
    (["page", "send", "docs/mockups/x/index.html"], ["page", "send", "docs/mockups/x/index.html"]),
    (["usage", "report", "--five", "20", "--week", "40"], ["usage", "report", "--five", "20", "--week", "40"]),
    (["usage", "report", "--five", "20", "--extra-off"], ["usage", "report", "--five", "20", "--extra-off"]),
])
def test_each_command_runs_as_its_wv_command(given, want):
    assert wv_args(*given, areas={"battle": 3}) == want


def test_sync_says_there_is_nothing_in_play():
    assert "Nothing in play" in wv_args("sync", "list")


def test_a_hook_never_fails_without_the_tool(monkeypatch, tmp_path):
    monkeypatch.setattr(shim, "tool", lambda root: None)
    assert shim.run(_parse("chat", "said"), {"home": "wv"}, tmp_path, None, None) == 0
    with pytest.raises(SystemExit):
        shim.run(_parse("inbox"), {"home": "wv"}, tmp_path, None, None)


def _signed_in(home, product=None, url="https://workshop-vibes.com", credential="wvc_test"):
    """This computer signed in with `wv login`, as wv keeps it (wv_tool._keep_credentials: {"servers": {address: …}}; a
    made-up credential)."""
    (home / ".config" / "workshop-vibes").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "workshop-vibes" / "credentials.json").write_text(
        json.dumps({"servers": {url: {"credential": credential, "product": product}}}))


def test_the_sign_in_is_read_as_wv_keeps_it(monkeypatch, tmp_path):
    """Only wv's own layout counts, a credential that is one (wvc_), at this address or, for the default one, the address
    a computer signed in at before plugin 0.15.1."""
    monkeypatch.delenv("WV_URL", raising=False)
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path)
    assert not shim.signed_in()
    (tmp_path / ".config" / "workshop-vibes").mkdir(parents=True)
    (tmp_path / ".config" / "workshop-vibes" / "credentials.json").write_text(json.dumps({shim.DEFAULT_URL: {"credential": "wvc_test"}}))
    assert not shim.signed_in()  # (not wv's layout)
    _signed_in(tmp_path, credential="wv_a_key")
    assert not shim.signed_in()  # (not a computer's credential)
    _signed_in(tmp_path)
    assert shim.signed_in() and shim.signed_in("https://workshop-vibes.com/ ")
    _signed_in(tmp_path, url=shim.RAILWAY_URL)
    assert shim.signed_in() and not shim.signed_in("https://elsewhere.test")


def test_the_tool_runs_with_askdnds_slug_and_brett_s_key(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text('WV_KEY="wv_claude"\n')
    monkeypatch.delenv("WV_KEY", raising=False)
    monkeypatch.delenv("WV_URL", raising=False)
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path / "home")
    ran = []

    class Done:
        returncode = 0

    monkeypatch.setattr(shim, "tool", lambda root: "/bin/wv")
    monkeypatch.setattr(shim.subprocess, "run", lambda args, env, check: ran.append((args, env)) or Done())
    assert shim.run(_parse("next"), {"home": "wv", "wv_url": "https://wv.test", "product": "askdnd"}, tmp_path, None, None) == 0
    args, env = ran[0]
    assert args == ["/bin/wv", "next"] and env["WV_PRODUCT"] == "askdnd" and env["WV_KEY"] == "wv_claude" and env["WV_URL"] == "https://wv.test"


@pytest.mark.parametrize(("product", "keyed"), [
    (None, False),  # (every product: the sign-in is used, so .env's key is left out)
    ("askdnd", False),  # (askdnd's alone: the same)
    ("workshop-vibes", True),  # (another product's alone: it can't act as askdnd, so .env's key still goes)
], ids=plain_id)
def test_a_computer_signed_in_for_askdnd_needs_no_key(monkeypatch, tmp_path, product, keyed):
    """Brett, Dec 8: one sign-in per computer (`wv login`, every product) in place of the shared key. wv reads a key
    before the sign-in, so .env's key is passed on only where the computer isn't signed in for askdnd: once that key is
    revoked, passing it on would have every command refused."""
    (tmp_path / ".env").write_text('WV_KEY="wv_claude"\n')
    monkeypatch.delenv("WV_KEY", raising=False)
    monkeypatch.delenv("WV_URL", raising=False)
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path / "home")
    _signed_in(tmp_path / "home", product)
    env = shim.env_for({"product": "askdnd"}, tmp_path)
    assert ("WV_KEY" in env) is keyed
    monkeypatch.setenv("WV_KEY", "wv_old")  # (one left in the session's environment hides the sign-in as well: issue 359)
    assert shim.env_for({"product": "askdnd"}, tmp_path).get("WV_KEY") == ("wv_old" if keyed else None)
    monkeypatch.delenv("WV_KEY")
    _signed_in(tmp_path / "home", product, url="https://elsewhere.test")  # (signed in at another address only)
    assert shim.env_for({"product": "askdnd"}, tmp_path)["WV_KEY"] == "wv_claude"


def test_lane_picks_from_workshop_vibes_rules_and_asks_for_the_live_run(monkeypatch, tmp_path, capsys):
    from app.fft import lanes

    ran = []

    class W:
        def run(self, args):
            ran.append(args)
            return 0

        def json(self, args):
            assert args == ["lanes"]
            return {"rules": [{"key": "bridge", "name": "The bridge", "lane": "look", "kind": "files", "match": ["extension/**"], "run": True}]}

    shim.set_lane(W(), lanes, 12, ["extension/askdnd-bridge/vtt-page.js"], lambda f: "")
    assert ran[0][:3] == ["lane", "12", "look"] and ran[1][:3] == ["run", "wanted", "12"]
    assert "live run is owed" in capsys.readouterr().out


def test_feedback_py_runs_every_command_in_workshop_vibes(monkeypatch, capsys):
    """Every command but `features` (the repo's own list) runs through the wv tool."""
    from scripts import feedback as fb

    monkeypatch.setattr(fb, "_home", lambda base: {"home": "wv", "wv_url": "https://wv.test"})
    monkeypatch.setattr(shim, "run", lambda a, where, root, b, p: 7 if a.cmd == "next" else 0)
    monkeypatch.setattr(sys, "argv", ["feedback.py", "next"])
    with pytest.raises(SystemExit) as e:
        fb.main()
    assert e.value.code == 7
    monkeypatch.setattr(shim, "run", lambda *a: pytest.fail("features ran in Workshop Vibes"))
    monkeypatch.setattr(sys, "argv", ["feedback.py", "features"])
    fb.main()
    assert "hp" in capsys.readouterr().out


def test_lane_says_when_workshop_vibes_refuses_and_never_that_a_run_is_owed(capsys):
    from app.fft import lanes

    class W:
        def __init__(self, codes):
            self.codes, self.ran = codes, []

        def run(self, args):
            self.ran.append(args)
            return self.codes.get(args[0], 0)

        def json(self, args):
            return {"rules": [{"key": "bridge", "name": "The bridge", "lane": "look", "kind": "files", "match": ["extension/**"], "run": True}]}

    assert shim.set_lane(W({"lane": 1}), lanes, 12, ["extension/x.js"], lambda f: "") == 1
    assert shim.set_lane(W({"run": 1}), lanes, 12, ["extension/x.js"], lambda f: "") == 1
    assert "owed" not in capsys.readouterr().out


def test_the_key_goes_only_to_https_or_this_machine(tmp_path, monkeypatch):
    monkeypatch.delenv("WV_URL", raising=False)
    with pytest.raises(SystemExit):
        shim.env_for({"wv_url": "http://evil.test"}, tmp_path)
    assert shim.env_for({"wv_url": "http://localhost:8011"}, tmp_path)["WV_URL"] == "http://localhost:8011"
    assert shim.env_for({"wv_url": "https://wv.test"}, tmp_path)["WV_URL"] == "https://wv.test"


def _kept(out: Path, *words):
    """Brett's words kept while the Workshop was moving (the file a hook wrote then)."""
    out.mkdir(parents=True, exist_ok=True)
    (out / shim.CHATS).write_text(json.dumps([{"askdnd_chat": 41 + i, "words": w, "session": "s1"} for i, w in enumerate(words)]))


def test_words_kept_while_moving_are_said_again_in_workshop_vibes(tmp_path, monkeypatch):
    _kept(tmp_path, "Keep going", "And this")
    said = []

    class Done:
        returncode, stdout = 0, "Workshop Vibes saved this message as chat 300"

    class Silent:
        returncode, stdout = 0, ""  # (Workshop Vibes away: the hook says nothing, nothing saved)

    answers = [Done(), Silent()]
    monkeypatch.setattr(shim.subprocess, "run", lambda args, env, input, capture_output, text, check: said.append(json.loads(input)) or answers.pop(0))
    assert shim.replay_chats(shim.Wv("/bin/wv", {}), tmp_path) == 1
    assert [s["prompt"] for s in said] == ["Keep going", "And this"]
    assert [c["askdnd_chat"] for c in json.loads((tmp_path / shim.CHATS).read_text())] == [42]  # (only what went is let go)
    answers.append(Done())
    assert shim.replay_chats(shim.Wv("/bin/wv", {}), tmp_path) == 1 and not (tmp_path / shim.CHATS).exists()
    assert shim.replay_chats(shim.Wv("/bin/wv", {}), tmp_path) == 0  # (once)


def _settings(root, enabled, name="settings.local.json"):
    (root / ".claude").mkdir(parents=True, exist_ok=True)
    (root / ".claude" / name).write_text(json.dumps({"enabledPlugins": {shim.PLUGIN: enabled}}))


def test_the_plugins_own_hooks_run_in_place_of_askdnds(monkeypatch, tmp_path):
    """Where the workshop-vibes plugin is enabled in the folder and can act as askdnd, its hooks save Brett's message and
    hold the turn: askdnd's own step aside, so a message is never saved twice. Other commands still run."""
    monkeypatch.setenv("WV_PRODUCT", "askdnd")
    monkeypatch.setenv("WV_KEY", "wv_test")
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path / "home")
    _settings(tmp_path, True)
    monkeypatch.setattr(shim, "tool", lambda root: pytest.fail("a hook ran beside the plugin's"))
    assert shim.run(_parse("chat", "said"), {"home": "wv"}, tmp_path, None, None) == 0
    assert shim.run(_parse("gaps", "--hook"), {"home": "wv"}, tmp_path, None, None) == 0
    with pytest.raises(pytest.fail.Exception):
        shim.run(_parse("inbox"), {"home": "wv"}, tmp_path, None, None)


@pytest.mark.parametrize(("enabled", "product", "key"), [
    (False, "askdnd", "wv_test"),  # (switched off in the folder)
    (None, "askdnd", "wv_test"),  # (never enabled here)
    (True, "", "wv_test"),  # (no product: its hooks say nothing)
    (True, "workshop-vibes", "wv_test"),  # (another product's: it would listen as that one)
    (True, "askdnd", ""),  # (no key)
], ids=plain_id)
def test_askdnds_hooks_run_unless_the_plugins_really_can(monkeypatch, tmp_path, enabled, product, key):
    """A standing rule (Brett, Nov 24, item 42: what he says in chat is saved): askdnd's hooks step aside only while the
    plugin is enabled here and can act as askdnd, never on a setting alone, so his words are never left unsaved."""
    monkeypatch.setenv("WV_PRODUCT", product)
    monkeypatch.setenv("WV_KEY", key)
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path / "home")
    if enabled is not None:
        _settings(tmp_path, enabled)
    assert not shim.plugin_hooks_on(tmp_path)


def test_the_plugins_hooks_act_on_the_computers_sign_in(monkeypatch, tmp_path):
    """With no key, the plugin's hooks act through this computer's sign-in (Brett, Dec 8): askdnd's own step aside only
    when it's for every product or askdnd's, never another product's alone."""
    monkeypatch.setenv("WV_PRODUCT", "askdnd")
    monkeypatch.delenv("WV_KEY", raising=False)
    monkeypatch.delenv("WV_URL", raising=False)
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path / "home")
    _settings(tmp_path, True)
    assert not shim.plugin_hooks_on(tmp_path)
    _signed_in(tmp_path / "home", "workshop-vibes")
    assert not shim.plugin_hooks_on(tmp_path)
    _signed_in(tmp_path / "home", None)
    assert shim.plugin_hooks_on(tmp_path)


def test_your_own_settings_count_when_the_folder_says_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("WV_PRODUCT", "askdnd")
    monkeypatch.setenv("WV_KEY", "wv_test")
    monkeypatch.setattr(shim.Path, "home", lambda: tmp_path / "home")
    _settings(tmp_path / "home", True, "settings.json")
    assert shim.plugin_hooks_on(tmp_path)
    _settings(tmp_path, False)  # (the folder's own wins)
    assert not shim.plugin_hooks_on(tmp_path)


def test_a_hook_hears_nothing_before_its_own_answer(tmp_path, monkeypatch):
    _kept(tmp_path / "private" / "fft", "Keep going")
    monkeypatch.setattr(shim, "tool", lambda root: "/bin/wv")
    monkeypatch.setattr(shim, "replay_chats", lambda *a: pytest.fail("replayed before the hook's answer"))

    class Done:
        returncode = 0

    monkeypatch.setattr(shim.subprocess, "run", lambda args, env, check: Done())
    assert shim.run(_parse("gaps", "--hook"), {"home": "wv", "wv_url": "https://wv.test"}, tmp_path, None, None) == 0



