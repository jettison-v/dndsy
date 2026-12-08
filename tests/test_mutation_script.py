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


def test_a_module_is_its_own_lines_only():
    """app.access's lines, never app.access_chart's (a module whose name starts the same)."""
    by = mutation.tally("    app.access_chart.x_draw__mutmut_1: killed\n", "access")
    assert by == {}
