"""Claude's side once askdnd's Workshop is in Workshop Vibes (Roadmap item 14, step 7): scripts/feedback.py becomes a
shim to the plugin's `wv` (scripts/feedback_wv.py), and scripts/workshop_back.py takes Workshop Vibes' export back
after a switch back. No internet: askdnd's answer and the tool are stand-ins."""

import argparse
import base64
import gzip
import io
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.fft import rules
from app.fft.models import FftEvent, FftIssue, FftItem, FftNote, FftScope
from scripts import feedback_wv as shim
from scripts import workshop_back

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
    assert shim.home("http://other.test", "k" * 40, tmp_path / "x", now=2000) == {"home": "askdnd"}  # (nothing kept: as before)


def test_an_askdnd_from_before_step_7_is_askdnd(monkeypatch, tmp_path):
    def old(req, timeout=0):
        raise shim.urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(shim.urllib.request, "urlopen", old)
    assert shim.home("http://askdnd.test", "k" * 40, tmp_path, now=1)["home"] == "askdnd"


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
    (["inbox"], ["inbox", "--listener", "main"]),
    (["inbox", "--peek", "--listener", "area-12"], ["inbox", "--peek", "--listener", "area-12", "--area", "12"]),
    (["wait", "--listener", "main"], ["wait", "--listener", "main", "--hours", "8", "--every", "30"]),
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
    (["usage", "report", "--five", "20", "--week", "40"], ["usage", "report", "--five", "20", "--week", "40", "--listener", "main"]),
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


