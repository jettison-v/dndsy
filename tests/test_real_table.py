"""The live test's reading of D&D Beyond's record (scripts/real_table.py, run on the Mac Mini): a run's change is seen,
and D&D Beyond's own rebuilding after a save isn't taken for one (Nov 10: the twins' give-back checks missed on it)."""
import copy
import os
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import real_table as rt


def spell(name: str, component: int, used: int = 0) -> dict:
    return {"id": None, "componentId": component, "componentTypeId": 12168134, "definition": {"id": component * 10, "name": name},
            "limitedUse": {"numberUsed": used}}


def record() -> dict:
    return {"spellSlots": [{"level": 1, "used": 0}, {"level": 2, "used": 0}],
            "spells": {"class": [spell("Find Steed", 1), spell("Find Steed", 1), spell("Command", 2), spell("Divine Smite", 3)],
                       "race": [spell("Hellish Rebuke", 4)]},
            "actions": {"class": [{"id": "a1", "limitedUse": {"numberUsed": 0}}, {"id": "a2", "limitedUse": {"numberUsed": 0}}]},
            "choices": {"definitionKeyNameMap": {"feat:1": "Tough"}}}


def test_a_spent_slot_is_a_change_and_putting_it_back_undoes_it():
    before, after = record(), record()
    after["spellSlots"][0]["used"] = 1
    assert rt.steady(rt.changes(before, after)) == [(".spellSlots[0].used", 0, 1)]
    assert not rt.steady(rt.changes(before, record()))


def test_d_and_d_beyonds_own_rebuilding_is_not_a_change():
    """After a save D&D Beyond lists granted spells with more or fewer duplicate copies, and looks choices' names up anew."""
    before, after = record(), record()
    after["spells"]["class"] = after["spells"]["class"][1:] + [spell("Divine Smite", 3)]  # (one Find Steed less, a second Smite)
    after["actions"]["class"].append({"id": "a1", "limitedUse": {"numberUsed": 0}})
    after["choices"]["definitionKeyNameMap"] = {"feat:2": "Lucky"}
    diff = rt.changes(before, after)
    assert diff and not rt.steady(diff)


def test_a_change_inside_a_rebuilt_list_is_still_seen():
    """A slot or a use spent while D&D Beyond also rebuilds the list it sits in."""
    before = record()
    after = copy.deepcopy(before)
    after["spells"]["class"].append(spell("Find Steed", 1))
    after["actions"]["class"][1]["limitedUse"]["numberUsed"] = 1
    after["spells"]["race"][0]["limitedUse"]["numberUsed"] = 1
    after["spells"]["class"][2]["limitedUse"]["numberUsed"] = 1  # (Command, its own use)
    kept = rt.steady(rt.changes(before, after))
    assert sorted(p for p, _, _ in kept) == [".actions.class[1].limitedUse.numberUsed",
                                            ".spells.class[Command#0].limitedUse.numberUsed",
                                            ".spells.race[0].limitedUse.numberUsed"]


def test_a_new_entry_elsewhere_is_still_a_change():
    """Only granted spells and actions are rebuilt: an item added to the inventory is a run's change."""
    before, after = record(), record()
    before["inventory"] = [{"id": 1, "quantity": 1}]
    after["inventory"] = [{"id": 1, "quantity": 1}, {"id": 2, "quantity": 1}]
    assert [p for p, _, _ in rt.steady(rt.changes(before, after))] == [".inventory{+}"]


def test_a_creature_back_as_a_new_row_is_back_as_found():
    """Nov 15 (wild-shape-forms on Levi's seat): a form let go of and learned again is a new row with a new id; the same
    form is known, so the sheet is back as found. Another form in its place is still a change."""
    form = lambda row, monster, name: {"id": row, "groupId": 13, "name": None, "definition": {"id": monster, "name": name}}
    before = {"creatures": [form(1, 4775801, "Spider"), form(2, 5195167, "Polar Bear")]}
    again = {"creatures": [form(2, 5195167, "Polar Bear"), form(9, 4775801, "Spider")]}
    assert not rt.steady(rt.changes(before, again))
    other = {"creatures": [form(2, 5195167, "Polar Bear"), form(9, 5194910, "Dire Wolf")]}
    assert sorted(p for p, _, _ in rt.steady(rt.changes(before, other))) == [".creatures{+}", ".creatures{-}"]


def test_a_familiar_run_that_stops_still_puts_the_owl_back_as_part_1_found_it(monkeypatch):
    """Issue 71, Nov 22: the first try stopped with the Owl switched on; the second took that as found and left it on."""
    owl = {"id": 5, "groupId": 2, "isActive": False, "name": "Ocho", "description": "", "entityTypeId": 9}
    found = {"creatures": [owl], "characterValues": []}
    dirty = {"creatures": [{**owl, "isActive": True, "name": "Pip"}], "characterValues": [], "actions": {"class": []}}
    sent, refused, missed = [], [], []

    class Sheet:
        def evaluate(self, script, args):
            sent.append(args[1])
            if refused:
                raise ConnectionError("out of reach")
            return [400 if method == "DELETE" else 200 for method, path, body in args[1]]  # (no creature type to remove: 400)

    class Seat:
        via_dm = True

        def sheet(self, seat):
            return Sheet()

        def battle(self, seat):
            return object()

        def note(self, ok, what):
            missed.append(what)

    def stops(*args):
        raise TimeoutError("stopped")

    seat = Seat()
    seat.found = {"player4": found}
    monkeypatch.setattr(rt, "connects", lambda *a: None)
    monkeypatch.setattr(rt, "record", lambda sheet: dirty)
    monkeypatch.setattr(rt, "ws_used", lambda d: 0)
    monkeypatch.setattr(rt, "caught_up", stops)
    for run in (rt.familiar, rt.wild_companion):
        sent.clear()
        try:
            run(seat)
        except TimeoutError:
            pass
        ops = {path: body for method, path, body in sent[0]}
        assert ops["creature/status"] == {"id": 5, "isActive": False}
        assert ops["creature"]["name"] == "Ocho"
    assert not missed
    refused.append(True)
    try:
        rt.familiar(seat)
    except TimeoutError:  # (what stopped the run is still what it says)
        pass
    assert len(missed) == 1  # (and the put-back that failed is a miss of its own)


