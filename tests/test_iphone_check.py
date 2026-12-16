"""The Mac Mini's nightly iPhone check (scripts/iphone_check.py): what it does when the simulator stops answering."""

import subprocess
import sys

import pytest

from scripts import iphone_check


def test_a_command_that_doesnt_answer_is_said_not_waited_on():
    with pytest.raises(iphone_check.Stalled):
        iphone_check.sh(sys.executable, "-c", "import time; time.sleep(5)", seconds=0.2)


def test_a_stall_before_any_device_still_reaches_sentry(monkeypatch):
    """Issue 397: listing the simulators or closing the seats sits outside the devices' own tries; a stall there ended
    the check before it reported, while the nightly said to look in Sentry."""
    reported = []
    monkeypatch.setattr(iphone_check, "APPIUM", iphone_check.HERE)  # (it exists)
    monkeypatch.setattr(iphone_check.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))

    def stalls(*a):
        raise iphone_check.Stalled("xcrun simctl list didn't answer in 300 seconds")

    monkeypatch.setattr(iphone_check, "run", stalls)
    monkeypatch.setattr(iphone_check, "report", reported.append)
    monkeypatch.setattr(sys, "argv", ["iphone_check.py", "--sentry"])
    assert iphone_check.main() == 1
    assert len(reported) == 1 and len(reported[0]) == 1 and "Stalled" in reported[0][0]  # (the one problem, by its kind)


class _Safari:
    def __init__(self, udid):
        pass

    def go(self, url):
        pass

    def js(self, *a):
        return None

    def quit(self):
        pass


def _one_night(monkeypatch, tmp_path, stalls_on: str) -> tuple[list[str], list[tuple]]:
    """`run` over two devices with everything but the simulator's commands stood in; `stalls_on` is the simctl command
    that doesn't answer. Returns the problems and every command run."""
    import contextlib

    import playwright.sync_api

    ran = []

    def sh(*args, **kw):
        ran.append(args)
        if stalls_on in args:
            raise iphone_check.Stalled(f"xcrun simctl {stalls_on} didn't answer in 300 seconds")
        return ""

    monkeypatch.setattr(iphone_check, "sh", sh)
    (tmp_path / "layout_check.js").write_text("")
    monkeypatch.setattr(iphone_check, "HERE", tmp_path)  # (the Mini's folder: its layout check beside the script)
    monkeypatch.setattr(iphone_check, "SHOTS", tmp_path / "shots")
    monkeypatch.setattr(iphone_check, "simulators", lambda: {k: {"udid": k, "name": k} for k in ("small", "ipad")})
    monkeypatch.setattr(iphone_check, "start_appium", lambda mode: subprocess.Popen([sys.executable, "-c", "pass"]))
    monkeypatch.setattr(iphone_check, "appium_answers", lambda: True)
    monkeypatch.setattr(iphone_check, "Safari", _Safari)
    monkeypatch.setattr(iphone_check, "seat_cookie", lambda seat, p: {})
    monkeypatch.setattr(iphone_check, "sign_in", lambda safari, seat, p: None)
    monkeypatch.setattr(iphone_check, "PAGES", {"dm": []})
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: contextlib.nullcontext(None))
    return iphone_check.run(["small", "ipad"], ["dm"]), ran


def test_after_a_stall_the_stuck_simulator_isnt_waited_on_again(monkeypatch, tmp_path):
    """Issue 397: a device whose simulator stops answering isn't shut down (another five minutes) nor tried again, and
    the devices after it are listed as not tried."""
    problems, ran = _one_night(monkeypatch, tmp_path, "boot")
    assert [a[2] for a in ran] == ["boot"]  # (no shutdown, no second try, nothing for the iPad)
    assert len(problems) == 2 and problems[1].startswith("ipad")


def test_a_stall_shutting_down_the_last_device_is_reported(monkeypatch, tmp_path):
    """The review of #652: the last device's shutdown stalling, after its pages passed, is still the night's problem."""
    problems, ran = _one_night(monkeypatch, tmp_path, "shutdown")
    assert [a[2] for a in ran] == ["boot", "bootstatus", "shutdown"] and len(problems) == 2  # (small's, then the iPad not tried)