def test_the_tool_runs_with_askdnds_slug_and_brett_s_key(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text('WV_KEY="wv_claude"\n')
    monkeypatch.delenv("WV_KEY", raising=False)
    monkeypatch.delenv("WV_URL", raising=False)
    ran = []

    class Done:
        returncode = 0

    monkeypatch.setattr(shim, "tool", lambda root: "/bin/wv")
    monkeypatch.setattr(shim.subprocess, "run", lambda args, env, check: ran.append((args, env)) or Done())
    assert shim.run(_parse("next"), {"home": "wv", "wv_url": "https://wv.test", "product": "askdnd"}, tmp_path, None, None) == 0
    args, env = ran[0]
    assert args == ["/bin/wv", "next"] and env["WV_PRODUCT"] == "askdnd" and env["WV_KEY"] == "wv_claude" and env["WV_URL"] == "https://wv.test"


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


def test_feedback_py_unchanged_while_home_is_askdnd(monkeypatch):
    """With WORKSHOP unset askdnd answers askdnd, and feedback.py runs its own command, never the tool."""
    from scripts import feedback as fb

    monkeypatch.setattr(fb, "_home", lambda base, fresh=False: {"home": "askdnd"})
    monkeypatch.setattr(shim, "run", lambda *a: pytest.fail("the shim ran"))
    called = []
    monkeypatch.setattr(fb, "features", lambda a: called.append("features"))
    monkeypatch.setattr(fb, "next_", lambda a: called.append("next"))
    monkeypatch.setattr(sys, "argv", ["feedback.py", "next"])
    fb.main()
    assert called == ["next"]


def test_feedback_py_hands_over_once_home_is_workshop_vibes(monkeypatch):
    from scripts import feedback as fb

    monkeypatch.setattr(fb, "_home", lambda base, fresh=False: {"home": "wv", "wv_url": "https://wv.test"})
    monkeypatch.setattr(shim, "run", lambda a, where, root, b, p: 7 if a.cmd == "next" else 0)
    monkeypatch.setattr(sys, "argv", ["feedback.py", "next"])
    with pytest.raises(SystemExit) as e:
        fb.main()
    assert e.value.code == 7


# ------------------------------------------------------------------ switching back

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _export(tmp_path, tables=None, events=None, settings=None, gone=None, gz=False) -> Path:
    """A file as Workshop Vibes' `wv.moves.askdnd.export` writes it (format wv-askdnd-back/1)."""
    data = {"format": workshop_back.FORMAT, "made_at": "2026-12-04T12:00:00+00:00", "moved_in": {}, "tables": tables or {},
            "gone": gone or {}, "events": events or [], "settings": settings or {}, "wv_settings": {"timezone": "America/Los_Angeles"}}
    raw = json.dumps(data).encode()
    f = tmp_path / ("export.json.gz" if gz else "export.json")
    f.write_bytes(gzip.compress(raw) if gz else raw)
    return f


def test_the_export_is_read_in_one_place_and_refuses_another_shape(tmp_path):
    assert workshop_back.read_export(_export(tmp_path, gz=True))["events"] == []
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": "something else"}))
    with pytest.raises(SystemExit):
        workshop_back.read_export(bad)


def test_switching_back_places_rows_by_number_and_children_by_parent_and_version(db, tmp_path):
    from app.fft.models import FftCheck, FftLine, FftTry

    item = FftItem(title="The move", section="now")
    db.add(item)
    db.flush()
    held = rules.send_note(db, user_id=None, first_name="Cole", role="player", kind="problem", text="Before", url="/", page="")
    held.context = {"wv_outbox": True, "wv_number": 900}
    check = FftCheck(title="Fits", version=1)
    db.add(check)
    db.flush()
    at = {"$dt": "2026-12-04T09:30:00+00:00"}
    tables = {
        "fft_items": [{"id": item.id, "title": "The move, renamed", "section": "now", "made": False, "wv": {"color": "x"}}],
        "fft_issues": [{"id": 5000, "title": "Born in Workshop Vibes", "state": "to_fix", "feature": "feedback", "created_at": at, "made": True}],
        "fft_scopes": [{"item_id": item.id, "version": 1, "what": "Copy it", "created_at": at, "askdnd_id": None,
                        "match": {"item_id": item.id, "version": 1}, "made": True}],
        "fft_notes": [{"id": 900, "first_name": "Cole", "role": "player", "kind": "problem", "text": "Before", "state": "filed",
                       "filed_as": "issue", "issue_id": 5000, "context": {"askdnd_note": held.id}},
                      {"id": held.id, "first_name": "Ann", "role": "player", "kind": "idea", "text": "Born there", "state": "waiting"}],
        "fft_lines": [{"issue_id": 5000, "note_id": None, "who": "claude", "to": "sender", "text": "On it", "approved": True, "created_at": at,
                       "askdnd_id": None, "match": {"issue_id": 5000, "note_id": None, "place": 1}}],
        "fft_tries": [{"check_id": check.id, "version": 1, "result": "passed", "device": "laptop", "where": "live", "created_at": at,
                       "askdnd_id": None, "match": {"check_id": check.id, "place": 1}}],
        "fft_try_issues": [{"issue_id": 5000, "try_id": None, "blocking": False, "how": "found", "askdnd_id": None,
                            "match": {"try_id": None, "issue_id": 5000}, "refs": {"try_id": {"check_id": check.id, "place": 1}}},
                           {"issue_id": 5000, "try_id": None, "askdnd_id": None, "match": {"issue_id": 5000},
                            "refs": {"try_id": {"check_id": check.id, "place": 7}}}],
        "fft_pictures": [{"note_id": None, "line_id": None, "kind": "page", "askdnd_id": None, "match": {"note_id": None, "n": 1},
                          "made": True, "wv": {"n": 1, "content_type": "image/png", "size": 12, "body": {"$b64": base64.b64encode(PNG).decode()},
                                               "safe_type": "", "safe_size": 0, "safe_body": None}}],
        "fft_nonsense": [{"id": 1}],
    }
    events = [{"wv_id": 1, "actor": "claude", "kind": "issue_new", "thing": "issue", "thing_id": 5000, "data": {}, "at": at, "area_id": None}]
    report = workshop_back.apply(db, workshop_back.read_export(_export(tmp_path, tables, events, {"fft_freeze": json.dumps({"on": False}), "secret": "1"},
                                                                       gone={"fft_lines": [3]})))
    db.expire_all()  # (it writes rows directly: read them again)
    assert db.get(FftItem, item.id).title == "The move, renamed"
    assert db.get(FftIssue, 5000).title == "Born in Workshop Vibes"
    assert db.get(FftNote, held.id).state == "filed" and db.get(FftNote, held.id).issue_id == 5000  # (matched by askdnd_note)
    assert db.get(FftNote, held.id).context["wv_outbox"] is True  # (its own marks kept)
    born = db.scalar(text("SELECT id FROM fft_notes WHERE text = 'Born there'"))
    assert born not in (held.id, None)  # (its number was askdnd's outbox note's: a new id)
    assert db.query(FftScope).filter_by(item_id=item.id, version=1).one().what == "Copy it"
    assert db.query(FftLine).filter_by(issue_id=5000).one().text == "On it"
    t = db.query(FftTry).filter_by(check_id=check.id).one()
    assert db.execute(text("SELECT try_id FROM fft_try_issues WHERE issue_id = 5000")).scalars().all() == [t.id]  # (its try found by its key)
    assert db.query(FftEvent).filter_by(kind="issue_new", thing_id=5000).count() == 1
    from app import files
    from app.fft.models import FftPicture

    (pic,) = db.query(FftPicture).all()  # (its bytes kept in askdnd's storage, its key filled in)
    assert files.read(pic.key) == PNG and pic.safe_key == pic.key
    said = "\n".join(report.lines())
    assert "fft_nonsense" in said and "place': 7" in said and "setting secret" in said and "no longer has 1" in said
    again = workshop_back.apply(db, workshop_back.read_export(_export(tmp_path, {"fft_scopes": tables["fft_scopes"]})))
    assert again.counts["fft_scopes"] == {"unchanged": 1}  # (the same row again: never twice, and said as unchanged)
    nxt = rules.new_issue(db, "claude", "After", feature="feedback")
    assert nxt.id > 5000  # (the sequence moved past what came back)


def test_a_forwarded_note_s_children_land_on_askdnd_s_note_and_a_rerun_adds_nothing(db, tmp_path):
    """Workshop Vibes numbers a forwarded note its own way: every note_id in the export (rows, matches, refs, events)
    comes back to askdnd's own note. A second run of the same export changes nothing and adds no event twice. Lines
    from both sides are found by what never changes, never by their place, and a player's words are never overwritten."""
    from app.fft.models import FftLine

    sent = rules.send_note(db, user_id=None, first_name="Cole", role="player", kind="problem", text="Mine", url="/", page="")
    sent.context = {"wv_outbox": True, "wv_number": 412}
    other = rules.send_note(db, user_id=None, first_name="Ann", role="player", kind="problem", text="Hers", url="/", page="")
    mine = rules.add_line(db, "askdnd", "My answer", note=sent, who="sender")
    back = FftLine(note_id=sent.id, who="claude", to="sender", text="Which coins?", context={"wv_key": "note:412:1"})
    db.add(back)
    db.flush()
    at = {"$dt": "2026-12-04T09:30:00+00:00"}
    tables = {
        "fft_lines": [
            {"note_id": 412, "issue_id": None, "who": "claude", "to": "sender", "text": "Which coins?", "approved": True,
             "askdnd_id": None, "match": {"note_id": 412, "issue_id": None, "place": 1}},  # (written back: by its name there)
            {"note_id": 412, "issue_id": None, "who": "sender", "to": "claude", "text": "CHANGED", "approved": True,
             "askdnd_id": None, "match": {"note_id": 412, "issue_id": None, "place": 2}, "askdnd_line": mine.id},  # (askdnd's own: its id at the top, as the export gives it)
            {"note_id": 412, "issue_id": None, "who": "admin", "to": "sender", "text": "Thanks", "approved": True, "created_at": at,
             "askdnd_id": None, "match": {"note_id": 412, "issue_id": None, "place": 3}}],  # (new there)
    }
    events = [{"wv_id": 900, "actor": "claude", "kind": "line_added", "thing": "note", "thing_id": 412, "data": {"note": 412}, "at": at, "area_id": None}]
    f = _export(tmp_path, tables, events)
    workshop_back.apply(db, workshop_back.read_export(f))
    db.expire_all()
    assert db.get(FftLine, mine.id).text == "My answer"  # (a player's words, never overwritten)
    assert db.query(FftLine).filter_by(note_id=sent.id).count() == 3 and db.query(FftLine).filter_by(note_id=other.id).count() == 0
    assert db.query(FftLine).filter_by(note_id=sent.id, text="Thanks").one().context["wv_key"] == "note:412:3"
    (ev,) = db.query(FftEvent).filter_by(kind="line_added", actor="claude").all()  # (the event back on askdnd's own note)
    assert ev.thing_id == sent.id and ev.data["note"] == sent.id
    n_events = db.query(FftEvent).count()
    again = workshop_back.apply(db, workshop_back.read_export(f))  # (the same export again)
    db.expire_all()
    assert db.query(FftLine).filter_by(note_id=sent.id).count() == 3 and db.query(FftEvent).count() == n_events
    assert again.counts["fft_events"]["applied before"] == 1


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


def test_words_said_while_moving_are_said_again_in_workshop_vibes(tmp_path, monkeypatch):
    shim.remember_chat(tmp_path, 41, "Keep going", "s1")
    shim.remember_chat(tmp_path, 42, "And this", "s1")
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


def test_a_hook_hears_nothing_before_its_own_answer(tmp_path, monkeypatch):
    shim.remember_chat(tmp_path / "private" / "fft", 41, "Keep going", "s1")
    monkeypatch.setattr(shim, "tool", lambda root: "/bin/wv")
    monkeypatch.setattr(shim, "replay_chats", lambda *a: pytest.fail("replayed before the hook's answer"))

    class Done:
        returncode = 0

    monkeypatch.setattr(shim.subprocess, "run", lambda args, env, check: Done())
    assert shim.run(_parse("gaps", "--hook"), {"home": "wv", "wv_url": "https://wv.test"}, tmp_path, None, None) == 0



def test_a_note_born_there_on_an_outbox_note_s_number_keeps_its_children(db, tmp_path):
    """A note made in Workshop Vibes whose number askdnd's outbox already used gets a new id here; its lines, pictures
    and events follow it, never onto the other player's note, and a re-run finds it again."""
    import base64

    from app.fft.models import FftLine, FftPicture

    held = rules.send_note(db, user_id=None, first_name="Cole", role="player", kind="problem", text="Cole's", url="/", page="")
    held.context = {"wv_outbox": True, "wv_number": 900}
    db.flush()
    n = held.id  # (Workshop Vibes' own note n: born there, another player's)
    b64 = {"$b64": base64.b64encode(PNG).decode()}
    tables = {
        "fft_notes": [{"id": n, "first_name": "Ann", "role": "player", "kind": "idea", "text": "Ann's", "state": "waiting"}],
        "fft_lines": [{"note_id": n, "issue_id": None, "who": "admin", "to": "sender", "text": "For Ann", "approved": True,
                       "askdnd_id": None, "match": {"note_id": n, "issue_id": None, "place": 1}}],
        "fft_pictures": [{"note_id": n, "line_id": None, "kind": "page", "askdnd_id": None, "match": {"note_id": n, "n": 1},
                          "wv": {"n": 1, "content_type": "image/png", "body": b64, "safe_type": "", "safe_body": None}},
                         {"note_id": None, "line_id": None, "kind": "added", "askdnd_id": None, "match": {"note_id": None, "n": 2},
                          "refs": {"line_id": {"note_id": n, "issue_id": None, "place": 1}},
                          "wv": {"n": 2, "content_type": "image/png", "body": {"$b64": base64.b64encode(PNG + b"2").decode()}}}],
    }
    events = [{"wv_id": 5, "actor": "admin", "kind": "line_added", "thing": "note", "thing_id": n, "data": {}, "at": {"$dt": "2026-12-04T10:00:00+00:00"}}]
    f = _export(tmp_path, tables, events)
    workshop_back.apply(db, workshop_back.read_export(f))
    db.expire_all()
    ann = db.scalar(select(FftNote).where(FftNote.text == "Ann's"))
    assert ann.id != held.id and ann.context["wv_number"] == n
    assert db.query(FftLine).filter_by(note_id=ann.id).one().text == "For Ann" and db.query(FftLine).filter_by(note_id=held.id).count() == 0
    line = db.query(FftLine).filter_by(note_id=ann.id).one()
    assert db.query(FftPicture).filter_by(note_id=ann.id).count() == 1 and db.query(FftPicture).filter_by(line_id=line.id).count() == 1
    assert db.query(FftPicture).filter_by(note_id=held.id).count() == 0
    assert db.query(FftEvent).filter_by(actor="admin", kind="line_added").one().thing_id == ann.id
    workshop_back.apply(db, workshop_back.read_export(f))  # (again: nothing twice)
    db.expire_all()
    assert db.query(FftNote).filter(FftNote.text == "Ann's").count() == 1 and db.query(FftPicture).count() == 2
    assert db.query(FftLine).filter_by(note_id=ann.id).count() == 1


def test_a_forwarded_note_s_and_line_s_pictures_are_already_here(db, tmp_path):
    """Workshop Vibes holds only the safe copy of a picture askdnd forwarded: on the way back it's the same picture (by
    either copy), on the note and on its sender's line (found by the line's askdnd id), never added again or unplaced."""
    import base64

    from app import files
    from app.fft.models import FftLine, FftPicture

    note = rules.send_note(db, user_id=None, first_name="Cole", role="player", kind="problem", text="Mine", url="/", page="")
    note.context = {"wv_outbox": True, "wv_number": 412}
    line = rules.add_line(db, "askdnd", "Here's another", note=note, who="sender")
    full, safe = PNG + b"full", PNG + b"safe"
    keys = [files.put(db, None, b, "image/png") for b in (full, safe, PNG + b"line-full", PNG + b"line-safe")]
    db.add_all([FftPicture(note_id=note.id, kind="page", key=keys[0], safe_key=keys[1]),
                FftPicture(line_id=line.id, kind="added", key=keys[2], safe_key=keys[3])])
    db.flush()
    enc = lambda b: {"$b64": base64.b64encode(b).decode()}
    match = {"note_id": 412, "issue_id": None, "place": 1}
    tables = {
        "fft_lines": [{"note_id": 412, "issue_id": None, "who": "sender", "to": "claude", "text": "Here's another", "approved": True,
                       "askdnd_id": None, "match": match, "wv": {"askdnd_line": line.id}}],
        "fft_pictures": [{"note_id": 412, "line_id": None, "kind": "page", "askdnd_id": None, "match": {"note_id": 412, "n": 1},
                          "wv": {"content_type": "image/png", "body": enc(safe), "safe_type": "image/png", "safe_body": enc(safe)}},
                         {"note_id": None, "line_id": None, "kind": "added", "askdnd_id": None, "match": {"note_id": None, "n": 2},
                          "refs": {"line_id": match}, "wv": {"content_type": "image/png", "body": enc(PNG + b"line-safe")}}],
    }
    report = workshop_back.apply(db, workshop_back.read_export(_export(tmp_path, tables)))
    assert report.counts["fft_pictures"]["already there"] == 2 and "not placed" not in report.counts["fft_pictures"]
    assert db.query(FftPicture).count() == 2
    db.expire_all()
    assert db.get(FftLine, line.id).text == "Here's another" and db.get(FftLine, line.id).context["wv_key"] == "note:412:1"



def test_a_chat_askdnd_saved_is_never_kept_to_say_again(monkeypatch, tmp_path):
    """While moving, askdnd saves Brett's words (they're in the backup the copy is made from): keeping them to say again
    in Workshop Vibes too would copy them twice. Only what askdnd didn't take (409 moved, or no answer) is kept."""
    from scripts import feedback as fb

    monkeypatch.setattr(fb, "OUT", tmp_path)
    monkeypatch.setattr(fb, "_home", lambda base, fresh=False: {"home": "moving"})
    hook = lambda: io.StringIO(json.dumps({"prompt": "Keep going", "session_id": "s1"}))
    monkeypatch.setattr(fb.sys, "stdin", hook())
    monkeypatch.setattr(fb, "call", lambda *a, **k: {"id": 257})
    fb.chat(type("A", (), {"do": "said", "base": ""})())
    assert not (tmp_path / shim.CHATS).exists()
    asked = []
    monkeypatch.setattr(fb, "_home", lambda base, fresh=False: asked.append(fresh) or {"home": "wv"})
    monkeypatch.setattr(fb.sys, "stdin", hook())
    monkeypatch.setattr(fb, "call", lambda *a, **k: (_ for _ in ()).throw(fb.Moved("askdnd answered 409 for /chat: moved")))
    fb.chat(type("A", (), {"do": "said", "base": ""})())
    assert [c["words"] for c in json.loads((tmp_path / shim.CHATS).read_text())] == ["Keep going"] and asked == [True]


def test_moved_refreshes_where_it_lives_and_runs_it_there_once(monkeypatch):
    """After the switch, the kept answer still says askdnd: askdnd's 409 "moved" asks again at once, and the command
    runs in Workshop Vibes, with no file to delete by hand."""
    from scripts import feedback as fb

    asked = []
    monkeypatch.setattr(fb, "_home", lambda base, fresh=False: asked.append(fresh) or ({"home": "wv"} if fresh else {"home": "askdnd"}))
    monkeypatch.setattr(fb, "inbox", lambda a: (_ for _ in ()).throw(fb.Moved("askdnd answered 409 for /inbox: moved")))
    ran = []
    monkeypatch.setattr(shim, "run", lambda a, where, root, b, p: ran.append((a.cmd, where["home"])) or 0)
    monkeypatch.setattr(sys, "argv", ["feedback.py", "inbox"])
    with pytest.raises(SystemExit) as e:
        fb.main()
    assert e.value.code == 0 and ran == [("inbox", "wv")] and asked == [False, True]



def test_a_command_is_never_sent_to_workshop_vibes_after_a_switch_back(monkeypatch):
    """The kept answer says wv, but askdnd has been switched back: askdnd is asked again before each command, and the
    command runs in askdnd, so no write is lost in Workshop Vibes."""
    from scripts import feedback as fb

    asked = []
    monkeypatch.setattr(fb, "_home", lambda base, fresh=False: asked.append(fresh) or ({"home": "askdnd"} if fresh else {"home": "wv"}))
    monkeypatch.setattr(shim, "run", lambda *a: pytest.fail("ran in Workshop Vibes after the switch back"))
    called = []
    monkeypatch.setattr(fb, "issue", lambda a: called.append(a.id))
    monkeypatch.setattr(sys, "argv", ["feedback.py", "issue", "7", "tell", "Fixed"])
    fb.main()
    assert called == ["7"] and asked == [False, True]


def test_a_returning_picture_is_found_by_its_bytes_wherever_askdnd_keeps_it(db, tmp_path):
    """askdnd keeps a picture under its campaign's folder; one coming back from Workshop Vibes is the same picture by
    its bytes (its key's hash), never a second copy. A setting as it already is says nothing."""
    import base64
    import hashlib

    from app.fft.models import FftPicture
    from app.models import StoredFile, ToolSetting

    note = rules.send_note(db, user_id=None, first_name="Cole", role="player", kind="problem", text="Mine", url="/", page="")
    note.context = {"wv_outbox": True, "wv_number": 123}
    keys = [f"9/{hashlib.sha256(b).hexdigest()}.png" for b in (PNG + b"full", PNG + b"safe")]
    db.add_all([StoredFile(key=k, content_type="image/png", size=1) for k in keys])
    db.flush()
    db.add(FftPicture(note_id=note.id, kind="page", key=keys[0], safe_key=keys[1]))
    db.add(ToolSetting(key="fft_available", value=json.dumps({"on": False})))
    db.flush()
    pic = {"note_id": 123, "line_id": None, "kind": "page", "askdnd_id": None, "match": {"note_id": 123, "n": 1},
           "wv": {"content_type": "image/png", "body": {"$b64": base64.b64encode(PNG + b"safe").decode()}}}
    report = workshop_back.apply(db, workshop_back.read_export(_export(tmp_path, {"fft_pictures": [pic, pic]},
                                                                       settings={"fft_available": json.dumps({"on": False})})))
    assert db.query(FftPicture).filter_by(note_id=note.id).count() == 1 and report.counts["fft_pictures"] == {"already there": 2}
    assert "tool_settings" not in report.counts