# The nightly's misses, filed (issues 163 and 296, Dec 8)

class Window:
    """askdnd's count window on a stand-in page: what askdnd holds as it opens (`spent` from the `ready`th opening on)."""

    def __init__(self, ready: int | None):
        self.ready, self.opened, self.open = ready, 0, False

    @property
    def spent(self) -> bool:
        return self.ready is not None and self.opened >= self.ready


class Button:
    def __init__(self, w: Window):
        self.w = w

    def click(self, **kw):
        self.w.opened += 1
        self.w.open = True

    def count(self):
        return 1 if self.w.open else 0

    @property
    def first(self):
        return self

    def is_enabled(self):
        return self.w.spent

    def inner_text(self, **kw):
        return "1 of 2 left" if self.w.spent else "2 of 2 left"


class Page:
    def __init__(self, w: Window):
        self.w, self.keyboard = w, self

    def press(self, key):
        self.w.open = False

    def wait_for_selector(self, *a, **kw):
        assert self.w.open

    def locator(self, selector):
        return Button(self.w)

    def wait_for_timeout(self, ms):
        pass


def table(page) -> rt.Table:
    t = rt.Table(None)
    t.contexts = {"player3": type("Seat", (), {"pages": [page]})()}
    return t


def test_a_count_window_opened_before_askdnd_has_the_change_is_opened_again_until_it_offers_it_back():
    """Issue 163: opened at once after Use one, the window can still say none spent, Give one back greyed; the run
    waited 30 seconds on that button and stopped, most nights since Nov 2. It now looks again, as a person would."""
    w = Window(ready=3)
    page = Page(w)
    t = table(page)
    assert rt.offered(t, page, lambda: Button(w), rt.BACK, "Second Wind: askdnd's window offers it back")
    assert w.opened == 3 and w.open
    assert t.results == [(True, "Second Wind: askdnd's window offers it back")]


def test_a_count_window_that_never_offers_it_back_is_a_miss_not_a_stop(capsys):
    w = Window(ready=None)
    page = Page(w)
    t = table(page)
    assert not rt.offered(t, page, lambda: Button(w), rt.BACK, "Death Coil: askdnd's window offers it back", seconds=0.3)
    assert t.results == [(False, "Death Coil: askdnd's window offers it back")]
    assert "2 of 2 left" in capsys.readouterr().out  # (what askdnd's window said, for the log)


def test_undo_gone_puts_the_sheet_right_itself(monkeypatch):
    """Dec 8: riders' Focus Point, left spent on No Name (twin) when Undo's card had gone, made no-name-twin-every miss on
    20 nights. With the card gone the run puts its own change back; with it, Undo is checked as before."""
    tidied, checked = [], []
    monkeypatch.setattr(rt, "tidy", lambda t, seat, ddb=None: tidied.append((seat, ddb)) or [])
    monkeypatch.setattr(rt, "undone", lambda t, sheet, before, what, seconds=rt.SLOW: checked.append(what))
    monkeypatch.setattr(rt, "undo", lambda page: False)
    rt.undo_or_tidy(None, None, None, {}, "Stunning Strike: Undo gives it back", "player4", 173230905)
    assert tidied == [("player4", 173230905)] and not checked
    monkeypatch.setattr(rt, "undo", lambda page: True)
    rt.undo_or_tidy(None, None, None, {}, "Stunning Strike: Undo gives it back", "player4", 173230905)
    assert checked == ["Stunning Strike: Undo gives it back"] and len(tidied) == 1


def test_a_run_that_opened_a_twin_has_the_twin_put_back_after_it(monkeypatch):
    """A run that spends on a twin's sheet (riders, party-fixes, free-cast) has that sheet tidied after it, and a
    leftover is that run's miss, not the next run on the twin's."""
    twin = rt.TWINS["no-name-twin"][1]

    class Seat:
        def __init__(self):
            self.pages = []

        def new_page(self):
            return type("Sheet", (), {"url": "", "goto": lambda *a, **kw: None, "on": lambda *a: None})()

    t = rt.Table(None)
    t.contexts = {s: Seat() for s in rt.SEATS}

    def run(t, seat="player4"):
        t.sheet("player4", ddb=twin)

    tidied = []
    monkeypatch.setitem(rt.RUNS, "spends-on-a-twin", run)
    monkeypatch.setattr(rt, "tidy", lambda t, seat, ddb=None: tidied.append((seat, ddb)) or (["limited uses spent"] if ddb else []))
    t.run = "spends-on-a-twin"
    missed = rt.attempt(t, "spends-on-a-twin")
    assert tidied == [("player4", None), ("player4", twin)]
    assert missed == ["spends-on-a-twin: put back No Name (twin)'s sheet (limited uses spent)"]
    rt.attempt(t, "spends-on-a-twin")
    assert len(tidied) == 4  # (each try tidies what it opened, once)


