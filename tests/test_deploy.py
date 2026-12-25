"""Deploying (docs/SETUP_LOG.md, 2026-10-24): the nightly backup service rebuilds only when a file it runs changes
(deploy_check.BACKUP_WATCH, its Railway watch paths), and scripts/deploy_check.py retries Railway's own build-machine
errors."""

import importlib.util
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


def _deploy_check():
    spec = importlib.util.spec_from_file_location("deploy_check", ROOT / "scripts" / "deploy_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_backup_service_rebuilds_when_anything_it_runs_changes():
    """Every app module the backup script loads is on the watch list, so a change to one rebuilds the backup service
    (a new column in app/models.py must reach the nightly backup)."""
    watched = set(_deploy_check().BACKUP_WATCH)
    code = ("import importlib.util, sys; sys.argv = ['x', '--help']; s = importlib.util.spec_from_file_location('b', 'scripts/backup_db.py');"
            "m = importlib.util.module_from_spec(s)\ntry: s.loader.exec_module(m)\nexcept SystemExit: pass\n"
            "print('\\n'.join(sorted(v.__file__ for k, v in sys.modules.items() if (k == 'app' or k.startswith('app.')) and getattr(v, '__file__', None))))")
    loaded = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    missing = [str(Path(f).relative_to(ROOT)) for f in loaded if str(Path(f).relative_to(ROOT)) not in watched]
    assert not missing, f"Add to BACKUP_WATCH in scripts/deploy_check.py, then run it with --set-backup-watch: {missing}"


def test_only_railways_own_build_errors_are_retried():
    check = _deploy_check()
    assert check.railway_glitch('Build Failed: build daemon returned an error < listing workers for Build: failed to list workers >')
    assert check.railway_glitch("Build Failed: build daemon returned an error < failed to solve: frontend grpc server closed unexpectedly >")
    assert check.railway_glitch("🚂 All aboard, next stop: builder v4")  # a build that never started
    assert not check.railway_glitch("error: Failed to install: pillow==99 not found")  # our own mistake: no retry
    assert not check.railway_glitch("sqlalchemy.exc.ProgrammingError: column users.dice does not exist")


def test_a_railway_glitch_is_built_again_and_our_own_failure_is_not(monkeypatch):
    check = _deploy_check()
    monkeypatch.setattr(check.time, "sleep", lambda s: None)
    monkeypatch.setattr(check, "say", lambda text: None)
    meta = {"commitHash": "abc1234def"}
    history = [[{"id": "d1", "status": "FAILED", "createdAt": "2026-10-24T01:00:00Z", "meta": meta}]]
    calls = []

    def run(*cmd, check=True):
        calls.append(cmd[:3])
        if cmd[:3] == ("railway", "redeploy", "--service"):  # the retry builds again and succeeds
            history.append(history[-1] + [{"id": "d2", "status": "SUCCESS", "createdAt": "2026-10-24T01:05:00Z", "meta": meta}])
        if cmd[:3] == ("railway", "logs", "--build"):
            return "Build Failed: build daemon returned an error < failed to list workers >" if cmd[3] == "d1" else ""
        return ""

    monkeypatch.setattr(check, "run", run)
    monkeypatch.setattr(check, "deployments", lambda service: history[-1])
    assert check.follow("askdnd-v2", "abc1234", appear=60)
    assert ("railway", "redeploy", "--service") in calls
    # Our own failure (a missing package): no retry, and it reports failure
    calls.clear()
    history[:] = [[{"id": "d3", "status": "FAILED", "createdAt": "2026-10-24T02:00:00Z", "meta": meta}]]
    monkeypatch.setattr(check, "run", lambda *cmd, check=True: (calls.append(cmd[:3]), "error: No solution found for pillow==99")[1])
    assert not check.follow("askdnd-v2", "abc1234", appear=60)
    assert ("railway", "redeploy", "--service") not in calls


def test_beta_gets_a_moment_to_switch_over(monkeypatch):
    """Right after a deploy, beta can miss once while the new copy takes over; that isn't "beta is down"."""
    import urllib.request

    answers = iter([OSError("switching over"), OSError("still switching"), 200])

    class Page:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout):
        got = next(answers)
        if isinstance(got, Exception):
            raise got
        return Page()

    deploy_check = _deploy_check()
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(deploy_check.time, "sleep", lambda s: None)
    assert deploy_check.beta_answers()
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: (_ for _ in ()).throw(OSError("down")))
    assert not deploy_check.beta_answers(tries=3)


