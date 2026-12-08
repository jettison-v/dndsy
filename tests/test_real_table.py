"""The live test's reading of D&D Beyond's record (scripts/real_table.py, run on the Mac Mini): a run's change is seen,
and D&D Beyond's own rebuilding after a save isn't taken for one (Nov 10: the twins' give-back checks missed on it)."""
import copy
import os
import sys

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


def night(day: str, flaky=(), missed=(), via_dm: bool = False, deployed: str | None = None) -> dict:
    """A line of logs/results.jsonl: each run's first try missed, and its second passed (`flaky`) or missed too."""
    checks = []
    for run in [*flaky, *missed]:
        checks += [{"run": run, "what": "Give one back", "ok": False}, {"run": f"{run} (again)", "what": "Give one back", "ok": run in flaky}]
    return {"at": f"{day}T04:30:00-08:00", "via_dm": via_dm, "after_deploy": deployed, "checks": checks + [{"run": "cast", "what": "x", "ok": True}]}


def test_a_run_passing_only_on_a_second_try_is_read_from_the_checks():
    assert rt.second_tries(night("2026-12-01", flaky=["trah-twin-every"], missed=["familiar"])) == {"trah-twin-every"}
    assert rt.second_tries({"checks": []}) == set()


def test_a_run_that_keeps_passing_only_on_a_second_try_is_filed_once():
    """Issues 163 and 296: a second-try pass isn't sent to Sentry each night, but one that keeps happening (3 of the
    last 7 nights) is sent once, as it starts, and from there filed in Workshop Vibes; again only once it stopped."""
    lines, filed = [], {}
    flaky_on = {"2026-12-01", "2026-12-03", "2026-12-05", "2026-12-06", "2026-12-07", "2026-12-20", "2026-12-21", "2026-12-22"}
    for day in [f"2026-12-{d:02}" for d in range(1, 23)]:
        lines.append(night(day, flaky=["trah-twin-every"] if day in flaky_on else []))
        lines.append(night(day, flaky=["trah-twin-every"], via_dm=True) if day == "2026-12-02" else night(day, via_dm=True))
        lines.append(night(day, flaky=["trah-twin-every"], deployed="abc"))  # (after a deploy: not the nightly's)
        got = rt.kept_trying(lines, False, rt.second_tries(lines[-3]))
        if got:
            filed[day] = got
    # Dec 5 is the third night in seven, then not every night after; it stopped, and Dec 22 is a third again
    assert filed == {"2026-12-05": {"trah-twin-every": 3}, "2026-12-22": {"trah-twin-every": 3}}
    assert rt.kept_trying(lines, True, {"trah-twin-every"}) == {}  # (through the DM counts its own nights)


def sentry(monkeypatch) -> list[tuple]:
    import sentry_sdk

    sent: list[tuple] = []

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

    monkeypatch.setenv("SENTRY_DSN", "a stand-in: sentry_sdk.init is replaced")
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: None)
    monkeypatch.setattr(sentry_sdk, "flush", lambda *a: None)
    monkeypatch.setattr(sentry_sdk, "new_scope", lambda: scope)
    monkeypatch.setattr(sentry_sdk, "capture_message", capture)
    return sent


def test_each_run_that_missed_is_its_own_sentry_issue(monkeypatch):
    """Issue 163: every miss of part 1 since Nov 2 joined one issue first seen then, so a new one was never filed."""
    sent = sentry(monkeypatch)
    rt.report(["trah-twin-every: 2nd-level: given back on D&D Beyond", "trah-twin-every (again): 2nd-level: given back on D&D Beyond",
               "familiar: brought back, it's on again", "setup: the DM's seat has the extension (Error)"], ["familiar"], "log")
    assert sorted(f for f, _, _ in sent) == [["live-test", "part-1", "familiar"], ["live-test", "part-1", "setup"],
                                             ["live-test", "part-1", "trah-twin-every"]]
    assert all(level == "error" for _, level, _ in sent)
    assert next(t for f, _, t in sent if f[-1] == "trah-twin-every").startswith("Live test part 1: trah-twin-every missed (trah-twin-every: 2nd-level")


def test_many_runs_missing_at_once_is_one_issue_and_a_repeat_second_try_a_warning(monkeypatch):
    sent = sentry(monkeypatch)
    rt.report([f"run-{i}: missed" for i in range(rt.MANY + 1)], [], "log", via_dm=True, repeats={"cole-twin-every": 3})
    assert [(f, level) for f, level, _ in sent] == [(["live-test", "part-1-via-dm"], "error"),
                                                    (["live-test", "part-1-via-dm", "cole-twin-every", "second-try"], "warning")]
    sent.clear()
    rt.report([], [], "log", deployed="abc123")
    assert sent == []  # (a pass on the second try alone sends nothing: issue 296)
