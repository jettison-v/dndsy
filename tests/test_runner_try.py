"""The Mac Mini's try at a runner check (scripts/runner_try.py): what it says when it can't send. Nothing is sent here."""

import importlib.util
import io
import urllib.error
from pathlib import Path

import pytest

from tests.table_setup import plain_id

spec = importlib.util.spec_from_file_location("runner_try", Path(__file__).parents[1] / "scripts" / "runner_try.py")
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)


def _answers(monkeypatch, with_):
    class Opener:
        def open(self, req, timeout):
            raise with_

    monkeypatch.setenv("FFT_MINI_KEY", "a stand-in")
    monkeypatch.setattr(rt.urllib.request, "build_opener", lambda *a: Opener())


@pytest.mark.parametrize(("wrong", "says"), [(urllib.error.URLError("no network"), "nothing sent"), (TimeoutError("timed out"), "may have been sent"),
                                             (ConnectionResetError("closed"), "may have been sent")], ids=plain_id)
def test_no_network_is_said_not_a_crash(monkeypatch, capsys, wrong, says):
    """Issue 436; its review: no answer after sending isn't "nothing sent"."""
    _answers(monkeypatch, wrong)
    assert rt.main(["163", "passed", "9 of 9"]) == 1
    assert says in capsys.readouterr().out


def test_a_refusal_or_a_redirect_says_which(monkeypatch, capsys):
    _answers(monkeypatch, urllib.error.HTTPError("u", 409, "no", None, io.BytesIO(b"already tried")))
    assert rt.main(["163", "passed"]) == 1 and "409 already tried" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["163", "passed", "--app-version"], ["163", "--app-version", "--x", "passed"]], ids=plain_id)
def test_a_version_left_out_is_said_not_a_crash(monkeypatch, capsys, args):
    """Issue 436."""
    _answers(monkeypatch, AssertionError("nothing is sent"))
    assert rt.main(args) == 2 and "needs the version" in capsys.readouterr().out