def night(day: str, flaky=(), missed=(), via_dm: bool = False, deployed: str | None = None, at: str = "04:30",
          ran=("trah-twin-every", "familiar", "cast"), reported: bool = True) -> dict:
    """A line of logs/results.jsonl: each run's first try missed, and its second passed (`flaky`) or missed too."""
    checks = []
    for run in [*flaky, *missed]:
        checks += [{"run": run, "what": "Give one back", "ok": False}, {"run": f"{run} (again)", "what": "Give one back", "ok": run in flaky}]
    return {"at": f"{day}T{at}:00-08:00", "via_dm": via_dm, "after_deploy": deployed, "runs": sorted({*ran, *flaky, *missed}),
            "checks": checks + [{"run": "cast", "what": "x", "ok": True}], "reported": reported}


def nights(lines: list[dict], line: dict) -> list[tuple]:
    """What `line` sends, then it's kept as main() keeps it (`sent` only when reported)."""
    sends = rt.to_send(lines, line, [f"{r}: Give one back" for r in sorted(rt.missed_runs(line))])
    lines.append({**line, "sent": [f for f, *_ in sends] if line["reported"] else []})
    return sends


def test_a_run_passing_only_on_a_second_try_is_read_from_the_checks():
    assert rt.second_tries(night("2026-12-01", flaky=["trah-twin-every"], missed=["familiar"])) == {"trah-twin-every"}
    assert rt.missed_runs(night("2026-12-01", flaky=["trah-twin-every"], missed=["familiar"])) == {"familiar"}
    assert rt.second_tries({"checks": []}) == set()


def test_a_run_that_keeps_passing_only_on_a_second_try_is_filed_once_per_streak():
    """Issues 163 and 296: a second-try pass isn't sent to Sentry each night, but one that keeps happening (3 of the
    last 7 nights) is sent once, as it starts, in an issue dated when it started, so it reaches Workshop Vibes (review
    of PR 638: an issue first seen long ago never does); again only after 7 nights without it, as a new issue."""
    lines, filed = [], {}
    flaky_on = {"2026-12-01", "2026-12-03", "2026-12-05", "2026-12-06", "2026-12-07", "2026-12-20", "2026-12-21", "2026-12-22"}
    for day in [f"2026-12-{d:02}" for d in range(1, 23)]:
        sent = nights(lines, night(day, flaky=["trah-twin-every"] if day in flaky_on else []))
        nights(lines, night(day, flaky=["trah-twin-every"], via_dm=True, at="05:00") if day == "2026-12-02" else night(day, via_dm=True, at="05:00"))
        nights(lines, night(day, flaky=["trah-twin-every"], deployed="abc", at="09:00"))  # (after a deploy: not the nightly's)
        if sent:
            filed[day] = [(f, level, title) for f, level, title, _ in sent]
    assert filed == {
        "2026-12-05": [(["live-test", "part-1", "trah-twin-every", "second-try", "2026-12-01"], "warning",
                        "Live test part 1: trah-twin-every passed only on a second try on 3 of the last 7 nights")],
        "2026-12-22": [(["live-test", "part-1", "trah-twin-every", "second-try", "2026-12-20"], "warning",
                        "Live test part 1: trah-twin-every passed only on a second try on 3 of the last 7 nights")]}


def test_a_hand_run_without_sentry_never_uses_up_the_one_filing():
    """Review of PR 638: a run by hand without --sentry sends nothing, so reaching 3 of 7 there isn't having sent it."""
    lines: list[dict] = []
    for day in ["2026-12-01", "2026-12-02"]:
        assert not nights(lines, night(day, flaky=["trah-twin-every"]))
    assert nights(lines, night("2026-12-03", flaky=["trah-twin-every"], at="14:00", reported=False))  # (would send: nothing does)
    sent = nights(lines, night("2026-12-04", flaky=["trah-twin-every"]))
    assert [f for f, *_ in sent] == [["live-test", "part-1", "trah-twin-every", "second-try", "2026-12-01"]]
    assert not nights(lines, night("2026-12-05", flaky=["trah-twin-every"]))


def test_a_run_missing_night_after_night_is_one_issue_and_missing_again_later_a_new_one():
    """Review of PR 638: each miss's issue is dated its first night of misses in a row; a night it didn't run doesn't
    end them, a night it passed does."""
    lines: list[dict] = []
    dates = {}
    for day, line in [("2026-12-01", night("2026-12-01", missed=["familiar"])),
                      ("2026-12-02", night("2026-12-02", missed=["familiar"])),
                      ("2026-12-03", night("2026-12-03", ran=["cast"])),  # (familiar not run: its seat wasn't ready)
                      ("2026-12-04", night("2026-12-04", missed=["familiar"])),
                      ("2026-12-05", night("2026-12-05")),
                      ("2026-12-06", night("2026-12-06", missed=["familiar"]))]:
        dates[day] = [(f, level, title) for f, level, title, _ in nights(lines, line)]
    fam = {day: [f[-1] for f, *_ in sent] for day, sent in dates.items() if sent}
    assert fam == {"2026-12-01": ["2026-12-01"], "2026-12-02": ["2026-12-01"], "2026-12-04": ["2026-12-01"], "2026-12-06": ["2026-12-06"]}
    assert dates["2026-12-06"] == [(["live-test", "part-1", "familiar", "2026-12-06"], "error", "Live test part 1: familiar missed (familiar: Give one back)")]