def test_the_browser_tests_image_matches_playwright():
    """The browser tests run in Playwright's image (.github/workflows/tests.yml), whose Chromium fits one Playwright
    version: upgrading Playwright in uv.lock means moving the image's tag with it."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    lock = re.search(r'name = "playwright"\nversion = "([\d.]+)"', (root / "uv.lock").read_text()).group(1)
    image = re.search(r"mcr\.microsoft\.com/playwright/python:v([\d.]+)-", (root / ".github/workflows/tests.yml").read_text()).group(1)
    assert image == lock, f"tests.yml uses Playwright's v{image} image but uv.lock has Playwright {lock}"


def test_every_browser_test_file_runs_in_exactly_one_part():
    """The browser tests run in parts side by side (.github/workflows/tests.yml's matrix, each part's `files`); moving a
    file from one part to another (issue 291: every roll beside the extension) must neither drop it nor run it twice."""
    import re

    every = {p.relative_to(ROOT).as_posix() for p in (ROOT / "tests" / "browser").glob("test_*.py")}
    runs: list[str] = []
    for line in re.findall(r"^\s+files: (.+)$", (ROOT / ".github/workflows/tests.yml").read_text(), re.M):
        words = line.split()
        ignored = {w.removeprefix("--ignore=") for w in words if w.startswith("--ignore=")}
        for w in words:
            if w.startswith("--"):
                continue
            runs += sorted(f for f in every if f.startswith(w.rstrip("/") + "/") and f not in ignored) if w == "tests/browser" else [w]
    assert sorted(runs) == sorted(every), f"run twice or never: {sorted(set(runs) ^ every) or [f for f in runs if runs.count(f) > 1]}"


def test_every_file_is_either_run_by_beta_or_never_needs_a_deploy():
    """beta rebuilds only when something it runs changes (deploy_check.APP_WATCH, its Railway watch paths): every file in
    git is either watched or in NOT_RUN, so a new folder the app needs can't be left out by accident."""
    check = _deploy_check()
    watched = [p.removesuffix("**") for p in check.APP_WATCH]
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    loose = [f for f in files if not any(f == w or (w.endswith("/") and f.startswith(w)) for w in watched + check.NOT_RUN)]
    assert not loose, f"Add each to APP_WATCH (then --set-app-watch) or NOT_RUN in scripts/deploy_check.py: {loose[:10]}"
    assert not set(check.BACKUP_WATCH) - {f for f in files if any(f == w or f.startswith(w) for w in watched)}  # (the backup builds from the same files)


