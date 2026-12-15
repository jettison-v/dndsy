#!/bin/bash
# The nightly canary (docs/live-test-plan.md › Every night): launchd runs this on the Mac Mini at 4:00
# (scripts/ai.askdnd.live-test.plist). It opens the test seats, runs part 1 of the live test against askdnd.ai (then again
# through the DM, --via-dm), and closes
# them, then starts the D&D Beyond drift check on GitHub and checks the seats' pages in real iPhone and iPad Safari. A
# miss, or seats that won't open, goes to Sentry (askdnd-v2), which alerts Brett like the app's own errors.
# SENTRY_DSN is in ~/askdnd-tests/.env on the Mini only (scripts/set-secret.sh SENTRY_DSN --mini), never in git.
#   real_table_nightly.sh              the nightly run
#   real_table_nightly.sh --try-alert  the same, plus one deliberate miss: checks the way to Sentry
T=$HOME/askdnd-tests
cd "$T" || exit 1
set -a; [ -f "$T/.env" ] && . "$T/.env"; set +a
mkdir -p "$T/logs"
# Each run reports through askdnd.ai to Workshop Vibes' Development › Scheduled (app/fft/api.py, forwarded): ok or failed, a line of
# what happened. FFT_MINI_KEY (the Mini's own key, in ~/askdnd-tests/.env) may report only the Mini's jobs.
report() {
  [ -n "$FFT_MINI_KEY" ] || return 0
  curl -s -m 20 -o /dev/null -X POST "https://askdnd.ai/api/fft/jobs/$1" -H "X-Fft-Key: $FFT_MINI_KEY" \
    -H "Content-Type: application/json" -H "User-Agent: askdnd-mini" -d "{\"result\": \"$2\", \"words\": \"$3\"}" || true
}
# The D&D Beyond drift check (.github/workflows/ddb-drift.yml) started on GitHub once part 1 is done (issue 350, Dec 8:
# GitHub's own daily timer started it 8 to 14 hours late, and once not at all, so Workshop Vibes marked it missed). It
# reports its own run, as before; GitHub's timer stays as the backup and stands aside on a day this started it.
# It signs in with the Mini's own GitHub sign-in (gh), or GH_DRIFT_TOKEN in ~/askdnd-tests/.env where that's set.
# Without either, GitHub's timer alone runs the check.
# Whatever ends this script, killed too: the token's file (`start_drift`) and the seats' lock, if it's ours, go
auth=; held=
cleanup() { [ -z "$auth" ] || rm -f "$auth"; [ -z "$held" ] || rmdir "$T/logs/.seats-busy" 2>/dev/null; }
trap cleanup EXIT
trap 'exit 143' TERM INT HUP
start_drift() {
  # (the Mini's own GitHub sign-in, `gh auth login` done once by Brett with a one-time code at github.com/login/device, so
  # nobody copies a key; GH_DRIFT_TOKEN in ~/askdnd-tests/.env, a fine-grained token, takes its place where it's set)
  local token="${GH_DRIFT_TOKEN:-$(/opt/homebrew/bin/gh auth token -h github.com 2>/dev/null)}"
  [ -n "$token" ] || { echo "drift check: the Mini isn't signed in to GitHub (gh auth login), GitHub's own timer starts it"; return 0; }
  # (the token through a file only this user reads, removed after, so it's never on a command line `ps` shows)
  auth=$(umask 077; mktemp "$T/logs/.gh-auth.XXXXXX") || return 0
  printf 'header = "Authorization: Bearer %s"\n' "$token" > "$auth"
  code=$(curl -s -m 20 -o /dev/null -w '%{http_code}' -K "$auth" -X POST \
    "https://api.github.com/repos/jettison-v/dndsy/actions/workflows/ddb-drift.yml/dispatches" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" -H "User-Agent: askdnd-mini" -d '{"ref": "main"}')
  rm -f "$auth"; auth=
  # (204: started. Anything else and GitHub's timer runs it later today, as before; it goes to Sentry as a warning, so a
  # token that expired or lost its access is noticed: 401 or 403)
  echo "drift check started on GitHub: $([ "$code" = 204 ] && echo yes || echo "no (GitHub answered ${code:-nothing})")"
  [ "$code" = 204 ] || [ -z "$SENTRY_DSN" ] || DRIFT_CODE="${code:-nothing}" .venv/bin/python -c '
import os, sentry_sdk, time
sentry_sdk.init(dsn=os.environ["SENTRY_DSN"], environment="live-test", server_name="mac-mini", default_integrations=False)
with sentry_sdk.new_scope() as scope:
    scope.fingerprint = ["live-test", "drift-start", os.environ["DRIFT_CODE"], time.strftime("%Y-%m")]  # (a new issue each month)
    scope.set_tag("source", "live-test")
    sentry_sdk.capture_message("The Mini could not start the D&D Beyond drift check on GitHub (GitHub answered "
                               + os.environ["DRIFT_CODE"] + "): its GitHub sign-in (gh auth login) or GH_DRIFT_TOKEN, docs/live-test-plan.md", level="warning")
sentry_sdk.flush(10)' || true
}
log="$T/logs/nightly-$(date +%F).log"
# The seats are the after-deploy check's too (real_table_after_deploy.sh): wait for it, up to 20 minutes (a lock left by
# a run that died over two hours ago is dropped)
find "$T/logs" -maxdepth 1 -name .seats-busy -mmin +120 -exec rmdir {} \; 2>/dev/null
# (real_table.py touches it before each run, so it's stale only when nothing has run for 2 hours)
for _ in $(seq 240); do mkdir "$T/logs/.seats-busy" 2>/dev/null && { held=1; break; }; sleep 5; done
{
  echo "#### $(date)"
  ./real_table_seats.sh close; sleep 3
  ./real_table_seats.sh open; sleep 10  # (if a seat won't open, the run below says so and reports it)
  .venv/bin/python real_table.py --sentry "$@"
  status=$?
  # The same changes through the DM (every sheet closed, the DM's seat on the campaign page): Manage › askdnd › D&D
  # Beyond bridge's table says what each connection can change, and this keeps it true (Brett, 2026-11-04)
  .venv/bin/python real_table.py --sentry --via-dm "$@" || status=1
  if [ $# -eq 0 ]; then
    if [ $status -eq 0 ]; then report nightly ok "Part 1 and through the DM passed"; else report nightly failed "A miss: see Sentry and the night's log"; fi
    start_drift
  fi
  # Real iPhone and iPad Safari in the iOS Simulator (docs/live-test-plan.md › iPhone Safari, Nov 8): the seats' pages,
  # read-only, its own Sentry issue. Only the plain nightly (a named run or --try-alert is about part 1)
  if [ $# -eq 0 ]; then
    # (it closes the seats once their sign-ins are read: a simulator beside the seats' Chrome maxed the Mini out; issue 114)
    # (Dec 15, issue 385: Xcode updated itself and simctl waited on installing its components, which needs an admin
    # password, holding the seats for two hours. Asked first, a minute at most: then it's said, not run)
    # (-k: a simctl waiting on that password may not stop when asked, so it's made to; a quick failure, Xcode's licence
    # or no simulator tools, is said as itself, not as a slow simulator)
    simctl=$(timeout -k 10 60 xcrun simctl list devices 2>&1 >/dev/null); rc=$?
    if [ $rc -eq 124 ] || [ $rc -eq 137 ]; then
      echo "iphone: skipped, the simulator didn't answer in a minute (after an Xcode update: open Xcode on the Mini once)"
      report iphone failed "Skipped: the iOS Simulator didn't answer in a minute (after an Xcode update, open Xcode on the Mini once)"
    elif [ $rc -ne 0 ]; then
      why=$(printf '%s' "$simctl" | head -1 | tr -d '"\\' | cut -c1-150)
      echo "iphone: skipped, the simulator tools failed ($rc): $why"
      report iphone failed "Skipped: the iOS Simulator's tools failed ($rc): $why"
    elif .venv/bin/python iphone_check.py --sentry --close-seats; then report iphone ok "Every page held together"
    else status=1; report iphone failed "A miss: see Sentry and the night's log"; fi
  fi
  ./real_table_seats.sh close
  echo "#### exit $status $(date)"
} >> "$log" 2>&1
exit $status