def test_setup_misses_are_dated_by_every_night_not_by_the_runs():
    lines: list[dict] = []
    setup = {"run": "", "what": "setup: the DM's seat has the extension (Error)", "ok": False}
    for day in ["2026-12-01", "2026-12-02", "2026-12-03"]:
        line = night(day)
        if day != "2026-12-02":
            line["checks"].append(setup)
        sent = rt.to_send(lines, line, [setup["what"]] if day != "2026-12-02" else [])
        lines.append({**line, "sent": [f for f, *_ in sent]})
    assert [f for f, *_ in sent] == [["live-test", "part-1", "setup", "2026-12-03"]]


def test_many_runs_missing_in_one_night_is_one_issue_of_that_nights_counting_both_parts():
    """Review of PR 638: more than MANY at once was the old undated issue (ASKDND-V2-D), so the worst nights never
    reached Workshop Vibes; and part 1 and through the DM are counted together."""
    lines: list[dict] = []
    many = [f"run-{i}" for i in range(rt.MANY + 1)]
    sent = nights(lines, night("2026-12-08", missed=many, via_dm=True))
    assert [(f, level) for f, level, *_ in sent] == [(["live-test", "nightly", "many", "2026-12-08"], "error")]
    assert sent[0][2].startswith(f"Live test part 1 through the DM: {rt.MANY + 1} runs missed (")
    lines.clear()
    assert len(nights(lines, night("2026-12-09", missed=many[:5]))) == 5  # (part 1: one each)
    sent = nights(lines, night("2026-12-09", missed=many[:4], via_dm=True, at="05:00"))  # (5 + 4 is more than MANY)
    assert [f for f, *_ in sent] == [["live-test", "nightly", "many", "2026-12-09"]]  # (one issue a night, whichever part finds it: issue 363)
    lines.clear()
    assert len(nights(lines, night("2026-12-10", missed=many[:5], reported=False))) == 5  # (by hand, nothing sent: not counted)
    assert len(nights(lines, night("2026-12-10", missed=many[:4], via_dm=True, at="05:00"))) == 4


def test_broken_nights_in_a_row_are_one_many_issue_and_a_broken_night_after_a_good_one_a_new_one():
    """Re-check of PR 638: the "many" issue is dated like a run's misses, by the first of its nights in a row."""
    lines: list[dict] = []
    many = [f"run-{i}" for i in range(rt.MANY + 1)]
    dates = {}
    for day, broken in [("2026-12-01", True), ("2026-12-02", True), ("2026-12-03", False), ("2026-12-04", True)]:
        sent = nights(lines, night(day, missed=many if broken else ["familiar"]))
        dates[day] = [f[-1] for f, *_ in sent if f[2] == "many"]
    assert dates == {"2026-12-01": ["2026-12-01"], "2026-12-02": ["2026-12-01"], "2026-12-03": [], "2026-12-04": ["2026-12-04"]}


def test_after_a_deploy_counts_its_own_and_never_repeats():
    lines = [night("2026-12-01", missed=["condition"])]
    lines[0]["sent"] = [["live-test", "part-1", "condition", "2026-12-01"]]
    sent = nights(lines, night("2026-12-01", missed=["condition"], flaky=["cast"], deployed="abc123", at="09:00"))
    assert [(f, t) for f, _, t, _ in sent] == [(["live-test", "after-deploy", "condition", "2026-12-01"],
                                                 "Live test after deploying abc123: condition missed (condition: Give one back)")]


def test_each_try_of_the_alert_is_an_issue_of_its_own():
    """Review of PR 638: --try-alert proves the way to Workshop Vibes only if each try is a new issue."""
    line = night("2026-12-08", at="10:15")
    sent = rt.to_send([], line, ["try-alert: a deliberate miss, to try the alert (--try-alert)"])
    assert [f for f, *_ in sent] == [["live-test", "part-1", "try-alert", "2026-12-08T10:15:00-08:00"]]


def test_a_line_that_cant_be_read_is_left_out_not_the_whole_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert rt.past() == []
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "results.jsonl").write_text('{"at": "2026-12-01"}\n{"at": "2026-12-0\n\n[1]\n{"at": "2026-12-03"}\n')
    assert rt.past() == [{"at": "2026-12-01"}, {"at": "2026-12-03"}]


def sentry(monkeypatch) -> list[tuple]:
    import sentry_sdk

    sent: list[tuple] = []
    made: dict = {}
    clock = [0.0]
    monkeypatch.setattr(rt, "time", SimpleNamespace(monotonic=lambda: sum(clock), time=rt.time.time, sleep=rt.time.sleep))

    class Scope:
        fingerprint = level = title = None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            sent.append((self.fingerprint, self.level, self.title))

        def set_tag(self, *a):
            pass

        def set_context(self, *a):
            pass

    scope = Scope()

    def capture(title, level):
        scope.title, scope.level = title, level
        if "lost on its way" in title:
            made["transport"].on_dropped_event(None, "network_error")  # (as Sentry's sender says so, from its own thread)
        return None if "not taken" in title else "an event id"

    monkeypatch.setenv("SENTRY_DSN", "a stand-in: sentry_sdk.init is replaced")
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: made.update(kw))
    monkeypatch.setattr(sentry_sdk, "flush", lambda takes: clock.append(takes) if "too slow" in scope.title else None)
    monkeypatch.setattr(sentry_sdk, "new_scope", lambda: scope)
    monkeypatch.setattr(sentry_sdk, "capture_message", capture)
    return sent