def test_a_skipped_deploy_that_changes_what_a_service_runs_is_noticed(monkeypatch):
    """Nov 7: Railway skipped PR 261 (its first tests failed) and the check said "nothing it runs changed"."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("deploy_check", Path(__file__).resolve().parent.parent / "scripts" / "deploy_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "run", lambda *cmd, check=True: "app/unwatched.py\ndocs/roadmap.html\n")
    assert mod.changes_what_it_runs("askdnd-v2", "abc") and not mod.changes_what_it_runs("askdnd-backup", "abc")
    assert mod.changes_what_it_runs("askdnd-worker", "abc")
    monkeypatch.setattr(mod, "run", lambda *cmd, check=True: "docs/roadmap.html\ntests/test_x.py\n")
    assert not mod.changes_what_it_runs("askdnd-v2", "abc")


@pytest.mark.parametrize(("left", "worker_says", "code"), [("", "abc1234", 0), ("askdnd-v2", "abc1234", 1), ("askdnd-worker", "abc1234", 1),
                                                           ("askdnd-backup", "abc1234", 1), ("", "old5678", 1), ("", "", 1)],
                         ids=["all-new", "app-left", "worker-left", "backup-left", "worker-says-older", "worker-silent"])
def test_every_service_that_runs_askdnd_is_followed(monkeypatch, left, worker_says, code):
    """Issue 449 (Dec 24): the worker, skipped with the app, stayed on the older version for 10 hours: only the app was
    built again. One left behind fails the check, and so does a worker that says it runs another version."""
    mod, followed = _deploy_check(), []
    monkeypatch.setattr("sys.argv", ["deploy_check.py", "--sha", "abc1234", "--no-ci"])
    monkeypatch.setattr(mod, "run", lambda *cmd, check=True: "")
    monkeypatch.setattr(mod, "say", lambda text: None)
    monkeypatch.setattr(mod, "beta_answers", lambda: True)
    monkeypatch.setattr(mod, "version", lambda want="", worker=False: worker_says if worker else want)
    monkeypatch.setattr(mod, "for_commit", lambda service, sha: {"status": "SUCCESS"})
    monkeypatch.setattr(mod, "follow", lambda service, sha, appear: followed.append(service) or service != left)
    with pytest.raises(SystemExit) as ended:
        mod.main()
    assert followed == ["askdnd-v2", "askdnd-worker", "askdnd-backup"] and ended.value.code == code


def _railway(monkeypatch, *history, newer=False, rebuilt=None):
    """The deploy check over a made-up Railway: its deploys, and what building from source adds."""
    mod, deploys, built = _deploy_check(), list(history), []

    def run(*cmd, check=True):
        if cmd[:2] == ("railway", "redeploy"):
            built.append(cmd[3])
            deploys.extend(rebuilt or [])
        return "app/main.py\n" if cmd[:2] == ("git", "diff") else ""

    clock = iter(range(0, 10**6, 100))
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod.time, "time", lambda: next(clock))
    monkeypatch.setattr(mod, "run", run)
    monkeypatch.setattr(mod, "say", lambda text: None)
    monkeypatch.setattr(mod, "deployments", lambda service: deploys)
    monkeypatch.setattr(mod, "runs_newer", lambda service, sha: newer)
    return mod, built


def _deploy(status, at, sha="abc1234def"):
    return {"id": at, "status": status, "createdAt": at, "meta": {"commitHash": sha}}


def test_a_worker_railway_skipped_is_built_from_source(monkeypatch):
    """The Dec 24 case itself (issue 449): skipped as the tests failed at first, though it changes what the worker runs."""
    old, skipped = _deploy("SUCCESS", "1", "0ld"), _deploy("SKIPPED", "2")
    mod, built = _railway(monkeypatch, old, skipped, rebuilt=[_deploy("SUCCESS", "3")])
    assert mod.follow("askdnd-worker", "abc1234", appear=60) and built == ["askdnd-worker"]
    mod, built = _railway(monkeypatch, old, skipped)  # (the build never appears)
    assert not mod.follow("askdnd-worker", "abc1234", appear=60) and built == ["askdnd-worker"]


def test_a_later_merge_this_copy_hasnt_heard_of_counts_as_newer(monkeypatch, tmp_path):
    """Issue 456, on real repositories: a merge made during the long wait for the tests isn't in this copy until fetched."""
    import subprocess

    def git(where, *args):
        return subprocess.run(["git", "-C", str(where), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    far, here = tmp_path / "far", tmp_path / "here"
    far.mkdir()
    git(far, "init", "-q", "-b", "main")
    git(far, "commit", "-q", "--allow-empty", "-m", "ours")
    ours = git(far, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", str(far), str(here))
    git(far, "commit", "-q", "--allow-empty", "-m", "later")
    later = git(far, "rev-parse", "HEAD")
    mod = _deploy_check()
    monkeypatch.chdir(here)
    monkeypatch.setattr(mod, "last_built", lambda service: later)
    assert mod.runs_newer("askdnd-worker", ours)
    monkeypatch.setattr(mod, "last_built", lambda service: ours)
    assert not mod.runs_newer("askdnd-worker", later)


def test_no_deploy_at_all_is_a_miss_for_the_worker_only(monkeypatch):
    """Every merge builds the worker, so no deploy means it was left behind; the backup service starts one only when a file
    it runs changed. One already on a newer version is neither built again nor a miss."""
    mod, built = _railway(monkeypatch)
    assert mod.follow("askdnd-backup", "abc1234", appear=60) and not mod.follow("askdnd-worker", "abc1234", appear=60)
    mod, built = _railway(monkeypatch, _deploy("SKIPPED", "2"), newer=True)
    assert mod.follow("askdnd-worker", "abc1234", appear=60) and built == []


def test_the_one_skipped_security_warning_still_has_its_reason():
    """pip-audit skips CVE-2026-137940 (Brett's yes, 2026-12-23): Pillow's ImageMath can crash on a made-up picture, no
    Pillow without it was out, and nothing askdnd runs uses ImageMath. When this fails, take --ignore-vuln out of
    .github/workflows/tests.yml and delete this test; keep both (naming the new version here) only if the scan still
    finds the warning."""
    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text()
    assert re.findall(r"--ignore-vuln[ =](\S+)", workflow) == ["CVE-2026-137940"]
    locked = {p["name"]: p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"] if "version" in p}
    assert locked["pillow"] == "13.0.0", "A new Pillow: its fix may be in, so the scan may need no skip"
    code = [f for folder in ("app", "scripts", "transcript_filter") for f in (ROOT / folder).rglob("*.py")]
    assert len(code) > 50 and not [str(f) for f in code if "ImageMath" in f.read_text()]
