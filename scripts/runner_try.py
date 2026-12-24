"""The Mac Mini's go at a runner check, sent to Workshop Vibes through askdnd (WV issue 250, Dec 16): a check a person
can't run alone (several seats, the real D&D Beyond) that the Mini ran. Its key (FFT_MINI_KEY in ~/askdnd-tests/.env)
goes to askdnd, which forwards it with its runner key, as the Mini's job reports go (app/fft/api.py `runner_tried`).

    .venv/bin/python runner_try.py 163 passed "two quick Next Turns three times, 9 of 9" [--app-version 0.15.0]

On the Mini, from ~/askdnd-tests (copied there with the live test's scripts: docs/live-test-plan.md)."""

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SITE = "https://askdnd.ai"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect isn't followed: it would carry the key to another address (as askdnd's own wv.py refuses them)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirected to {newurl}: not followed", headers, fp)


def _key() -> str:
    """The Mini's key, from the environment or its .env beside this script (never printed)."""
    if os.getenv("FFT_MINI_KEY"):
        return os.environ["FFT_MINI_KEY"].strip()
    env = Path(__file__).with_name(".env")
    for line in env.read_text().splitlines() if env.exists() else []:
        if line.startswith("FFT_MINI_KEY="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def main(argv: list[str]) -> int:
    version = ""
    if "--app-version" in argv:
        i = argv.index("--app-version")
        version, argv = " ".join(argv[i + 1:i + 2]), argv[:i] + argv[i + 2:]
        if not version or version.startswith("--"):
            print("--app-version needs the version after it, like 0.15.2: nothing sent.")
            return 2
    if len(argv) < 2 or not argv[0].isdigit() or argv[1] not in ("passed", "failed", "cant"):
        print(__doc__)
        return 2
    key = _key()
    if not key:
        print("No FFT_MINI_KEY here: nothing sent.")
        return 1
    body = {"check": int(argv[0]), "result": argv[1], "words": " ".join(argv[2:])} | ({"app_version": version} if version else {})
    req = urllib.request.Request(f"{SITE}/api/fft/runner/tries", data=json.dumps(body).encode(), method="POST",
                                 headers={"X-Fft-Key": key, "Content-Type": "application/json", "User-Agent": "askdnd-mini"})
    try:
        with urllib.request.build_opener(_NoRedirects).open(req, timeout=30) as r:  # (the key goes to askdnd.ai and nowhere else)
            print(r.status, r.read().decode()[:400])
            return 0
    except urllib.error.HTTPError as e:
        print(e.code, e.read().decode()[:400] if e.fp else e.reason)
        return 1
    except urllib.error.URLError as e:  # (it never got there)
        print(f"askdnd.ai couldn't be reached ({e.reason}): nothing sent, try again.")
        return 1
    except OSError as e:  # (sent, then a timeout or a line cut: it may have been taken)
        print(f"askdnd.ai didn't answer ({e}): it may have been sent, so look at the check before trying again.")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
