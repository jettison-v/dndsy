"""Mutation testing on one module of core logic (foundations F8, docs/plans/2026-11-13-engineering-practices.md).

    uv run python scripts/mutation.py access        # app/access.py
    uv run python scripts/mutation.py roll_plan     # app/roll_plan.py

mutmut puts small deliberate bugs into the module, one at a time (a > made >=, a True made False, a key renamed), and
runs the tests that reach it; each bug the tests don't notice "survived": a missing test, or a change nobody could see
(wording, which the tests don't pin on purpose: CLAUDE.md, markers not text). It lists the survivors with what changed.
Slow (minutes to an hour a module): run it by hand on the module you're changing, never in CI. Its working copy is
mutants/ (ignored by git), made fresh each run. Never reports to Sentry or uses the local copy of beta.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

CORE = ("access", "roll_plan", "hit_points", "rules_book", "measure", "areas", "fog", "coins", "initiative", "conditions", "death_saves")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in CORE:
        print(f"Which module? One of: {', '.join(CORE)}")
        return 2
    module = sys.argv[1]
    problem = unready()
    if problem:
        print(problem)
        return 2
    # (OBJC_DISABLE_INITIALIZE_FORK_SAFETY: macOS aborts a forked test process that touches its own system libraries,
    # which crashed 54 runs; mutmut forks one per bug)
    env = {**os.environ, "SENTRY_DSN": "", "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES", "TEST_DATABASE_URL": os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://localhost/askdnd_test_mutation")}
    # a fresh copy each run: mutmut keeps its old copy of what isn't Python (templates, data), so a template changed since
    # failed its first full test run and nothing was tested (Nov 14)
    shutil.rmtree(Path(__file__).resolve().parent.parent / "mutants", ignore_errors=True)
    ran = subprocess.run(["uv", "run", "mutmut", "run", "--max-children", "4", f"app.{module}.*"], env=env, check=False)
    if ran.returncode:  # (its clean first run failed, so no bug was planted: "0 survived" would read as a pass; run 4 of
        print(f"\nNothing was tested: mutmut's first full run failed (exit {ran.returncode}), see above.")  # Test the tests)
        return 1
    # (--all: without it mutmut lists only what wasn't caught, so the caught bugs read as none and every run with a
    # survivor said "Nothing was really tested", issue 293)
    out = subprocess.run(["uv", "run", "mutmut", "results", "--all", "true"], env=env, capture_output=True, text=True).stdout
    by = tally(out, module)
    problem = verdict(by, module)
    if problem:
        print(f"\n{problem}")
        return 1
    survived, untested = by.get("survived", []), by.get("no tests", [])
    print(f"\napp/{module.replace('.', '/')}.py: {caught(by)} planted bugs caught, {len(survived)} survived, "
          f"{len(untested)} in code no test reaches")
    for name in survived:
        diff = subprocess.run(["uv", "run", "mutmut", "show", name], env=env, capture_output=True, text=True).stdout
        changed = [d for d in diff.splitlines() if d.startswith(("+ ", "- "))]
        print(f"  {name}\n    " + "\n    ".join(changed[:4]))
    if untested:  # (by function: every bug planted in one that no test calls is the same missing test)
        print("  No test reaches: " + ", ".join(sorted({n.rsplit("__mutmut_", 1)[0] for n in untested})))
    return 0


def unready() -> str:
    """What stops the tests running in mutmut's copy, said before it's made (empty when nothing does). The party's saved
    sheets must open: without FIXTURES_KEY (a fresh worktree has no .env) every test failed to load and mutmut said only
    "Failed to run pytest" (issue 170). Unlocked here, so its copy of tests/ has them."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("askdnd_fixtures", Path(__file__).resolve().parent / "fixtures.py")
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    try:
        fixtures.ready()
    except fixtures.NoKey as e:
        return f"Nothing was tested: {e}"
    return ""


# Caught: a test failed on it, it ran past its time limit (a bug that loops), or the types refused it
CAUGHT = ("killed", "timeout", "caught by type check")


def tally(results: str, module: str) -> dict[str, list[str]]:
    """`mutmut results --all true` (a line each, "    app.access.x_allows__mutmut_3: killed"): this module's, by status."""
    by: dict[str, list[str]] = {}
    for line in results.splitlines():
        name, said, status = line.strip().rpartition(": ")
        if said and name.startswith(f"app.{module}."):
            by.setdefault(status, []).append(name)
    return by


def caught(by: dict[str, list[str]]) -> int:
    return sum(len(by.get(s, ())) for s in CAUGHT)


def verdict(by: dict[str, list[str]], module: str) -> str:
    """Why this run's numbers can't be read as a result (empty when they can): a run that caught nothing at all tested
    nothing (run 4 of Test the tests: 0 of 233, the tests never ran against them), and one that left bugs unchecked
    stopped early; either would read "0 survived" as a pass."""
    planted = sum(len(v) for v in by.values())
    if not planted:
        return f"Nothing was tested: mutmut lists no planted bugs in app/{module}.py."
    if by.get("not checked"):
        return f"The run stopped early: {len(by['not checked'])} of {planted} planted bugs weren't checked. Run it again."
    unjudged = {s: len(v) for s, v in by.items() if s not in (*CAUGHT, "survived", "no tests", "skipped")}
    if unjudged:  # (suspicious, segfault, interrupted: the run crashed on them, so they were never judged)
        return ("Some planted bugs were never judged (" + ", ".join(f"{n} {s}" for s, n in sorted(unjudged.items()))
                + f" of {planted}): the run crashed on them. Run it again.")
    if not caught(by):
        return f"Nothing was really tested: none of the {planted} planted bugs was caught, so the tests didn't run against them."
    return ""


if __name__ == "__main__":
    sys.exit(main())
