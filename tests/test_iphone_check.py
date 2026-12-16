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
    assert len(reported) == 1 and "couldn't run" in reported[0][0] and "didn't answer" in reported[0][0]
