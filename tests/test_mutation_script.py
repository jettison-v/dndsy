"""scripts/mutation.py reads mutmut's results right (foundations F8): what was caught counts as tested (issue 293: mutmut
lists only what survived unless asked for all, so a run with a survivor said "Nothing was really tested"), and a run
that caught nothing, or stopped early, never reads as a pass."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("mutation", Path(__file__).parent.parent / "scripts" / "mutation.py")
mutation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mutation)

# As `mutmut results --all true` prints them (another module's lines among them)
RESULTS = """    app.access.x_allows__mutmut_1: killed
    app.access.x_allows__mutmut_2: survived
    app.access.x_allows__mutmut_3: timeout
    app.access.x_is_dm__mutmut_1: no tests
    app.access.x_is_dm__mutmut_2: no tests
    app.roll_plan.x_plan__mutmut_1: survived
"""


def test_caught_bugs_count_as_tested_beside_a_survivor():
    by = mutation.tally(RESULTS, "access")
    assert by == {"killed": ["app.access.x_allows__mutmut_1"], "survived": ["app.access.x_allows__mutmut_2"],
                  "timeout": ["app.access.x_allows__mutmut_3"],
                  "no tests": ["app.access.x_is_dm__mutmut_1", "app.access.x_is_dm__mutmut_2"]}
    assert mutation.caught(by) == 2  # (a timeout is caught: the bug looped)
    assert mutation.verdict(by, "access") == ""


def test_a_run_that_caught_nothing_or_stopped_early_is_never_a_pass():
    assert "Nothing was really tested" in mutation.verdict(mutation.tally(RESULTS, "roll_plan"), "roll_plan")
    assert "Nothing was tested" in mutation.verdict(mutation.tally(RESULTS, "fog"), "fog")
    stopped = mutation.tally(RESULTS + "    app.access.x_allows__mutmut_4: not checked\n", "access")
    assert "stopped early" in mutation.verdict(stopped, "access")


def test_without_the_sheets_key_it_says_so_before_running_anything(monkeypatch, tmp_path):
    """Issue 170: in a checkout without .env (a fresh worktree) the party's saved sheets stay locked, every test in
    mutmut's copy failed to load, and mutmut said only "Failed to run pytest". It says why first, and runs nothing."""
    monkeypatch.delenv("FIXTURES_KEY", raising=False)
    import shutil

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(Path(mutation.__file__), scripts / "mutation.py")
    shutil.copy(Path(mutation.__file__).parent / "fixtures.py", scripts / "fixtures.py")
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    (tmp_path / "tests" / "fixtures" / "ddb.locked").write_bytes(b"locked")  # (no readable copies, no .env beside it)
    spec = importlib.util.spec_from_file_location("mutation_elsewhere", scripts / "mutation.py")
    elsewhere = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(elsewhere)
    monkeypatch.setattr(elsewhere.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran mutmut")))
    monkeypatch.setattr(elsewhere.sys, "argv", ["mutation.py", "access"])
    assert "FIXTURES_KEY" in elsewhere.unready()
    assert elsewhere.main() == 2


def test_a_module_is_its_own_lines_only():
    """app.access's lines, never app.access_chart's (a module whose name starts the same)."""
    by = mutation.tally("    app.access_chart.x_draw__mutmut_1: killed\n", "access")
    assert by == {}


def test_a_run_that_crashed_on_some_bugs_is_never_a_pass():
    """Bugs mutmut couldn't judge (suspicious, segfault, interrupted) aren't caught or survived: the run says so."""
    by = {"killed": ["app.coins.x__mutmut_1"], "suspicious": ["app.coins.x__mutmut_2"], "segfault": ["app.coins.x__mutmut_3"]}
    said = mutation.verdict(by, "coins")
    assert "never judged" in said and "1 suspicious" in said and "1 segfault" in said
    assert mutation.verdict({"killed": ["a"], "survived": ["b"], "skipped": ["c"]}, "coins") == ""