def test_the_history_keeps_only_what_sentry_took(monkeypatch):
    """Re-check of PR 638: a send that didn't go mustn't count as filed, or a repeat would never be filed again."""
    sent = sentry(monkeypatch)
    sends = [(["live-test", "part-1", "a", "2026-12-08"], "error", "a missed", []), (["live-test", "part-1", "b", "2026-12-08"], "error", "b not taken", [])]
    # (queued isn't sent: Sentry out of reach drops it later, without a word; issue 363)
    sends += [(["live-test", "part-1", what, "2026-12-08"], "error", f"{what} missed", []) for what in ("lost on its way", "too slow", "c")]
    assert rt.report(sends, [], "log") == [["live-test", "part-1", "a", "2026-12-08"], ["live-test", "part-1", "c", "2026-12-08"]]
    assert len(sent) == 5
    import sentry_sdk

    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: (_ for _ in ()).throw(ValueError("no key")))
    assert rt.report(sends, [], "log") == []  # (and no crash: the night's line is still written)


@pytest.mark.parametrize(("status", "wait", "went"), [(200, 0.3, 1), (429, 0, 0), (200, 1.5, 0)], ids=["slow", "refused", "too-slow"])
def test_a_report_counts_once_sentry_itself_answered(monkeypatch, status, wait, went):
    """The review of issue 363: Sentry's own library, against a server here. Its flush says "pending" after 0.1 seconds,
    which an ordinary send is still busy at, so nearly every report read as lost."""
    import http.server
    import threading

    class Sentry(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            threading.Event().wait(wait)
            self.send_response(status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Sentry)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    import sentry_sdk

    monkeypatch.setenv("SENTRY_DSN", f"http://key@127.0.0.1:{server.server_port}/1")
    monkeypatch.setattr(rt, "TAKES", 1)
    try:
        assert len(rt.report([(["live-test", "part-1", "a", "2026-12-08"], "error", "a missed", [])], [], "log")) == went
    finally:
        sentry_sdk.get_global_scope().set_client(None)
        server.shutdown()


@pytest.mark.parametrize("closed", [False, True], ids=["sheet-open", "through-the-dm"])
def test_the_newest_of_ddbs_copies_is_the_sheet(monkeypatch, closed):
    """Dec 24: for minutes after a change D&D Beyond answers with the sheet as it is or as it was, turn about. A closed sheet
    read from the DM's page (`Remote`) waits and asks again too (it couldn't: two runs through the DM stopped there)."""
    new, old = {"n": 2, "dateModified": "2026-12-24T07:54:21.990853Z"}, {"n": 1, "dateModified": "2026-12-24T07:54:15.141Z"}
    answers = iter([old, new, old, old, old, old, {**new, "dateModified": "2026-12-24T07:54:21.99Z"}, {"n": 3, "dateModified": "2026-12-24T07:55:00Z"}])
    page = SimpleNamespace(evaluate=lambda js, url: {"data": next(answers)}, wait_for_timeout=lambda ms: None)
    page = rt.Remote(page, 7) if closed else page
    monkeypatch.setattr(rt, "_newest", {})
    assert [rt.record_of(page, 7)["n"] for _ in range(3)] == [2, 2, 3]


def test_only_older_copies_is_no_answer(monkeypatch):
    """A copy known to be from before a change never passes for the sheet, however often D&D Beyond sends it."""
    page = SimpleNamespace(evaluate=lambda js, url: {"data": {"dateModified": "2026-12-24T07:54:15Z"}}, wait_for_timeout=lambda ms: None)
    monkeypatch.setattr(rt, "_newest", {"7": rt.stamp({"dateModified": "2026-12-24T07:54:21Z"})})
    monkeypatch.setattr(rt, "PATIENCE", 0.05)
    with pytest.raises(RuntimeError, match="older copies"):
        rt.record_of(page, 7)


def test_a_read_between_checks_outlasts_a_spell_of_old_copies(monkeypatch):
    """Dec 24: a few seconds of old copies stopped two runs, where a check would have looked again. Inside a check one look
    stays short, so the check still ends on its own clock."""
    old, new = {"n": 1, "dateModified": "2026-12-24T07:54:15Z"}, {"n": 2, "dateModified": "2026-12-24T07:54:21Z"}
    reads = []

    def answer(js, url):
        reads.append(1)
        return {"data": new if len(reads) > rt.LOOKS * 3 else old}

    page = SimpleNamespace(evaluate=answer, wait_for_timeout=lambda ms: None)
    monkeypatch.setattr(rt, "_newest", {"7": rt.stamp(new)})
    assert rt.record_of(page, 7)["n"] == 2
    reads.clear()
    looks = []
    t = table(Page(Window(ready=1)))
    seen = t.expect("the change shows", lambda: looks.append(1) or rt.record_of(page, 7)["n"] == 2, 5)
    assert seen
    assert len(looks) == 4 and rt._checking == [False]


def test_back_as_it_was_takes_more_than_one_old_copy():
    """A copy from before the change, sent under the change's own date, says "back as it was" too: one such read (or two)
    isn't Undo having worked."""
    page = Page(Window(ready=1))
    reads = iter([True, True, False] * 40)  # (Undo broken, the old copy two times in three)
    t = table(page)
    assert not t.back("Undo puts it back", lambda: next(reads), 0.05)
    assert t.back("Undo puts it back", lambda: True, 0.05)


def test_a_check_ends_on_the_clock():
    """One look can be many reads of a slow D&D Beyond: 60 seconds is 60 seconds, not 120 looks."""
    looks = []
    t = table(Page(Window(ready=1)))
    assert not t.expect("the slot is spent", lambda: looks.append(time.sleep(0.05)), 0.2)
    assert 2 <= len(looks) <= 6


def test_a_potion_taken_off_is_waited_for(monkeypatch):
    """The next try starts on a sheet that's seen without it: an old copy's row would pass for the potion it adds."""
    potion = {"id": 5, "definition": {"name": "Potion of Climbing"}}
    copies = iter([[potion], [], [potion], *[[]] * 20])
    waited = []
    sheet = SimpleNamespace(evaluate=lambda js, args: [200], wait_for_timeout=waited.append)
    monkeypatch.setattr(rt, "record", lambda s: {"inventory": next(copies)})
    assert rt.take_off(None, "player2", sheet, {"inventory": []}, "Potion of Climbing")
    assert len(waited) == 1
    assert not rt.take_off(None, "player2", sheet, {"inventory": []}, "Potion of Climbing")


def test_a_miss_never_tried_again_is_a_warning_not_a_miss_twice_over():
    """Issue 363: a second try skipped for time (or --once) was still filed as an error, as if it had missed twice."""
    t = SimpleNamespace(results=[], tried_once=[], run="", note=lambda *a: None)
    once = night("2026-12-08", missed=["familiar", "cast"]) | {"tried_once": ["familiar"]}
    sent = {f[2]: (level, title) for f, level, title, _ in rt.to_send([], once, ["familiar: x", "cast: x"])}
    assert sent["familiar"] == ("warning", "Live test part 1: familiar missed, not tried again (familiar: x)")
    assert sent["cast"] == ("error", "Live test part 1: cast missed (cast: x)")
    tries = []
    with pytest.MonkeyPatch.context() as m:
        m.setattr(rt, "hold_seats", lambda: None)
        m.setattr(rt, "attempt", lambda t, name: tries.append(name) or ["a miss"])
        rt.run_part(t, ["familiar"], once=True)
        assert tries == ["familiar"] and t.tried_once == ["familiar"]
        rt.run_part(t, ["cast"])
        assert tries == ["familiar", "cast", "cast"] and t.tried_once == ["familiar"]


def test_each_run_that_missed_is_its_own_sentry_issue(monkeypatch):
    """Issue 163: every miss of part 1 since Nov 2 joined one issue first seen then, so a new one was never filed."""
    sent = sentry(monkeypatch)
    missed = ["trah-twin-every: 2nd-level: given back on D&D Beyond", "trah-twin-every (again): 2nd-level: given back on D&D Beyond",
              "familiar: brought back, it's on again", "setup: the DM's seat has the extension (Error)"]
    rt.report(rt.to_send([], night("2026-12-08"), missed), ["familiar"], "log")
    assert sorted(f for f, _, _ in sent) == [["live-test", "part-1", "familiar", "2026-12-08"], ["live-test", "part-1", "setup", "2026-12-08"],
                                             ["live-test", "part-1", "trah-twin-every", "2026-12-08"]]
    assert all(level == "error" for _, level, _ in sent)
    assert next(t for f, _, t in sent if f[2] == "trah-twin-every").startswith("Live test part 1: trah-twin-every missed (trah-twin-every: 2nd-level")
    sent.clear()
    rt.report(rt.to_send([], night("2026-12-08", flaky=["cast"], deployed="abc123"), []), [], "log")
    assert sent == []  # (a pass on the second try alone sends nothing: issue 296)


class Fake:
    """Anything a run touches that the test doesn't look at: every attribute, call and item is another Fake."""

    def __getattr__(self, name):
        return Fake()

    def __call__(self, *a, **kw):
        return Fake()


def test_two_windows_in_a_row_not_offering_stop_the_run():
    """Review of PR 638: a broken night's windows each waited their 30 seconds, run after run, for hours."""
    w = Window(ready=None)
    page = Page(w)
    t = table(page)
    assert not rt.offered(t, page, lambda: Button(w), rt.BACK, "Focus: askdnd's window offers it back", seconds=0.1)
    try:
        rt.offered(t, page, lambda: Button(w), rt.BACK, "Rage: askdnd's window offers it back", seconds=0.1)
        raise AssertionError("not stopped")
    except rt.Stop:
        pass
    t.offer_misses = 0
    assert not rt.offered(t, page, lambda: Button(w), rt.BACK, "Focus: askdnd's window offers it back", seconds=0.1)
    w.ready, w.opened = 1, 0
    assert rt.offered(t, page, lambda: Button(w), rt.BACK, "Rage: askdnd's window offers it back")
    assert t.offer_misses == 0  # (one that offers starts the count again)


def test_a_try_over_its_time_stops(monkeypatch):
    t = table(Page(Window(ready=None)))
    t.until = 0
    try:
        t.expect("anything", lambda: True)
        raise AssertionError("not stopped")
    except rt.Stop:
        pass

    def slow(t):  # (its try's time runs out partway)
        t.until = 0
        t.expect("anything", lambda: True)

    monkeypatch.setitem(rt.RUNS, "slow", slow)
    monkeypatch.setattr(rt, "tidy", lambda *a, **kw: [])
    t.run = "slow"
    assert rt.attempt(t, "slow") == [f"slow: stopped with Stop: over its {rt.RUN_BUDGET // 60} minutes "]
    assert t.until == float("inf")


def test_heroic_inspiration_is_put_back_when_the_window_never_offers_the_change_back(monkeypatch):
    """Review of PR 638: given in askdnd, then the window never offered to spend it: it was left given on the sheet."""
    states = iter([False, True])
    state = {"inspiration": False}
    evaluated = []

    def record(sheet):
        state["inspiration"] = next(states, state["inspiration"])
        return dict(state)

    sheet = type("Sheet", (), {"evaluate": lambda self, js, args: evaluated.append(args) or [200]})()
    t = type("T", (), {"sheet": lambda self, seat: sheet, "battle": lambda self, seat: Fake(), "expect": lambda self, *a, **kw: True})()
    offers = iter([True, False])
    monkeypatch.setattr(rt, "connects", lambda t, page: None)
    monkeypatch.setattr(rt, "record", record)
    monkeypatch.setattr(rt, "offered", lambda *a, **kw: next(offers))
    rt.inspiration(t)
    assert evaluated == [[rt.SHEETS["player2"], [["PUT", "character/inspiration", {"inspiration": False}]]]]
    # a run stopped while it's given (over its time) puts it back too
    states, offers, evaluated[:] = iter([False, True]), iter([True]), []

    def stopped(*a, **kw):
        if next(offers, None) is None:
            raise rt.Stop("over its 8 minutes")
        return True

    monkeypatch.setattr(rt, "offered", stopped)
    try:
        rt.inspiration(t)
        raise AssertionError("not stopped")
    except rt.Stop:
        pass
    assert evaluated == [[rt.SHEETS["player2"], [["PUT", "character/inspiration", {"inspiration": False}]]]]


def test_a_twins_use_not_given_back_isnt_taken_for_casts_change(monkeypatch):
    """Review of PR 638: Focus left spent (its window never offered it back) made Cast's 'spent on D&D Beyond' pass on
    the leftover; the sheet is read again first."""
    reads = iter([{"classes": [], "n": 0}, {"classes": [], "n": 1}])
    befores = []
    monkeypatch.setattr(rt, "connects", lambda t, page: None)
    monkeypatch.setattr(rt, "record", lambda sheet: next(reads))
    monkeypatch.setattr(rt, "go", lambda *a: None)
    monkeypatch.setattr(rt, "changed", lambda t, sheet, before, what, *a: befores.append((what, before["n"])))
    monkeypatch.setattr(rt, "offered", lambda *a, **kw: False)
    monkeypatch.setattr(rt, "spell_window", lambda page: None)
    monkeypatch.setattr(rt, "undo_or_tidy", lambda t, page, sheet, before, what, *a: befores.append((what, before["n"])))
    t = type("T", (), {"sheet": lambda self, seat, ddb=None: Fake(), "battle_of": lambda self, seat, name: Fake(),
                       "expect": lambda self, *a, **kw: True})()
    rt.twin(t, "trah-twin")
    assert befores == [("Second Wind: one is spent on D&D Beyond", 0), ("Cast: the slot is spent on D&D Beyond", 1),
                       ("Undo gives the slot back on D&D Beyond", 1)]


def test_a_part_over_its_time_stops_under_a_run_of_its_own_and_keeps_the_seats_held(monkeypatch, tmp_path):
    """Re-check of PR 638: the part's stop was noted under the last run's name, and filed as that run's miss. The
    seats' lock is touched before each run, so the other script never takes a busy lock for a dead one."""
    import time

    monkeypatch.chdir(tmp_path)
    (tmp_path / "logs" / ".seats-busy").mkdir(parents=True)
    os.utime(tmp_path / "logs" / ".seats-busy", (1, 1))

    def slow(t):
        time.sleep(0.2)
        t.note(False, "Give one back")

    monkeypatch.setitem(rt.RUNS, "slow-run", slow)
    monkeypatch.setitem(rt.RUNS, "next-run", lambda t: t.note(True, "x"))
    monkeypatch.setattr(rt, "PART_BUDGET", 0.1)
    monkeypatch.setattr(rt, "tidy", lambda *a, **kw: [])
    t = rt.Table(None)
    rt.run_part(t, ["slow-run", "next-run"])
    assert (tmp_path / "logs" / ".seats-busy").stat().st_mtime > 1
    assert [c["run"] for c in t.checks] == ["slow-run", "stopped"]  # (no second try once over its time)
    assert t.results[-1][1].startswith("stopped: over ") and t.results[-1][1].endswith("1 runs not tried (next-run)")
    line = {"checks": t.checks}
    assert rt.missed_runs(line) == {"slow-run", "stopped"} and rt.second_tries(line) == set()


# What the runs leave on the seats (the weekly review: issues 482 to 484)

def sheet_with(potions: int = 3, spent: int = 0, equipped: bool = True, gold: int = 5) -> dict:
    rows = [{"id": 1, "definition": {"name": "Staff of Healing"}, "quantity": 1, "equipped": equipped, "isAttuned": True, "limitedUse": {"numberUsed": spent}}]
    return {"currencies": {"gp": gold}, "inventory": rows + [{"id": 2, "definition": {"name": "Potion of Healing"}, "quantity": potions, "equipped": False}] * bool(potions)}


@pytest.mark.parametrize("was,now,ok", [
    ({}, {}, True), ({}, {"equipped": False}, False), ({}, {"spent": 1}, False), ({}, {"potions": 2}, False), ({}, {"gold": 4}, False),
    ({"potions": 1}, {}, True), ({"potions": 0}, {}, True), ({"potions": 0}, {"potions": 1}, False), ({"spent": 2}, {}, True),
], ids=["the same", "unequipped", "a charge short", "a potion short", "gold short", "topped up by a run", "stocked by a run", "one left on another's sheet", "a charge back by a Long Rest"])
def test_an_item_a_run_left_changed_is_reported(monkeypatch, was, now, ok):
    page = Page(Window(ready=1))
    t = table(page)
    t.sheet = lambda seat: page
    monkeypatch.setattr(rt, "record", lambda sheet: sheet_with(**now))
    monkeypatch.setattr(rt.Table, "back", lambda self, what, check, seconds=20: self.note(check(), what))
    rt.as_found(t, {"player2": sheet_with(**was)})
    assert [r[0] for r in t.results] == [ok]


@pytest.mark.parametrize("seat,ok", [("player2", True), ("player3", False)])
def test_only_the_stocked_seat_may_end_with_the_runs_stock(monkeypatch, seat, ok):
    """A potion Give left on another seat, 2 becoming the stock's 3, read as back as found (issue 499)."""
    page = Page(Window(ready=1))
    t = table(page)
    t.sheet = lambda seat: page
    monkeypatch.setattr(rt, "record", lambda sheet: sheet_with())
    monkeypatch.setattr(rt.Table, "back", lambda self, what, check, seconds=20: self.note(check(), what))
    rt.as_found(t, {seat: sheet_with(potions=2)})
    assert [r[0] for r in t.results] == [ok]


class Masteries:
    """Big C (twin) on stand-in pages: what askdnd shows (`shown`) and D&D Beyond's record (`held`), which can trail it."""

    def __init__(self, monkeypatch, late: tuple = ()):
        self.names = {1: "Longsword", 2: "Dagger", 3: "Spear"}
        self.shown, self.held, self.late, self.presses = [1, 2], [1, 2], list(late), 0
        self.url, self.keyboard, self.slot = "/characters/7/battle", self, None  # (no slot picked: the first)
        t = rt.Table(None)
        t.sheet = t.battle_of = lambda *a, **kw: self
        t.expect = lambda what, check, seconds=20: (t.note(bool(check()), what), t.results[-1][0])[1]
        self.t = t
        monkeypatch.setattr(rt, "connects", lambda *a: None)
        monkeypatch.setattr(rt, "go", lambda *a: None)
        monkeypatch.setattr(rt, "undo", self.undo)
        monkeypatch.setattr(rt, "record", lambda s: {"choices": {"feat": [{"componentId": rt.WEAPON_MASTERY_FEAT, "optionValue": w} for w in self.held]}})

    def made(self):
        self.presses += 1
        if self.presses not in self.late:
            self.held = list(self.shown)

    def undo(self, page):
        self.shown = [1, 2]
        self.made()
        return True

    def goto(self, *a, **kw):
        pass

    def press(self, key):
        pass

    def locator(self, selector, has_text=None):
        page, by = self, {v: k for k, v in self.names.items()}
        offered = lambda: [w for w in page.names if w not in page.shown]

        class Found:
            first = property(lambda self: self)

            def count(self):
                return len(offered()) if "option" in selector else int(has_text is None or by[has_text] in page.shown)

            def get_attribute(self, name):
                return str(offered()[0])

            def inner_text(self):
                return page.names[int(selector.split('value="')[1].split('"')[0])] + " · Sap"

            def select_option(self, to):
                page.to = int(to)

            def click(self, **kw):
                if "slots" in selector:
                    page.slot = by[has_text]
                elif "data-use-go" in selector:
                    page.shown = [page.to if w == (page.slot or page.shown[0]) else w for w in page.shown]
                    page.slot = None
                    page.made()
        return Found()


def test_a_mastery_change_shown_late_is_put_back_by_the_next_try(monkeypatch):
    """The first try stopped without the weapon it replaced, and the next took the changed sheet for the twin's own."""
    m = Masteries(monkeypatch, late=(1,))
    rt.mastery(m.t)
    assert m.t.left and [r[0] for r in m.t.results][-1] is False
    m.held = list(m.shown)  # (it shows after all, over a minute later)
    rt.mastery(m.t)
    assert m.held == [1, 2] and not m.t.left


def test_a_mastery_undo_shown_late_isnt_put_back_a_second_time(monkeypatch):
    """askdnd has the weapon back already: the run looked for one it no longer shows, and missed twice."""
    m = Masteries(monkeypatch, late=(2,))
    rt.mastery(m.t)
    assert m.presses == 2 and m.shown == [1, 2] and m.t.left  # (waited for, never pressed again)
    m.held = [1, 2]
    rt.mastery(m.t)
    assert m.held == [1, 2] and not m.t.left and m.presses == 4


def test_a_leftover_potion_takes_only_its_own_bonuses_from_what_part_1_found(monkeypatch):
    """Dec 29: its climbing bonuses went with it and were reported as left changed; before that, taking the whole sheet
    again hid what earlier runs had left (issue 482)."""
    left = {"id": 9, "definition": {"id": 77, "name": "Potion of Climbing"}, "quantity": 1}
    found = {"currencies": {"gp": 5}, "inventory": [left], "modifiers": {"item": [{"id": "434", "componentId": 77}, {"id": "615", "componentId": 5246}]}}
    page = Page(Window(ready=1))
    t = table(page)
    t.found, t.sheet, t.battle = {"player2": found}, lambda *a: page, lambda *a: page
    monkeypatch.setattr(rt, "connects", lambda *a: None)
    monkeypatch.setattr(rt, "cid_of", lambda page: "7")
    monkeypatch.setattr(rt, "record", lambda sheet: {"currencies": {"gp": 4}, "inventory": [left]})
    monkeypatch.setattr(rt, "take_off", lambda *a: True)
    monkeypatch.setattr(rt, "browse", lambda *a: (_ for _ in ()).throw(TimeoutError("enough")))
    with pytest.raises(TimeoutError):
        rt.remove_used(t)
    assert found["currencies"] == {"gp": 5} and [m["id"] for m in found["modifiers"]["item"]] == ["615"]
